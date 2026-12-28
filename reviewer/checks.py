"""The daily review: mechanical checks on a finished episode. Free (no AI calls), so it runs every day.

It catches what can be measured: backup writer or voices, late or short episodes, stories stretched out of too
little source text, repeated subjects and worn-out phrases. It can't judge whether a claim is true or a
conversation is good; the fact-check step (reviewer/editor.py) and the weekly review (reviewer/WEEKLY.md) do that.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from xpodcast.common import episodes_root, read_json
from xpodcast.style import TICS, count_tics, max_words_for, same_topic

IST = timezone(timedelta(hours=5, minutes=30))
READY_BY_HOUR = 8  # India time


def publishes_on(config: dict[str, Any], day: date) -> bool:
    days = config["show"].get("publish_days")
    return not days or day.strftime("%a").lower() in [str(d).lower() for d in days]


def segments(script: dict[str, Any]) -> list[dict[str, Any]]:
    """The script's chapters, each with its own lines."""
    ch = script.get("chapters", [])
    ends = [c["line"] for c in ch[1:]] + [len(script["lines"])]
    return [{**c, "lines": script["lines"][c["line"]:end]} for c, end in zip(ch, ends)]


def _words(lines: list[dict]) -> int:
    return sum(len(ln["text"].split()) for ln in lines)


def _names(text: str, regulars: set[str] = frozenset()) -> set[str]:
    """Capitalised names, for spotting the same closing item two days running. `regulars`: people and sources that
    are on the show all the time, so their names don't mean it's the same item."""
    common = {"One", "The", "That", "What", "And", "Thanks", "It", "If", "Google", "OpenAI", "Podcast", "Daily", "Breaking",
              "Tech", "Kotwal", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday", "December",
              "January", "When", "But", "Right", "There"}
    return {w for w in re.findall(r"\b[A-Z][A-Za-z]{3,}\b", text)} - common - regulars


