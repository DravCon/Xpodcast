"""Offline tests: no network, no API keys. Run with `pytest -q`."""

from __future__ import annotations

import json
import os
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from xpodcast import common, fetch, following, publish, write
from xpodcast.common import Item, load_config

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture()
def cfg():
    config = load_config()
    config["tts"]["engine"] = "kokoro"   # length tests assume a fixed pace (148 wpm), whatever the live voice is
    return config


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
    return {"items": [Item("Simon Willison", "A", "https://a", "2026-12-13T00:00:00+00:00", handle="simonw",
                           text="Full article. " * 200).to_dict(),
                      Item("Hacker News", "B", "https://b", "2026-12-13T00:00:00+00:00", points=300,
                           text="Full article. " * 200).to_dict()]}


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


def test_script_has_chapters_at_segment_starts(cfg, monkeypatch):
    fake, _ = _fake_writer(seg_words=320, n_segments=6)
    monkeypatch.setattr(write, "write_with_gemini", fake)
    monkeypatch.setenv("XPODCAST_WRITER", "gemini")
    script = write.run_write(cfg, _digest(), date(2026, 12, 13))
    ch = script["chapters"]
    assert ch[0] == {"title": "Intro", "line": 0, "links": []}
    assert [c["title"] for c in ch[1:-1]] == [f"Story {i}" for i in range(6)]
    assert ch[-1]["title"] == "One thing to watch" and ch[-1]["line"] == len(script["lines"]) - 1
    assert ch[1]["line"] == 1 and ch[1]["links"][0]["url"] == "https://a"


def test_chapter_times_and_id3_tags(tmp_path):
    from mutagen.id3 import ID3

    from xpodcast import synth

    script = {"chapters": [{"title": "Intro", "line": 0}, {"title": "Story", "line": 2, "links": []},
                           {"title": "Outro", "line": 4}]}
    times = synth.chapter_times(script, [0.0, 3.0, 10.5, 20.0, 31.0], 40.0)
    assert [(c["start_s"], c["end_s"]) for c in times] == [(0.0, 10.5), (10.5, 31.0), (31.0, 40.0)]
    mp3 = tmp_path / "x.mp3"
    synth.to_mp3(synth.chapter_chime(), mp3)
    synth.tag_mp3(mp3, "Ep", "Show", times)
    tags = ID3(mp3)
    chaps = sorted(tags.getall("CHAP"), key=lambda c: c.start_time)
    assert [c.sub_frames["TIT2"].text[0] for c in chaps] == ["Intro", "Story", "Outro"]
    assert chaps[1].start_time == 10500 and tags.getall("CTOC")[0].child_element_ids == ["chp0", "chp1", "chp2"]


def test_feed_has_chapters_and_timestamps(cfg, tmp_repo, monkeypatch):
    monkeypatch.setenv("GITHUB_REPOSITORY", "DravCon/Xpodcast")
    ep = {"date": "2026-12-14", "title": "T", "summary": "S", "stories": [],
          "audio_url": "https://x/a.mp3", "bytes": 1, "duration_s": 900, "published_at": "2026-12-14T00:30:00+00:00",
          "chapters": [{"title": "Intro", "start_s": 0, "end_s": 40, "links": []},
                       {"title": "Seagate sells out", "start_s": 40.2, "end_s": 900,
                        "links": [{"headline": "h", "source": "Hacker News", "url": "https://s.com"}]}]}
    common.write_json(tmp_repo / "episodes" / "2026-12-14" / "episode.json", ep)
    site = publish.build_site(cfg)
    feed = (site / "feed.xml").read_text()
    root = ET.fromstring(feed)
    ns = {"podcast": "https://podcastindex.org/namespace/1.0"}
    assert root.find("channel/item/podcast:chapters", ns).get("url").endswith("/chapters/2026-12-14.json")
    assert "00:40 Seagate sells out" in feed and 'href="https://s.com"' in feed
    chapters = json.loads((site / "chapters" / "2026-12-14.json").read_text())
    assert chapters["chapters"][1] == {"startTime": 40.2, "title": "Seagate sells out", "url": "https://s.com"}


