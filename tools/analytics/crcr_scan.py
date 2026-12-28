#!/usr/bin/env python3
"""
Record the downstream CI results of each release in flight, at its newest RC with CRCR
reports in default.crcr_workflow_job (the crcr_summary step, shown at HUD /release/<version>/crcr).
"""

import argparse
import base64
import json
import os
import re
import sys
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterator, List, NamedTuple, Optional, Tuple
from urllib.parse import urlencode
from urllib.request import Request, urlopen


sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from dev_discuss_scan import github_get, releases_in_flight  # noqa: E402
from github_analyze import (  # noqa: E402
    insert_clickhouse_rows,
    workflow_run_info,
    write_step_summary,
)
from nightly_scan import step_row  # noqa: E402


CHECK_TYPE = "crcr_summary"
UPSTREAM = "pytorch/pytorch"
GREEN = ("success", "skipped", "neutral")
MAX_FAILING_JOBS = 50
# Repo names the HUD API accepts.
REPO_NAME = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")

# The newest row of each job attempt (dynamoKey) reported for the candidate.
RESULTS_SQL = """SELECT
    downstream_repo,
    workflow_name,
    job_name,
    run_id,
    run_attempt,
    check_run_id,
    conclusion,
    workflow_run_url,
    toString(completed_at) AS completed_at
FROM default.crcr_workflow_job
WHERE delivery_id = {sha:String}
  AND event_type = 'release'
  AND release = {release:String}
  AND rc = {rc:String}
  AND status = 'completed'
ORDER BY _inserted_at DESC
LIMIT 1 BY dynamoKey
FORMAT JSONEachRow"""

Row = Dict[str, Any]


class Backend(NamedTuple):
    repo: str
    level: Optional[str]
    owner: Optional[str]


def parse_allowlist(text: str) -> List[Backend]:
    """The repos on the Release roster; in the old layout, the L2+ repos with
    `release` in their events."""
    import yaml

    data = yaml.safe_load(text) or {}
    tiers = data.get("PerPR") or data
    # GitHub names are case-insensitive, and the portal refuses a repo listed twice.
    roster = list({r.lower(): r for r in data.get("Release") or []}.values())

    def entries(raw: Any) -> List[Tuple[str, Any]]:
        if isinstance(raw, dict):
            return list(raw.items())
        return [(e, None) if isinstance(e, str) else next(iter(e.items())) for e in raw]

    backends = []
    for level in ("L2", "L3", "L4"):
        raw: Any = tiers.get(level) or ({} if level == "L3" else [])
        # L3 maps each device to its repos.
        pairs = (
            [p for repos in raw.values() for p in entries(repos or [])]
            if level == "L3"
            else entries(raw)
        )
        for repo, meta in pairs:
            events = meta.get("events") if isinstance(meta, dict) else None
            opted_in = (
                repo in roster if "PerPR" in data else "release" in (events or [])
            )
            if opted_in:
                oncalls = (
                    meta.get("oncalls") if isinstance(meta, dict) else meta
                ) or []
                if isinstance(oncalls, str):
                    oncalls = oncalls.split(",")
                owner = ", ".join(o.strip() for o in oncalls if o.strip()) or None
                backends.append(Backend(repo.strip(), level, owner))
    # A repo on the Release roster need not be in an L2+ tier.
    listed = {b.repo for b in backends}
    backends += [Backend(repo, None, None) for repo in roster if repo not in listed]
    return backends


def fetch_allowlist() -> str:
    found = github_get(f"repos/{UPSTREAM}/contents/.github/allowlist.yml?ref=main")
    return base64.b64decode(found["content"]).decode()


def query_clickhouse(sql: str, params: Dict[str, str]) -> List[Row]:
    endpoint = os.environ["CLICKHOUSE_ENDPOINT"].rstrip("/")
    if not endpoint.startswith("http"):
        endpoint = f"https://{endpoint}"
    query = urlencode({"query": sql, **{f"param_{k}": v for k, v in params.items()}})
    request = Request(
        f"{endpoint}/?{query}",
        headers={
            "X-ClickHouse-User": os.environ["CLICKHOUSE_USERNAME"],
            "X-ClickHouse-Key": os.environ["CLICKHOUSE_PASSWORD"],
        },
    )
    with urlopen(request, timeout=60) as response:
        return [json.loads(line) for line in response if line.strip()]


def group(rows: List[Row], key: Callable[[Row], Any]) -> Dict[Any, List[Row]]:
    groups: Dict[Any, List[Row]] = {}
    for row in rows:
        groups.setdefault(key(row), []).append(row)
    return groups


def newest(rows: List[Row]) -> Row:
    return max(rows, key=lambda r: (r["completed_at"], int(r["run_attempt"])))


def canonical_jobs(rows: List[Row]) -> List[Row]:
    """Each job at its newest report across runs: a job that has not finished in a
    resent run keeps its result from the earlier one."""
    jobs = group(rows, lambda r: (r["workflow_name"], r["job_name"]))
    return [newest(jobs[key]) for key in sorted(jobs)]


def run_url(row: Row) -> Optional[str]:
    """Built from the repo the relay verified, not the URL the downstream reported."""
    run_id = str(row["run_id"])
    if run_id.isdigit():
        return f"https://github.com/{row['downstream_repo']}/actions/runs/{run_id}"
    url = str(row["workflow_run_url"])
    return url if url.startswith("https://buildkite.com/") else None


