"""Breaking Tech sources that the main show doesn't have: Techmeme and Bluesky.

Techmeme is the best free signal for "what mattered in tech today": its editors pick the top
stories, and its front page lists how many other outlets and people are covering each one.
Bluesky is where many credible tech journalists and researchers now post; links they share are
a second signal. Both are free and need no API key. Every fetcher here never raises: a source
that fails is logged and skipped.
"""

from __future__ import annotations

import html
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

import requests

from xpodcast.common import Item, log
from xpodcast.fetch import USER_AGENT, trim

TECHMEME_HOME = "https://www.techmeme.com/"
TECHMEME_RIVER = "https://www.techmeme.com/river"
BSKY_FEED = "https://public.api.bsky.app/xrpc/app.bsky.feed.getAuthorFeed"
EASTERN = ZoneInfo("America/New_York")  # Techmeme's timestamps
TIMEOUT = 25


def _get(url: str, **kw: Any) -> requests.Response:
    resp = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT, **kw)
    resp.raise_for_status()
    return resp


def _text(fragment: str) -> str:
    """Inline HTML -> plain text on one line."""
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", fragment or "")).split())


def _cite(fragment: str) -> tuple[str, str]:
    """'Ben Cohen / <A ...>Wall Street Journal</A>:' -> ('Wall Street Journal', 'Ben Cohen')."""
    outlet = re.search(r"<a\b[^>]*>(.*?)</a>", fragment or "", flags=re.S | re.I)
    name = _text(outlet.group(1)) if outlet else _text(fragment).rstrip(":")
    before = _text(fragment[: outlet.start()]) if outlet else ""
    author = before.rstrip("/ ").strip() if "/" in before else ""
    return name.rstrip(":").strip(), author


# ---------------------------------------------------------------- Techmeme

def parse_river(page: str) -> list[dict[str, Any]]:
    """Every headline on techmeme.com/river: time (UTC), outlet, author, title, url and permalink id."""
    rows = []
    for sec in re.finditer(r"<H2>([^<]+)</H2>(.*?)(?=<H2>|$)", page, flags=re.S | re.I):
        try:
            day = datetime.strptime(sec.group(1).strip(), "%B %d, %Y").date()
        except ValueError:
            continue
        for row in re.finditer(r'<tr class="ritem">(.*?)</tr>', sec.group(2), flags=re.S | re.I):
            r = row.group(1)
            clock = re.search(r"(\d{1,2}:\d{2}\s*[AP]M)", r)
            cite = re.search(r"<cite>(.*?)</cite>", r, flags=re.S | re.I)
            link = re.search(r'<a href="([^"]+)"[^>]*>(.*?)</a>', r[cite.end():] if cite else r, flags=re.S | re.I)
            if not (clock and link):
                continue
            t = datetime.strptime(clock.group(1).replace(" ", ""), "%I:%M%p").time()
            outlet, author = _cite(cite.group(1)) if cite else ("Techmeme", "")
            pml = re.search(r'pml="([^"]+)"', r)
            rows.append({
                "when": datetime.combine(day, t, tzinfo=EASTERN).astimezone(timezone.utc),
                "outlet": outlet, "author": author, "title": _text(link.group(2)),
                "url": html.unescape(link.group(1)), "pml": pml.group(1) if pml else "",
            })
    return rows


def parse_home(page: str) -> dict[str, dict[str, Any]]:
    """Techmeme's front page, keyed by permalink id: each top story's rank, summary, the other
    outlets covering it ("More:") and how many people are discussing it (X, Bluesky, forums...).

    One block of the page ("clus") can hold several stories: related ones, and near the bottom a run of
    unrelated ones. Each has its own CLASS="itc1" container, so split there, or the first story in a
    block would be credited with every other story's coverage."""
    stories: dict[str, dict[str, Any]] = {}
    blocks = re.split(r'CLASS="itc1"', page, flags=re.I)[1:]
    for rank, block in enumerate(blocks):
        pml = re.search(r'CLASS="itc2" ID="([^"]+)"', block, flags=re.I)
        lead = re.search(r'CLASS="ourh" HREF="([^"]+)">(.*?)</A>', block, flags=re.S | re.I)
        if not (pml and lead):
            continue
        after = block[lead.end():]
        summary = re.search(r"&mdash;&nbsp;(.*?)</DIV>", after, flags=re.S | re.I)
        more, talk, seen = [], 0, set()
        for sec in re.finditer(r'<DIV CLASS="drhed">([^<:]+):</DIV>(.*?)(?=<DIV CLASS="drhed">|$)', after,
                               flags=re.S | re.I):
            entries = re.findall(r'<DIV CLASS="di"><CITE>(.*?)</CITE>.*?<A HREF="([^"]+)">(.*?)</A>', sec.group(2),
                                 flags=re.S | re.I)
            if sec.group(1).strip().lower() == "more":
                for cite, url, title in entries:
                    if url in seen:  # the page has a short and a full version of each list
                        continue
                    seen.add(url)
                    outlet, _ = _cite(cite)
                    more.append({"source": outlet, "url": html.unescape(url),
                                 "title": _text(title).split(" — ")[0][:200]})
            else:  # X, Bluesky, Threads, Mastodon, LinkedIn, Forums: people talking about it
                urls = {url for _, url, _ in entries} - seen
                seen |= urls
                talk += len(urls)
        stories[pml.group(1)] = {"rank": rank, "summary": _text(summary.group(1)) if summary else "",
                                 "more": more, "talk": talk}
    return stories


