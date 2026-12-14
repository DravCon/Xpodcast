"""Turn a day of headlines into the stories that mattered.

1. Drop anything that isn't news (deals, how-tos, puzzle hints, Ask HN...).
2. Group headlines about the same story, across outlets: same link, or titles that share
   enough of the same names and words.
3. Score each story by how widely it was reported, and by whom: an official announcement or a
   Techmeme top story counts more than one small blog; Hacker News points and people sharing it on
   Bluesky add to that. Stories matching the listener's interests get a small bonus.
4. Keep the top stories, each with the best article to read and a list of who else covered it.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any

from xpodcast.common import Item
from xpodcast.fetch import normalize_url

# Titles that are never breaking news. Extend with `exclude_titles` in the config.
DEFAULT_EXCLUDE = [
    r"\bdeals?\b", r"\b\d+% off\b", r"\bsave \$", r"\bcoupons?\b", r"\bpromo codes?\b", r"\bgift guide\b",
    r"\bblack friday\b", r"\bcyber monday\b", r"\bprime day\b", r"\bbest .{0,40}\b(to buy|for 20\d\d|right now)\b",
    r"^how to\b", r"\bhere'?s how to\b", r"\b(wordle|connections|strands|quordle|crossword)\b.{0,30}\b(hints?|answers?|today)\b",
    r"^(ask|show|tell|launch) hn\b", r"\bsponsored\b", r"\bweek in review\b", r"\bthis week in\b", r"\bpodcast\b",
    r"\bnewsletter\b", r"\bsunday reading\b", r"\bweekend reads?\b", r"\bhoroscope\b",
]

STOPWORDS = set("""
a an the and or but nor of to in on for with at by from as is are was were be been being am it its this that
these those after amid over into about than then just now new news says say said saying report reports reported
reportedly according could would should will can may might must what why how who whom when where which while more
most less up out off via vs per inc co ltd corp company companies firm their his her they them we you our your i
he she has have had do does did not no yes also first last latest today week year years day days month months
one two three four five six seven eight nine ten million billion people sources source exclusive update updated
here there all any some its own like get gets got make makes made big top way ways next back still even amp
""".split())

KIND_WEIGHT = {"official": 3.0, "news": 1.5, "blog": 1.0, "newsletter": 1.0}
SMALL_ROUND = re.compile(r"\b(rais(es|ed|ing)|funding|Series [A-D]|seed round)\b", re.I)
BIG_MONEY = re.compile(r"\$\s?\d+(\.\d+)?\s?(B\b|billion)|\b(IPO|acquir|merger|valuation of \$\d+(\.\d+)?B)", re.I)


# ---------------------------------------------------------------- filtering

def is_excluded(title: str, patterns: list[str]) -> bool:
    return any(re.search(p, title, flags=re.I) for p in patterns)


# ---------------------------------------------------------------- grouping

def _stem(w: str) -> str:
    w = w.lower().strip("'’.-")
    for suf in ("'s", "’s"):
        if w.endswith(suf):
            w = w[: -len(suf)]
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 4 and w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w


def title_tokens(title: str) -> tuple[frozenset[str], frozenset[str]]:
    """(words, key words). Key words are names, products and numbers: capitalised words that aren't the
    first word, anything with a digit, acronyms. Two headlines about one story share at least one."""
    words = re.findall(r"[A-Za-z0-9][A-Za-z0-9.+’'\-]*", title)
    tokens, keys = set(), set()
    for n, raw in enumerate(words):
        w = _stem(raw)
        if not w or w in STOPWORDS or (len(w) < 3 and not any(c.isdigit() for c in w)):
            continue
        tokens.add(w)
        if any(c.isdigit() for c in raw) or (raw.isupper() and len(raw) >= 2) or (n > 0 and raw[0].isupper()):
            keys.add(w)
    return frozenset(tokens), frozenset(keys)


def similarity(a: tuple[frozenset[str], frozenset[str]], b: tuple[frozenset[str], frozenset[str]]) -> float:
    """Overlap of two headlines' words (0 = unrelated). Needs a shared name/number and 2+ shared words."""
    (ta, ka), (tb, kb) = a, b
    shared = ta & tb
    if len(shared) < 2 or not (shared & (ka | kb)) or not ta or not tb:
        return 0.0
    sim = len(shared) / min(len(ta), len(tb))
    return sim if (len(shared) >= 3 and sim >= 0.4) or sim >= 0.6 else 0.0


def group(items: list[Item]) -> list[list[Item]]:
    """Cluster headlines about the same story (same link, or similar titles)."""
    clusters: list[list[Item]] = []
    toks: list[list[tuple]] = []
    by_url: dict[str, int] = {}
    for it in sorted(items, key=lambda i: -i.score):
        key = normalize_url(it.url)
        t = title_tokens(it.title)
        idx = by_url.get(key)
        if idx is None:
            best, best_sim = None, 0.0
            for i, members in enumerate(toks):
                sim = max(similarity(t, m) for m in members)
                if sim > best_sim:
                    best, best_sim = i, sim
            idx = best
        if idx is None:
            clusters.append([])
            toks.append([])
            idx = len(clusters) - 1
        clusters[idx].append(it)
        toks[idx].append(t)
        by_url.setdefault(key, idx)
        for r in it.related:  # other outlets' links for this story (from Techmeme)
            by_url.setdefault(normalize_url(r.get("url", "")), idx)
    return clusters


# ---------------------------------------------------------------- scoring

def outlet_key(name: str) -> str:
    """'The New York Times' and 'New York Times' are the same outlet."""
    return re.sub(r"^the\s+|\s*\(.*?\)$", "", name.strip().lower())


