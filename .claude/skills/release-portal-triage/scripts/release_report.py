#!/usr/bin/env python3
"""Summarize PyTorch releases from the Release Portal API: what needs attention.

For each release (the active ones when none is given) it prints the board's
header, then the steps that are not done, grouped by why they need attention:
blocking, overdue, due soon, ready to start (every dependency done), waiting on
a person (`manual`), stale (the collector has not seen them recently) and never
collected. Informational steps are left out, as the board leaves them out of
its counts.

The same board always gives the same report, so a person, an agent or a
scheduled job reads the same thing.

Usage:
  release_report.py                     # every active release
  release_report.py 2.17.0 2.16.1       # these releases
  release_report.py 2.17.0 --json       # the grouped steps as JSON
  release_report.py 2.17.0 --due-days 14 --stale-hours 48

Authentication: with a GitHub token in GITHUB_TOKEN or GH_TOKEN, or from
`gh auth token`, it calls /api/authed/releases, which programs can use. Without
one it calls the public /api/releases, which may answer a program with a bot
challenge (HTTP 429); then set a token. HTTPS_PROXY is honoured.

Standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional


HUD = "https://hud.pytorch.org"
# Board phases of a release that is over (board.ts); nothing is collected for it.
FINISHED = ("Released", "Cancelled")
GROUPS = [
    ("blocking", "Blocking"),
    ("overdue", "Overdue"),
    ("due_soon", "Due soon"),
    ("ready", "Ready (every dependency done)"),
    ("manual", "Needs a person to check"),
    ("stale", "Stale (not checked recently)"),
    ("not_collected", "Not collected yet"),
]


def github_token() -> Optional[str]:
    for name in ("GITHUB_TOKEN", "GH_TOKEN"):
        if os.environ.get(name):
            return os.environ[name]
    try:
        out = subprocess.run(
            ["gh", "auth", "token"], capture_output=True, text=True, timeout=10
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    return out.stdout.strip() or None


class Api:
    def __init__(self, token: Optional[str]) -> None:
        self.token = token

    def get(self, path: str) -> Any:
        """GET /api/[authed/]releases{path}; falls back to the public path on 401/403."""
        if self.token:
            try:
                return self._get(f"{HUD}/api/authed/releases{path}", self.token)
            except urllib.error.HTTPError as error:
                if error.code not in (401, 403):
                    raise
                print(
                    f"note: /api/authed answered {error.code} for this token "
                    "(it needs write access to pytorch/pytorch); using the public API",
                    file=sys.stderr,
                )
                self.token = None
        return self._get(f"{HUD}/api/releases{path}", None)

    @staticmethod
    def _get(url: str, token: Optional[str]) -> Any:
        headers = {"Accept": "application/json", "User-Agent": "release-report"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        request = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.load(response)


def parse_time(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def classify(
    board: Dict[str, Any], today: date, now: datetime, due_days: int, stale_hours: int
) -> Dict[str, List[Dict[str, Any]]]:
    """The open steps of a board, in the groups of GROUPS. A step can be in several."""
    steps = [step for phase in board["phases"] for step in phase["steps"]]
    status = {step["id"]: step["status"] for step in steps}
    # Collection only matters up to the current phase: steps of later phases are
    # normally not collected yet (no release branch, no RC, no tag).
    names = [phase["name"] for phase in board["phases"]]
    current = names.index(board["phase"]) if board["phase"] in names else len(names)
    later = {
        step["id"]
        for phase in board["phases"][current + 1 :]
        for step in phase["steps"]
    }
    groups: Dict[str, List[Dict[str, Any]]] = {key: [] for key, _ in GROUPS}
    groups["later_not_collected"] = []
    for step in steps:
        if step.get("informational") or step["status"] == "done":
            continue
        due = date.fromisoformat(step["due"]) if step.get("due") else None
        checked = parse_time(step.get("last_checked"))
        # A dependency the board does not show was removed from this release.
        deps_done = all(status.get(dep, "done") == "done" for dep in step["depends_on"])
        if step.get("blocking"):
            groups["blocking"].append(step)
        if due and due < today:
            groups["overdue"].append(step)
        elif due and due <= today + timedelta(days=due_days):
            groups["due_soon"].append(step)
        if deps_done and step["depends_on"]:
            groups["ready"].append(step)
        if step.get("manual"):
            groups["manual"].append(step)
        elif checked is None:
            later_phase = step["id"] in later
            groups["later_not_collected" if later_phase else "not_collected"].append(
                step
            )
        elif now - checked > timedelta(hours=stale_hours):
            groups["stale"].append(step)
    return groups


def runbook_text(runbook: Optional[Dict[str, str]]) -> Optional[str]:
    if not runbook:
        return None
    for kind in ("skill", "script", "url"):
        if runbook.get(kind):
            return f"{kind}: {runbook[kind]}"
    return None


def step_lines(step: Dict[str, Any], now: datetime) -> List[str]:
    rc = f" [{step['rc']}]" if step.get("rc") else ""
    due = f", due {step['due']}" if step.get("due") else ""
    lines = [
        f"- {step['id']}{rc} {step['name']} ({step['status']}, {step['owner']}{due})"
    ]
    evidence = step.get("evidence") or {}
    if evidence.get("text") or evidence.get("url"):
        lines.append(
            "    evidence: "
            + " ".join(filter(None, [evidence.get("text"), evidence.get("url")]))
        )
    checked = parse_time(step.get("last_checked"))
    if checked:
        hours = int((now - checked).total_seconds() // 3600)
        lines.append(f"    last checked: {step['last_checked']} ({hours}h ago)")
    if step.get("manual"):
        manual = step["manual"]
        lines.append(
            f"    check by hand: {manual.get('what_to_check')} {manual.get('link') or ''}".rstrip()
        )
    open_deps = step.get("_open_deps")
    if open_deps:
        lines.append(f"    waiting on: {', '.join(open_deps)}")
    if runbook_text(step.get("runbook")):
        lines.append(f"    runbook: {runbook_text(step.get('runbook'))}")
    return lines


def report(
    show_finished: bool,
    board: Dict[str, Any],
    groups: Dict[str, List[Dict[str, Any]]],
    now: datetime,
) -> str:
    stats = board["stats"]
    milestone = stats.get("next_milestone") or {}
    head = (
        f"## {board['version']}: {board['phase']}, {stats['done']}/{stats['total']} done, "
        f"{stats['blocking']} blocking"
    )
    if board.get("current_rc"):
        head += f", current RC {board['current_rc']}"
    if milestone:
        head += f", next: {milestone['name']} {milestone['date']}"
    out = [head, f"{HUD}/release/{board['version']}"]
    if stats.get("last_checked"):
        out.append(f"collectors last wrote: {stats['last_checked']}")
    if board["phase"] in FINISHED and not show_finished:
        left = sum(len(groups[key]) for key in ("not_collected", "stale", "manual"))
        out.append(
            f"\n{board['phase']}: the collectors no longer scan it"
            + (f"; {left} steps left open from earlier phases" if left else "")
            + " (--show-finished lists them)."
        )
        return "\n".join(out)
    steps = {s["id"]: s for p in board["phases"] for s in p["steps"]}
    for key, title in GROUPS:
        if not groups[key]:
            continue
        out.append(f"\n{title}:")
        for step in groups[key]:
            if key in ("blocking", "overdue", "due_soon"):
                step = dict(step)
                step["_open_deps"] = [
                    dep
                    for dep in step["depends_on"]
                    if steps.get(dep, {}).get("status", "done") != "done"
                ]
            out.extend(step_lines(step, now))
    if groups["later_not_collected"]:
        ids = ", ".join(step["id"] for step in groups["later_not_collected"])
        out.append(f"\nLater phases, not collected yet (normal): {ids}")
    if not any(groups.values()):
        out.append("\nNothing open.")
    return "\n".join(out)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "versions", nargs="*", help="X.Y.Z (default: the active releases)"
    )
    parser.add_argument(
        "--due-days", type=int, default=7, help="'due soon' window (default 7)"
    )
    parser.add_argument(
        "--stale-hours",
        type=int,
        default=36,
        help="an open step not checked for this long is stale (default 36; the collectors run daily)",
    )
    parser.add_argument(
        "--show-finished",
        action="store_true",
        help="list the open steps of a release that is Released or Cancelled",
    )
    parser.add_argument("--json", action="store_true", help="print the groups as JSON")
    args = parser.parse_args(argv)

    api = Api(github_token())
    now = datetime.now(timezone.utc)
    try:
        versions = args.versions
        if not versions:
            index = api.get("")
            versions = [release["version"] for release in index.get("active", [])]
            if not versions:
                print("No active releases.")
                return 0
        results = []
        for version in versions:
            board = api.get(f"/{version}")
            groups = classify(board, now.date(), now, args.due_days, args.stale_hours)
            results.append((board, groups))
    except urllib.error.HTTPError as error:
        print(f"error: {error.url} answered HTTP {error.code}", file=sys.stderr)
        if error.code == 429:
            print(
                "the public API refused a program; set GITHUB_TOKEN or log in with gh",
                file=sys.stderr,
            )
        return 1
    except (urllib.error.URLError, OSError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1

    if args.json:
        print(
            json.dumps(
                {
                    board["version"]: {
                        "phase": board["phase"],
                        "stats": board["stats"],
                        "current_rc": board.get("current_rc"),
                        **{
                            key: [step["id"] for step in steps]
                            for key, steps in groups.items()
                        },
                    }
                    for board, groups in results
                },
                indent=2,
            )
        )
    else:
        print(
            "\n\n".join(
                report(args.show_finished, board, groups, now)
                for board, groups in results
            )
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
