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


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    path = Path(path) if path else ROOT / "config.yaml"
    with open(path, encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def episode_dir(day: date) -> Path:
    d = EPISODES_DIR / day.isoformat()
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

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Item":
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})