def test_contractions_make_speech_natural():
    from xpodcast.synth import contract

    assert contract("I am Maya. Let us start. That is a fair caveat.") == "I'm Maya. Let's start. That's a fair caveat."
    assert contract("And that is what it is.") == "And that's what it is."   # sentence-final "it is" untouched
    assert contract("It is not cheap, we do not know.") == "It's not cheap, we don't know."


def test_length_target_follows_voice_speed(cfg, monkeypatch):
    monkeypatch.setenv("XPODCAST_TTS", "gemini")
    cfg["tts"]["gemini_model"] = "gemini-2.5-flash-preview-tts"
    assert write.words_per_minute(cfg) == 167
    cfg["tts"]["gemini_model"] = "gemini-3.8-flash-tts"
    assert write.words_per_minute(cfg) == 165
    monkeypatch.setenv("XPODCAST_TTS", "kokoro")
    assert write.words_per_minute(cfg) == 148


class _ORResp:
    def __init__(self, code, data):
        self.status_code, self._d, self.text = code, data, json.dumps(data)

    def json(self):
        return self._d


def test_openrouter_writer_parses_and_falls_back(monkeypatch):
    import requests

    sent = []
    replies = iter([
        _ORResp(400, {"error": {"message": "This model does not support response_format json_schema"}}),
        _ORResp(200, {"model": "x/y", "choices": [{"message": {"content": 'Sure! {"lines": []} Hope that helps.'}}]}),
    ])

    def fake_post(url, json=None, headers=None, timeout=None):
        sent.append(dict(json))
        return next(replies)

    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    monkeypatch.setattr(requests, "post", fake_post)
    out = write.write_with_openrouter("sys", "user", {"type": "object"}, "a/main", ["b/backup"])
    assert out == {"lines": []}
    assert sent[0]["models"] == ["a/main", "b/backup"] and "response_format" in sent[0]
    assert "response_format" not in sent[1]                      # retried without structured output
    assert "JSON Schema" in sent[0]["messages"][1]["content"]    # schema also given in the prompt


def test_openrouter_bad_key_fails_fast(monkeypatch):
    import requests

    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    monkeypatch.setattr(requests, "post", lambda *a, **k: _ORResp(401, {"error": {"message": "No auth"}}))
    with pytest.raises(RuntimeError, match="key"):
        write.write_with_openrouter("s", "u", {}, "a/b")


def test_normalize_lines_fixes_speaker_drift():
    lines = [{"speaker": "maya", "text": "Hi"}, {"speaker": "Theo (host)", "text": "Hey"},
             {"speaker": "Narrator", "text": "So"}, {"speaker": "Maya", "text": "  "}]
    assert write.normalize_lines(lines, ["Maya", "Theo"]) == [
        {"speaker": "Maya", "text": "Hi"}, {"speaker": "Theo", "text": "Hey"}, {"speaker": "Maya", "text": "So"}]


def test_openrouter_engine_uses_model_override(cfg, monkeypatch):
    fake, _ = _fake_writer(seg_words=320, n_segments=6)
    used = []
    monkeypatch.setattr(write, "write_with_openrouter",
                        lambda s, u, sc, model, fb: used.append(model) or fake(s, u, sc, model))
    monkeypatch.setenv("XPODCAST_WRITER", "openrouter")
    monkeypatch.setenv("XPODCAST_WRITER_MODEL", "some/model")
    script = write.run_write(cfg, _digest(), date(2026, 12, 13))
    assert set(used) == {"some/model"} and script["writer"] == "openrouter:some/model"


