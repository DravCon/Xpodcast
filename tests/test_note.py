"""The spoken note at the start of each episode. Offline."""

from __future__ import annotations

from datetime import date

import numpy as np
import pytest

from xpodcast import __main__ as main_show
from xpodcast import common, note, synth
from xpodcast.common import load_config

SOL = "openrouter:openai/gpt-6.2-sol"


@pytest.fixture()
def cfg(monkeypatch):
    monkeypatch.delenv("XPODCAST_TTS", raising=False)
    return load_config()


def test_normal_day(cfg):
    s = {"writer": SOL, "writer_models": ["openai/gpt-6.2-sol-2026-11-12"], "fact_check": {"found": 2, "fixed": 2}}
    assert note.how_it_was_made(cfg, s, "gemini") == (
        "Quick production note: no fallbacks today. The usual writer, GPT 6.2 Sol, wrote this episode. "
        "The fact-check ran and corrected two lines. The voices are the usual ones, from Gemini.")
    s["fact_check"] = {"found": 0, "fixed": 0}
    assert "found nothing to correct" in note.how_it_was_made(cfg, s, "gemini")
    s["fact_check"] = {"found": 3, "fixed": 1}
    assert "found three problems and corrected one line." in note.how_it_was_made(cfg, s, "gemini")


def test_backup_writer_like_28_december(cfg):
    s = {"writer": "gemini", "writer_fallback_reason": "OpenRouter refused the request (HTTP 403: Key limit exceeded"}
    assert note.how_it_was_made(cfg, s, "gemini") == (
        "Quick production note: there was a fallback today. The backup writer, Gemini, wrote this episode, because the "
        "OpenRouter key hit its spending limit. The fact-check didn't run, so double-check anything important. "
        "The voices are the usual ones, from Gemini.")


def test_quiet_fallbacks_are_reported_too(cfg):
    ok = {"writer": SOL, "writer_models": ["openai/gpt-6.2-sol"], "fact_check": {"found": 0, "fixed": 0}}
    second = note.how_it_was_made(cfg, {**ok, "writer_models": ["openai/gpt-6.1-sol", "openai/gpt-6.2-sol"]}, "gemini")
    assert "there was a fallback" in second and "the second choice, GPT 6.1 Sol," in second
    voices = note.how_it_was_made(cfg, ok, "kokoro")
    assert "there was a fallback" in voices and "the backup ones, from Kokoro" in voices
    missed = note.how_it_was_made(cfg, {**ok, "fact_check": None}, "gemini")
    assert "no fallbacks today, but the fact-check was missed" in missed


def test_note_comes_first_in_both_shows_and_chapters_still_match():
    for path in (common.ROOT / "config.yaml", common.ROOT / "breaking" / "config.yaml"):
        cfg = load_config(path)
        host = cfg["hosts"][0]["name"]
        s = {"writer": SOL, "lines": [{"speaker": host, "text": "Welcome."}, {"speaker": host, "text": "Story."}],
             "chapters": [{"title": "Intro", "line": 0}, {"title": "Story", "line": 1}]}
        note.add_note(cfg, note.add_note(cfg, s))  # a second call must not add a second note
        assert len(s["lines"]) == 3 and s["lines"][0]["text"].startswith("Quick production note")
        assert [c["line"] for c in s["chapters"]] == [0, 2] and s["lines"][2]["text"] == "Story."


def test_note_is_corrected_when_the_voices_fall_back(cfg, tmp_path, monkeypatch):
    cfg["paths"] = {"episodes": str(tmp_path)}
    s = note.add_note(cfg, {"title": "T", "writer": SOL, "fact_check": {"found": 0, "fixed": 0}, "chapters": [],
                            "lines": [{"speaker": "Maya", "text": "Welcome."}]})
    assert "usual ones, from Gemini" in s["lines"][0]["text"]
    day = date(2026, 12, 28)
    common.write_json(tmp_path / day.isoformat() / "script.json", s)
    read_out = []

    def no_gemini(*a, **k):
        raise RuntimeError("quota")

    def kokoro(lines, *a, **k):
        read_out.extend(ln["text"] for ln in lines)
        assert synth.speakable("Kotwal") == "Kohtwaal"  # switched to a spelling the backup voices can read
        return np.zeros(synth.SAMPLE_RATE, dtype=np.float32), [0.0] * len(lines)
    monkeypatch.setattr(synth, "synth_gemini", no_gemini)
    monkeypatch.setattr(synth, "synth_kokoro", kokoro)
    main_show.cmd_synth(cfg, day, tmp_path / "out")
    assert "there was a fallback today" in read_out[0] and "backup ones, from Kokoro" in read_out[0]
    assert common.read_json(tmp_path / day.isoformat() / "script.json")["lines"][0]["text"] == read_out[0]  # transcript agrees
