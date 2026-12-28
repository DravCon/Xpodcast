"""Voice samples: the opening of the latest episode, voiced by each Gemini TTS model (no fallback).

Used to compare voices by ear, and to check that the API key's billing works for TTS.
"""

from __future__ import annotations

import os
from datetime import date
from pathlib import Path
from typing import Any

import requests

from .common import EPISODES_DIR, log, read_json
from .synth import SAMPLE_RATE, host_styles, set_pronunciations, synth_gemini, to_mp3

MODELS_URL = "https://generativelanguage.googleapis.com/v1beta/models"


def tts_models() -> list[str]:
    """Gemini models this key can use that generate speech."""
    resp = requests.get(MODELS_URL, params={"pageSize": 1000},
                        headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"]}, timeout=30)
    resp.raise_for_status()
    return sorted(m["name"].removeprefix("models/") for m in resp.json().get("models", []) if "tts" in m["name"])


def opening_lines(max_words: int = 230) -> tuple[str, list[dict[str, Any]]]:
    """The intro and start of the first story of the newest main-show episode."""
    latest = sorted(EPISODES_DIR.glob("*/script.json"))[-1]
    lines, words = [], 0
    for line in read_json(latest)["lines"]:
        lines.append(line)
        words += len(line["text"].split())
        if words >= max_words:
            break
    return latest.parent.name, lines


def run_samples(config: dict[str, Any], models: list[str], out_dir: Path) -> list[dict[str, Any]]:
    set_pronunciations(config)
    day, lines = opening_lines()
    voices = {h["name"]: h["gemini_voice"] for h in config["hosts"][:2]}
    out_dir.mkdir(parents=True, exist_ok=True)
    results = []
    for model in models:
        path = out_dir / f"voice-{model}.mp3"
        try:
            audio, _ = synth_gemini(lines, voices, model, styles=host_styles(config["hosts"][:2]))
            to_mp3(audio, path, config.get("tts", {}).get("mp3_bitrate_kbps", 64))
            results.append({"model": model, "ok": True, "seconds": round(len(audio) / SAMPLE_RATE), "path": path})
        except Exception as exc:
            log.warning("%s failed: %s", model, exc)
            results.append({"model": model, "ok": False, "error": str(exc)[:400]})
    log.info("samples from episode %s: %s", day, [(r["model"], r["ok"]) for r in results])
    return results
