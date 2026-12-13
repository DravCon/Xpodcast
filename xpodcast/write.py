"""Stage 2: turn the day's digest into a two-host dialogue script (JSON)."""

from __future__ import annotations

import json
import os
import re
from datetime import date
from typing import Any


from .common import PROMPTS_DIR, gemini_generate, log

WORDS_PER_MINUTE = 140  # measured: Kokoro at speed 1.05, including pauses


def script_schema(host_names: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "title": {"type": "string"},
            "summary": {"type": "string"},
            "lines": {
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
            },
            "stories": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "headline": {"type": "string"},
                        "source": {"type": "string"},
                        "url": {"type": "string"},
                    },
                    "required": ["headline", "source", "url"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["title", "summary", "lines", "stories"],
        "additionalProperties": False,
    }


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
        min_words=lo * WORDS_PER_MINUTE,
        max_words=hi * WORDS_PER_MINUTE,
        min_minutes=lo,
        max_minutes=hi,
    )


def build_material(digest: dict[str, Any]) -> str:
    """Render the digest as plain text the model can read."""
    blocks = []
    for n, it in enumerate(digest["items"], 1):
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
            "maxOutputTokens": 16000,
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


def run_write(config: dict[str, Any], digest: dict[str, Any], day: date) -> dict[str, Any]:
    host_names = [h["name"] for h in config["hosts"][:2]]
    if not digest["items"]:
        raise RuntimeError("Nothing new in the last day — no episode today.")
    system = build_system_prompt(config, day)
    material = build_material(digest)
    schema = script_schema(host_names)
    wcfg = config.get("writer", {})
    engine = os.environ.get("XPODCAST_WRITER") or wcfg.get("engine", "gemini")
    lo, hi = length_range(config)
    min_words, max_words = lo * WORDS_PER_MINUTE, hi * WORDS_PER_MINUTE
    log.info("writing script with %s from %d items (%d-%d words)", engine, len(digest["items"]), min_words, max_words)

    def draft(extra: str = "") -> dict[str, Any]:
        if engine == "gemini":
            out = write_with_gemini(system, material + extra, schema, wcfg.get("gemini_model", "gemini-3.5-flash-lite"))
        elif engine == "anthropic":
            out = write_with_anthropic(system, material + extra, schema, wcfg.get("anthropic_model", "claude-opus-5-5"))
        else:
            raise ValueError(f"Unknown writer engine: {engine}")
        return validate_script(out, host_names)

    def fits(s: dict[str, Any]) -> bool:
        return 0.9 * min_words <= s["word_count"] <= max_words

    script = draft()
    # Models often miss the length. If the first draft is off, ask once for a corrected version.
    if not fits(script):
        n = script["word_count"]
        if n < min_words:
            fix = ("far too short. Give each story more depth: context from the source text, why it matters "
                   "for people who build products, real back-and-forth between the hosts, and a concrete takeaway. "
                   "Do not pad with filler or invent facts.")
        else:
            fix = "too long. Cut the weakest story and tighten the rest; keep the best back-and-forth."
        log.info("draft was %d words (wanted %d-%d); asking for a revision", n, min_words, max_words)
        revised = draft(f"\n\n---\n\nIMPORTANT: a previous draft was {n} words, {fix} "
                        f"The episode must be between {min_words} and {max_words} words.")
        if fits(revised) or abs(revised["word_count"] - (min_words + max_words) / 2) < abs(n - (min_words + max_words) / 2):
            script = revised
    script["date"] = day.isoformat()
    script["writer"] = engine
    log.info("script: %d lines, %d words, %d stories",
             len(script["lines"]), script["word_count"], len(script.get("stories", [])))
    return script
