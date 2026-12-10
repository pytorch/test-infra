#!/usr/bin/env python3
"""Append a release workflow's own outcomes to misc.release_event.

A step whose check is `release_pipeline` is not observed by a collector: the workflow
named in the check reports it, with source 'release_pipeline'. Each --outcome NAME=RESULT
sets the steps whose check has that `outcome` to done (RESULT is success) or blocked
(anything else, e.g. failure or skipped). A step scoped to the RC (`rc_scoped`) is
reported for the newest v{release}-rcN tag of pytorch/pytorch, the RC whose binaries are in
the test channel, or for --rc. Run without --write-to-clickhouse to print the rows.

$ python3 release_pipeline_report.py --release 2.16.0 --workflow release-stage-pypi.yml \\
    --outcome staged=success --outcome validated=failure \\
    --evidence "validated=48 wheels, metadata consistent, largest 912.3 MB (limit 850 MB)"
"""

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional


sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from github_analyze import (  # noqa: E402
    gh_release_candidates,
    insert_clickhouse_rows,
    workflow_run_info,
)
from torchci.release_portal_config import load_resolved, RELEASES_DIR  # noqa: E402


CHECK_TYPE = "release_pipeline"


def _pairs(values: List[str], flag: str) -> Dict[str, str]:
    pairs = {}
    for value in values:
        name, sep, rest = value.partition("=")
        if not sep or not name:
            raise SystemExit(f"{flag} must be NAME=VALUE, got {value!r}")
        pairs[name] = rest
    return pairs


def _scoped(config: Dict[str, Any], step_id: str) -> bool:
    return any(s["id"] == step_id and s.get("rc_scoped") for s in config["steps"])


def report_rows(
    config: Dict[str, Any],
    workflow: str,
    outcomes: Dict[str, str],
    evidence: Dict[str, str],
    run_id: str,
    run_url: str,
    observed_at: datetime,
    rc: str = "",
) -> List[Dict[str, Any]]:
    """One row per step of the release whose release_pipeline check names workflow and
    one of outcomes, for rc if the step is rc_scoped. Unknown outcomes are an error, so
    a renamed outcome cannot leave a step silently unreported."""
    steps = [
        s
        for s in config["steps"]
        if s["check"]["type"] == CHECK_TYPE and s["check"]["workflow"] == workflow
    ]
    unknown = set(outcomes) - {s["check"]["outcome"] for s in steps}
    if unknown:
        raise SystemExit(
            f"no {CHECK_TYPE} step of {config['release']} for {workflow} has outcome "
            f"{sorted(unknown)}"
        )
    rows = []
    for step in steps:
        outcome = step["check"]["outcome"]
        if outcome not in outcomes:
            continue
        result = outcomes[outcome]
        done = result == "success"
        text = evidence.get(outcome) or f"{workflow} {outcome}: {result}"
        rows.append(
            {
                "release": config["release"],
                "step_id": step["id"],
                "rc": rc if step.get("rc_scoped") else "",
                "status": "done" if done else "blocked",
                "blocking": 0 if done else 1,
                "evidence_text": text,
                "evidence_url": run_url,
                "check_type": CHECK_TYPE,
                "source": "release_pipeline",
                "run_id": run_id,
                "run_url": run_url,
                "config_sha": os.environ.get("GITHUB_SHA", "0" * 40),
                "details": json.dumps(
                    {"workflow": workflow, "outcome": outcome, "result": result}
                ),
                "observed_at": observed_at.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
            }
        )
    return rows


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--release", required=True, help="release X.Y.Z")
    parser.add_argument(
        "--workflow", required=True, help="workflow file, e.g. release-stage-pypi.yml"
    )
    parser.add_argument(
        "--outcome",
        action="append",
        default=[],
        metavar="NAME=RESULT",
        help="outcome of the check and the result of the step that produced it "
        "(steps.<id>.outcome); repeatable",
    )
    parser.add_argument(
        "--evidence",
        action="append",
        default=[],
        metavar="NAME=TEXT",
        help="evidence line shown on the board for an outcome; repeatable",
    )
    parser.add_argument(
        "--rc",
        help="RC the run was for, e.g. rc4 (default: the newest v{release}-rcN tag)",
    )
    parser.add_argument(
        "--write-to-clickhouse",
        action="store_true",
        help="append the rows to misc.release_event",
    )
    args = parser.parse_args(argv)
    if not (RELEASES_DIR / f"{args.release}.yml").exists():
        print(f"::warning::{args.release} is not a configured release; not reported")
        return 0
    config = load_resolved(args.release)
    rc = args.rc
    if rc is None and any(
        s.get("rc_scoped")
        for s in config["steps"]
        if s["check"]["type"] == CHECK_TYPE and s["check"]["workflow"] == args.workflow
    ):
        rcs = gh_release_candidates("pytorch/pytorch", args.release)
        if not rcs:
            print(
                f"::warning::no v{args.release}-rcN tag; RC-scoped steps not reported"
            )
        rc = rcs[-1] if rcs else None
    run_id, run_url = workflow_run_info()
    rows = report_rows(
        config,
        args.workflow,
        _pairs(args.outcome, "--outcome"),
        _pairs(args.evidence, "--evidence"),
        run_id,
        run_url,
        datetime.now(timezone.utc),
        rc or "",
    )
    # an RC-scoped step whose RC is unknown would be recorded for no RC: leave it out
    rows = [r for r in rows if r["rc"] or not _scoped(config, r["step_id"])]
    for row in rows:
        rc_text = f" ({row['rc']})" if row["rc"] else ""
        print(f"{row['step_id']}{rc_text}: {row['status']} - {row['evidence_text']}")
    if args.write_to_clickhouse and rows:
        insert_clickhouse_rows("misc.release_event", rows)
        print(f"Inserted {len(rows)} rows into misc.release_event")
    return 0


if __name__ == "__main__":
    sys.exit(main())
