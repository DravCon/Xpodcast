"""Stage 4: host the MP3 and (re)build the podcast RSS feed your phone subscribes to."""

from __future__ import annotations

import hashlib
import html
import os
import shutil
from datetime import date, datetime, timezone
from email.utils import format_datetime
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

import requests

from .common import EPISODES_DIR, ROOT, SITE_DIR, episodes_root, log, read_json, utcnow, write_json

GITHUB_API = "https://api.github.com"


def base_url(config: dict[str, Any]) -> str:
    """Public URL of this show's folder on the site. A second show lives in a subfolder (`show.site_subdir`)."""
    url = (config["show"].get("base_url") or "").rstrip("/")
    if not url:
        repo = os.environ.get("GITHUB_REPOSITORY")
        if repo:
            owner, name = repo.split("/", 1)
            url = f"https://{owner.lower()}.github.io/{name}"
        else:
            url = "http://localhost:8000"
    sub = (config["show"].get("site_subdir") or "").strip("/")
    return f"{url}/{sub}" if sub else url


def site_dir(config: dict[str, Any]) -> Path:
    sub = (config["show"].get("site_subdir") or "").strip("/")
    return SITE_DIR / sub if sub else SITE_DIR


def show_id(config: dict[str, Any]) -> str:
    """Short id for a second show (`show.id`): used in release tags and episode GUIDs. Empty for the main show."""
    return (config["show"].get("id") or "").strip()


# ---------------------------------------------------------------- audio hosting

def _gh_headers() -> dict[str, str]:
    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        raise RuntimeError("GITHUB_TOKEN is not set (it is provided automatically inside GitHub Actions)")
    return {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}


def upload_to_github_release(day: date, mp3: Path, title: str, show: str = "Podcast", tag_prefix: str = "ep",
                             replaces: str | None = None) -> str:
    """Attach the MP3 to a release tagged <tag_prefix>-YYYY-MM-DD and return its public download URL.

    `replaces`: file-name stem of earlier versions of this episode, removed from the release.
    """
    repo = os.environ["GITHUB_REPOSITORY"]
    headers = _gh_headers()
    tag = f"{tag_prefix}-{day.isoformat()}"
    r = requests.get(f"{GITHUB_API}/repos/{repo}/releases/tags/{tag}", headers=headers, timeout=30)
    if r.status_code == 200:
        release = r.json()
    else:
        r = requests.post(f"{GITHUB_API}/repos/{repo}/releases", headers=headers, timeout=30, json={
            "tag_name": tag, "name": f"{day.isoformat()} — {title}",
            "body": f"{show} audio. Generated automatically.", "make_latest": "false",
        })
        r.raise_for_status()
        release = r.json()
    for asset in release.get("assets", []):  # re-run: replace the old file(s)
        if asset["name"] == mp3.name or (replaces and asset["name"].startswith(replaces)):
            requests.delete(asset["url"], headers=headers, timeout=30).raise_for_status()
    upload_url = release["upload_url"].split("{")[0]
    with open(mp3, "rb") as fh:
        r = requests.post(upload_url, params={"name": mp3.name}, data=fh, timeout=600,
                          headers={**headers, "Content-Type": "audio/mpeg"})
    r.raise_for_status()
    return r.json()["browser_download_url"]


def episode_guid(config: dict[str, Any], ep: dict[str, Any]) -> str:
    """Stable ID for the feed. A remade episode gets a new one (-v2, -v3...), so podcast apps
    treat it as a new episode and download it, instead of keeping the copy they already have."""
    version = int(ep.get("version", 1))
    return f"{show_id(config) or 'xpodcast'}-{ep['date']}" + (f"-v{version}" if version > 1 else "")


def publish_episode(config: dict[str, Any], day: date, script: dict[str, Any], mp3: Path,
                    audio: dict[str, Any], target: str) -> dict[str, Any]:
    ep_path = episodes_root(config, EPISODES_DIR) / day.isoformat() / "episode.json"
    previous = read_json(ep_path) if ep_path.exists() else None
    version = int(previous.get("version", 1)) + 1 if previous and previous.get("audio_url") else 1
    stem = mp3.stem
    if version > 1:  # new file name too, so no app or cache serves the old audio for it
        versioned = mp3.with_name(f"{stem}-v{version}{mp3.suffix}")
        shutil.copy2(mp3, versioned)
        mp3 = versioned
    if target == "github":
        audio_url = upload_to_github_release(day, mp3, script["title"], config["show"]["title"],
                                             show_id(config) or "ep", replaces=stem)
    elif target == "local":
        dest = site_dir(config) / "audio" / mp3.name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(mp3, dest)
        audio_url = f"{base_url(config)}/audio/{mp3.name}"
    else:
        raise ValueError(f"Unknown publish target: {target}")
    episode = {
        "date": day.isoformat(),
        "version": version,
        "title": script["title"],
        "summary": script["summary"],
        "stories": script.get("stories", []),
        "audio_url": audio_url,
        "bytes": audio["bytes"],
        "duration_s": audio["duration_s"],
        "published_at": utcnow().isoformat(),
        "writer": script.get("writer"),
        "tts": audio.get("tts"),
        "chapters": audio.get("chapters", []),
    }
    write_json(ep_path, episode)
    log.info("published %s%s -> %s", day, f" (version {version})" if version > 1 else "", audio_url)
    return episode


