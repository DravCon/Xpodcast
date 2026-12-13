"""Stage 2: turn the day's digest into a two-host dialogue script (JSON)."""

from __future__ import annotations

import json
import os
import re
from datetime import date
from typing import Any


from .common import PROMPTS_DIR, gemini_generate, log

WORDS_PER_MINUTE = 148  # measured: Kokoro voices, including pauses
SPEAKING_RATE = {"kokoro": 148, "gemini": 167}  # measured words per minute for each voice engine


def words_per_minute(config: dict[str, Any]) -> int:
    engine = os.environ.get("XPODCAST_TTS") or config.get("tts", {}).get("engine", "kokoro")
    return SPEAKING_RATE.get(engine, WORDS_PER_MINUTE)


def _lines_prop(host_names: list[str]) -> dict[str, Any]:
    return {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {
                "speaker": {"type": "string", "enum": host_names},
                "text": {"type": "string"},
            },
            "required": ["speaker", "text"],
            "additionalProperties": False,
        },
    }


def plan_schema(host_names: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "title": {"type": "string"},
            "summary": {"type": "string"},
            "segments": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "items": {"type": "array", "items": {"type": "integer"}},
                        "headline": {"type": "string"},
                        "angle": {"type": "string"},
                    },
                    "required": ["items", "headline", "angle"],
                    "additionalProperties": False,
                },
            },
            "intro_lines": _lines_prop(host_names),
            "outro_lines": _lines_prop(host_names),
        },
        "required": ["title", "summary", "segments", "intro_lines", "outro_lines"],
        "additionalProperties": False,
    }


def segment_schema(host_names: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {"lines": _lines_prop(host_names)},
        "required": ["lines"],
        "additionalProperties": False,
    }


PLAN_TASK = """

---

TASK (part 1 of the episode): plan today's show.
- "segments": the 6 to 9 stories to cover, most important first (fewer only if the material is thin). Each has "items" (the Item numbers it draws on), a short "headline" of 3-8 words that works as a chapter title (e.g. "Seagate sells out its hard drives"), and an "angle": one sentence on what the hosts should dig into.
- "intro_lines": the opening, about {intro_words} words: welcome, the date, and a teaser of the top 2-3 segments.
- "outro_lines": the close, about {outro_words} words: one thing to watch, then a short sign-off.
- "title": a short, specific episode title. "summary": 2-3 sentence show notes.
"""

SEGMENT_TASK = """

---

TASK: write segment {num} of {total} of today's episode, about this story only:
Headline: {headline}
Angle: {angle}

Length: {words} words of dialogue (between {lo} and {hi}). Cover what happened, why it matters for people who build products, and one sharp question, caveat or takeaway. Make it a lively back-and-forth: mostly short turns, at least two quick reaction lines, and one moment of humor or friendly disagreement.
The previous line of the show was ({prev_speaker}): "{prev_text}"
Start with a natural hand-off from that line into this story.{next_hint} Do not welcome listeners, recap other stories, or sign off. Return only "lines".
"""


def length_range(config: dict[str, Any]) -> tuple[int, int]:
    ep = config["episode"]
    return ep.get("min_minutes", 15), ep.get("max_minutes", 20)


def build_system_prompt(config: dict[str, Any], day: date) -> str:
    hosts = config["hosts"]
    lo, hi = length_range(config)
    template = (PROMPTS_DIR / "script_writer.md").read_text(encoding="utf-8")
    return template.format(
        show_title=config["show"]["title"],
        date_long=day.strftime("%A, %B %-d, %Y"),
        host_a=hosts[0]["name"], persona_a=hosts[0]["persona"],
        host_b=hosts[1]["name"], persona_b=hosts[1]["persona"],
        interests="\n".join(f"- {i}" for i in config.get("interests", [])),
        min_minutes=lo,
        max_minutes=hi,
    )