def techmeme_heat(story: dict[str, Any] | None) -> float:
    """How big Techmeme rates a story: front-page position, other outlets covering it, people discussing it."""
    if not story:
        return 0.0
    return max(0.0, (15 - story["rank"]) / 5) + 0.4 * min(len(story["more"]), 10) + 0.1 * min(story["talk"], 15)


def fetch_techmeme(cfg: dict[str, Any], since: datetime, max_chars: int) -> list[Item]:
    """Techmeme headlines from the window (river), enriched with front-page coverage."""
    try:
        rows = parse_river(_get(TECHMEME_RIVER).text)
    except Exception as exc:
        log.warning("Techmeme river failed: %s", exc)
        return []
    try:
        home = parse_home(_get(TECHMEME_HOME).text)
    except Exception as exc:
        log.warning("Techmeme front page failed (no coverage counts today): %s", exc)
        home = {}
    items = []
    for r in rows:
        if r["when"] < since:
            continue
        story = home.get(r["pml"])
        items.append(Item(
            source=r["outlet"] or "Techmeme",
            title=r["title"],
            url=r["url"],
            published=r["when"].isoformat(),
            author=r["author"],
            text=trim(story["summary"], max_chars) if story else "",
            kind="news",
            tags=["techmeme"] + (["techmeme-front-page"] if story else []),
            related=(story or {}).get("more", [])[:8],
            coverage=[m["source"] for m in (story or {}).get("more", [])],
            score=float(cfg.get("weight", 3)) + techmeme_heat(story),
        ))
    log.info("Techmeme: %d headlines in the window (%d on the front page)", len(items),
             sum("techmeme-front-page" in i.tags for i in items))
    return items


# ---------------------------------------------------------------- Bluesky

def _bsky_link(post: dict[str, Any]) -> tuple[str, str, str]:
    """(url, title, description) of the link a post shares, if any."""
    embed = post.get("embed") or {}
    ext = embed.get("external") or (embed.get("media") or {}).get("external")
    if ext and ext.get("uri"):
        return ext["uri"], ext.get("title", ""), ext.get("description", "")
    for facet in (post.get("record") or {}).get("facets", []) or []:
        for feat in facet.get("features", []):
            if feat.get("$type", "").endswith("#link") and feat.get("uri"):
                return feat["uri"], "", ""
    return "", "", ""


def _iso(value: str | None) -> datetime | None:
    try:
        when = datetime.fromisoformat((value or "").replace("Z", "+00:00"))
        return when if when.tzinfo else when.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def fetch_bluesky_account(handle: str, since: datetime, max_chars: int) -> list[Item]:
    try:
        feed = _get(BSKY_FEED, params={"actor": handle, "limit": 60, "filter": "posts_no_replies"}).json()
    except Exception as exc:
        log.warning("Bluesky %s failed: %s", handle, exc)
        return []
    items = []
    for entry in feed.get("feed", []):
        post = entry.get("post") or {}
        record = post.get("record") or {}
        reason = entry.get("reason") or {}
        when = _iso(reason.get("indexedAt") if reason else record.get("createdAt") or post.get("indexedAt"))
        url, title, desc = _bsky_link(post)
        if not when or when < since or not url or re.search(r"//(bsky\.app|x\.com|twitter\.com)/", url):
            continue
        sharer = handle  # the account we follow (also for its reposts)
        text = " ".join((record.get("text") or "").split())
        items.append(Item(
            source="Bluesky",
            title=title or text[:140],
            url=url,
            published=when.isoformat(),
            author=sharer,
            text=trim(f"{sharer} on Bluesky: {text}\n\n{desc}".strip(), max_chars),
            kind="social",
        ))
    return items


def fetch_bluesky(cfg: dict[str, Any], since: datetime, max_chars: int) -> list[Item]:
    accounts = cfg.get("accounts", [])
    with ThreadPoolExecutor(max_workers=8) as pool:
        batches = list(pool.map(lambda h: fetch_bluesky_account(h, since, max_chars), accounts))
    items = [it for b in batches for it in b]
    log.info("Bluesky: %d shared links from %d accounts", len(items), len(accounts))
    return items
