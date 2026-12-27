"""Offline tests for the reviewer and the quality rules: no network, no API keys."""

from __future__ import annotations

import copy
from datetime import date

import pytest

from reviewer import checks, editor, guard
from xpodcast import common, fetch, style, write
from xpodcast.common import Item, load_config

DAY = date(2026, 12, 20)


@pytest.fixture()
def cfg():
    return load_config()


def _script(titles=("A new chip", "A new model"), words=40, closing="One thing to watch: Megaspeed in Singapore court.", **kw):
    lines, chapters = [{"speaker": "Maya", "text": "Welcome."}], [{"title": "Intro", "line": 0, "links": []}]
    for n, t in enumerate(titles):
        chapters.append({"title": t, "line": len(lines), "links": [{"headline": t, "source": "S", "url": f"https://s/{n}"}]})
        lines += [{"speaker": "Theo", "text": "word " * (words // 2)}, {"speaker": "Maya", "text": "word " * (words // 2)}]
    chapters.append({"title": "One thing to watch", "line": len(lines), "links": []})
    lines.append({"speaker": "Maya", "text": closing})
    return {"title": "T", "lines": lines, "chapters": chapters, "writer": "openrouter:x",
            "stories": [c["links"][0] for c in chapters if c["links"]], **kw}


def _save(root, day, script, chars=3000, **ep):
    folder = root / day.isoformat()
    common.write_json(folder / "script.json", script)
    common.write_json(folder / "digest.json", {"items": [{"source": "S", "title": "t", "published": "", "url": s["url"],
                                                          "text": "x" * chars} for s in script["stories"]]})
    common.write_json(folder / "episode.json", {"duration_s": 1000, "tts": "gemini", "version": 1,
                                                "published_at": f"{day}T01:00:00+00:00", **ep})


@pytest.fixture()
def root(cfg, tmp_path):
    cfg["paths"] = {"episodes": str(tmp_path)}
    return tmp_path


def _found(cfg, day=DAY):
    return {i["check"] for i in checks.check_episode(cfg, day)["issues"]}


def test_clean_episode_scores_100(cfg, root):
    _save(root, DAY, _script())
    r = checks.check_episode(cfg, DAY)
    assert r["score"] == 100 and not r["serious"] and "Nothing to flag" in checks.to_markdown(r)


def test_backup_writer_voices_lateness_and_length_are_flagged(cfg, root):
    s = _script(writer_fallback_reason="HTTP 403 Key limit exceeded https://openrouter.ai/keys/abc")
    _save(root, DAY, s, tts="kokoro", duration_s=300, published_at=f"{DAY}T06:20:00+00:00")
    r = checks.check_episode(cfg, DAY)
    assert {i["check"] for i in r["issues"]} == {"backup writer", "backup voices", "late", "short"} and r["serious"]
    text = checks.to_markdown(r)
    assert "spending limit" in text and "openrouter.ai" not in text and "11:50 AM" in text
    assert checks.check_episode(cfg, date(2026, 1, 1))["issues"][0]["check"] == "missing"


def test_stretched_and_repeated_stories(cfg, root):
    _save(root, date(2026, 12, 18), _script(["Who Grades the Agent?", "Cheap GPUs"]))
    _save(root, DAY, _script(["Who Grades the Agent Grader?", "Skydive ships"], words=400,
                             closing="One thing to watch: PyCon talks."), chars=150)
    assert _found(cfg) == {"stretched stories", "repeats"}
    cfg["episode"]["lookback_hours"] = 24      # a news show may follow a developing story...
    assert _found(cfg) == {"stretched stories"}
    _save(root, date(2026, 12, 19), _script(["Other"]))
    _save(root, DAY, _script(["Skydive ships"]))
    assert _found(cfg) == {"repeats"}          # ...but not close on the same item twice


def test_same_topic():
    assert style.same_topic("Good Leads Aren’t Discoveries", "A Lead Isn't a Discovery")
    assert style.same_topic("Downloads Aren’t the Same as Adoption", "When Downloads Stop Meaning Adoption")
    assert not style.same_topic("The Voice Agent Keeps Listening", "When Agents Keep Working")


# ---------------------------------------------------------------- fact-check step

def test_fact_check_can_be_off_and_never_breaks_an_episode(cfg, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("no credit")
    monkeypatch.setattr(editor, "write_with_openrouter", boom)
    script = _script()
    digest = {"items": [Item("S", "t", "https://s/0", "", text="x").to_dict()]}
    before = copy.deepcopy(script)
    cfg["editor"]["enabled"] = False
    assert editor.fact_check(cfg, digest, script) == before
    cfg["editor"]["enabled"] = True
    assert editor.fact_check(cfg, digest, script) == before


def test_fact_check_replaces_only_flagged_lines(cfg, monkeypatch):
    seen = {}

    def fake(system, user, schema, model):
        seen["user"] = user
        return {"problems": [{"line": 1, "problem": "The source says macOS", "fix": "Theo: It was macOS, not iOS."},
                             {"line": 99, "problem": "?", "fix": "nope"}], "scores": [], "verdict": "Good."}
    monkeypatch.setattr(editor, "write_with_openrouter", fake)
    cfg["editor"]["enabled"] = True
    script = _script(["A", "B", "C"])
    speakers = [ln["speaker"] for ln in script["lines"]]
    editor.fact_check(cfg, {"items": [Item("S", "t", "https://s/0", "", text="macOS on a Raspberry Pi").to_dict()]}, script)
    assert script["lines"][1]["text"] == "It was macOS, not iOS." and speakers == [ln["speaker"] for ln in script["lines"]]
    assert script["fact_check"]["found"] == 2 and script["fact_check"]["fixed"] == 1
    assert "macOS on a Raspberry Pi" in seen["user"] and "\n1. Theo:" in seen["user"]
    lines = copy.deepcopy(script["lines"])
    assert editor.apply_fixes(script, [{"line": n, "problem": "", "fix": "x"} for n in range(6)]) == []  # a rewrite is refused
    assert script["lines"] == lines


# ---------------------------------------------------------------- limits of the weekly reviewer

def test_guard_allows_editorial_changes_only(cfg):
    new = copy.deepcopy(cfg)
    new["interests"].append("design tools")
    new["episode"]["max_per_source"] = 2
    assert guard.config_problems("config.yaml", cfg, new) == []
    new["writer"]["openrouter_model"] = "pricey"
    new["editor"]["enabled"] = not cfg["editor"]["enabled"]
    new["episode"]["max_minutes"] = 40
    assert len(guard.config_problems("config.yaml", cfg, new)) == 3
    old = "Hi {host_a}, keep it short. " * 5
    assert guard.prompt_problems("p", old, old.replace("short", "brief")) == []
    assert guard.prompt_problems("p", old, old.replace("{host_a}", "Maya")) and guard.prompt_problems("p", old, old * 2)


# ---------------------------------------------------------------- the fixes the reviewer checks for

def test_thin_feed_items_read_the_article_or_are_dropped(cfg, tmp_path, monkeypatch):
    now = common.utcnow().isoformat()
    items = [Item("LangChain Blog", "Raven", "https://l/1", now, text="Blurb.", kind="blog", boost=1),
             Item("OpenAI News", "Blocked", "https://o/1", now, text="Blurb.", kind="blog", boost=1),
             Item("Ethan Mollick on Bluesky", "Post", "https://b/1", now, text="A short post.", kind="social", boost=1)]
    monkeypatch.setattr(fetch, "fetch_feed", lambda s, *a: [i for i in items if i.source == s["name"]] or [])
    monkeypatch.setattr(fetch, "fetch_article_text", lambda url, n: "Full text. " * 100 if "l/1" in url else "")
    monkeypatch.setattr(fetch, "fetch_papers", lambda *a: [])
    monkeypatch.setattr(fetch, "fetch_voices", lambda *a: [items[2]])
    cfg["paths"] = {"episodes": str(tmp_path)}
    _save(tmp_path, date(2026, 12, 19), _script(["Who Grades the Agent?"]))
    d = fetch.run_fetch(cfg, DAY, tmp_path / "d.json")
    assert {i["title"] for i in d["items"]} == {"Raven", "Post"} and len(d["items"][0]["text"]) > 1000
    assert "Who Grades the Agent?" in d["recently_covered"] and any("Megaspeed" in t for t in d["recently_covered"])


def test_source_caps_and_release_notes(cfg):
    import re
    items = [Item("LangChain Blog", str(n), f"https://l/{n}", "", boost=5) for n in range(3)]
    assert len(fetch.select(items, set(), 10, 3, {"LangChain Blog": 1})) == 1
    skip = [re.compile(p, re.I) for p in cfg["exclude_titles"]]
    assert any(p.search("datasette-sparklines 0.1") for p in skip)
    assert not any(p.search(t) for p in skip for t in ("Claude Opus 5.6", "GPT-6.2 is here", "Gemini 3.8"))


def test_story_length_follows_source_text_and_phrases_run_out(cfg, monkeypatch):
    calls = []

    def fake(system, user, schema, model):
        calls.append(user)
        if "segments" in schema["properties"]:
            return {"title": "T", "summary": "S", "segments": [{"items": [1], "headline": f"S{i}", "angle": "a"} for i in range(6)],
                    "intro_lines": [{"speaker": "Maya", "text": "Hello there."}], "outro_lines": []}
        return {"lines": [{"speaker": "Theo", "text": "That doesn't tell us much. It isn't the same as shipping."}] * 2}
    monkeypatch.setattr(write, "write_with_gemini", fake)
    monkeypatch.setenv("XPODCAST_WRITER", "gemini")
    write.run_write(cfg, {"items": [Item("S", "t", "https://s", "", text="x" * 400).to_dict()]}, DAY)
    assert "Length: 220 words" in calls[1] and "used up" not in calls[1]
    assert "These habits are used up" in calls[2] and "isn't the same as" in calls[2]
    long = {"items": [Item("S", "t", "https://s", "", text="word " * 900).to_dict()]}
    assert len(write.build_material(long)) < 2200 < 4500 < len(write.build_material(long, only=[1]))
