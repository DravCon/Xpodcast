"""Stage 1: collect the last day's posts from RSS/Atom feeds and Hacker News."""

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

from .common import EPISODES_DIR, Item, log, read_json, utcnow, write_json

USER_AGENT = "Mozilla/5.0 (compatible; xpodcast/0.1; personal podcast feed reader)"
HN_SEARCH = "https://hn.algolia.com/api/v1/search"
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


# ---------------------------------------------------------------- sources

def fetch_feed(src: dict[str, Any], since: datetime, max_chars: int) -> list[Item]:
    """Return items newer than `since` from one RSS/Atom feed. Never raises."""
    name, url = src["name"], src["url"]
    try:
        resp = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT)
        resp.raise_for_status()
        parsed = feedparser.parse(resp.content)
    except Exception as exc:  # network errors, 404s, etc.
        log.warning("feed failed: %s (%s): %s", name, url, exc)
        return []
    items: list[Item] = []
    for entry in parsed.entries:
        when = _entry_time(entry)
        if not when or when < since or not entry.get("link"):
            continue
        items.append(Item(
            source=name,
            title=html.unescape(entry.get("title", "(untitled)")).strip(),
            url=entry["link"],
            published=when.isoformat(),
            author=entry.get("author", ""),
            handle=src.get("handle", ""),
            text=trim(html_to_text(_entry_html(entry)), max_chars),
            tags=[t.get("term", "") for t in entry.get("tags", []) if t.get("term")][:6],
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
        ))
    if cfg.get("fetch_articles", True):
        need = [it for it in items if not it.text and it.url != it.comments_url]
        with ThreadPoolExecutor(max_workers=6) as pool:
            for it, text in zip(need, pool.map(lambda i: fetch_article_text(i.url, max_chars), need)):
                it.text = text
    log.info("Hacker News: %d stories >= %s points", len(items), cfg.get("min_points"))
    return items


# ---------------------------------------------------------------- selection

def recently_used_urls(day: date, days: int) -> set[str]:
    """URLs already covered in the previous `days` episodes, so we don't repeat ourselves."""
    seen: set[str] = set()
    for i in range(1, days + 1):
        p = EPISODES_DIR / (day - timedelta(days=i)).isoformat() / "digest.json"
        if p.exists():
            seen.update(normalize_url(it["url"]) for it in read_json(p).get("items", []))
    return seen


def select(items: list[Item], seen: set[str], max_items: int) -> list[Item]:
    """De-duplicate and rank. People you follow come first, then HN by points."""
    merged: dict[str, Item] = {}
    for it in items:
        key = normalize_url(it.url)
        if key in seen:
            continue
        if key in merged:  # same link from a blog and from HN: credit the person you follow, keep HN points
            cur = merged[key]
            if it.handle and not cur.handle:
                merged[key], cur, it = it, it, cur
            cur.points = max(cur.points, it.points)
            cur.comments_url = cur.comments_url or it.comments_url
            if len(it.text) > len(cur.text):
                cur.text = it.text
            continue
        merged[key] = it

    def score(it: Item) -> float:
        followed = 1000 if it.handle else 0
        return followed + it.points + (50 if len(it.text) > 500 else 0)

    ranked = sorted(merged.values(), key=score, reverse=True)
    return ranked[:max_items]


def run_fetch(config: dict[str, Any], day: date, out_path) -> dict[str, Any]:
    ep = config["episode"]
    since = utcnow() - timedelta(hours=ep.get("lookback_hours", 26))
    max_chars = ep.get("max_chars_per_item", 3500)
    sources = config.get("sources", {})

    with ThreadPoolExecutor(max_workers=8) as pool:
        batches = list(pool.map(lambda s: fetch_feed(s, since, max_chars), sources.get("rss", [])))
    items = [it for batch in batches for it in batch]
    hn = sources.get("hackernews", {})
    if hn.get("enabled"):
        items += fetch_hackernews(hn, since, max_chars)

    chosen = select(items, recently_used_urls(day, ep.get("skip_days_seen", 3)), ep.get("max_items", 20))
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
    return results
