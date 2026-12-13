"""Turn your X data export (following.js) and/or a copy-paste of x.com/<you>/following into a CSV.

X's archive lists followed accounts by numeric ID only. To get handles, names and bios for free,
open https://x.com/<your_handle>/following, scroll to the bottom, select all, copy, and paste
into a text file. This module parses both and writes one tidy CSV.
"""

from __future__ import annotations

import csv
import json
import re
from pathlib import Path
from typing import Any

HANDLE_RE = re.compile(r"^@([A-Za-z0-9_]{1,15})$")
UI_NOISE = {"following", "follow", "follows you", "click to unfollow", "unfollow", "verified", "·"}

TOPICS = {
    "AI": ["ai", "ml", "machine learning", "llm", "gpt", "neural", "deep learning", "agents", "openai",
           "anthropic", "deepmind", "research scientist", "nlp", "generative"],
    "Engineering": ["engineer", "developer", "software", "programmer", "open source", "rust", "python",
                    "javascript", "devops", "infra", "cto", "hacker", "code"],
    "Design": ["design", "designer", "ux", "ui", "illustrat", "typograph", "creative", "adobe", "figma", "art"],
    "Product": ["product manager", "product", "pm ", "growth", "ux research"],
    "Startups/VC": ["founder", "startup", "vc", "investor", "partner at", "y combinator", "yc", "ceo", "indie"],
    "Finance": ["finance", "markets", "investing", "stocks", "economist", "trading", "crypto", "bitcoin"],
    "News/Media": ["journalist", "reporter", "editor", "news", "podcast", "writer", "newsletter"],
}


def parse_following_js(path: Path) -> list[dict[str, str]]:
    """Parse data/following.js from the X archive -> [{account_id, user_link}]."""
    raw = path.read_text(encoding="utf-8")
    payload = raw[raw.index("["):]  # strip 'window.YTD.following.part0 = '
    rows = json.loads(payload)
    return [
        {"account_id": r["following"]["accountId"], "user_link": r["following"].get("userLink", "")}
        for r in rows if "following" in r
    ]


def parse_following_paste(text: str) -> list[dict[str, str]]:
    """Parse text copied from the x.com following page into handle/name/bio records."""
    lines = [ln.strip() for ln in text.splitlines()]
    lines = [ln for ln in lines if ln]
    idx = [i for i, ln in enumerate(lines) if HANDLE_RE.match(ln)]
    people = []
    for n, i in enumerate(idx):
        handle = HANDLE_RE.match(lines[i]).group(1)
        name = lines[i - 1] if i > 0 and not HANDLE_RE.match(lines[i - 1]) else handle
        end = idx[n + 1] - 1 if n + 1 < len(idx) else len(lines)  # stop before next person's name line
        bio_lines = [ln for ln in lines[i + 1:end] if ln.lower() not in UI_NOISE]
        people.append({"handle": handle, "name": name, "bio": " ".join(bio_lines)[:400]})
    # de-duplicate (infinite scroll can repeat rows)
    seen, unique = set(), []
    for p in people:
        if p["handle"].lower() not in seen:
            seen.add(p["handle"].lower())
            unique.append(p)
    return unique


def tag_topics(bio: str, name: str = "") -> list[str]:
    text = f" {name} {bio} ".lower()
    return [topic for topic, kws in TOPICS.items() if any(k in text for k in kws)]


def build_csv(out: Path, archive: Path | None = None, paste: Path | None = None) -> dict[str, Any]:
    ids = parse_following_js(archive) if archive else []
    people = parse_following_paste(paste.read_text(encoding="utf-8")) if paste else []
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        if people:
            w.writerow(["handle", "name", "topics", "bio", "url"])
            for p in people:
                w.writerow([p["handle"], p["name"], "; ".join(tag_topics(p["bio"], p["name"])),
                            p["bio"], f"https://x.com/{p['handle']}"])
        else:
            w.writerow(["account_id", "user_link"])
            for r in ids:
                w.writerow([r["account_id"], r["user_link"]])
    topic_counts: dict[str, int] = {}
    for p in people:
        for t in tag_topics(p["bio"], p["name"]) or ["Other"]:
            topic_counts[t] = topic_counts.get(t, 0) + 1
    return {
        "archive_count": len(ids),
        "parsed_people": len(people),
        "missing_from_paste": max(0, len(ids) - len(people)) if ids and people else None,
        "topics": dict(sorted(topic_counts.items(), key=lambda kv: -kv[1])),
        "csv": str(out),
    }