# ---------------------------------------------------------------- feed + site

def load_episodes(limit: int = 90, root: Path | None = None) -> list[dict[str, Any]]:
    eps = [read_json(p) for p in sorted((root or EPISODES_DIR).glob("*/episode.json"), reverse=True)]
    return eps[:limit]


def _duration(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


def _clock(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60:02d}:{s % 60:02d}"


def _notes_html(ep: dict[str, Any]) -> str:
    """Show notes. With chapters: a timestamped topic list (tappable in most podcast apps) with source links."""
    parts = [f"<p>{html.escape(ep['summary'])}</p>"]
    if ep.get("chapters"):
        rows = []
        for ch in ep["chapters"]:
            links = ", ".join(
                f'<a href="{html.escape(l["url"], quote=True)}">{html.escape(l.get("source") or l["headline"])}</a>'
                for l in ch.get("links", [])
            )
            rows.append(f"{_clock(ch['start_s'])} {html.escape(ch['title'])}" + (f" ({links})" if links else ""))
        parts.append("<p>" + "<br>\n".join(rows) + "</p>")
    elif ep.get("stories"):
        parts.append("<ul>" + "".join(
            f'<li><a href="{html.escape(s["url"], quote=True)}">{html.escape(s["headline"])}</a>'
            f' — {html.escape(s.get("source", ""))}</li>' for s in ep["stories"]) + "</ul>")
    return "\n".join(parts)


def chapters_json(ep: dict[str, Any]) -> dict[str, Any]:
    """Podcasting 2.0 JSON chapters (podcastindex.org namespace), read by newer apps."""
    return {"version": "1.2.0", "chapters": [
        {"startTime": ch["start_s"], "title": ch["title"],
         **({"url": ch["links"][0]["url"]} if ch.get("links") else {})}
        for ch in ep.get("chapters", [])
    ]}


def render_feed(config: dict[str, Any], episodes: list[dict[str, Any]]) -> str:
    show, site = config["show"], base_url(config)
    items = []
    for ep in episodes:
        pub = datetime.fromisoformat(ep["published_at"]).astimezone(timezone.utc)
        notes = _notes_html(ep).replace("]]>", "]]&gt;")
        chapters_tag = (f'\n      <podcast:chapters url="{escape(site)}/chapters/{ep["date"]}.json" '
                        f'type="application/json+chapters"/>' if ep.get("chapters") else "")
        items.append(f"""    <item>
      <title>{escape(ep["title"])}</title>
      <description><![CDATA[{notes}]]></description>
      <itunes:summary>{escape(ep["summary"])}</itunes:summary>
      <pubDate>{format_datetime(pub)}</pubDate>
      <guid isPermaLink="false">{escape(episode_guid(config, ep))}</guid>
      <enclosure url="{escape(ep["audio_url"])}" length="{ep["bytes"]}" type="audio/mpeg"/>
      <itunes:duration>{_duration(ep["duration_s"])}</itunes:duration>
      <itunes:episodeType>full</itunes:episodeType>{chapters_tag}
    </item>""")
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd"
     xmlns:googleplay="http://www.google.com/schemas/play-podcasts/1.0"
     xmlns:atom="http://www.w3.org/2005/Atom"
     xmlns:podcast="https://podcastindex.org/namespace/1.0">
  <channel>
    <title>{escape(show["title"])}</title>
    <link>{escape(site)}/</link>
    <atom:link href="{escape(site)}/feed.xml" rel="self" type="application/rss+xml"/>
    <description>{escape(show["description"])}</description>
    <language>{escape(show.get("language", "en-us"))}</language>
    <lastBuildDate>{format_datetime(utcnow())}</lastBuildDate>
    <itunes:author>{escape(show.get("author", ""))}</itunes:author>
    <itunes:image href="{escape(site)}/{cover_name(config)}"/>
    <image><url>{escape(site)}/{cover_name(config)}</url><title>{escape(show["title"])}</title><link>{escape(site)}/</link></image>
    <itunes:category text="Technology"/>
    <itunes:explicit>false</itunes:explicit>
    <!-- personal feed: keep it out of public podcast directories -->
    <itunes:block>Yes</itunes:block>
    <googleplay:block>yes</googleplay:block>
{chr(10).join(items)}
  </channel>
</rss>
"""


def render_index(config: dict[str, Any], episodes: list[dict[str, Any]]) -> str:
    show, site = config["show"], base_url(config)
    rows = "\n".join(
        f"""<article><h2>{html.escape(ep["date"])} · {html.escape(ep["title"])}</h2>
<audio controls preload="none" src="{html.escape(ep["audio_url"], quote=True)}"></audio>
{_notes_html(ep)}</article>"""
        for ep in episodes
    ) or "<p>No episodes yet.</p>"
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow">
<title>{html.escape(show["title"])}</title>
<style>
 body {{ font: 16px/1.5 system-ui, sans-serif; max-width: 720px; margin: 2rem auto; padding: 0 1rem; color: #1a1a1a; }}
 code {{ background: #f2f2f2; padding: .15rem .35rem; border-radius: 4px; word-break: break-all; }}
 article {{ border-top: 1px solid #ddd; padding: 1rem 0; }} audio {{ width: 100%; }} h2 {{ font-size: 1.1rem; }}
</style></head><body>
<h1>{html.escape(show["title"])}</h1>
<p>Subscribe in your podcast app (Apple Podcasts: Library → ⋯ → Follow a Show by URL; Overcast / Pocket Casts: Add URL):</p>
<p><code>{html.escape(site)}/feed.xml</code></p>
{rows}
</body></html>
"""


def make_cover(path: Path, title: str, tagline: str = "AI · tech · daily", background: str = "#111827") -> None:
    """Generate simple 1400x1400 cover art (podcast apps require a square image)."""
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (1400, 1400), background)
    draw = ImageDraw.Draw(img)
    for i, color in enumerate([(99, 102, 241), (236, 72, 153), (34, 197, 94)]):
        draw.ellipse((880 - i * 140, 160 + i * 90, 1240 - i * 140, 520 + i * 90), outline=color, width=18)
    words, lines, cur = title.split(), [], ""
    for w in words:
        if len(cur) + len(w) > 11 and cur:
            lines.append(cur)
            cur = w
        else:
            cur = f"{cur} {w}".strip()
    lines.append(cur)
    lines = lines[:3]
    size, step = (150, 170) if len(lines) <= 2 else (136, 152)
    try:
        big, small = ImageFont.load_default(size=size), ImageFont.load_default(size=64)
    except TypeError:  # very old Pillow
        big = small = ImageFont.load_default()
    y = 1195 - step * len(lines)  # bottom-align the title just above the tagline
    for ln in lines:
        draw.text((110, y), ln, font=big, fill=(255, 255, 255))
        y += step
    draw.text((115, 1240), tagline, font=small, fill=(156, 163, 175))
    img.save(path, "PNG")


