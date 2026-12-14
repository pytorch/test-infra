#!/usr/bin/env python3
"""Refresh the portal's promotion validation from durable GitHub run titles."""

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from github_analyze import (  # noqa: E402
    insert_clickhouse_rows,
    release_outcome,
    release_step_states,
    workflow_run_info,
    write_step_summary,
)
from nightly_scan import (  # noqa: E402
    resolved_workflow_check,
    step_row,
    workflow_run_result,
    workflow_runs,
)
from torchci.release_portal_config import load_resolved, RELEASES_DIR  # noqa: E402


def validation_result(
    check: Dict[str, Any], release: str, runs: List[Dict[str, Any]]
) -> Tuple[str, str, str, Dict[str, Any]]:
    targets = f"Validate promoted PyTorch {release} (channel=release, os=all, index=download.pytorch.org)"
    matching = [
        run
        for run in runs
        if run.get("event") == "workflow_dispatch"
        and run.get("display_title") == targets
    ]
    status, evidence, url, details = workflow_run_result(check, matching)
    details.update(
        version=release, channel="release", os="all", index="download.pytorch.org"
    )
    if status == "todo":
        evidence = (
            f"No verified promotion validation for PyTorch {release}. "
            f"Run Release Binaries Validations on {check['ref']} with version={release}."
        )
        url = (
            f"https://github.com/{check['repo']}/actions/workflows/{check['workflow']}"
        )
        details["validation_evidence"] = "unavailable"
    elif details["conclusion"] != "success":
        status = "blocked"
    return status, evidence, url, details


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--release", action="append", help="configured release X.Y.Z, repeatable"
    )
    parser.add_argument("--write-to-clickhouse", action="store_true")
    args = parser.parse_args(argv)
    releases = args.release or [
        path.stem for path in sorted(RELEASES_DIR.glob("*.yml"))
    ]
    cache: Dict[Tuple[str, str, str], List[Dict[str, Any]]] = {}
    events = []
    ok = True
    for release in dict.fromkeys(releases):
        try:
            config = load_resolved(release)
            if (
                args.write_to_clickhouse
                and release_outcome(config, release_step_states(release)) == "Cancelled"
            ):
                continue
            for step in config["steps"]:
                check = step["check"]
                if (
                    check["type"] != "index_listing"
                    or "validation" not in check
                    or step.get("informational")
                ):
                    continue
                validation = resolved_workflow_check(
                    check["validation"], config["branch"]
                )
                key = (validation["repo"], validation["workflow"], validation["ref"])
                if key not in cache:
                    cache[key] = workflow_runs(*key, event="workflow_dispatch")
                event = step_row(
                    release,
                    step["id"],
                    "github_workflow_run",
                    validation_result(validation, release, cache[key]),
                    os.environ.get("GITHUB_SHA", "0" * 40),
                    *workflow_run_info(),
                    datetime.now(timezone.utc),
                )
                print(json.dumps(event))
                if args.write_to_clickhouse:
                    insert_clickhouse_rows("misc.release_event", [event])
                events.append(event)
        except Exception as error:
            print(f"::error::{release}: {error}")
            ok = False
    write_step_summary("Release promotion validation", events, args.write_to_clickhouse)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
