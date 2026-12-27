"""Command line for the reviewer:  python -m reviewer <command>

  daily --show main|breaking [--date D] [--issue]   review one episode; saves review.json next to it.
                                                    --issue opens a GitHub issue if something serious went wrong
  week [--date D]                                   score table for both shows, 7 days ending on D
  guard --base <git ref>                            check that a weekly tweak stays within its limits
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import date

from xpodcast.common import ROOT, episodes_root, load_config, write_json

SHOWS = {"main": ROOT / "config.yaml", "breaking": ROOT / "breaking" / "config.yaml"}


def open_issue(title: str, body: str) -> str:
    """One issue per show and day (GitHub notifies the repo's owner). A re-run doesn't open a second one."""
    import requests

    api = f"https://api.github.com/repos/{os.environ['GITHUB_REPOSITORY']}/issues"
    headers = {"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}", "Accept": "application/vnd.github+json"}
    r = requests.get(api, params={"state": "all", "per_page": 50}, headers=headers, timeout=30)
    r.raise_for_status()
    for i in r.json():
        if i["title"] == title:
            return i["html_url"]
    r = requests.post(api, json={"title": title, "body": body}, headers=headers, timeout=30)
    r.raise_for_status()
    return r.json()["html_url"]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="reviewer", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", choices=["daily", "week", "guard"])
    p.add_argument("--show", choices=list(SHOWS), default="main")
    p.add_argument("--date", type=date.fromisoformat, default=date.today())
    p.add_argument("--issue", action="store_true")
    p.add_argument("--base")
    a = p.parse_args(argv)

    if a.command == "guard":
        from .guard import check

        if not a.base:
            p.error("guard needs --base")
        problems = check(a.base)
        print("\n".join(f"NOT ALLOWED: {x}" for x in problems) or "OK: within the reviewer's limits")
        return 1 if problems else 0

    from .checks import check_episode, to_markdown, week_table

    if a.command == "week":
        for path in SHOWS.values():
            print(week_table(load_config(path), a.date))
        return 0

    cfg = load_config(SHOWS[a.show])
    review = check_episode(cfg, a.date)
    folder = episodes_root(cfg) / a.date.isoformat()
    if folder.exists():
        write_json(folder / "review.json", review)
    text = to_markdown(review)
    print(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
            fh.write(text + "\n")
    if a.issue and review["serious"]:
        print("Issue:", open_issue(f"{review['show']} {review['date']}: needs attention", text))
    return 0


if __name__ == "__main__":
    sys.exit(main())
