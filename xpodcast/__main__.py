"""Command line entry point:  python -m xpodcast <command>

  run          fetch -> write -> voice -> publish (what the daily GitHub Action calls)
  fetch        only collect today's stories into episodes/<date>/digest.json
  write        only write the script from an existing digest
  synth        only voice an existing script into an MP3
  site         rebuild site/feed.xml + index.html from episodes/*/episode.json
  check-feeds  test every RSS feed in config.yaml
  following    turn your X archive / copied following page into a CSV
  openrouter-models  list OpenRouter models with price per episode (--free for free ones)
  bakeoff      write today's script with several models and compare (--models a,b,c)
  voice-samples  voice the latest episode's opening with Gemini TTS models (--models a,b; --publish github)
"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import date
from pathlib import Path

from .common import CACHE_DIR, ROOT, episode_dir, load_config, log, read_json, write_json


def _day(s: str | None) -> date:
    return date.fromisoformat(s) if s else date.today()


def cmd_fetch(cfg, day):
    from .fetch import run_fetch

    return run_fetch(cfg, day, episode_dir(day, cfg) / "digest.json")


def cmd_write(cfg, day):
    from reviewer.editor import fact_check

    from .note import add_note
    from .write import run_write

    d = episode_dir(day, cfg)
    digest = read_json(d / "digest.json")
    script = add_note(cfg, fact_check(cfg, digest, run_write(cfg, digest, day)))
    write_json(d / "script.json", script)
    return script


def cmd_synth(cfg, day, out_dir: Path):
    from .synth import run_synth

    script_path = episode_dir(day, cfg) / "script.json"
    script = read_json(script_path)
    out_dir.mkdir(parents=True, exist_ok=True)
    mp3 = out_dir / f"daily-brief-{day.isoformat()}.mp3"
    info = run_synth(cfg, script, mp3)
    write_json(script_path, script)  # the spoken note changes if the backup voices stepped in
    write_json(out_dir / f"{day.isoformat()}.audio.json", info)
    return mp3, info


def cmd_run(cfg, day, publish: str, out_dir: Path):
    from .publish import build_site, publish_episode

    digest = cmd_fetch(cfg, day)
    if not digest["items"]:
        log.warning("No new stories in the window: skipping today's episode.")
        build_site(cfg)
        return 0
    script = cmd_write(cfg, day)
    mp3, info = cmd_synth(cfg, day, out_dir)
    if publish != "none":
        publish_episode(cfg, day, script, mp3, info, publish)
        build_site(cfg)
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="xpodcast", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", choices=["run", "fetch", "write", "synth", "site", "check-feeds", "following",
                                       "openrouter-models", "bakeoff", "voice-samples"])
    p.add_argument("--date", help="episode date YYYY-MM-DD (default: today)")
    p.add_argument("--config", help="path to config.yaml")
    p.add_argument("--publish", choices=["github", "local", "none"], default="local",
                   help="where to host the MP3 (run only)")
    p.add_argument("--out", default=str(CACHE_DIR / "audio"), help="directory for generated MP3s")
    p.add_argument("--archive", help="following: path to following.js from your X archive")
    p.add_argument("--paste", help="following: text file copied from x.com/<you>/following")
    p.add_argument("--csv", default=str(ROOT / "data" / "following.csv"), help="following: output CSV")
    p.add_argument("--models", help="bakeoff: comma-separated writers, e.g. gemini,openai/gpt-6.2-sol")
    p.add_argument("--word", help="voice-samples: a name to try with --spellings instead of comparing models")
    p.add_argument("--spellings", help="voice-samples: comma-separated spellings of --word")
    p.add_argument("--free", action="store_true", help="openrouter-models: only free models")
    p.add_argument("--match", help="openrouter-models: only ids containing this text (comma-separated)")
    p.add_argument("-v", "--verbose", action="store_true")
    a = p.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(message)s", datefmt="%H:%M:%S")
    cfg = load_config(a.config)
    day = _day(a.date)
    out_dir = Path(a.out)

    if a.command == "run":
        return cmd_run(cfg, day, a.publish, out_dir)
    if a.command == "fetch":
        cmd_fetch(cfg, day)
    elif a.command == "write":
        cmd_write(cfg, day)
    elif a.command == "synth":
        cmd_synth(cfg, day, out_dir)
    elif a.command == "site":
        from .publish import build_site

        build_site(cfg)
    elif a.command == "voice-samples":
        from .voice_sample import pronunciation_sample, run_samples, tts_models

        if a.word and a.spellings:
            path = pronunciation_sample(cfg, a.word, [x.strip() for x in a.spellings.split(",") if x.strip()], Path(a.out))
            if a.publish == "github":
                from .publish import upload_to_github_release
                print(upload_to_github_release(day, path, "Voice samples", cfg["show"]["title"], tag_prefix="voice-samples"))
            return 0
        try:
            print("Gemini TTS models this key can use:", ", ".join(tts_models()))
        except Exception as exc:
            print(f"Could not list models: {exc}")
        models = [x.strip() for x in (a.models or cfg["tts"].get("gemini_model", "")).split(",") if x.strip()]
        results = run_samples(cfg, models, Path(a.out))
        for r in results:
            if r["ok"] and a.publish == "github":
                from .publish import upload_to_github_release
                r["url"] = upload_to_github_release(day, r["path"], "Voice samples", cfg["show"]["title"],
                                                    tag_prefix="voice-samples")
            print(f"- {r['model']}: " + (f"OK, {r['seconds']} s  {r.get('url', r['path'])}" if r["ok"]
                                          else f"FAILED: {r['error']}"))
        return 0 if all(r["ok"] for r in results) else 1
    elif a.command == "check-feeds":
        from .fetch import check_feeds

        bad = 0
        for name, url, status in check_feeds(cfg):
            ok = status.startswith("OK")
            bad += not ok
            print(f"{'✓' if ok else '✗'} {name:42s} {status}\n    {url}")
        return 1 if bad else 0
    elif a.command == "bakeoff":
        from .bakeoff import run_bakeoff

        if not a.models:
            p.error("bakeoff needs --models")
        d = episode_dir(day, cfg)
        digest = read_json(d / "digest.json") if (d / "digest.json").exists() else cmd_fetch(cfg, day)
        print(run_bakeoff(cfg, digest, day, [m.strip() for m in a.models.split(",") if m.strip()],
                          Path(a.out) / "bakeoff"))
    elif a.command == "openrouter-models":
        from .write import episode_cost, list_openrouter_models

        rows = list_openrouter_models(free_only=a.free)
        if a.match:
            keys = [k.strip().lower() for k in a.match.split(",") if k.strip()]
            rows = [r for r in rows if any(k in r["id"].lower() for k in keys)]
        rows.sort(key=lambda r: -r["created"])
        print("| model id | $/episode | in $/M | out $/M | context | JSON mode |\n|---|---|---|---|---|---|")
        for r in rows:
            print(f"| `{r['id']}` | {episode_cost(r):.3f} | {r['in_per_m']} | {r['out_per_m']} | "
                  f"{r['context']:,} | {'yes' if r['structured'] else ''} |")
    elif a.command == "following":
        from .following import build_csv

        if not (a.archive or a.paste):
            p.error("following needs --archive and/or --paste")
        stats = build_csv(Path(a.csv), Path(a.archive) if a.archive else None, Path(a.paste) if a.paste else None)
        for k, v in stats.items():
            print(f"{k}: {v}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
