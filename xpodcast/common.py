"""Shared config loading, paths and data structures."""

from __future__ import annotations

import json
import logging
import os
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
EPISODES_DIR = ROOT / "episodes"
SITE_DIR = ROOT / "site"
PROMPTS_DIR = ROOT / "prompts"
CACHE_DIR = Path(os.environ.get("XPODCAST_CACHE", Path.home() / ".cache" / "xpodcast"))

log = logging.getLogger("xpodcast")
# phonemizer logs a harmless "words count mismatch" warning for every sentence
logging.getLogger("phonemizer").setLevel(logging.ERROR)


def gemini_generate(model: str, body: dict[str, Any], timeout: int = 300, attempts: int = 6) -> dict[str, Any]:
    """POST generateContent. If Google has retired `model`, retry once with the model its error suggests.
    Rate limits and outages are retried up to `attempts` times, waiting a little longer each time."""
    import re

    import requests

    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        raise RuntimeError("GEMINI_API_KEY is not set (get a free key at https://aistudio.google.com/apikey)")
    import time

    for attempt in range(attempts):
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        resp = requests.post(url, json=body, headers={"x-goog-api-key": key}, timeout=timeout)
        if resp.status_code == 200:
            return resp.json()
        if resp.status_code in (429, 500, 503) and attempt < attempts - 1:  # free-tier rate limit / transient
            wait = min(15 * (attempt + 1), 90)
            log.warning("Gemini %s for %s; retrying in %ss", resp.status_code, model, wait)
            time.sleep(wait)
            continue
        suggested = re.search(r"use (?:models/)?([\w.\-]+) for", resp.text) if resp.status_code == 404 else None
        if suggested and suggested.group(1) != model:
            log.warning("Gemini model %s retired; retrying with %s (update config.yaml)", model, suggested.group(1))
            model = suggested.group(1)
            continue
        break
    raise RuntimeError(f"Gemini error {resp.status_code} for {model}: {resp.text[:600]}")


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    path = Path(path) if path else ROOT / "config.yaml"
    with open(path, encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def episodes_root(config: dict[str, Any] | None = None, default: Path | None = None) -> Path:
    """Where a show keeps its daily folders. A second show sets `paths.episodes` in its config
    (relative to the repo root); without it this is the main show's episodes/ folder."""
    sub = ((config or {}).get("paths") or {}).get("episodes")
    return ROOT / sub if sub else (default or EPISODES_DIR)


def episode_dir(day: date, config: dict[str, Any] | None = None) -> Path:
    d = episodes_root(config) / day.isoformat()
    d.mkdir(parents=True, exist_ok=True)
    return d


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


@dataclass
class Item:
    """One candidate story: a blog post, newsletter issue or Hacker News link."""

    source: str                 # e.g. "Simon Willison" or "Hacker News"
    title: str
    url: str
    published: str              # ISO-8601 UTC
    author: str = ""
    handle: str = ""            # X handle of the person behind the source, if any
    text: str = ""              # cleaned article text (trimmed)
    points: int = 0             # Hacker News points, 0 for RSS
    comments_url: str = ""
    tags: list[str] = field(default_factory=list)
    kind: str = ""              # blog | newsletter | news | paper | hn
    boost: int = 0              # ranking weight from config (see fetch.select)
    upvotes: int = 0            # Hugging Face Daily Papers upvotes (papers only)
    who: str = ""               # who the person/source is, so the hosts can say why it's worth hearing
    coverage: list[str] = field(default_factory=list)       # outlets that reported the same story
    related: list[dict[str, str]] = field(default_factory=list)  # their articles: source, title, url
    score: float = 0.0          # ranking score (Breaking Tech show)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Item":
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})
