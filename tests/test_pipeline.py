"""Offline tests: no network, no API keys. Run with `pytest -q`."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from xpodcast import common, fetch, following, publish, write
from xpodcast.common import Item, load_config

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture()
def cfg():
    return load_config()


@pytest.fixture()
def tmp_repo(tmp_path, monkeypatch):
    """Point episodes/ and site/ at a temp dir."""
    monkeypatch.setattr(common, "EPISODES_DIR", tmp_path / "episodes")
    monkeypatch.setattr(fetch, "EPISODES_DIR", tmp_path / "episodes")
    monkeypatch.setattr(publish, "EPISODES_DIR", tmp_path / "episodes")
    monkeypatch.setattr(publish, "SITE_DIR", tmp_path / "site")
    return tmp_path


class FakeResp:
    def __init__(self, content: bytes, status: int = 200, headers=None):
        self.content, self.status_code = content, status
        self.text = content.decode("utf-8", "replace")
        self.headers = headers or {"content-type": "application/xml"}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return json.loads(self.content)


def atom_feed(entries: list[tuple[str, str, datetime, str]]) -> bytes:
    body = "".join(
        f"<entry><title>{t}</title><link href='{u}'/><updated>{d.isoformat()}</updated>"
        f"<content type='html'>{c}</content></entry>"
        for t, u, d, c in entries
    )
    return f"<?xml version='1.0'?><feed xmlns='http://www.w3.org/2005/Atom'><title>x</title>{body}</feed>".encode()


def test_normalize_url():
    assert fetch.normalize_url("http://www.Example.com/a/?utm_source=x&id=2#frag") == "https://example.com/a?id=2"


def test_fetch_feed_filters_by_time(monkeypatch):
    now = datetime.now(timezone.utc)
    feed = atom_feed([
        ("Fresh post", "https://blog.example/new", now - timedelta(hours=2), "&lt;p&gt;New model released today.&lt;/p&gt;"),
        ("Old post", "https://blog.example/old", now - timedelta(days=5), "old"),
    ])
    monkeypatch.setattr(fetch.requests, "get", lambda *a, **k: FakeResp(feed))
    items = fetch.fetch_feed({"name": "Blog", "url": "https://blog.example/feed", "handle": "someone"},
                             now - timedelta(hours=26), 2000)
    assert [i.title for i in items] == ["Fresh post"]
    assert "New model released" in items[0].text
    assert items[0].handle == "someone"


def test_fetch_feed_survives_errors(monkeypatch):
    def boom(*a, **k):
        raise ConnectionError("down")
    monkeypatch.setattr(fetch.requests, "get", boom)
    assert fetch.fetch_feed({"name": "Down", "url": "https://x"}, datetime.now(timezone.utc), 100) == []


def test_select_dedupes_and_ranks():
    now = datetime.now(timezone.utc).isoformat()
    items = [
        Item("Hacker News", "Big story", "https://a.com/post?utm_source=hn", now, points=500, comments_url="hn1"),
        Item("Simon Willison", "Big story", "https://a.com/post", now, handle="simonw", text="x" * 600),
        Item("Hacker News", "Other", "https://b.com", now, points=200),
        Item("Hacker News", "Already covered", "https://c.com", now, points=900),
    ]
    out = fetch.select(items, seen={"https://c.com/"}, max_items=10)
    assert [i.title for i in out] == ["Big story", "Other"]
    assert out[0].points == 500 and out[0].handle == "simonw"


def test_prompt_and_material(cfg):
    day = date(2026, 12, 13)
    system = write.build_system_prompt(cfg, day)
    assert "Sunday, December 13, 2026" in system and "Maya" in system and "Theo" in system
    digest = {"items": [Item("Simon Willison", "T", "https://u", "2026-12-13T00:00:00+00:00",
                             handle="simonw", text="body").to_dict()]}
    material = write.build_material(digest)
    assert "@simonw" in material and "https://u" in material


def test_validate_script_rejects_unknown_speaker():
    lines = [{"speaker": "Maya", "text": "hi"}] * 6 + [{"speaker": "Bob", "text": "?"}]
    with pytest.raises(ValueError):
        write.validate_script({"lines": lines}, ["Maya", "Theo"])


def test_parse_json_strips_fences():
    assert write.parse_json('```json\n{"a": 1}\n```') == {"a": 1}


def test_following_paste_and_archive(tmp_path):
    stats = following.build_csv(tmp_path / "out.csv", FIXTURES / "following.js", FIXTURES / "following_paste.txt")
    rows = (tmp_path / "out.csv").read_text().splitlines()
    assert rows[0] == "handle,name,topics,bio,url"
    assert any(r.startswith("karpathy,Andrej Karpathy,AI") for r in rows)
    assert stats["archive_count"] == 3 and stats["parsed_people"] == 3
    assert "Following" not in (tmp_path / "out.csv").read_text().split("\n", 1)[1]


def test_feed_and_site(cfg, tmp_repo, monkeypatch):
    monkeypatch.setenv("GITHUB_REPOSITORY", "DravCon/xpodcast")
    ep = {
        "date": "2026-12-13", "title": "Agents & <evals>", "summary": "Two stories.",
        "stories": [{"headline": "A", "source": "S", "url": "https://a.com/?x=1&y=2"}],
        "audio_url": "https://github.com/x/y/releases/download/ep/a.mp3", "bytes": 1234,
        "duration_s": 754.2, "published_at": "2026-12-13T06:00:00+00:00",
    }
    common.write_json(tmp_repo / "episodes" / "2026-12-13" / "episode.json", ep)
    site = publish.build_site(cfg)
    root = ET.parse(site / "feed.xml").getroot()  # must be valid XML
    item = root.find("channel/item")
    assert item.find("title").text == "Agents & <evals>"
    assert item.find("enclosure").get("length") == "1234"
    assert root.find("channel/link").text == "https://dravcon.github.io/xpodcast/"
    assert (site / "cover.png").stat().st_size > 1000
    assert "feed.xml" in (site / "index.html").read_text()


def test_gemini_retired_model_fallback(monkeypatch):
    calls = []

    class R:
        def __init__(self, code, text, data=None):
            self.status_code, self.text, self._d = code, text, data

        def json(self):
            return self._d

    def fake_post(url, **kw):
        calls.append(url)
        if "old-model" in url:
            return R(404, '{"message": "Please update your code to use models/new-model-lite for the latest"}')
        return R(200, "", {"ok": True})

    import requests
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setattr(requests, "post", fake_post)
    assert common.gemini_generate("old-model", {}) == {"ok": True}
    assert "new-model-lite:generateContent" in calls[-1]


def _fake_writer(seg_words: int, n_segments: int = 7):
    """Fake model: first call returns a plan, later calls return segments of `seg_words` words."""
    calls = []

    def fake(system, user, schema, model):
        calls.append(user)
        if "segments" in schema["properties"]:
            return {
                "title": "T", "summary": "S",
                "segments": [{"items": [1 + (i % 2), 99], "headline": f"Story {i}", "angle": "a"}
                             for i in range(n_segments)],
                "intro_lines": [{"speaker": "Maya", "text": "word " * 90}],
                "outro_lines": [{"speaker": "Theo", "text": "word " * 80}],
            }
        n = seg_words // 20
        return {"lines": [{"speaker": "Maya" if i % 2 else "Theo", "text": "word " * 20} for i in range(n)]}
    return fake, calls


def _digest():
    return {"items": [Item("Simon Willison", "A", "https://a", "2026-12-13T00:00:00+00:00", handle="simonw").to_dict(),
                      Item("Hacker News", "B", "https://b", "2026-12-13T00:00:00+00:00", points=300).to_dict()]}


def test_segmented_script_lands_in_range(cfg, monkeypatch):
    fake, calls = _fake_writer(seg_words=320)
    monkeypatch.setattr(write, "write_with_gemini", fake)
    monkeypatch.setenv("XPODCAST_WRITER", "gemini")
    script = write.run_write(cfg, _digest(), date(2026, 12, 13))
    assert len(calls) == 1 + 7                     # plan + one call per segment
    assert 2220 <= script["word_count"] <= 2960    # 15-20 minutes
    assert "segment 3 of 7" in calls[3] and "Story 2" in calls[3]
    assert "Item 99" not in calls[1]               # bad item numbers are ignored
    assert [s["url"] for s in script["stories"]] == ["https://a", "https://b"]


def test_undershooting_model_gets_bigger_asks(cfg, monkeypatch):
    """A model that writes ~70% of what it's asked should still land in range."""
    calls = []

    def fake(system, user, schema, model):
        calls.append(user)
        if "segments" in schema["properties"]:
            return {"title": "T", "summary": "S",
                    "segments": [{"items": [1], "headline": f"S{i}", "angle": "a"} for i in range(7)],
                    "intro_lines": [{"speaker": "Maya", "text": "word " * 90}],
                    "outro_lines": [{"speaker": "Theo", "text": "word " * 80}]}
        import re
        asked = int(re.search(r"Length: (\d+) words", user).group(1))
        return {"lines": [{"speaker": "Maya", "text": "word " * int(asked * 0.7)}]}

    monkeypatch.setattr(write, "write_with_gemini", fake)
    monkeypatch.setenv("XPODCAST_WRITER", "gemini")
    script = write.run_write(cfg, _digest(), date(2026, 12, 13))
    assert 2220 <= script["word_count"] <= 2960


def test_overlong_script_drops_last_segments(cfg, monkeypatch):
    fake, _ = _fake_writer(seg_words=600, n_segments=9)
    monkeypatch.setattr(write, "write_with_gemini", fake)
    monkeypatch.setenv("XPODCAST_WRITER", "gemini")
    script = write.run_write(cfg, _digest(), date(2026, 12, 13))
    assert script["word_count"] <= 2960           # never more than 20 minutes