def build_material(digest: dict[str, Any], only: list[int] | None = None) -> str:
    """Render the digest (or only the given 1-based item numbers) as plain text the model can read."""
    blocks = []
    for n, it in enumerate(digest["items"], 1):
        if only is not None and n not in only:
            continue
        meta = [f"Source: {it['source']}"]
        if it.get("handle"):
            meta.append(f"(followed on X as @{it['handle']})")
        if it.get("points"):
            meta.append(f"Hacker News: {it['points']} points")
        blocks.append(
            f"### Item {n}: {it['title']}\n"
            f"{' '.join(meta)}\nPublished: {it['published']}\nURL: {it['url']}\n\n"
            f"{it.get('text') or '(no article text available — use the title only, do not guess details)'}"
        )
    return "Today's source material:\n\n" + "\n\n---\n\n".join(blocks)


# ---------------------------------------------------------------- backends

def write_with_gemini(system: str, material: str, schema: dict, model: str) -> dict[str, Any]:
    # Gemini's responseSchema accepts an OpenAPI subset: strip keys it doesn't understand.
    def clean(s: Any) -> Any:
        if isinstance(s, dict):
            return {k: clean(v) for k, v in s.items() if k != "additionalProperties"}
        if isinstance(s, list):
            return [clean(v) for v in s]
        return s

    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": material}]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "responseSchema": clean(schema),
            "temperature": 0.8,
            "maxOutputTokens": 8000,
        },
    }
    data = gemini_generate(model, body)
    try:
        text = "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"])
    except (KeyError, IndexError) as exc:
        raise RuntimeError(f"Unexpected Gemini response: {json.dumps(data)[:500]}") from exc
    return parse_json(text)


def write_with_anthropic(system: str, material: str, schema: dict, model: str) -> dict[str, Any]:
    import anthropic

    client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY
    with client.beta.messages.stream(
        model=model,
        max_tokens=32000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",  # re-run on a fallback model if a safety classifier declines
        system=system,
        messages=[{"role": "user", "content": material}],
        output_config={"effort": "high", "format": {"type": "json_schema", "schema": schema}},
    ) as stream:
        message = stream.get_final_message()
    if message.stop_reason == "refusal":
        raise RuntimeError(f"Claude declined the request: {message.stop_details}")
    if message.stop_reason == "max_tokens":
        raise RuntimeError("Claude hit max_tokens before finishing the script")
    text = next(b.text for b in message.content if b.type == "text")
    return json.loads(text)


def parse_json(text: str) -> dict[str, Any]:
    text = text.strip()
    fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, flags=re.S)
    if fence:
        text = fence.group(1)
    return json.loads(text)


def validate_script(script: dict[str, Any], host_names: list[str]) -> dict[str, Any]:
    lines = [
        {"speaker": ln["speaker"], "text": ln["text"].strip()}
        for ln in script.get("lines", [])
        if ln.get("text", "").strip()
    ]
    if len(lines) < 6:
        raise ValueError(f"Script too short ({len(lines)} lines)")
    bad = {ln["speaker"] for ln in lines} - set(host_names)
    if bad:
        raise ValueError(f"Unknown speakers in script: {bad}")
    script["lines"] = lines
    script["word_count"] = sum(len(ln["text"].split()) for ln in lines)
    return script


def _words(lines: list[dict]) -> int:
    return sum(len(ln["text"].split()) for ln in lines)


