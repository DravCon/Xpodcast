"""Compare script writers: same stories, several models, one side-by-side report."""

from __future__ import annotations

import os
import re
import time
from datetime import date
from pathlib import Path
from typing import Any

from . import write
from .common import log, write_json


def _engine_and_model(spec: str) -> tuple[str, str | None]:
    """'gemini' | 'anthropic:claude-opus-5-5' | 'openrouter:vendor/model' | 'vendor/model' (OpenRouter)."""
    if spec in ("gemini", "anthropic"):
        return spec, None
    if spec.startswith(("gemini:", "anthropic:", "openrouter:")):
        engine, model = spec.split(":", 1)
        return engine, model
    return "openrouter", spec


def run_bakeoff(config: dict[str, Any], digest: dict[str, Any], day: date, specs: list[str],
                out_dir: Path) -> str:
    out_dir.mkdir(parents=True, exist_ok=True)
    rows, excerpts = [], []
    for spec in specs:
        engine, model = _engine_and_model(spec)
        os.environ["XPODCAST_WRITER"] = engine
        if model:
            os.environ["XPODCAST_WRITER_MODEL"] = model
        else:
            os.environ.pop("XPODCAST_WRITER_MODEL", None)
        before = dict(write.USAGE)
        t0 = time.time()
        try:
            script = write.run_write(config, digest, day, allow_fallback=False)
        except Exception as exc:
            log.warning("bake-off: %s failed: %s", spec, exc)
            rows.append(f"| `{spec}` | ✗ failed | | | | {str(exc)[:80]} |")
            continue
        secs = time.time() - t0
        cost = write.USAGE["cost"] - before["cost"]
        wpm = write.words_per_minute(config)
        write_json(out_dir / (re.sub(r"[^A-Za-z0-9_.-]+", "_", spec) + ".json"), script)
        reactions = sum(1 for ln in script["lines"] if len(ln["text"].split()) <= 5)
        rows.append(f"| `{spec}` | {script['word_count']:,} words | ~{script['word_count'] / wpm:.0f} min | "
                    f"{'$%.3f' % cost if cost else 'n/a'} | {secs:.0f}s | {len(script['chapters'])} chapters, "
                    f"{reactions} quick reactions |")
        lines = script["lines"][:10]
        excerpts.append(f"### `{spec}` — {script['title']}\n\n" +
                        "\n".join(f"> **{ln['speaker']}:** {ln['text']}  " for ln in lines))
    os.environ.pop("XPODCAST_WRITER", None)
    os.environ.pop("XPODCAST_WRITER_MODEL", None)
    report = ("## Script bake-off\n\n"
              f"{len(digest['items'])} stories from {day.isoformat()}. Same stories and instructions for every model.\n\n"
              "| writer | length | est. audio | cost | time | notes |\n|---|---|---|---|---|---|\n"
              + "\n".join(rows) + "\n\n" + "\n\n".join(excerpts) + "\n")
    (out_dir / "REPORT.md").write_text(report, encoding="utf-8")
    return report