def cover_name(config: dict[str, Any]) -> str:
    """A new file name whenever the artwork changes, so podcast apps don't keep showing their saved old cover."""
    custom = config["show"].get("cover_image")
    if custom and (ROOT / custom).exists():
        return f"cover-{hashlib.sha256((ROOT / custom).read_bytes()).hexdigest()[:8]}.png"
    return "cover.png"


def prepare_cover(src: Path, dest: Path, size: int = 3000) -> None:
    """Podcast apps want square RGB artwork between 1400 and 3000 px: centre-crop and resize."""
    from PIL import Image

    img = Image.open(src).convert("RGB")
    side = min(img.size)
    left, top = (img.width - side) // 2, (img.height - side) // 2
    img = img.crop((left, top, left + side, top + side))
    img.resize((min(size, max(1400, side)),) * 2, Image.LANCZOS).save(dest, "PNG", optimize=True)


def build_site(config: dict[str, Any]) -> Path:
    out = site_dir(config)
    out.mkdir(parents=True, exist_ok=True)
    episodes = load_episodes(root=episodes_root(config, EPISODES_DIR))
    (out / "feed.xml").write_text(render_feed(config, episodes), encoding="utf-8")
    for ep in episodes:
        if ep.get("chapters"):
            write_json(out / "chapters" / f"{ep['date']}.json", chapters_json(ep))
    (out / "index.html").write_text(render_index(config, episodes), encoding="utf-8")
    SITE_DIR.mkdir(parents=True, exist_ok=True)
    (SITE_DIR / ".nojekyll").write_text("", encoding="utf-8")
    cover = out / "cover.png"
    custom = config["show"].get("cover_image")
    if custom and (ROOT / custom).exists():
        prepare_cover(ROOT / custom, cover)
        shutil.copy2(cover, out / cover_name(config))
    else:
        make_cover(cover, config["show"]["title"], config["show"].get("tagline") or "AI · tech · daily",
                   config["show"].get("cover_background") or "#111827")
    log.info("site: %d episodes -> %s/feed.xml", len(episodes), base_url(config))
    return out
