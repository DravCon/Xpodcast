"""Publishing days, covers and pronunciations. Offline."""

from __future__ import annotations

import subprocess
from datetime import date

import yaml

from reviewer.checks import publishes_on, week_table
from xpodcast import common, publish, synth
from xpodcast.common import load_config

MAIN, BREAKING = common.ROOT / "config.yaml", common.ROOT / "breaking" / "config.yaml"


def _gate(tmp_path, day: str, event: str = "schedule", if_missing: str = "", exists: bool = False) -> bool:
    """Run the workflow's own gate script, pretending today is `day` (e.g. 'Wed')."""
    wf = yaml.safe_load((common.ROOT / ".github/workflows/daily.yml").read_text())
    script = next(s for s in wf["jobs"]["gate"]["steps"] if s.get("id") == "check")["run"]
    script = script.replace("${{ github.event_name }}", event).replace("${{ inputs.if_missing }}", if_missing)
    (tmp_path / "config.yaml").write_text(MAIN.read_text(encoding="utf-8"), encoding="utf-8")
    ep = tmp_path / "episodes/2026-12-30/episode.json"
    ep.unlink(missing_ok=True)
    if exists:
        ep.parent.mkdir(parents=True, exist_ok=True)
        ep.write_text("{}")
    out = tmp_path / "out"
    out.write_text("")
    fake = f'date() {{ case "$*" in *%a*) echo {day};; *) echo 2026-12-30;; esac; }}\n'
    subprocess.run(["bash", "-eo", "pipefail", "-c", fake + script], cwd=tmp_path, check=True, env={"GITHUB_OUTPUT": str(out), "PATH": "/usr/bin:/bin"})
    return "run=true" in out.read_text()


def test_main_show_runs_by_itself_only_on_its_days(tmp_path):
    assert [d for d in "Mon Tue Wed Thu Fri Sat Sun".split() if _gate(tmp_path, d)] == ["Wed", "Sat"]
    assert not _gate(tmp_path, "Mon", "workflow_dispatch", "true")   # the morning task on an off day
    assert _gate(tmp_path, "Wed", "workflow_dispatch", "true")
    assert not _gate(tmp_path, "Wed", exists=True)                    # already made
    assert _gate(tmp_path, "Mon", "workflow_dispatch", "false")      # by hand: any day


def test_off_days_are_not_missing_episodes(tmp_path):
    cfg = load_config(MAIN)
    assert [publishes_on(cfg, date(2026, 12, d)) for d in (28, 30, 31)] == [False, True, False]
    assert publishes_on(load_config(BREAKING), date(2026, 12, 28))
    cfg["paths"] = {"episodes": str(tmp_path)}
    table = week_table(cfg, date(2027, 1, 10))
    assert table.count("missing") == 2 and "2027-01-06" in table and "2027-01-07" not in table


def test_covers_are_valid_different_and_get_a_new_name(tmp_path):
    from PIL import Image
    names = []
    for path in (MAIN, BREAKING):
        cfg = load_config(path)
        img = Image.open(common.ROOT / cfg["show"]["cover_image"])
        assert img.size == (3000, 3000)
        name = publish.cover_name(cfg)
        assert name != "cover.png" and f"/{name}" in publish.render_feed(cfg, [])
        names.append(name)
    assert names[0] != names[1]


def test_name_is_respelled_only_for_the_voices():
    for path in (MAIN, BREAKING):
        for engine in ("gemini", "kokoro"):
            synth.set_pronunciations(load_config(path), engine)
            assert synth.speakable("Welcome to Kotwal's Tech Podcast.") == "Welcome to Kote-vaal's Tech Podcast."
    both = {"pronunciations": {"Kotwal": {"gemini": "कोतवाल", "kokoro": "Kohtwaal"}}}  # a spelling per engine also works
    synth.set_pronunciations(both, "gemini")
    assert synth.speakable("Kotwal") == "कोतवाल"
    synth.set_pronunciations(both, "kokoro")
    try:
        assert synth.speakable("Welcome to Kotwal's Tech Podcast.") == "Welcome to Kohtwaal's Tech Podcast."
        assert synth.speakable("Kotwal’s show, Kotwalia") == "Kohtwaal’s show, Kotwalia"
    finally:
        synth.set_pronunciations({})
