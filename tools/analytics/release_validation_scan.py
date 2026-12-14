#!/usr/bin/env python3
"""Refresh the portal's promotion validation from durable GitHub run and job metadata."""

import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.error import URLError


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from analytics.promotion_validation_matrix import PLATFORMS  # noqa: E402
from github_analyze import (  # noqa: E402
    insert_clickhouse_rows,
    release_outcome,
    release_step_states,
    workflow_run_info,
    write_step_summary,
)
from nightly_scan import (  # noqa: E402
    release_target,
    resolved_workflow_check,
    run_jobs,
    run_started_at,
    step_row,
    workflow_run_result,
    workflow_runs,
)
from torchci.release_portal_config import load_resolved, RELEASES_DIR  # noqa: E402


MATRIX_JOB = re.compile(r"Promotion matrix ([\w-]+) at PyTorch ([a-f0-9]{40})")
SCOPE = f"Smoke tests cover {', '.join(PLATFORMS.values())}."


def promotion_jobs(repo: str, run: Dict[str, Any]) -> Dict[str, Tuple[str, str]]:
    """The latest matrix job per platform, including matrices reused on a retry."""
    jobs = run_jobs(repo, run, all_attempts=run.get("run_attempt", 1) > 1)
    matrices = {}
    for job in sorted(jobs, key=lambda item: (item.get("run_attempt", 1), item["id"])):
        match = MATRIX_JOB.fullmatch(job["name"].rsplit(" / ", 1)[-1])
        if match and match[1] in PLATFORMS:
            matrices[match[1]] = (match[2], job.get("conclusion") or "unknown")
    return matrices


def validation_result(
    check: Dict[str, Any],
    release: str,
    target: Optional[Dict[str, str]],
    runs: List[Dict[str, Any]],
) -> Tuple[str, str, str, Dict[str, Any]]:
    title = f"Validate promoted PyTorch {release} (channel=release, os=all, index=download.pytorch.org)"
    current_sha = target["sha"] if target else None
    matching = [
        run
        for run in runs
        if run.get("event") == "workflow_dispatch"
        and run.get("display_title") == title
        and run.get("status") == "completed"
    ]
    details: Dict[str, Any] = {
        **{key: check[key] for key in ("repo", "workflow", "ref")},
        "version": release,
        "channel": "release",
        "index": "download.pytorch.org",
        "smoke_test_platforms": list(PLATFORMS.values()),
        "target_ref": target["ref"] if target else None,
        "target_sha": current_sha,
    }
    reason = ""
    diagnostic = None
    for run in sorted(matching, key=run_started_at, reverse=True):
        status, evidence, url, result = workflow_run_result(check, [run])
        if status == "todo":  # Cancelled and skipped runs do not replace a result.
            continue
        try:
            matrices = promotion_jobs(check["repo"], run)
        except (URLError, TimeoutError) as error:
            print(
                f"::warning::{release}: cannot read validation jobs for run {run['id']}: {error}"
            )
            reason = "GitHub job metadata is unavailable. "
            break
        shas = {sha for sha, _ in matrices.values()}
        success = result["conclusion"] == "success"
        if not target or shas != {target["sha"]}:
            if not shas and not success and diagnostic is None:
                diagnostic = (url, result)
            continue
        if success and (
            matrices.keys() != PLATFORMS.keys()
            or any(conclusion != "success" for _, conclusion in matrices.values())
        ):
            continue
        tested_sha = target["sha"]
        source = f"PyTorch {target['ref']} ({tested_sha[:12]})"
        return (
            "done" if success else "blocked",
            f"{evidence} ({source}). {SCOPE}",
            url,
            {**details, **result, "tested_pytorch_sha": tested_sha},
        )

    target_label = f" at {target['ref']} ({target['sha'][:12]})" if target else ""
    next_step = (
        f"Run Release Binaries Validations on {check['ref']} with version={release}."
    )
    if target is None:
        next_step = f"Wait for a PyTorch RC or GA tag, then run Release Binaries Validations on {check['ref']} with version={release}."
    url = f"https://github.com/{check['repo']}/actions/workflows/{check['workflow']}"
    if diagnostic is not None:
        failed_url, failed_run = diagnostic
        details["diagnostic_run_id"] = failed_run["run_id"]
        reason += (
            f"Run {failed_run['run_id']} reported {failed_run['conclusion']} "
            "before recording a PyTorch commit. "
        )
        url = failed_url or url
    evidence = (
        f"No verified promotion validation for PyTorch {release}{target_label}. "
        f"{reason}{next_step} {SCOPE}"
    )
    return "todo", evidence, url, {**details, "validation_evidence": "unavailable"}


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
                    validation_result(
                        validation, release, release_target(release), cache[key]
                    ),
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
