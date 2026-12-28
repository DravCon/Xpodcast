"""What the weekly reviewer may change by itself. Checked by code, not left to its judgement.

Allowed: the two prompts, the two config files within limits, and its own notes in reviews/. Anything that could cost
more money, change who hosts or where the show is published, or touch code needs Avinash's approval."""

from __future__ import annotations

import string
import subprocess
from typing import Any

import yaml

from xpodcast.common import ROOT

PROMPTS = {"prompts/script_writer.md", "breaking/prompt.md"}
CONFIGS = {"config.yaml", "breaking/config.yaml"}
LOCKED = ("show", "paths", "hosts", "writer", "tts", "editor", "pronunciations")            # voices, models, spending, publishing
CEILINGS = {"max_minutes": None, "max_items": None, "max_chars_per_item": None, "max_segments": None}  # never above today's


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True, text=True).stdout


def config_problems(name: str, old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    out = [f"{name}: '{k}' can't be changed by the reviewer" for k in LOCKED if old.get(k) != new.get(k)]
    for k in CEILINGS:
        a, b = old["episode"].get(k), new["episode"].get(k)
        if a is not None and (not isinstance(b, (int, float)) or b > a):
            out.append(f"{name}: episode.{k} can't go above {a} (longer or costlier episodes)")
    return out


def prompt_problems(name: str, old: str, new: str) -> list[str]:
    def fields(t: str) -> set[str]:
        return {f for _, f, _, _ in string.Formatter().parse(t) if f}
    try:
        missing, extra = fields(old) - fields(new), fields(new) - fields(old)
    except ValueError as exc:
        return [f"{name}: broken placeholder ({exc})"]
    out = [f"{name}: placeholders changed ({', '.join(sorted(missing | extra))})"] if missing or extra else []
    if len(new) > 1.25 * len(old):
        out.append(f"{name}: grew by more than a quarter; replace rules instead of piling them up")
    return out


def check(base: str) -> list[str]:
    """Problems with everything changed since `base` (committed or not). Empty means it may be published."""
    changed = set(_git("diff", "--name-only", base).split("\n")) | set(
        _git("ls-files", "--others", "--exclude-standard").split("\n"))
    out = []
    for name in sorted(filter(None, changed)):
        if name.startswith("reviews/") and name.endswith(".md"):
            continue
        if name not in PROMPTS | CONFIGS:
            out.append(f"{name}: outside what the reviewer may change")
            continue
        path = ROOT / name
        if not path.exists():
            out.append(f"{name}: deleted")
            continue
        old, new = _git("show", f"{base}:{name}"), path.read_text(encoding="utf-8")
        out += (prompt_problems(name, old, new) if name in PROMPTS
                else config_problems(name, yaml.safe_load(old), yaml.safe_load(new)))
    return out
