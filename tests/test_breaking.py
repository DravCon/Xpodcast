"""Offline tests for the Breaking Tech show: no network, no API keys."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone

import pytest

from breaking import fetch as bfetch
from breaking import rank, sources
from xpodcast import common, publish, write
from xpodcast.common import Item, load_config

RIVER = """<HTML><BODY><DIV ID="countercol">
<H2>December 13, 2026</H2>
<TABLE>
<tr class="ritem"><td>8:35 AM &nbsp;&bull;</td><td><div class="rshr" id="s0" pml="261213p13"></div><cite><A HREF="https://www.ft.com/">Financial Times</A>:</cite>&nbsp; <a href="https://www.ft.com/content/abc">PC prices rose 10.5%</a></td></tr>
<tr class="ritem"><td>6:35 AM &nbsp;&bull;</td><td><div class="rshr" id="s1" pml="261213p12"></div><cite>Ben Cohen / <A HREF="https://www.wsj.com/">Wall Street Journal</A>:</cite>&nbsp; <a href="https://www.wsj.com/tech/ai/math-55">Harvard&#39;s Math 55 sees record enrollment as AI transforms math</a></td></tr>
</TABLE>
<H2>December 12, 2026</H2>
<TABLE>
<tr class="ritem"><td>11:10 PM &nbsp;&bull;</td><td><div class="rshr" pml="261212p30"></div><cite><A HREF="https://www.reuters.com/">Reuters</A>:</cite>&nbsp; <a href="https://www.reuters.com/x">Old story</a></td></tr>
</TABLE></DIV></BODY></HTML>"""

HOME = """<DIV CLASS="clus">
<A NAME="a261213p12"></A>
<DIV CLASS="itc1"><DIV CLASS="itc2" ID="261213p12"><DIV CLASS="item" ID="0i1">
<CITE>Ben Cohen / <A HREF="https://www.wsj.com/">Wall Street Journal</A>:</CITE>
<DIV CLASS="ii"><STRONG CLASS="L3"><A CLASS="ourh" HREF="https://www.wsj.com/tech/ai/math-55">Harvard's Math 55 sees record enrollment</A></STRONG>&nbsp; &mdash;&nbsp; A notoriously difficult class has never been more popular.</DIV>
<DIV ID="0p1" STYLE="display: none;"><DIV CLASS="dbpt">
<DIV CLASS="drhed">More:</DIV>
<DIV CLASS="di"><CITE>Konstantin Kakaes / <A HREF="https://www.quantamagazine.org/">Quanta Magazine</A>:</CITE> &nbsp; <A HREF="https://www.quantamagazine.org/ai-math/">The AI Avalanche Continues to Sweep Over Math</A></DIV></DIV>
<DIV CLASS="dbpt">
<DIV CLASS="drhed">Bluesky:</DIV>
<DIV CLASS="di"><CITE>Tim Carmody / <A HREF="https://bsky.app/profile/tcarmody.bsky.social">@tcarmody</A>:</CITE> &nbsp; <A HREF="https://bsky.app/profile/x/post/1">Didn't this course also have a record?</A></DIV></DIV>
</DIV></DIV></DIV></DIV>"""


@pytest.fixture()
def bcfg():
    cfg = load_config(common.ROOT / "breaking" / "config.yaml")
    cfg["episode"]["min_score"] = 0  # ranking-logic tests use tiny samples; the bar has its own test
    return cfg


def item(title, source="The Verge", url=None, kind="news", hours_ago=1, **kw) -> Item:
    when = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
    return Item(source=source, title=title, url=url or f"https://example.com/{abs(hash(title + source))}",
                published=when.isoformat(), kind=kind, **kw)


def test_parse_techmeme_river_and_front_page():
    rows = sources.parse_river(RIVER)
    assert [r["outlet"] for r in rows] == ["Financial Times", "Wall Street Journal", "Reuters"]
    assert rows[1]["author"] == "Ben Cohen" and rows[1]["title"].startswith("Harvard's Math 55")
    assert rows[1]["when"] == datetime(2026, 12, 13, 11, 35, tzinfo=timezone.utc)  # 6:35 AM Eastern
    home = sources.parse_home(HOME)
    story = home["261213p12"]
    assert story["rank"] == 0 and story["summary"].startswith("A notoriously difficult class")
    assert story["more"] == [{"source": "Quanta Magazine", "url": "https://www.quantamagazine.org/ai-math/",
                              "title": "The AI Avalanche Continues to Sweep Over Math"}]
    assert story["talk"] == 1
    assert sources.techmeme_heat(story) > sources.techmeme_heat(None)


def test_front_page_block_with_several_stories_keeps_their_coverage_apart():
    def story(pml, title, outlet, twice=False):
        more = (f'<DIV CLASS="dbpt"><DIV CLASS="drhed">More:</DIV><DIV CLASS="di"><CITE><A HREF="https://o/">{outlet}</A>:</CITE> '
                f'<A HREF="https://o/{pml}">{outlet} on it</A></DIV></DIV>')
        return (f'<DIV CLASS="itc1"><DIV CLASS="itc2" ID="{pml}"><STRONG><A CLASS="ourh" HREF="https://x/{pml}">{title}</A></STRONG>&nbsp; &mdash;&nbsp; '
                f'About {title}.</DIV>' + more * (2 if twice else 1))
    page = ('<DIV CLASS="clus"><A NAME="a261227p1"></A>' + story("261227p1", "Lead story", "Reuters")
            + '<DIV CLASS="clus"><A NAME="a261227p14"></A><A NAME="a261227p8"></A>' + story("261227p14", "Mistral breach", "AFP", twice=True) + story("261227p8", "Gulf data centers", "Al Jazeera"))
    home = sources.parse_home(page)
    assert {k: [m["source"] for m in v["more"]] for k, v in home.items()} == {
        "261227p1": ["Reuters"], "261227p14": ["AFP"], "261227p8": ["Al Jazeera"]}
    assert [v["rank"] for v in home.values()] == [0, 1, 2] and home["261227p8"]["summary"] == "About Gulf data centers."


def test_fetch_techmeme_keeps_window_and_adds_coverage(monkeypatch):
    class R:
        def __init__(self, text):
            self.text = text

    monkeypatch.setattr(sources, "_get", lambda url, **kw: R(RIVER if "river" in url else HOME))
    since = datetime(2026, 12, 13, 5, 0, tzinfo=timezone.utc)  # Reuters ran at 11:10 PM Eastern = 04:10 UTC
    items = sources.fetch_techmeme({"weight": 3}, since, 1000)
    assert [i.source for i in items] == ["Financial Times", "Wall Street Journal"]  # the Dec 12 story is too old
    wsj = items[1]
    assert "techmeme-front-page" in wsj.tags and wsj.coverage == ["Quanta Magazine"]
    assert wsj.score > items[0].score and wsj.text.startswith("A notoriously")


def test_bluesky_link_posts_only(monkeypatch):
    now = datetime.now(timezone.utc)
    feed = {"feed": [
        {"post": {"record": {"text": "Big launch today", "createdAt": now.isoformat()},
                  "embed": {"$type": "app.bsky.embed.external#view",
                            "external": {"uri": "https://openai.com/x", "title": "Introducing X", "description": "d"}}}},
        {"post": {"record": {"text": "just a thought", "createdAt": now.isoformat()}}},
        {"post": {"record": {"text": "old", "createdAt": (now - timedelta(days=3)).isoformat()},
                  "embed": {"external": {"uri": "https://example.com/old", "title": "Old"}}}},
    ]}

    class R:
        def json(self):
            return feed

    monkeypatch.setattr(sources, "_get", lambda url, **kw: R())
    items = sources.fetch_bluesky_account("someone.bsky.social", now - timedelta(hours=24), 500)
    assert len(items) == 1 and items[0].url == "https://openai.com/x" and items[0].kind == "social"
    assert items[0].title == "Introducing X" and items[0].author == "someone.bsky.social"


def test_excluded_titles():
    pats = rank.DEFAULT_EXCLUDE
    for t in ["The best Apple deals right now", "How to set up your new iPhone", "Ask HN: what are you reading?",
              "Today's NYT Connections hints and answers", "Save $200 on the Pixel 10"]:
        assert rank.is_excluded(t, pats), t
    for t in ["OpenAI launches GPT-6", "Apple sued by DOJ over App Store", "Nvidia earnings beat estimates"]:
        assert not rank.is_excluded(t, pats), t


def test_grouping_same_story_across_outlets():
    a = item("OpenAI releases GPT-6 with a 2 million token context window", "The Verge")
    b = item("OpenAI's GPT-6 is here: 2 million tokens of context", "TechCrunch")
    c = item("Apple announces new MacBook Pro with M6 chip", "9to5Mac")
    d = item("Google cuts Gemini API prices", "Ars Technica")
    e = item("Google Gemini 4 launches in preview", "The Decoder")
    clusters = rank.group([a, b, c, d, e])
    sizes = sorted(len(c) for c in clusters)
    assert sizes == [1, 1, 1, 2]  # only the two GPT-6 headlines merge
    same_link = rank.group([item("Headline one", "A", url="https://x.com/a?utm_source=z"),
                            item("Completely different words", "B", url="https://www.x.com/a/")])
    assert len(same_link) == 1


def test_scoring_prefers_widely_reported_and_official(bcfg):
    now = datetime.now(timezone.utc)
    big = [item("Nvidia unveils Rubin Ultra GPU", s) for s in ("The Verge", "TechCrunch", "Bloomberg")]
    official = [item("Introducing Claude 6", "Anthropic", kind="official")]
    small = [item("Startup Foo raises $12M Series A for widgets", "SiliconANGLE")]
    lone_share = [item("My favourite essay", "Bluesky", kind="social", author="a")]
    picked, considered = rank.pick_stories(big + official + small + lone_share, bcfg, now=now)
    titles = [p.title for p in picked]
    assert considered == 3  # one person's share alone isn't news
    assert titles[0] == "Nvidia unveils Rubin Ultra GPU"
    assert titles[1] == "Introducing Claude 6"
    assert "Startup Foo raises $12M Series A for widgets" not in titles[:2]  # small rounds rank low (or drop out)
    top = picked[0]
    assert len(top.coverage) == 3 and len(top.related) == 2


def test_two_bluesky_shares_make_news(bcfg):
    shares = [item("A new open model beats GPT-6", "Bluesky", kind="social", author=a, url="https://lab.ai/model")
              for a in ("alice", "bob")]
    picked, _ = rank.pick_stories(shares, bcfg)
    assert len(picked) == 1 and picked[0].coverage == ["shared on Bluesky by alice", "shared on Bluesky by bob"]


def test_recently_covered_stories_are_skipped(bcfg):
    old = item("OpenAI releases GPT-6 with a 2 million token context window", "The Verge")
    new = item("Apple announces new MacBook Pro with M6 chip", "9to5Mac")
    picked, _ = rank.pick_stories([old, new], bcfg, seen_titles=["OpenAI releases GPT-6 with 2 million token context"])
    assert [p.title for p in picked] == [new.title]
    picked, _ = rank.pick_stories([old, new], bcfg, seen_urls={"https://example.com/zzz", bfetch.normalize_url(new.url)})
    assert [p.title for p in picked] == [old.title]


def test_paywalled_story_reads_another_outlet(monkeypatch):
    s = item("India requires SIM binding for messaging apps", "Reuters", url="https://www.reuters.com/a",
             related=[{"source": "Digit", "title": "SIM binding", "url": "https://digit.in/a"}])
    s.text = "Short summary."
    monkeypatch.setattr(bfetch, "fetch_article_text", lambda url, n: "" if "reuters" in url else "Full text. " * 100)
    bfetch.add_article_text([s], 3000)
    assert s.text.startswith("Short summary.") and "[From Digit's report on the same story]" in s.text


def test_breaking_prompt_material_and_length(bcfg):
    day = date(2026, 12, 14)
    system = write.build_system_prompt(bcfg, day)
    assert "Breaking Tech" in system and "Ava" in system and "Leo" in system and "last 24 hours" in system
    digest = {"items": [item("Nvidia unveils Rubin Ultra GPU", "The Verge",
                             coverage=["The Verge", "TechCrunch", "Hacker News (300 points)"]).to_dict()],
              "recently_covered": ["OpenAI releases GPT-6"]}
    material = write.build_material(digest)
    assert "Who's covering it (3): The Verge, TechCrunch, Hacker News (300 points)" in material
    assert "Already covered in the last few episodes" in material and "OpenAI releases GPT-6" in material
    assert "Already covered" not in write.build_material(digest, only=[1])
    assert write.segment_range(bcfg) == (5, 10) and write.length_range(bcfg) == (10, 14)


def test_breaking_site_lives_in_its_own_folder(bcfg, tmp_path, monkeypatch):
    monkeypatch.setattr(publish, "SITE_DIR", tmp_path / "site")
    monkeypatch.setattr(publish, "ROOT", tmp_path)
    monkeypatch.setattr(common, "ROOT", tmp_path)
    monkeypatch.setenv("GITHUB_REPOSITORY", "DravCon/Xpodcast")
    eps = tmp_path / "breaking" / "episodes" / "2026-12-14"
    common.write_json(eps / "episode.json", {
        "date": "2026-12-14", "title": "Chips and chatbots", "summary": "s", "stories": [],
        "audio_url": "https://github.com/DravCon/Xpodcast/releases/download/breaking-2026-12-14/breaking-2026-12-14.mp3",
        "bytes": 100, "duration_s": 600, "published_at": "2026-12-14T01:00:00+00:00"})
    out = publish.build_site(bcfg)
    assert out == tmp_path / "site" / "breaking"
    feed = (out / "feed.xml").read_text()
    root = ET.fromstring(feed)
    assert root.find("channel/title").text == "Breaking Tech"
    assert root.find("channel/item/guid").text == "breaking-2026-12-14"
    assert "https://dravcon.github.io/Xpodcast/breaking/feed.xml" in feed
    assert "https://dravcon.github.io/Xpodcast/breaking/cover.png" in feed
    assert (out / "cover.png").exists() and (tmp_path / "site" / ".nojekyll").exists()
    assert not (tmp_path / "site" / "feed.xml").exists()  # the main show's feed is untouched


def test_main_show_keeps_its_ids():
    cfg = load_config()
    assert publish.show_id(cfg) == "" and publish.site_dir(cfg) == publish.SITE_DIR
    assert common.episodes_root(cfg) == common.EPISODES_DIR
    assert write.prompt_file(cfg) == common.PROMPTS_DIR / "script_writer.md"


def test_minor_stories_fall_below_the_news_bar(bcfg):
    now = datetime.now(timezone.utc)
    bcfg["episode"]["min_score"] = load_config(common.ROOT / "breaking" / "config.yaml")["episode"]["min_score"]
    big = [item("Nvidia unveils Rubin Ultra GPU", s) for s in ("The Verge", "TechCrunch", "Bloomberg")]
    official = [item("Introducing Claude 6", "Anthropic", kind="official")]
    funding = [item("Startup Foo raises $30M Series B for hospital scheduling", s) for s in ("TechCrunch", "CTech")]
    hn_only = [item("Linux now runs on M4 Macs", "Hacker News", kind="hn", points=395)]
    picked, _ = rank.pick_stories(big + official + funding + hn_only, bcfg, now=now)
    assert [p.title for p in picked] == ["Nvidia unveils Rubin Ultra GPU"]


def test_breaking_skips_what_the_main_show_covered(tmp_path, monkeypatch):
    from datetime import date
    from xpodcast.common import write_json

    day = date(2026, 12, 14)
    write_json(tmp_path / "2026-12-14" / "script.json",
               {"stories": [{"headline": "Gravity Linux reaches M4 Macs", "url": "https://gravitylinux.org/blog/m4"}]})
    urls, titles = bfetch.recently_covered(tmp_path, day, 1, start=0)
    assert urls == {bfetch.normalize_url("https://gravitylinux.org/blog/m4")} and titles == ["Gravity Linux reaches M4 Macs"]