def test_bakeoff_compares_models(cfg, monkeypatch, tmp_path):
    from xpodcast import bakeoff

    fake, _ = _fake_writer(seg_words=320, n_segments=6)

    def fake_or(s, u, sc, model, fb):
        if model == "bad/model":
            raise RuntimeError("model not found")
        write.USAGE["cost"] += 0.01
        return fake(s, u, sc, model)

    monkeypatch.setattr(write, "write_with_openrouter", fake_or)
    monkeypatch.setattr(write, "write_with_gemini", fake)
    report = bakeoff.run_bakeoff(cfg, _digest(), date(2026, 12, 13),
                                 ["gemini", "openai/gpt-x", "bad/model"], tmp_path)
    assert "| `gemini` |" in report and "| `openai/gpt-x` |" in report and "$0.070" in report
    assert "✗ failed" in report and (tmp_path / "openai_gpt-x.json").exists()
    assert "XPODCAST_WRITER" not in os.environ


def test_writer_falls_back_to_gemini_when_openrouter_fails(cfg, monkeypatch):
    fake, _ = _fake_writer(seg_words=320, n_segments=6)

    def broken(*a, **k):
        raise RuntimeError("OpenRouter refused the request (HTTP 402: out of credit)")

    monkeypatch.setattr(write, "write_with_openrouter", broken)
    monkeypatch.setattr(write, "write_with_gemini", fake)
    monkeypatch.delenv("XPODCAST_WRITER", raising=False)
    monkeypatch.delenv("XPODCAST_WRITER_MODEL", raising=False)
    assert cfg["writer"]["engine"] == "openrouter"
    script = write.run_write(cfg, _digest(), date(2026, 12, 13))
    assert script["writer"] == "gemini" and "402" in script["writer_fallback_reason"]
    with pytest.raises(RuntimeError):
        write.run_write(cfg, _digest(), date(2026, 12, 13), allow_fallback=False)


def test_custom_cover_is_squared(cfg, tmp_repo, monkeypatch, tmp_path):
    from PIL import Image

    src = tmp_path / "me.jpg"
    Image.new("RGB", (2000, 1500), (200, 100, 50)).save(src)
    monkeypatch.setattr(publish, "ROOT", tmp_path)
    cfg["show"]["cover_image"] = "me.jpg"
    site = publish.build_site(cfg)
    assert Image.open(site / "cover.png").size == (1500, 1500)


def test_papers_from_hugging_face(monkeypatch):
    from datetime import datetime, timedelta, timezone
    from xpodcast import fetch

    now = datetime.now(timezone.utc)
    rows = [
        {"publishedAt": now.isoformat(), "paper": {"id": "2612.00001", "title": "Small  Models\nThink", "upvotes": 80,
         "summary": "We show small models can reason.", "authors": [{"name": n} for n in "ABCD"]}},
        {"publishedAt": now.isoformat(), "paper": {"id": "2612.00002", "title": "Low votes", "upvotes": 3}},
        {"publishedAt": (now - timedelta(days=3)).isoformat(), "paper": {"id": "2612.00003", "title": "Old", "upvotes": 99}},
    ]

    class Resp:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return rows

    monkeypatch.setattr(fetch.requests, "get", lambda *a, **k: Resp())
    items = fetch.fetch_papers({"min_upvotes": 15, "max_items": 3}, now - timedelta(hours=26), 3500)
    assert [i.url for i in items] == ["https://arxiv.org/abs/2612.00001"]
    p = items[0]
    assert p.title == "Small Models Think" and p.author == "A, B, C et al." and p.kind == "paper"
    assert p.boost == fetch.BOOST_PAPER + 80


def test_select_ranks_by_weight_and_caps_each_source():
    from xpodcast.common import Item
    from xpodcast.fetch import select

    def it(src, n, **kw):
        return Item(source=src, title=f"{src} {n}", url=f"https://{src.replace(' ', '')}.com/{n}",
                    published="2026-12-13T00:00:00+00:00", **kw)

    items = ([it("Simon", n, handle="simonw") for n in range(6)]
             + [it("Interconnects", 1, kind="newsletter", boost=300)]
             + [it("Hacker News", n, points=200 + n, kind="hn") for n in range(3)]
             + [it("arXiv", 1, kind="paper", boost=250 + 20)])
    chosen = select(items, set(), max_items=20, max_per_source=4)
    sources = [c.source for c in chosen]
    assert sources.count("Simon") == 4                       # capped
    assert sources[:4] == ["Simon"] * 4                       # followed people first
    assert sources[4] == "Interconnects"                      # newsletter above HN 200-202
    assert sources[5] == "arXiv"                              # 250 + 20 upvotes beats HN at 200-202 points
    assert sources[6:] == ["Hacker News"] * 3


