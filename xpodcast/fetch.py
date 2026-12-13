"""Stage 1: collect the last day's posts from RSS/Atom feeds, Hacker News and arXiv."""

from __future__ import annotations

import calendar
import html
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import feedparser
import requests

from .common import EPISODES_DIR, Item, episodes_root, log, read_json, utcnow, write_json

USER_AGENT = "Mozilla/5.0 (compatible; xpodcast/0.1; personal podcast feed reader)"
HN_SEARCH = "https://hn.algolia.com/api/v1/search"
HF_PAPERS = "https://huggingface.co/api/daily_papers"

# Default ranking weights (override per source with `boost:` in config.yaml).
# Hacker News stories score their points (150+), so these place each kind relative to HN.
BOOST_FOLLOWED = 1000   # blogs of people you follow on X: always considered first
BOOST_SOURCE = 300      # other blogs, newsletters and news sites
BOOST_PAPER = 250       # arXiv papers, plus their Hugging Face upvotes
TIMEOUT = 20


# ---------------------------------------------------------------- helpers

def normalize_url(url: str) -> str:
    """Canonical form used for de-duplication (drops tracking params, fragments, trailing slash)."""
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return url
    query = "&".join(
        p for p in parts.query.split("&")
        if p and not p.lower().startswith(("utm_", "ref=", "source="))
    )
    host = parts.netloc.lower().removeprefix("www.")
    path = parts.path.rstrip("/") or "/"
    return urlunsplit(("https", host, path, query, ""))


def html_to_text(raw: str) -> str:
    """Turn feed HTML into readable plain text."""
    if not raw:
        return ""
    try:
        import trafilatura

        text = trafilatura.extract(f"<html><body>{raw}</body></html>", include_comments=False)
        if text:
            return text.strip()
    except Exception:  # trafilatura is best-effort
        pass
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw, flags=re.S | re.I)
    text = re.sub(r"<br\s*/?>|</p>|</li>|</h\d>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    text = re.sub(r"[ \t]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


def trim(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    cut = text[:limit]
    # end on a sentence boundary when possible
    stop = max(cut.rfind(". "), cut.rfind("\n"))
    return (cut[: stop + 1] if stop > limit * 0.6 else cut).rstrip() + " […]"


def _entry_time(entry: Any) -> datetime | None:
    for key in ("published_parsed", "updated_parsed", "created_parsed"):
        t = entry.get(key)
        if t:
            return datetime.fromtimestamp(calendar.timegm(t), tz=timezone.utc)
    return None


def _entry_html(entry: Any) -> str:
    if entry.get("content"):
        return max((c.get("value", "") for c in entry["content"]), key=len)
    return entry.get("summary", "") or entry.get("description", "")


# ---------------------------------------------------------------- undated feeds

UNDATED_SEEN = EPISODES_DIR / "undated_seen.json"


def undated_new(feed: str, links: list[str], store_path=None) -> list[str]:
    """For feeds without dates: return links not seen before, and remember them.

    The first time a feed is seen, everything is recorded and nothing is returned,
    so the back catalogue doesn't flood the episode. The store is committed with the episodes.
    """
    path = store_path or UNDATED_SEEN
    store = read_json(path) if path.exists() else {}
    known = set(store.get(feed, []))
    first_time = feed not in store
    new = [] if first_time else [u for u in links if u not in known]
    if first_time or new:
        store[feed] = sorted(known | set(links))
        write_json(path, store)
    return new


# ---------------------------------------------------------------- sources

def fetch_feed(src: dict[str, Any], since: datetime, max_chars: int, store_path=None) -> list[Item]:
    """Return items newer than `since` from one RSS/Atom feed. Never raises.

    `store_path` is where undated feeds remember what they've seen (default: episodes/undated_seen.json)."""
    name, url = src["name"], src["url"]
    try:
        resp = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT)
        resp.raise_for_status()
        parsed = feedparser.parse(resp.content)
    except Exception as exc:  # network errors, 404s, etc.
        log.warning("feed failed: %s (%s): %s", name, url, exc)
        return []
    items: list[Item] = []
    undated = [e["link"] for e in parsed.entries if e.get("link") and not _entry_time(e)]
    fresh = set(undated_new(name, undated, store_path)) if undated else set()
    for entry in parsed.entries:
        when = _entry_time(entry)
        if not when and entry.get("link") in fresh:
            when = utcnow()  # first time we've seen this undated post: treat it as new today
        title = html.unescape(entry.get("title") or "").strip()
        if not when or when < since or not entry.get("link") or not title:
            continue
        items.append(Item(
            source=name,
            title=title,
            url=entry["link"],
            published=when.isoformat(),
            author=entry.get("author", ""),
            handle=src.get("handle", ""),
            text=trim(html_to_text(_entry_html(entry)), max_chars),
            tags=[t.get("term", "") for t in entry.get("tags", []) if t.get("term")][:6],
            kind=src.get("kind", "blog"),
            boost=int(src.get("boost", BOOST_FOLLOWED if src.get("handle") else BOOST_SOURCE)),
        ))
    log.info("feed %-40s %d new", name, len(items))
    return items


def fetch_article_text(url: str, max_chars: int) -> str:
    try:
        resp = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT)
        if resp.status_code != 200 or "html" not in resp.headers.get("content-type", ""):
            return ""
        import trafilatura

        return trim(trafilatura.extract(resp.text, include_comments=False) or "", max_chars)
    except Exception as exc:
        log.debug("article fetch failed %s: %s", url, exc)
        return ""


