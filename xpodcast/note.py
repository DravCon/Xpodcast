"""The spoken note that opens every episode: was there a fallback, who wrote it, was it fact-checked, whose voices.

The text is put together here from what really happened, never by the AI writer, so it can't be skipped or made up.
Turn it off with `show.spoken_note: false` in the show's config."""

from __future__ import annotations

import os
import re
from typing import Any

VOICES = {"gemini": "Gemini", "kokoro": "Kokoro"}
SMALL = "no one two three four five six seven eight nine ten".split()


def _count(n: int, thing: str) -> str:
    return f"{SMALL[n] if n < len(SMALL) else n} {thing}{'' if n == 1 else 's'}"


def _base(model: str) -> str:
    """'openai/gpt-6.2-sol-2026-11-12' -> 'gpt-6.2-sol' (providers add dates and prefixes to the same model)"""
    return re.sub(r"-(\d{8}|\d{4}-\d\d-\d\d)$", "", model.lower().split("/")[-1].split(":")[0])


def model_name(model: str) -> str:
    """'openai/gpt-6.2-sol' -> 'GPT 6.2 Sol'"""
    words = _base(model).split("-")
    return " ".join(w.upper() if w == "gpt" else w.capitalize() for w in words)


def planned_voices(config: dict[str, Any]) -> str:
    return os.environ.get("XPODCAST_TTS") or config.get("tts", {}).get("engine", "kokoro")


def _why(reason: str) -> str:
    r = reason.lower()
    if "limit exceeded" in r:
        return "because the OpenRouter key hit its spending limit"
    if "402" in r or "insufficient credit" in r:
        return "because OpenRouter ran out of credit"
    if "refused the request" in r:
        return "because OpenRouter refused the key"
    return "because the usual writer wasn't available"


def how_it_was_made(config: dict[str, Any], script: dict[str, Any], voices: str) -> str:
    engine, _, model = (script.get("writer") or "").partition(":")
    reason = script.get("writer_fallback_reason")
    second = [m for m in script.get("writer_models", []) if model and _base(m) != _base(model)]
    backup_voices = voices != config.get("tts", {}).get("engine", voices)
    fallback = bool(reason or second or backup_voices)

    writer = model_name(model) if model else VOICES.get(engine, engine.capitalize())
    if reason:
        wrote = f"The backup writer, {writer}, wrote this episode, {_why(reason)}."
    elif second:
        wrote = (f"The usual writer, {writer}, wasn't always available, so the second choice, "
                 f"{model_name(second[0])}, wrote some or all of this episode.")
    else:
        wrote = f"The usual writer, {writer}, wrote this episode."

    fc, unchecked = script.get("fact_check"), False
    if fc:
        found, fixed = fc.get("found", 0), fc.get("fixed", 0)
        checked = ("The fact-check ran and found nothing to correct." if not found
                   else f"The fact-check ran and corrected {_count(fixed, 'line')}." if fixed >= found
                   else f"The fact-check found {_count(found, 'problem')} and corrected {_count(fixed, 'line')}.")
    elif (config.get("editor") or {}).get("enabled"):
        checked, unchecked = "The fact-check didn't run, so double-check anything important.", True
    else:
        checked = "The fact-check is turned off."

    spoken = f"The voices are the {'backup' if backup_voices else 'usual'} ones, from {VOICES.get(voices, voices)}."
    opening = ("there was a fallback today." if fallback
               else "no fallbacks today, but the fact-check was missed." if unchecked else "no fallbacks today.")
    return f"Quick production note: {opening} {wrote} {checked} {spoken}"


def add_note(config: dict[str, Any], script: dict[str, Any]) -> dict[str, Any]:
    """Put the note first, before the welcome. Call it last, once the script is final."""
    if not config["show"].get("spoken_note") or script.get("spoken_note"):
        return script
    text = how_it_was_made(config, script, planned_voices(config))
    script["lines"].insert(0, {"speaker": config["hosts"][0]["name"], "text": text})
    for c in script.get("chapters", []):
        if c["line"] > 0:
            c["line"] += 1
    script["spoken_note"] = True
    script["word_count"] = sum(len(ln["text"].split()) for ln in script["lines"])
    return script


def update_voices(config: dict[str, Any], script: dict[str, Any], voices: str) -> None:
    """The voices are only known while recording: correct the note before the backup voices read it out."""
    if script.get("spoken_note"):
        script["lines"][0]["text"] = how_it_was_made(config, script, voices)