def test_undated_feed_items_are_new_only_once(tmp_path):
    from xpodcast.fetch import undated_new

    store = tmp_path / "seen.json"
    assert undated_new("PG", ["a", "b"], store) == []          # first sight: back catalogue, not news
    assert undated_new("PG", ["c", "a", "b"], store) == ["c"]   # a new essay appears
    assert undated_new("PG", ["c", "a", "b"], store) == []      # and is only news once


def test_product_takeaways_capped_and_no_forced_segues(cfg, monkeypatch):
    calls = []

    def fake(system, user, schema, model):
        calls.append(user)
        if "segments" in schema["properties"]:
            return {"title": "T", "summary": "S",
                    "segments": [{"items": [i + 1], "headline": f"Story {i}", "angle": "a", "product_takeaway": True}
                                 for i in range(7)],
                    "intro_lines": [{"speaker": "Maya", "text": "word " * 90}],
                    "outro_lines": [{"speaker": "Theo", "text": "word " * 80}]}
        return {"lines": [{"speaker": "Maya", "text": "word " * 20}] * 16}

    monkeypatch.setattr(write, "write_with_gemini", fake)
    monkeypatch.setenv("XPODCAST_WRITER", "gemini")
    digest = {"items": [Item("Blog", f"T{i}", f"https://x/{i}", "2026-12-13T00:00:00+00:00").to_dict() for i in range(7)]}
    write.run_write(cfg, digest, date(2026, 12, 13))
    segs = calls[1:]
    assert sum(write.ENDING_TAKEAWAY in c for c in segs) == 2      # the model asked for 7; capped at 2
    assert all('Never use the phrase "speaking of"' in c for c in segs)
    assert all(write.OPENING_CLEAN in c for c in segs)              # no shared items, so no bridges


def test_thin_day_runs_short_instead_of_padding(cfg, monkeypatch):
    fake, calls = _fake_writer(seg_words=320, n_segments=3)
    monkeypatch.setattr(write, "write_with_gemini", fake)
    monkeypatch.setenv("XPODCAST_WRITER", "gemini")
    script = write.run_write(cfg, _digest(), date(2026, 12, 13))
    import re
    asks = [int(re.search(r"Length: (\d+) words", c).group(1)) for c in calls[1:]]
    assert asks[0] < 650              # each story near its normal length (~500-600), not ~800+ to fill 15 minutes
    assert script["word_count"] < 2220


def test_main_show_skips_only_stories_it_discussed(tmp_path):
    from xpodcast.fetch import normalize_url, recently_used_urls

    common.write_json(tmp_path / "2026-12-13" / "digest.json", {"items": [{"url": "https://a"}, {"url": "https://b"}]})
    common.write_json(tmp_path / "2026-12-13" / "episode.json", {"stories": [{"url": "https://a"}]})
    assert recently_used_urls(date(2026, 12, 14), 3, tmp_path) == {normalize_url("https://a")}