def fetch_hackernews(cfg: dict[str, Any], since: datetime, max_chars: int) -> list[Item]:
    """Top Hacker News stories from the window, filtered by points."""
    params = {
        "tags": "story",
        "numericFilters": f"created_at_i>{int(since.timestamp())},points>={cfg.get('min_points', 150)}",
        "hitsPerPage": 50,
    }
    try:
        resp = requests.get(HN_SEARCH, params=params, timeout=TIMEOUT)
        resp.raise_for_status()
        hits = resp.json().get("hits", [])
    except Exception as exc:
        log.warning("Hacker News failed: %s", exc)
        return []
    hits.sort(key=lambda h: h.get("points") or 0, reverse=True)
    items = []
    for h in hits[: cfg.get("max_items", 12)]:
        hn_url = f"https://news.ycombinator.com/item?id={h['objectID']}"
        items.append(Item(
            source="Hacker News",
            title=h.get("title", ""),
            url=h.get("url") or hn_url,
            published=datetime.fromtimestamp(h["created_at_i"], tz=timezone.utc).isoformat(),
            author=h.get("author", ""),
            points=int(h.get("points") or 0),
            comments_url=hn_url,
            text=trim(html_to_text(h.get("story_text") or ""), max_chars),
            kind="hn",
        ))
    if cfg.get("fetch_articles", True):
        need = [it for it in items if not it.text and it.url != it.comments_url]
        with ThreadPoolExecutor(max_workers=6) as pool:
            for it, text in zip(need, pool.map(lambda i: fetch_article_text(i.url, max_chars), need)):
                it.text = text
    log.info("Hacker News: %d stories >= %s points", len(items), cfg.get("min_points"))
    return items