def job_url(row: Row) -> Optional[str]:
    run, check_run = run_url(row), str(row["check_run_id"])
    if run and run.startswith("https://github.com/") and check_run.isdigit():
        return f"{run}/job/{check_run}"
    return None


def repo_result(backend: Backend, rc: str, rows: List[Row]) -> Row:
    entry = {
        "repo": backend.repo,
        "level": backend.level,
        "rc": rc,
        "owner": backend.owner,
    }
    if not rows:
        return {
            **entry,
            "result": "no_result",
            "summary": f"No result reported for {rc}",
            "failing_jobs": [],
            "run_url": None,
            "finished_at": None,
        }
    jobs = canonical_jobs(rows)
    failed = sorted(
        (j for j in jobs if j["conclusion"] not in GREEN), key=lambda j: j["job_name"]
    )
    last = newest(jobs)
    finished = last["completed_at"]
    return {
        **entry,
        "result": "failed" if failed else "passed",
        "summary": f"{len(failed) if failed else len(jobs)}/{len(jobs)} jobs "
        + ("failed" if failed else "passed"),
        "failing_jobs": [
            {"name": j["job_name"], "url": job_url(j)}
            for j in failed[:MAX_FAILING_JOBS]
        ],
        "run_url": run_url(last),
        "finished_at": None
        if finished.startswith("1970")
        else finished[:19].replace(" ", "T") + "Z",
    }


def collect_repos(backends: List[Backend], rc: str, rows: List[Row]) -> List[Row]:
    """Every opted-in repo with its result; repos match case-insensitively."""
    by_repo = group(rows, lambda r: r["downstream_repo"].lower())
    repos = [
        repo_result(b, rc, by_repo.get(b.repo.lower(), []))
        for b in backends
        if REPO_NAME.fullmatch(b.repo)
    ]
    return sorted(repos, key=lambda r: r["repo"].lower())


def summary_result(
    release: str, rc: str, repos: List[Row]
) -> Tuple[str, str, str, Row]:
    """Informational step: never blocked, done once every repo has reported."""
    count = {
        k: sum(r["result"] == k for r in repos)
        for k in ("passed", "failed", "no_result")
    }
    reported = count["passed"] + count["failed"]
    status = (
        "done" if reported == len(repos) else "todo" if reported == 0 else "in_progress"
    )
    text = (
        f"{count['passed']} passing, {count['failed']} failing, "
        f"{count['no_result']} no result of {len(repos)} repos on {rc}"
    )
    return (
        status,
        text,
        f"https://hud.pytorch.org/release/{release}/crcr",
        {"repos": repos},
    )


def rc_tags(release: str) -> Iterator[Tuple[str, str]]:
    """(rc, commit) of the release's RC tags, newest first."""
    pattern = re.compile(rf"refs/tags/v{re.escape(release)}-rc(\d+)")
    refs = github_get(f"repos/{UPSTREAM}/git/matching-refs/tags/v{release}-rc")
    tags = [
        (int(m[1]), ref["object"])
        for ref in refs
        if (m := pattern.fullmatch(ref["ref"]))
    ]
    for number, obj in sorted(tags, key=lambda t: t[0], reverse=True):
        sha = obj["sha"]
        if obj["type"] == "tag":
            sha = github_get(f"repos/{UPSTREAM}/git/tags/{sha}")["object"]["sha"]
        yield f"rc{number}", sha


def reported_candidate(release: str) -> Optional[Tuple[str, List[Row]]]:
    """The newest RC with reports, which is the one the dispatch sent, and its reports."""
    for rc, sha in rc_tags(release):
        rows = query_clickhouse(RESULTS_SQL, {"sha": sha, "release": release, "rc": rc})
        if rows:
            return rc, rows
    return None


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", help="X.Y.Z; default: the releases in flight")
    parser.add_argument("--write-to-clickhouse", action="store_true")
    args = parser.parse_args(argv)

    if not os.environ.get("CLICKHOUSE_ENDPOINT"):
        print("CLICKHOUSE_ENDPOINT is not set: the results cannot be read")
        return 1 if args.write_to_clickhouse else 0

    from torchci.release_portal_config import load_resolved, RELEASES_DIR

    backends = parse_allowlist(fetch_allowlist())
    run_id, run_link = workflow_run_info()
    now = datetime.now(timezone.utc)
    config_sha = os.environ.get("GITHUB_SHA", "0" * 40)
    events: List[Row] = []
    for release in [args.release] if args.release else releases_in_flight():
        if not (RELEASES_DIR / f"{release}.yml").exists():
            print(f"::warning::{release} has no release config")
            continue
        steps = [
            s
            for s in load_resolved(release)["steps"]
            if s["check"]["type"] == CHECK_TYPE
        ]
        found = reported_candidate(release) if steps else None
        if not found:
            print(f"{release}: no {CHECK_TYPE} step or no RC reported yet")
            continue
        rc, rows = found
        repos = collect_repos(backends, rc, rows)
        result = summary_result(release, rc, repos)
        print(f"{release} {rc}: {result[0]}: {result[1]}")
        for repo in repos:
            print(f"  {repo['repo']}: {repo['result']}: {repo['summary']}")
        events += [
            step_row(
                release,
                s["id"],
                CHECK_TYPE,
                result,
                config_sha,
                run_id,
                run_link,
                now,
                rc,
            )
            for s in steps
        ]
    if args.write_to_clickhouse and events:
        insert_clickhouse_rows("misc.release_event", events)
    write_step_summary(
        "Downstream CI results of the RCs (CRCR)", events, args.write_to_clickhouse
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
