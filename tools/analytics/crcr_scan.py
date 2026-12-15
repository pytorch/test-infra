#!/usr/bin/env python3
"""
Record the downstream CI results of a release candidate (the crcr_summary step, shown at
HUD /release/<version>/crcr), read from the CRCR reports in default.crcr_workflow_job.
"""

import argparse
import base64
import json
import os
import re
import sys
from datetime import datetime, timezone
from typing import Any, Dict, List, NamedTuple, Optional, Tuple
from urllib.parse import urlencode
from urllib.request import Request, urlopen


sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from crcr_release_dispatch import builds_not_ready  # noqa: E402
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
    level: str
    owner: Optional[str]


def parse_allowlist(text: str) -> List[Backend]:
    """The repos at L2 or above with `release` in their events."""
    import yaml

    data = yaml.safe_load(text) or {}

    def entries(raw: Any) -> List[Tuple[str, Any]]:
        if isinstance(raw, dict):
            return list(raw.items())
        return [(e, None) if isinstance(e, str) else next(iter(e.items())) for e in raw]

    backends = []
    for level in ("L2", "L3", "L4"):
        raw: Any = data.get(level) or []
        # L3 maps each device to its repos.
        pairs = (
            [p for repos in raw.values() for p in entries(repos or [])]
            if level == "L3"
            else entries(raw)
        )
        for repo, meta in pairs:
            if isinstance(meta, dict) and "release" in (meta.get("events") or []):
                oncalls = meta.get("oncalls") or []
                if isinstance(oncalls, str):
                    oncalls = oncalls.split(",")
                owner = ", ".join(o.strip() for o in oncalls if o.strip()) or None
                backends.append(Backend(repo.strip(), level, owner))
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


def group(rows: List[Row], key: str) -> Dict[str, List[Row]]:
    groups: Dict[str, List[Row]] = {}
    for row in rows:
        groups.setdefault(str(row[key]), []).append(row)
    return groups


def newest_run(rows: List[Row]) -> List[Row]:
    """The rows of the run whose last job finished last."""
    return max(
        group(rows, "run_id").values(),
        key=lambda run: max(r["completed_at"] for r in run),
    )


def canonical_jobs(rows: List[Row]) -> List[Row]:
    """Each workflow at its newest run, each job at its final attempt."""
    jobs: Dict[Tuple[str, str], Row] = {}
    for workflow, workflow_rows in group(rows, "workflow_name").items():
        for row in newest_run(workflow_rows):
            key = (workflow, row["job_name"])
            if key not in jobs or int(row["run_attempt"]) > int(
                jobs[key]["run_attempt"]
            ):
                jobs[key] = row
    return [jobs[key] for key in sorted(jobs)]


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
    last = newest_run(jobs)
    finished = max(r["completed_at"] for r in last)
    return {
        **entry,
        "result": "failed" if failed else "passed",
        "summary": f"{len(failed) if failed else len(jobs)}/{len(jobs)} jobs "
        + ("failed" if failed else "passed"),
        "failing_jobs": [
            {"name": j["job_name"], "url": job_url(j)}
            for j in failed[:MAX_FAILING_JOBS]
        ],
        "run_url": run_url(last[0]),
        "finished_at": None
        if finished.startswith("1970")
        else finished[:19].replace(" ", "T") + "Z",
    }


def collect_repos(backends: List[Backend], rc: str, rows: List[Row]) -> List[Row]:
    """Every opted-in repo with its result; repos match case-insensitively."""
    by_repo = group([{**r, "key": r["downstream_repo"].lower()} for r in rows], "key")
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


def rc_tags(release: str) -> List[Tuple[int, Row]]:
    """The release's RC tags, newest first."""
    pattern = re.compile(rf"refs/tags/v{re.escape(release)}-rc(\d+)")
    refs = github_get(f"repos/{UPSTREAM}/git/matching-refs/tags/v{release}-rc")
    found = [(int(m[1]), ref) for ref in refs if (m := pattern.fullmatch(ref["ref"]))]
    return sorted(found, key=lambda f: f[0], reverse=True)


def sent_candidate(release: str) -> Optional[Tuple[str, str]]:
    """(rc, sha) of the newest RC whose builds succeeded: what the dispatch sends."""
    for number, ref in rc_tags(release):
        sha = ref["object"]["sha"]
        if ref["object"]["type"] == "tag":
            sha = github_get(f"repos/{UPSTREAM}/git/tags/{sha}")["object"]["sha"]
        reason = builds_not_ready(f"v{release}-rc{number}", sha)
        if reason is None:
            return f"rc{number}", sha
        print(reason)
    return None


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--release",
        help="X.Y.Z; default: the newest release in flight with an RC, as dispatched",
    )
    parser.add_argument("--write-to-clickhouse", action="store_true")
    args = parser.parse_args(argv)

    if not os.environ.get("CLICKHOUSE_ENDPOINT"):
        print("CLICKHOUSE_ENDPOINT is not set: the results cannot be read")
        return 1 if args.write_to_clickhouse else 0

    release = args.release or next(
        (r for r in releases_in_flight() if rc_tags(r)), None
    )
    if not release:
        print("No release in flight has an RC")
        return 0
    from torchci.release_portal_config import load_resolved

    steps = [
        s for s in load_resolved(release)["steps"] if s["check"]["type"] == CHECK_TYPE
    ]
    found = sent_candidate(release)
    if not steps or not found:
        print(f"{release}: no {CHECK_TYPE} step or no RC sent downstream yet")
        return 0
    rc, sha = found

    rows = query_clickhouse(RESULTS_SQL, {"sha": sha, "release": release, "rc": rc})
    repos = collect_repos(parse_allowlist(fetch_allowlist()), rc, rows)
    result = summary_result(release, rc, repos)
    run_id, run_link = workflow_run_info()
    now = datetime.now(timezone.utc)
    sha_config = os.environ.get("GITHUB_SHA", "0" * 40)
    events = [
        step_row(
            release, s["id"], CHECK_TYPE, result, sha_config, run_id, run_link, now, rc
        )
        for s in steps
    ]
    print(f"{release} {rc}: {result[0]}: {result[1]}")
    for repo in repos:
        print(f"  {repo['repo']}: {repo['result']}: {repo['summary']}")
    if args.write_to_clickhouse:
        insert_clickhouse_rows("misc.release_event", events)
    write_step_summary(
        "Downstream CI results of the RC (CRCR)", events, args.write_to_clickhouse
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