def run_write(config: dict[str, Any], digest: dict[str, Any], day: date) -> dict[str, Any]:
    """Plan the show, then write each story segment to a word budget so the episode lands in range."""
    host_names = [h["name"] for h in config["hosts"][:2]]
    if not digest["items"]:
        raise RuntimeError("Nothing new in the last day — no episode today.")
    wcfg = config.get("writer", {})
    engine = os.environ.get("XPODCAST_WRITER") or wcfg.get("engine", "gemini")

    def call(user: str, schema: dict[str, Any]) -> dict[str, Any]:
        if engine == "gemini":
            return write_with_gemini(system, user, schema, wcfg.get("gemini_model", "gemini-3.5-flash-lite"))
        if engine == "anthropic":
            return write_with_anthropic(system, user, schema, wcfg.get("anthropic_model", "claude-opus-5-5"))
        raise ValueError(f"Unknown writer engine: {engine}")

    system = build_system_prompt(config, day)
    lo, hi = length_range(config)
    wpm = words_per_minute(config)
    min_words, max_words = lo * wpm, hi * wpm
    target = (min_words + max_words) // 2
    log.info("writing with %s from %d items (aim %d words, range %d-%d)",
             engine, len(digest["items"]), target, min_words, max_words)

    # Part 1: plan + intro/outro
    plan = call(build_material(digest) + PLAN_TASK.format(intro_words=90, outro_words=80), plan_schema(host_names))
    n_items = len(digest["items"])
    segments = []
    for seg in plan.get("segments", [])[:9]:
        nums = [i for i in seg.get("items", []) if 1 <= i <= n_items]
        if nums:
            segments.append({**seg, "items": nums})
    if not segments:
        raise RuntimeError("The plan picked no usable stories")
    intro = [ln for ln in plan.get("intro_lines", []) if ln.get("text", "").strip()]
    outro = [ln for ln in plan.get("outro_lines", []) if ln.get("text", "").strip()]

    # Part 2: one call per segment. Models rarely hit a word count exactly, so after each segment
    # we measure how much of the request it delivered and scale the next request to stay on target.
    seg_lines: list[list[dict]] = []
    prev = intro[-1] if intro else {"speaker": host_names[0], "text": "Welcome to the show."}
    asked_total = got_total = 0
    for k, seg in enumerate(segments, 1):
        remaining = target - _words(intro) - _words(outro) - got_total
        need = max(150, remaining // (len(segments) - k + 1))
        ratio = (got_total / asked_total) if asked_total else 1.0
        ask = int(min(700, need / max(ratio, 0.4)))
        nxt = segments[k]["headline"] if k < len(segments) else None
        user = build_material(digest, only=seg["items"]) + SEGMENT_TASK.format(
            num=k, total=len(segments), headline=seg["headline"], angle=seg["angle"],
            words=ask, lo=int(ask * 0.85), hi=int(ask * 1.15),
            prev_speaker=prev["speaker"], prev_text=prev["text"][-300:],
            next_hint=f" The next segment is about: {nxt}. You may end with a light lead-in to it." if nxt else "",
        )
        lines = [ln for ln in call(user, segment_schema(host_names)).get("lines", []) if ln.get("text", "").strip()]
        got = _words(lines)
        asked_total += ask
        got_total += got
        log.info("  segment %d/%d: asked %d, got %d words — %s", k, len(segments), ask, got, seg["headline"])
        seg_lines.append(lines)
        if lines:
            prev = lines[-1]

    # Hard cap: drop the least important (last) segments until we're under the maximum length.
    while len(seg_lines) > 3 and _words(intro) + sum(map(_words, seg_lines)) + _words(outro) > max_words:
        dropped = segments.pop()
        seg_lines.pop()
        log.info("  over %d words: dropped segment '%s'", max_words, dropped["headline"])

    items = digest["items"]
    stories = []
    all_lines: list[dict] = list(intro)
    # Chapters: where each part of the show starts (line index), so the audio step can timestamp them.
    chapters = [{"title": "Intro", "line": 0, "links": []}] if intro else []
    for seg, lines in zip(segments, seg_lines):
        links = []
        for i in seg["items"]:
            it = items[i - 1]
            link = {"headline": it["title"], "source": it["source"], "url": it["url"]}
            links.append(link)
            if not any(s["url"] == it["url"] for s in stories):
                stories.append(link)
        if lines:
            chapters.append({"title": seg["headline"], "line": len(all_lines), "links": links})
            all_lines += lines
    if outro:
        chapters.append({"title": "One thing to watch", "line": len(all_lines), "links": []})
    all_lines += outro
    script = {
        "title": plan.get("title", "The Daily Brief"),
        "summary": plan.get("summary", ""),
        "lines": all_lines,
        "stories": stories,
        "chapters": chapters,
    }
    script = validate_script(script, host_names)
    if script["word_count"] < min_words:
        log.warning("episode is %d words (< %d): slow news day, keeping it short rather than padding",
                    script["word_count"], min_words)
    script["date"] = day.isoformat()
    script["writer"] = engine
    log.info("script: %d lines, %d words (~%.0f min), %d segments",
             len(script["lines"]), script["word_count"], script["word_count"] / wpm, len(segments))
    return script