def check_episode(config: dict[str, Any], day: date) -> dict[str, Any]:
    root = episodes_root(config)
    folder = root / day.isoformat()
    show = config["show"]["title"]
    if not (folder / "episode.json").exists():
        return {"show": show, "date": day.isoformat(), "score": 0, "serious": True,
                "issues": [{"check": "missing", "points": 100, "serious": True, "detail": "No episode was published."}]}
    script, digest, ep = (read_json(folder / f"{n}.json") for n in ("script", "digest", "episode"))
    issues: list[dict[str, Any]] = []

    def add(check: str, points: int, detail: str, serious: bool = False) -> None:
        issues.append({"check": check, "points": points, "serious": serious, "detail": detail})

    # --- did the pipeline run as intended?
    if script.get("writer_fallback_reason"):
        why = re.sub(r"https?://\S+", "[link]", script["writer_fallback_reason"])
        why = "the writer's API key has hit its spending limit" if "limit exceeded" in why else why[:160]
        add("backup writer", 25, f"Written by the weaker backup model ({script.get('writer')}): {why}", True)
    wanted = config.get("tts", {}).get("engine")
    if ep.get("tts") and wanted and ep["tts"] != wanted:
        add("backup voices", 10, f"Voiced with {ep['tts']} instead of {wanted} (usually a usage limit).", True)
    if ep.get("published_at"):
        t = datetime.fromisoformat(ep["published_at"]).astimezone(IST)
        if t.date() == day and t.hour >= READY_BY_HOUR and int(ep.get("version", 1) or 1) == 1:
            add("late", 5, f"Ready at {t:%-I:%M %p} India time (goal: before {READY_BY_HOUR} AM).")
    minutes, lo = ep["duration_s"] / 60, config["episode"]["min_minutes"]
    if minutes < lo * 0.8:
        add("short", 10, f"{minutes:.0f} minutes (goal: {lo}+).")

    # --- is there enough behind each story?
    items = {i["url"]: i for i in digest["items"]}
    segs = segments(script)
    stories = [s for s in segs if s.get("links")]
    thin = []
    for s in stories:
        chars = sum(len(items[ln["url"]].get("text") or "") for ln in s["links"] if ln["url"] in items)
        words = _words(s["lines"])
        if words > 1.15 * max_words_for(chars):
            thin.append(f"\"{s['title']}\" ({words} words from {chars} characters of source)")
    if thin:
        add("stretched stories", min(5 * len(thin), 20), "Too little source text for their length: " + "; ".join(thin))

    # --- has the listener heard this before?
    repeats = []
    is_news = config["episode"].get("lookback_hours", 24) <= 24  # a news show may follow a story as it develops
    src = config.get("sources", {})
    regulars = {w for s in src.get("rss", []) + [a for a in src.get("bluesky", {}).get("accounts", []) if isinstance(a, dict)]
                for w in re.findall(r"[A-Za-z]+", s.get("name", ""))}
    closing = " ".join(ln["text"] for ln in segs[-1]["lines"]) if segs and not segs[-1].get("links") else ""
    memory = max(6, config["episode"].get("topic_memory_days", 6))
    for back in range(1, memory + 1):
        p = root / (day - timedelta(days=back)).isoformat() / "script.json"
        if not p.exists():
            continue
        old = segments(read_json(p))
        for s in [] if is_news else stories:
            for o in old:
                if o.get("links") and same_topic(s["title"], o["title"]):
                    repeats.append(f"\"{s['title']}\" is close to \"{o['title']}\" {back} day(s) earlier")
        if back <= 7 and closing and old and not old[-1].get("links"):
            both = _names(closing, regulars) & _names(" ".join(ln["text"] for ln in old[-1]["lines"]), regulars)
            if len(both) >= 2 or any(re.search(r"[a-z][A-Z]", w) for w in both):  # a product name like CodeMender
                repeats.append(f"the closing item repeats the one from {back} day(s) earlier ({', '.join(sorted(both)[:3])})")
    if repeats:
        add("repeats", min(5 * len(repeats), 15), "; ".join(repeats))

    # --- worn-out phrases
    worn = [f"{label} x{n}" for label, n in count_tics([ln["text"] for ln in script["lines"]]).items()
            if n > TICS[label][1]]
    if worn:
        add("worn-out phrases", min(3 * len(worn), 9), "; ".join(worn))

    return {"show": show, "date": day.isoformat(), "score": max(0, 100 - sum(i["points"] for i in issues)),
            "serious": any(i["serious"] for i in issues), "minutes": round(minutes, 1), "stories": len(stories),
            "issues": issues, "fact_check": script.get("fact_check")}


def to_markdown(r: dict[str, Any]) -> str:
    out = [f"### {r['show']}, {r['date']}: {r['score']}/100"]
    out += [f"- **{i['check']}** (-{i['points']}): {i['detail']}" for i in r["issues"]] or ["- Nothing to flag."]
    fc = r.get("fact_check")
    if fc:
        out.append(f"- **fact-check**: {fc.get('fixed', 0)} line(s) corrected before recording; {fc.get('verdict', '')}")
    return "\n".join(out)


def week_table(config: dict[str, Any], end: date, days: int = 7) -> str:
    rows = [f"**{config['show']['title']}**\n", "| Date | Score | Issues |", "|---|---|---|"]
    scores = []
    for i in reversed(range(days)):
        day = end - timedelta(days=i)
        if not publishes_on(config, day) and not (episodes_root(config) / day.isoformat() / "episode.json").exists():
            continue  # an off day, not a missing episode
        r = check_episode(config, day)
        scores.append(r["score"])
        rows.append(f"| {r['date']} | {r['score']} | {', '.join(x['check'] for x in r['issues']) or 'none'} |")
    return "\n".join(rows) + f"\n\nAverage: {sum(scores) / max(1, len(scores)):.0f}/100\n"
