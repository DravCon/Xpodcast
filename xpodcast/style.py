"""Quality rules shared by the writer (which follows them) and the reviewer (which checks them)."""

from __future__ import annotations

import re
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from .common import read_json

# Verbal habits that are fine once and grating when they come back every segment.
# label (shown to the writer) -> (pattern, how many uses per episode are fine)
TICS: dict[str, tuple[str, int]] = {
    '"X isn\'t the same as Y" / "that doesn\'t tell us..." / "that doesn\'t mean..."':
        (r"\b(?:is|are|does|do)n[’']?t (?:the same (?:as|thing)|tell (?:us|you|me)|mean\b)|\bnot the same (?:as|thing)", 3),
    '"I\'d want to see..." / "I\'d watch for..." / "I\'d like to know..."':
        (r"\bI[’']d (?:want|watch|like|ask|look)\b|\bthat[’']s what I[’']d (?:want|watch)", 4),
    '"all over the (tech) press" / "making waves" / "everywhere today"':
        (r"\ball over the\b|\bmaking waves\b|\beverywhere today\b", 1),
    '"Hold on" / "Hang on" / "Wait, ..."': (r"\b(?:hold on|hang on)\b|(?:^|[.!?—] )wait\b", 4),
    '"Classic ..." as a reaction': (r"(?:^|[.!?] )classic\b", 1),
}


def count_tics(texts: list[str]) -> dict[str, int]:
    return {label: sum(len(re.findall(pat, t, flags=re.I)) for t in texts) for label, (pat, _) in TICS.items()}


def used_up_tics(texts: list[str]) -> list[str]:
    """Habits that have already had their fair share of this episode."""
    return [label for label, n in count_tics(texts).items() if n >= TICS[label][1]]


def max_words_for(source_chars: int, per_char: float = 0.25, base: int = 120) -> int:
    """How many words of dialogue a story's source text can honestly carry.

    A 150-character blurb supports about 150 words; an article of 2,000+ characters supports a full segment.
    Beyond that the hosts have run out of facts and start speculating."""
    return int(base + per_char * source_chars)


# ---------------------------------------------------------------- topics covered lately

_STOP = set("""a an the and or but of to in on for with at by from as is are was were be it its this that these those
who what when where why how which gets get got goes your you our their they we i one two not no isn aren doesn don
more less than into out up down over under still even just new ai same about can could does do did has have had
mean meaning make makes keep keeps good really actually need needs want wants""".split())


def _stem(w: str) -> str:
    for a, b in (("ies", "y"), ("ers", ""), ("er", ""), ("ing", ""), ("ed", ""), ("es", "e"), ("s", "")):
        if len(w) > len(a) + 3 and w.endswith(a):
            return w[: -len(a)] + b
    return w


def topic_words(title: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", re.sub(r"[’']\w+", "", title.lower()))
    return {_stem(w) for w in words if len(w) > 2 and w not in _STOP}


def same_topic(a: str, b: str) -> bool:
    """Do two chapter titles look like the same subject? ("Who Grades the Agent?" / "Who Grades the Agent Grader?")"""
    ta, tb = topic_words(a), topic_words(b)
    shared = ta & tb
    return len(shared) >= 2 and len(shared) / min(len(ta), len(tb)) >= 0.6


def recent_topics(root: Path, day: date, days: int) -> list[str]:
    """Chapter titles and closing items of the last `days` episodes, newest first.

    Links alone don't catch a repeat: two posts about grading agents have different URLs but make the same segment."""
    out: list[str] = []
    for i in range(1, days + 1):
        p = root / (day - timedelta(days=i)).isoformat() / "script.json"
        if not p.exists():
            continue
        script = read_json(p)
        chapters: list[dict[str, Any]] = script.get("chapters", [])
        out += [c["title"] for c in chapters if c.get("links")]
        if chapters and not chapters[-1].get("links") and chapters[-1]["line"] > 0:
            closing = " ".join(ln["text"] for ln in script["lines"][chapters[-1]["line"]:])
            out.append("(closing item) " + closing[:160])
    return list(dict.fromkeys(out))