def _iso(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return None


def _paper_time(row: dict[str, Any]) -> datetime | None:
    """When the paper was featured on Daily Papers (falls back to its arXiv date)."""
    paper = row.get("paper") or {}
    for value in (paper.get("submittedOnDailyAt"), row.get("submittedOnDailyAt"),
                  row.get("publishedAt"), paper.get("publishedAt")):
        when = _iso(value or "")
        if when:
            return when
    return None


def _get_papers() -> list[dict[str, Any]]:
    resp = requests.get(HF_PAPERS, params={"limit": 100}, headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT)
    resp.raise_for_status()
    rows = resp.json()
    return rows if isinstance(rows, list) else []


def fetch_papers(cfg: dict[str, Any], since: datetime, max_chars: int) -> list[Item]:
    """Notable new arXiv papers, as upvoted by the community on Hugging Face Daily Papers.

    Raw arXiv lists hundreds of AI papers a day; Daily Papers is a curated, upvoted shortlist.
    """
    # Papers trend for a day or two after they're featured, and none are featured at weekends,
    # so look further back than for blogs (repeats are still skipped via skip_days_seen).
    since = min(since, utcnow() - timedelta(hours=cfg.get("lookback_hours", 72)))
    try:
        rows = _get_papers()
    except Exception as exc:
        log.warning("arXiv papers (Hugging Face Daily Papers) failed: %s", exc)
        return []
    items = []
    for row in rows:
        paper = row.get("paper") or {}
        pid = paper.get("id")
        when = _paper_time(row)
        upvotes = int(paper.get("upvotes") or 0)
        if not pid or not when or when < since or upvotes < cfg.get("min_upvotes", 10):
            continue
        names = [a.get("name", "") for a in paper.get("authors", []) if a.get("name")]
        authors = ", ".join(names[:3]) + (" et al." if len(names) > 3 else "")
        items.append(Item(
            source="arXiv",
            title=" ".join((paper.get("title") or row.get("title") or "").split()),
            url=f"https://arxiv.org/abs/{pid}",
            published=when.isoformat(),
            author=authors,
            text=trim(" ".join((paper.get("summary") or "").split()), max_chars),
            kind="paper",
            boost=int(cfg.get("boost", BOOST_PAPER)) + upvotes,
            upvotes=upvotes,
        ))
    items.sort(key=lambda i: i.upvotes, reverse=True)
    items = items[: cfg.get("max_items", 3)]
    log.info("arXiv papers: %d with >= %s upvotes", len(items), cfg.get("min_upvotes", 10))
    return items


# ---------------------------------------------------------------- selection

def recently_used_urls(day: date, days: int, root=None) -> set[str]:
    """URLs already covered in the previous `days` episodes, so we don't repeat ourselves."""
    seen: set[str] = set()
    for i in range(1, days + 1):
        p = (root or EPISODES_DIR) / (day - timedelta(days=i)).isoformat() / "digest.json"
        if p.exists():
            seen.update(normalize_url(it["url"]) for it in read_json(p).get("items", []))
    return seen


def select(items: list[Item], seen: set[str], max_items: int, max_per_source: int = 4) -> list[Item]:
    """De-duplicate and rank: people you follow first, then newsletters, papers and HN by weight.

    No single source (other than Hacker News) gets more than `max_per_source` slots,
    so one prolific blog can't crowd everything else out.
    """
    merged: dict[str, Item] = {}
    for it in items:
        key = normalize_url(it.url)
        if key in seen:
            continue
        if key in merged:  # same link from a blog and from HN: credit the person you follow, keep HN points
            cur = merged[key]
            if (it.handle and not cur.handle) or (it.boost > cur.boost and not cur.handle):
                merged[key], cur, it = it, it, cur
            cur.points = max(cur.points, it.points)
            cur.comments_url = cur.comments_url or it.comments_url
            if len(it.text) > len(cur.text):
                cur.text = it.text
            continue
        merged[key] = it

    def score(it: Item) -> float:
        boost = it.boost or (BOOST_FOLLOWED if it.handle else 0)
        return boost + it.points + (50 if len(it.text) > 500 else 0)

    chosen: list[Item] = []
    per_source: dict[str, int] = {}
    for it in sorted(merged.values(), key=score, reverse=True):
        if it.source != "Hacker News" and per_source.get(it.source, 0) >= max_per_source:
            continue
        per_source[it.source] = per_source.get(it.source, 0) + 1
        chosen.append(it)
        if len(chosen) == max_items:
            break
    return chosen


def run_fetch(config: dict[str, Any], day: date, out_path) -> dict[str, Any]:
    ep = config["episode"]
    since = utcnow() - timedelta(hours=ep.get("lookback_hours", 26))
    max_chars = ep.get("max_chars_per_item", 3500)
    sources = config.get("sources", {})

    root = episodes_root(config, EPISODES_DIR)
    store = root / "undated_seen.json"
    with ThreadPoolExecutor(max_workers=8) as pool:
        batches = list(pool.map(lambda s: fetch_feed(s, since, max_chars, store), sources.get("rss", [])))
    items = [it for batch in batches for it in batch]
    hn = sources.get("hackernews", {})
    if hn.get("enabled"):
        items += fetch_hackernews(hn, since, max_chars)
    papers = sources.get("arxiv", {})
    if papers.get("enabled"):
        items += fetch_papers(papers, since, max_chars)

    chosen = select(items, recently_used_urls(day, ep.get("skip_days_seen", 3), root), ep.get("max_items", 20),
                    ep.get("max_per_source", 4))
    digest = {
        "date": day.isoformat(),
        "generated_at": utcnow().isoformat(),
        "window_start": since.isoformat(),
        "candidates": len(items),
        "items": [it.to_dict() for it in chosen],
    }
    write_json(out_path, digest)
    log.info("digest: %d candidates -> %d selected -> %s", len(items), len(chosen), out_path)
    return digest


def check_feeds(config: dict[str, Any]) -> list[tuple[str, str, str]]:
    """Report the status of every configured feed (for setup / troubleshooting)."""
    results = []
    for src in config.get("sources", {}).get("rss", []):
        try:
            resp = requests.get(src["url"], headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT)
            parsed = feedparser.parse(resp.content)
            if resp.status_code != 200:
                status = f"HTTP {resp.status_code}"
            elif not parsed.entries:
                status = "no entries"
            else:
                latest = max((_entry_time(e) for e in parsed.entries if _entry_time(e)), default=None)
                status = f"OK, {len(parsed.entries)} entries, latest {latest:%Y-%m-%d}" if latest else "OK (no dates)"
        except Exception as exc:
            status = f"ERROR {type(exc).__name__}: {exc}"
        results.append((src["name"], src["url"], status))
    if config.get("sources", {}).get("arxiv", {}).get("enabled"):
        try:
            rows = _get_papers()
            times = [t for t in map(_paper_time, rows) if t]
            status = (f"OK, {len(rows)} papers, top upvotes "
                      f"{max((int((r.get('paper') or {}).get('upvotes') or 0) for r in rows), default=0)}, "
                      f"newest featured {max(times):%Y-%m-%d %H:%M} UTC" if rows and times else "no papers")
        except Exception as exc:
            status = f"ERROR {type(exc).__name__}: {exc}"
        results.append(("arXiv (Hugging Face Daily Papers)", HF_PAPERS, status))
    return results
