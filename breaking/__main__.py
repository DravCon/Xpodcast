"""Breaking Tech: a daily podcast of the tech and AI news that broke in the last 24 hours.

  python -m breaking run --publish github   fetch -> write -> voice -> publish (what the daily Action runs)
  python -m breaking fetch                  only pick today's stories into breaking/episodes/<date>/digest.json
  python -m breaking write                  only write the script from that digest
  python -m breaking synth                  only voice the script into an MP3
  python -m breaking site                   rebuild site/breaking/ (feed.xml, index.html, cover)
  python -m breaking check-sources          test every source

It shares the writer, voices and publishing code with the main show (the xpodcast package);
everything specific to this show is in this folder.
"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import date
from pathlib import Path

from xpodcast.common import CACHE_DIR, ROOT, episode_dir, load_config, log, read_json, write_json

CONFIG = ROOT / "breaking" / "config.yaml"


def cmd_fetch(cfg, day):
    from .fetch import run_fetch

    return run_fetch(cfg, day, episode_dir(day, cfg) / "digest.json")


def cmd_write(cfg, day):
    from reviewer.editor import fact_check
    from xpodcast.note import add_note
    from xpodcast.write import run_write

    d = episode_dir(day, cfg)
    digest = read_json(d / "digest.json")
    script = add_note(cfg, fact_check(cfg, digest, run_write(cfg, digest, day)))
    write_json(d / "script.json", script)
    return script


def cmd_synth(cfg, day, out_dir: Path):
    from xpodcast.synth import run_synth

    script_path = episode_dir(day, cfg) / "script.json"
    script = read_json(script_path)
    out_dir.mkdir(parents=True, exist_ok=True)
    mp3 = out_dir / f"{cfg['show'].get('id', 'breaking')}-{day.isoformat()}.mp3"
    info = run_synth(cfg, script, mp3)
    write_json(script_path, script)  # the spoken note changes if the backup voices stepped in
    write_json(out_dir / f"{cfg['show'].get('id', 'breaking')}-{day.isoformat()}.audio.json", info)
    return mp3, info


def cmd_run(cfg, day, publish: str, out_dir: Path) -> int:
    from xpodcast.publish import build_site, publish_episode

    digest = cmd_fetch(cfg, day)
    if not digest["items"]:
        log.warning("No news in the last 24 hours: skipping today's episode.")
        build_site(cfg)
        return 0
    script = cmd_write(cfg, day)
    mp3, info = cmd_synth(cfg, day, out_dir)
    if publish != "none":
        publish_episode(cfg, day, script, mp3, info, publish)
        build_site(cfg)
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="breaking", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", choices=["run", "fetch", "write", "synth", "site", "check-sources"])
    p.add_argument("--date", help="episode date YYYY-MM-DD (default: today)")
    p.add_argument("--config", default=str(CONFIG), help="path to this show's config.yaml")
    p.add_argument("--publish", choices=["github", "local", "none"], default="local", help="where to host the MP3 (run only)")
    p.add_argument("--out", default=str(CACHE_DIR / "audio"), help="directory for generated MP3s")
    p.add_argument("-v", "--verbose", action="store_true")
    a = p.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(message)s", datefmt="%H:%M:%S")
    cfg = load_config(a.config)
    day = date.fromisoformat(a.date) if a.date else date.today()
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
        from xpodcast.publish import build_site

        build_site(cfg)
    elif a.command == "check-sources":
        from .fetch import check_sources

        bad = 0
        for name, url, status in check_sources(cfg):
            ok = status.startswith("OK")
            bad += not ok
            print(f"{'✓' if ok else '✗'} {name:42s} {status}\n    {url}")
        return 1 if bad else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
