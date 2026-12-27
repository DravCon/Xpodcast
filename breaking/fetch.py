"""Stage 1 for Breaking Tech: collect the last 24 hours of tech and AI news and pick the stories that mattered."""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from typing import Any

from xpodcast.common import EPISODES_DIR, episodes_root, log, read_json, utcnow, write_json
from xpodcast.fetch import check_feeds, fetch_article_text, fetch_feed, fetch_hackernews, normalize_url

from xpodcast.style import recent_topics

from .rank import pick_stories
from .sources import (BSKY_FEED, TECHMEME_HOME, TECHMEME_RIVER, _get, fetch_bluesky, fetch_techmeme, parse_home,
                      parse_river)

NO_ARTICLE = re.compile(r"//([a-z]+\.)?(bsky\.app|x\.com|twitter\.com|youtube\.com|youtu\.be|reddit\.com)/", re.I)


def collect(config: dict[str, Any], since, store) -> list:
    """Every candidate headline from every source, in the window. Sources that fail are skipped."""
    src = config.get("sources", {})
    max_chars = config["episode"].get("max_chars_per_item", 3000)
    jobs = [lambda s=s: fetch_feed(s, since, max_chars, store) for s in src.get("rss", [])]
    if src.get("techmeme", {}).get("enabled", True):
        jobs.append(lambda: fetch_techmeme(src.get("techmeme", {}), since, max_chars))
    if src.get("hackernews", {}).get("enabled"):
        jobs.append(lambda: fetch_hackernews(src["hackernews"], since, max_chars))
    if src.get("bluesky", {}).get("enabled") and src["bluesky"].get("accounts"):
        jobs.append(lambda: fetch_bluesky(src["bluesky"], since, max_chars))
    with ThreadPoolExecutor(max_workers=10) as pool:
        batches = list(pool.map(lambda job: job(), jobs))
    return [it for batch in batches for it in batch]


def recently_covered(root, day: date, days: int, start: int = 1) -> tuple[set[str], list[str]]:
    """Links and headlines a show covered in its episodes from `start` to `days` days ago."""
    urls, titles = set(), []
    for i in range(start, days + 1):
        p = root / (day - timedelta(days=i)).isoformat() / "script.json"
        if p.exists():
            for s in read_json(p).get("stories", []):
                urls.add(normalize_url(s.get("url", "")))
                titles.append(s.get("headline", ""))
    return urls, [t for t in titles if t]


def add_article_text(stories: list, max_chars: int) -> None:
    """Feeds and Techmeme often carry only a sentence or two, and some outlets are paywalled. For each
    picked story with little text, fetch its article; if that fails, read another outlet's article on
    the same story (labelled with that outlet, so the hosts attribute it correctly)."""

    def readable(story) -> list[tuple[str, str]]:
        own = [("", story.url)]
        others = [(r.get("source", ""), r["url"]) for r in story.related if r.get("url")]
        return [(src, url) for src, url in own + others if not NO_ARTICLE.search(url)][:4]

    def enrich(story) -> bool:
        for src, url in readable(story):
            text = fetch_article_text(url, max_chars)
            if len(text) < 800:
                continue
            if not src:
                story.text = text
            else:
                story.text = (f"{story.text}\n\n[From {src}'s report on the same story]\n{text}").strip()
            return True
        return False

    need = [s for s in stories if len(s.text) < 800]
    with ThreadPoolExecutor(max_workers=8) as pool:
        got = sum(pool.map(enrich, need))
    log.info("article text added for %d of %d short stories", got, len(need))


def run_fetch(config: dict[str, Any], day: date, out_path) -> dict[str, Any]:
    ep = config["episode"]
    now = utcnow()
    since = now - timedelta(hours=ep.get("lookback_hours", 24))
    root = episodes_root(config)
    items = collect(config, since, root / "undated_seen.json")
    seen_urls, seen_titles = recently_covered(root, day, ep.get("skip_days_seen", 2))
    # Don't repeat what the main show (Kotwal's Daily Podcast) covered this morning or yesterday.
    main_urls, main_titles = recently_covered(EPISODES_DIR, day, 1, start=0)
    seen_urls |= main_urls
    seen_titles += main_titles
    stories, considered = pick_stories(items, config, seen_urls, seen_titles, now)
    add_article_text(stories, ep.get("max_chars_per_item", 3000))
    digest = {
        "date": day.isoformat(),
        "generated_at": now.isoformat(),
        "window_start": since.isoformat(),
        "candidates": len(items),
        "stories_considered": considered,
        "items": [s.to_dict() for s in stories],
        "recently_covered": list(dict.fromkeys(recent_topics(root, day, ep.get("topic_memory_days", 3)) + seen_titles))[:45],
    }
    write_json(out_path, digest)
    log.info("digest: %d headlines -> %d stories -> %d picked -> %s", len(items), considered, len(stories), out_path)
    return digest


def check_sources(config: dict[str, Any]) -> list[tuple[str, str, str]]:
    """Status of every source, for setup and troubleshooting."""
    results = list(check_feeds(config))
    src = config.get("sources", {})
    if src.get("techmeme", {}).get("enabled", True):
        for name, url, parse in (("Techmeme river", TECHMEME_RIVER, parse_river), ("Techmeme front page", TECHMEME_HOME, parse_home)):
            try:
                n = len(parse(_get(url).text))
                results.append((name, url, f"OK, {n} stories" if n else "no stories parsed (page layout changed?)"))
            except Exception as exc:
                results.append((name, url, f"ERROR {type(exc).__name__}: {exc}"))
    since = utcnow() - timedelta(hours=config["episode"].get("lookback_hours", 24))
    if src.get("bluesky", {}).get("enabled"):
        for handle in src["bluesky"].get("accounts", []):
            try:
                feed = _get(BSKY_FEED, params={"actor": handle, "limit": 20}).json().get("feed", [])
                results.append((f"Bluesky @{handle}", BSKY_FEED, f"OK, {len(feed)} recent posts"))
            except Exception as exc:
                results.append((f"Bluesky @{handle}", BSKY_FEED, f"ERROR {type(exc).__name__}: {exc}"))
    if src.get("hackernews", {}).get("enabled"):
        n = len(fetch_hackernews({**src["hackernews"], "fetch_articles": False}, since, 100))
        results.append(("Hacker News", "https://hn.algolia.com/api/v1/search", f"OK, {n} stories in the window"))
    return results