def channel(it: Item) -> str:
    """Who reported or shared it: an outlet, Hacker News, or one Bluesky account."""
    if it.kind == "social":
        return f"Bluesky: {it.author}"
    return outlet_key(it.source)


def item_weight(it: Item, weights: dict[str, float]) -> float:
    if it.kind == "hn":
        return min(it.points / 100, 4.0)
    if it.kind == "social":
        return 0.75
    base = weights.get(outlet_key(it.source), KIND_WEIGHT.get(it.kind, 1.0))
    return max(base, it.score)  # Techmeme items carry their own score (weight + front-page heat)


def story_score(cluster: list[Item], weights: dict[str, float], interests: list[str],
                now: datetime | None = None) -> float:
    best: dict[str, float] = {}
    for it in cluster:
        ch = channel(it)
        best[ch] = max(best.get(ch, 0.0), item_weight(it, weights))
    social = sum(v for k, v in best.items() if k.startswith("Bluesky: "))
    score = sum(v for k, v in best.items() if not k.startswith("Bluesky: ")) + min(social, 3.0)
    # other outlets Techmeme lists as covering the story, that we didn't fetch ourselves
    extra = {outlet_key(c) for it in cluster for c in it.coverage} - set(best)
    score += 0.3 * min(len(extra), 10)
    titles = " ".join(it.title for it in cluster)
    if any(re.search(rf"\b{re.escape(k)}\b", titles, flags=re.I) for k in interests):
        score += 1.0
    if SMALL_ROUND.search(titles) and not BIG_MONEY.search(titles):
        score -= 3.0  # a startup's funding round is everywhere on press-release wires, but rarely big news
    if now:
        newest = max(datetime.fromisoformat(it.published) for it in cluster)
        score += 0.5 if now - newest < timedelta(hours=8) else 0.0
    return round(score, 2)


def is_news(cluster: list[Item]) -> bool:
    """A link only a single person shared on Bluesky isn't news yet; two people, or any outlet, is."""
    if any(it.kind != "social" for it in cluster):
        return True
    return len({it.author for it in cluster}) >= 2


def representative(cluster: list[Item]) -> Item:
    """The article the hosts read: an official announcement with real text, else the fullest article."""
    def rank(it: Item) -> tuple:
        return (it.kind == "official" and len(it.text) >= 400, it.kind != "social", it.kind != "hn",
                min(len(it.text), 2500), it.score)
    return max(cluster, key=rank)


def label(it: Item) -> str:
    if it.kind == "hn":
        return f"Hacker News ({it.points} points)"
    if it.kind == "social":
        return f"shared on Bluesky by {it.author}"
    if "techmeme-front-page" in it.tags:
        return f"{it.source} (a top story on Techmeme)"
    return it.source


def summarize(cluster: list[Item], score: float) -> Item:
    rep = representative(cluster)
    seen_urls = {normalize_url(rep.url)}
    related: list[dict[str, str]] = []
    for it in cluster:
        for r in [{"source": label(it), "title": it.title, "url": it.url}] + list(it.related):
            key = normalize_url(r.get("url", ""))
            if key and key not in seen_urls:
                seen_urls.add(key)
                related.append({"source": r.get("source", ""), "title": r.get("title", ""), "url": r["url"]})
    coverage: list[str] = []
    for c in [label(it) for it in cluster] + [c for it in cluster for c in it.coverage]:
        if c and c not in coverage:
            coverage.append(c)
    return Item(**{**rep.to_dict(), "related": related[:8], "coverage": coverage, "score": score,
                   "points": max(it.points for it in cluster),
                   "comments_url": next((it.comments_url for it in cluster if it.comments_url), "")})


def covered_recently(cluster: list[Item], seen_urls: set[str], seen_titles: list[str]) -> bool:
    if any(normalize_url(it.url) in seen_urls for it in cluster):
        return True
    old = [title_tokens(t) for t in seen_titles]
    for it in cluster:
        t = title_tokens(it.title)
        if any(len(t[0] & o[0]) >= 3 and similarity(t, o) >= 0.75 for o in old):
            return True
    return False


def pick_stories(items: list[Item], cfg: dict[str, Any], seen_urls: set[str] | None = None,
                 seen_titles: list[str] | None = None, now: datetime | None = None) -> tuple[list[Item], int]:
    """Filter, group, score and pick. Returns (stories best first, number of stories considered)."""
    patterns = DEFAULT_EXCLUDE + list(cfg.get("exclude_titles", []))
    items = [it for it in items if it.title and not is_excluded(it.title, patterns)]
    weights = {outlet_key(s["name"]): float(s["weight"]) for s in cfg.get("sources", {}).get("rss", []) if "weight" in s}
    interests = cfg.get("interest_keywords", [])
    clusters = [c for c in group(items) if is_news(c)]
    scored = []
    for c in clusters:
        if covered_recently(c, seen_urls or set(), seen_titles or []):
            continue
        scored.append((story_score(c, weights, interests, now), c))
    ep = cfg["episode"]
    # A story needs real coverage to count as breaking news. Below the bar it's left out, and a quiet
    # day makes a shorter episode instead of one padded with minor stories.
    scored = [sc for sc in scored if sc[0] >= ep.get("min_score", 0)]
    scored.sort(key=lambda sc: -sc[0])
    cap, per_source, out = ep.get("max_per_source", 3), {}, []
    for score, c in scored:
        story = summarize(c, score)
        if per_source.get(story.source, 0) >= cap:
            continue
        per_source[story.source] = per_source.get(story.source, 0) + 1
        out.append(story)
        if len(out) == ep.get("max_items", 16):
            break
    return out, len(clusters)