def test_bluesky_voice_keeps_own_substantial_posts(monkeypatch):
    from datetime import datetime, timedelta, timezone
    from xpodcast import fetch

    now = datetime.now(timezone.utc)

    def post(text, likes, hours=1, repost=False):
        e = {"post": {"uri": f"at://did:plc:x/app.bsky.feed.post/{abs(hash(text))}", "likeCount": likes,
                      "record": {"text": text, "createdAt": (now - timedelta(hours=hours)).isoformat()}}}
        if repost:
            e["reason"] = {"$type": "app.bsky.feed.defs#reasonRepost"}
        return e

    long = "Long-context benchmarks mostly test retrieval, not reasoning over the whole document, and that matters a lot."
    feed = {"feed": [post(long, 300), post("lol", 900), post(long + " Again.", 5), post(long + " Old.", 400, hours=80),
                     post("Someone else's great point about evals and why they matter so much right now.", 999, repost=True)]}

    class Resp:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return feed

    monkeypatch.setattr(fetch.requests, "get", lambda *a, **k: Resp())
    items = fetch.fetch_voice({"handle": "emollick.bsky.social", "name": "Ethan Mollick", "who": "Wharton professor"},
                              now - timedelta(hours=48), {"min_likes": 20, "min_chars": 80}, 3500)
    assert len(items) == 1
    it = items[0]
    assert it.source == "Ethan Mollick on Bluesky" and it.who == "Wharton professor" and it.kind == "social"
    assert "300 likes" in it.text and "lol" not in it.text and "Again." not in it.text and "Old." not in it.text
    assert "Someone else" not in it.text
    assert it.url.startswith("https://bsky.app/profile/emollick.bsky.social/post/")
    assert "Who: Wharton professor" in write.build_material({"items": [it.to_dict()]})


def test_people_are_introduced_once(cfg, monkeypatch):
    calls = []

    def fake(system, user, schema, model):
        calls.append(user)
        if "segments" in schema["properties"]:
            return {"title": "T", "summary": "S",
                    "segments": [{"items": [1], "headline": "A", "angle": "a", "product_takeaway": False},
                                 {"items": [2], "headline": "B", "angle": "b", "product_takeaway": False},
                                 {"items": [1], "headline": "C", "angle": "c", "product_takeaway": False}],
                    "intro_lines": [{"speaker": "Maya", "text": "hi"}], "outro_lines": [{"speaker": "Theo", "text": "bye"}]}
        return {"lines": [{"speaker": "Maya", "text": "word " * 20}] * 10}

    monkeypatch.setattr(write, "write_with_gemini", fake)
    monkeypatch.setenv("XPODCAST_WRITER", "gemini")
    digest = {"items": [Item("Simon Willison", "A", "https://a", "2026-12-13T00:00:00+00:00", who="Django co-creator").to_dict(),
                        Item("Ethan Mollick on Bluesky", "B", "https://b", "2026-12-13T00:00:00+00:00", author="Ethan Mollick",
                             kind="social", who="Wharton professor").to_dict()]}
    write.run_write(cfg, digest, date(2026, 12, 13))
    assert "Already introduced" not in calls[1]
    assert "don't repeat who they are: Simon Willison." in calls[2]
    assert "don't repeat who they are: Simon Willison, Ethan Mollick." in calls[3]


def test_remade_episode_gets_new_id_and_file(cfg, tmp_repo, monkeypatch):
    monkeypatch.setenv("GITHUB_REPOSITORY", "me/pod")
    day = date(2026, 12, 14)
    script = {"title": "T", "summary": "S", "stories": []}
    audio = {"bytes": 10, "duration_s": 60.0, "tts": "kokoro"}
    mp3 = tmp_repo / "daily-brief-2026-12-14.mp3"
    mp3.write_bytes(b"x" * 10)

    first = publish.publish_episode(cfg, day, script, mp3, audio, "local")
    assert first["version"] == 1 and first["audio_url"].endswith("/daily-brief-2026-12-14.mp3")
    second = publish.publish_episode(cfg, day, script, mp3, audio, "local")
    assert second["version"] == 2 and second["audio_url"].endswith("/daily-brief-2026-12-14-v2.mp3")

    feed = publish.render_feed(cfg, [second, {**first, "date": "2026-12-13"}])
    assert ">xpodcast-2026-12-14-v2</guid>" in feed      # apps see the remake as a new episode
    assert ">xpodcast-2026-12-13</guid>" in feed         # untouched episodes keep their IDs
