#!/usr/bin/env python3
"""Print the release portal alarms that are new since the last run, as JSON.

Alarms are the blocking and overdue steps of the active releases. Nothing is printed when
there is nothing new. The alarms seen are kept in $RELWATCH_HOME/state.json, and an alarm
that clears is forgotten, so it alerts again if it comes back.
"""

import json
import os
import subprocess
import sys
from pathlib import Path


REPO = Path(__file__).resolve().parents[2]
REPORT = REPO / ".claude/skills/release-portal-triage/scripts/release_report.py"
HOME = Path(os.environ.get("RELWATCH_HOME", Path.home() / ".release-watcher"))
KINDS = ("blocking", "overdue")


def main() -> int:
    out = subprocess.run(
        [sys.executable, "-I", str(REPORT), "--json"],
        capture_output=True,
        text=True,
        timeout=300,
    )
    if out.returncode != 0:
        print(out.stderr.strip() or "release_report.py failed", file=sys.stderr)
        return 1
    try:
        report = json.loads(out.stdout)
    except ValueError:  # "No active releases." is plain text
        report = {}

    current = {
        f"{version}:{kind}:{step}": {"version": version, "kind": kind, "step": step}
        for version, groups in report.items()
        for kind in KINDS
        for step in groups.get(kind, [])
    }
    state = HOME / "state.json"
    try:
        seen = set(json.loads(state.read_text()))
    except (OSError, ValueError):
        seen = set()

    new = [alarm for key, alarm in sorted(current.items()) if key not in seen]
    tmp = state.with_suffix(".tmp")
    tmp.write_text(json.dumps(sorted(current)))
    tmp.replace(state)

    if new:
        print(json.dumps({"new": new, "report": report}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
