#!/usr/bin/env python3
"""
Check the CI signals before the branch cut of the releases in flight, and record them in
misc.release_event. Two release portal checks are read here:

- `nightly_binaries`: whether the wheel, libtorch and docker builds of the latest nightly of
  pytorch/pytorch are green (https://hud.pytorch.org/hud/pytorch/pytorch/nightly/1).
- `viable_strict_lag`: how many hours viable/strict is behind main. A branch that stops
  advancing means trunk CI is red, and a release branch cut from it would not be green.
- `rc_binaries`: the same wheel, libtorch and docker builds for the newest release candidate
  of the release (the runs of its v<version>-rc<N> tag, which is a commit of the release
  branch, as https://hud.pytorch.org/hud/pytorch/pytorch/release%2F2.15/1 shows them).
- `docs_build`: whether the docs workflow is green on the commit of the newest release
  candidate, and the versioned docs of the release are in the docs site repo.

The nightly and viable/strict are one branch for every release, so each is read once and
written for every release in flight that is before its branch cut (release/X.Y does not exist yet). Each run records the
newest nightly commit whose workflow runs have all finished, and the newest row of a step is
what the board shows, so a result replaces all the earlier ones. A nightly that is not green,
or a viable/strict that is too far behind, is written as `blocked` with the blocking flag, which
the board shows in red. Once the release branch is cut the steps are not written any more and
the last result stands (the board stops flagging them, see `blocks_until_branch_cut`). The
release candidate builds are the other way round: they exist after the cut, and are written
for every release in flight that has a release candidate tag, until the release tag exists.

A job counts for the category it belongs to: the jobs of the Build Official Docker Images
workflow are docker, the jobs named libtorch-* are libtorch, and every other job of the
nightly workflows is a wheel build.

Only the standard library and PyYAML (through the portal config) are needed, and no checkout
of pytorch: the releases in flight are the open milestones of pytorch/pytorch whose
v<version> tag does not exist yet.
"""

import argparse
import base64
import json
import os
import re
import sys
from datetime import datetime, timezone
from functools import lru_cache
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import quote


sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from dev_discuss_scan import github_get, releases_in_flight  # noqa: E402
from github_analyze import (  # noqa: E402
    fill_step_template,
    insert_clickhouse_rows,
    release_outcome,
    release_step_events,
    workflow_run_info,
    write_step_summary,
)


CHECK_TYPE = "nightly_binaries"
VIABLE_STRICT_CHECK_TYPE = "viable_strict_lag"
RC_CHECK_TYPE = "rc_binaries"
RC_VALIDATION_CHECK_TYPE = "rc_validation"
# The validation the wheel workflows of an RC tag run once their uploads succeeded
# (pytorch/pytorch#210639): the jobs of their `validate` job, which calls
# validate-binaries.yml. rc_binaries leaves them to rc_validation.
VALIDATION_JOB_PREFIX = "validate / "
WORKFLOW_RUN_CHECK_TYPE = "github_workflow_run"
# The inputs a release-channel Validate binaries run must record in its title
# (validate-binaries.yml run-name). use-only-dl-pytorch-org=true checks only
# download.pytorch.org (step 4.17, before the PyPI upload); false also installs wheels
# from PyPI (step 4.18). A check's `use_only_dl_pytorch_org` picks one; without it,
# either counts.
RELEASE_VALIDATION_INPUTS = {
    "channel": ("release",),
    "os": ("all",),
    "version": ("default",),
    "torchonly": ("false",),
    "include-torchaudio": ("false",),
    "use-only-dl-pytorch-org": ("false", "true"),
    "use-wheel-variants": ("false",),
    "use-extra-index-url": ("false",),
}
VALIDATION_TITLE = re.compile(r"^Validate binaries \((?P<inputs>[^()]*)\)$")
DOCS_CHECK_TYPE = "docs_build"
DOCKER_WORKFLOW = ".github/workflows/docker-release.yml"
# The workflows that build the binaries, on the nightly branch and on a release candidate tag
# (a tag also starts others, like the builds of the manywheel docker images, which are not
# binaries).
BINARY_WORKFLOW = re.compile(r"^\.github/workflows/generated-.*binary.*\.yml$")
CATEGORIES = ("wheel", "libtorch", "docker")
# A job that ended in one of these is not a failure.
GREEN = ("success", "skipped", "neutral")
WORKFLOW_GREEN = ("success", "neutral")
WORKFLOW_IGNORED = ("cancelled", "skipped")
RUNS_PER_PAGE = 100
# GitHub answers 502 after ~10s for a page of 100 jobs of a run with many attempts (the
# linux-binary-manywheel nightly: 112 jobs, 228 with the earlier attempts), every time;
# pages of 30 take 5-7s each and always work.
JOBS_PER_PAGE = 30
MAX_FAILED_LISTED = 20


def hud_url(repo: str, branch: str) -> str:
    return f"https://hud.pytorch.org/hud/{repo}/{branch}/1?per_page=50"


def job_category(workflow_path: str, job_name: str) -> str:
    """The category a job of a nightly workflow counts for."""
    if workflow_path == DOCKER_WORKFLOW:
        return "docker"
    if "libtorch" in job_name.lower():
        return "libtorch"
    return "wheel"


def latest_finished_commit(
    runs: List[Dict[str, Any]],
) -> Tuple[Optional[str], List[Dict[str, Any]], Optional[str]]:
    """
    The newest commit whose workflow runs have all completed, its runs, and the newest commit
    when it is still running (so it was passed over), else None. A commit is as new as the
    latest run created for it.
    """
    by_sha: Dict[str, List[Dict[str, Any]]] = {}
    for run in runs:
        by_sha.setdefault(run["head_sha"], []).append(run)
    shas = sorted(
        by_sha, key=lambda s: max(r["created_at"] for r in by_sha[s]), reverse=True
    )
    for index, sha in enumerate(shas):
        if all(r["status"] == "completed" for r in by_sha[sha]):
            return sha, by_sha[sha], shas[0] if index > 0 else None
    return None, [], shas[0] if shas else None


def summarize(
    runs: List[Dict[str, Any]],
    jobs_of: Callable[[Dict[str, Any]], List[Dict[str, Any]]],
) -> Dict[str, Dict[str, Any]]:
    """
    Per category: the jobs that ran, and the ones that did not end green. A job that has not
    finished (the runs of a commit that is still going) is neither.
    """
    summary: Dict[str, Dict[str, Any]] = {
        c: {"jobs": 0, "failed": []} for c in CATEGORIES
    }
    for run in runs:
        for job in jobs_of(run):
            conclusion = job.get("conclusion")
            if conclusion == "skipped" or (
                conclusion is None and job.get("status") != "completed"
            ):
                continue
            entry = summary[job_category(run.get("path", ""), job["name"])]
            entry["jobs"] += 1
            if conclusion not in GREEN:
                entry["failed"].append(
                    {
                        "workflow": run["name"],
                        "job": job["name"],
                        "conclusion": conclusion or job.get("status", "unknown"),
                        "url": job.get("html_url", ""),
                    }
                )
    return summary


def nightly_result(
    repo: str,
    branch: str,
    runs: List[Dict[str, Any]],
    jobs_of: Callable[[Dict[str, Any]], List[Dict[str, Any]]],
    url: Optional[str] = None,
) -> Tuple[str, str, str, Dict[str, Any]]:
    """
    The status, evidence text, evidence URL and details of the nightly_binaries step (and,
    with a tag as `branch` and the HUD page of the release branch as `url`, of the
    rc_binaries step): done
    when green, blocked when a build failed or a category has no jobs, in_progress while the
    newest runs are going and nothing has failed yet.

    The newest commit is what counts. When all its runs have finished it is read as it is.
    While some are still running, a job of it that has failed already makes the step not
    green (waiting for the rest would hide the failure, and a run that is re-run stays open
    for hours); if nothing has failed yet, the result of the latest finished commit stands.
    """
    url = url or hud_url(repo, branch)
    details: Dict[str, Any] = {"repo": repo, "branch": branch}
    sha, finished, newest = latest_finished_commit(runs)

    def report(
        commit: str,
        commit_runs: List[Dict[str, Any]],
        summary: Dict[str, Dict[str, Any]],
        running: bool,
    ) -> Tuple[str, str, str, Dict[str, Any]]:
        date = max(r["created_at"] for r in commit_runs)[:10]
        details.update(
            sha=commit,
            date=date,
            runs=len(commit_runs),
            run_ids=sorted(r["id"] for r in commit_runs),
            jobs={c: s["jobs"] for c, s in summary.items()},
            failed=[f for c in CATEGORIES for f in summary[c]["failed"]][
                :MAX_FAILED_LISTED
            ],
            still_running=running,
        )
        where = f"{branch} {date} ({commit[:10]})"
        failed = [
            f"{c} {len(summary[c]['failed'])} failed"
            for c in CATEGORIES
            if summary[c]["failed"]
        ]
        missing = [c for c in CATEGORIES if summary[c]["jobs"] == 0]
        if failed:
            text = f"not green on {where}: {', '.join(failed)}"
            if running:
                text += " (other runs are still going)"
            elif missing:
                text += f"; no {', '.join(missing)} jobs"
            return "blocked", text, url, details
        if missing:
            return (
                "blocked",
                f"no {', '.join(missing)} jobs on {where}",
                url,
                details,
            )
        jobs = sum(s["jobs"] for s in summary.values())
        text = (
            f"wheel, libtorch and docker builds are green on {where}: "
            f"{len(commit_runs)} workflows, {jobs} jobs"
        )
        return "done", text, url, details

    if newest is not None:
        going = [r for r in runs if r["head_sha"] == newest]
        summary = summarize(going, jobs_of)
        if any(s["failed"] for s in summary.values()):
            return report(newest, going, summary, True)
    if sha is None:
        if newest is None:
            return "todo", f"no workflow runs on {repo} {branch}", url, details
        details["sha"] = newest
        text = f"the runs of the newest {branch} commit {newest[:10]} are still running"
        return "in_progress", text, url, details
    if newest is not None:
        details["newer_commit_running"] = newest
    return report(sha, finished, summarize(finished, jobs_of), False)


def step_row(
    release: str,
    step_id: str,
    check_type: str,
    result: Tuple[str, str, str, Dict[str, Any]],
    config_sha: str,
    run_id: str,
    run_url: str,
    observed_at: datetime,
    rc: str = "",
) -> Dict[str, Any]:
    """A misc.release_event row; a blocked step is the one the board flags in red."""
    status, evidence, url, details = result
    return {
        "release": release,
        "step_id": step_id,
        "rc": rc,
        "status": status,
        "blocking": int(status == "blocked"),
        "evidence_text": evidence,
        "evidence_url": url,
        "check_type": check_type,
        "source": "collector",
        "run_id": run_id,
        "run_url": run_url,
        "config_sha": config_sha,
        "details": json.dumps(details),
        "observed_at": observed_at.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
    }


def nightly_step_rows(
    release: str,
    config: Dict[str, Any],
    result_for: Callable[[str, str], Tuple[str, str, str, Dict[str, Any]]],
    config_sha: str,
    run_id: str,
    run_url: str,
    observed_at: datetime,
) -> List[Dict[str, Any]]:
    """
    The misc.release_event rows of one scan of a release: one per nightly_binaries step, done
    when the wheel, libtorch and docker builds of the latest finished nightly are green and
    blocked when they are not.
    """
    return [
        step_row(
            release,
            step["id"],
            CHECK_TYPE,
            result_for(step["check"]["repo"], step["check"]["branch"]),
            config_sha,
            run_id,
            run_url,
            observed_at,
        )
        for step in config["steps"]
        if step["check"]["type"] == CHECK_TYPE
    ]


def parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def viable_strict_result(
    repo: str,
    branch: str,
    base: str,
    max_hours: float,
    head_of: Callable[[str], Dict[str, Any]],
) -> Tuple[str, str, str, Dict[str, Any]]:
    """
    The status, evidence text, evidence URL and details of the viable_strict_lag step: how many
    hours the head commit of `branch` is behind the head commit of `base` (by commit time).
    Done below `max_hours`, blocked at `max_hours` or more.
    """
    base_head = head_of(base)
    head = head_of(branch)
    hours = (parse_time(base_head["date"]) - parse_time(head["date"])).total_seconds()
    hours = max(hours, 0) / 3600
    details = {
        "repo": repo,
        "branch": branch,
        "base": base,
        "hours_behind": round(hours, 1),
        "max_hours": max_hours,
        "sha": head["sha"],
        "date": head["date"],
        "base_sha": base_head["sha"],
        "base_date": base_head["date"],
    }
    url = f"https://github.com/{repo}/compare/{head['sha']}...{base_head['sha']}"
    text = (
        f"{branch} is {hours:.1f} hours behind {base} ({head['sha'][:10]} of "
        f"{head['date'][:16].replace('T', ' ')} UTC; {base} is at {base_head['sha'][:10]})"
    )
    if hours >= max_hours:
        return "blocked", f"{text}, {max_hours:g} or more", url, details
    return "done", text, url, details


def viable_strict_step_rows(
    release: str,
    config: Dict[str, Any],
    result_for: Callable[[Dict[str, Any]], Tuple[str, str, str, Dict[str, Any]]],
    config_sha: str,
    run_id: str,
    run_url: str,
    observed_at: datetime,
) -> List[Dict[str, Any]]:
    """The rows of one scan of a release: one per viable_strict_lag step."""
    return [
        step_row(
            release,
            step["id"],
            VIABLE_STRICT_CHECK_TYPE,
            result_for(step["check"]),
            config_sha,
            run_id,
            run_url,
            observed_at,
        )
        for step in config["steps"]
        if step["check"]["type"] == VIABLE_STRICT_CHECK_TYPE
    ]


def nightly_runs(repo: str, branch: str) -> List[Dict[str, Any]]:
    """The newest push runs on the nightly branch (about two weeks of them)."""
    found = github_get(
        f"repos/{repo}/actions/runs?branch={quote(branch, safe='')}"
        f"&event=push&per_page={RUNS_PER_PAGE}"
    )
    return found["workflow_runs"]


def run_jobs(repo: str, run: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The jobs of the latest attempt of a run."""
    jobs: List[Dict[str, Any]] = []
    page = 1
    while True:
        found = github_get(
            f"repos/{repo}/actions/runs/{run['id']}/jobs"
            f"?filter=latest&per_page={JOBS_PER_PAGE}&page={page}"
        )["jobs"]
        jobs.extend(found)
        if len(found) < JOBS_PER_PAGE:
            return jobs
        page += 1


def latest_rc(repo: str, version: str) -> Optional[Tuple[str, str, str]]:
    """The newest release candidate tag of a release: (rc1, v2.15.0-rc1, commit sha)."""
    pattern = re.compile(rf"refs/tags/v{re.escape(version)}-rc(\d+)")
    found = []
    for ref in github_get(f"repos/{repo}/git/matching-refs/tags/v{version}-rc"):
        match = pattern.fullmatch(ref["ref"])
        if match:
            found.append((int(match[1]), ref))
    if not found:
        return None
    number, ref = max(found, key=lambda f: f[0])
    sha = ref["object"]["sha"]
    if ref["object"]["type"] == "tag":  # an annotated tag points at the commit
        sha = github_get(f"repos/{repo}/git/tags/{sha}")["object"]["sha"]
    return f"rc{number}", f"v{version}-rc{number}", sha


def rc_runs(repo: str, tag: str, sha: str) -> List[Dict[str, Any]]:
    """The binary build runs the push of a release candidate tag started."""
    runs = []
    page = 1
    while True:
        found = github_get(
            f"repos/{repo}/actions/runs?head_sha={sha}&per_page={RUNS_PER_PAGE}&page={page}"
        )["workflow_runs"]
        runs.extend(found)
        if len(found) < RUNS_PER_PAGE:
            break
        page += 1
    return [
        r
        for r in runs
        if r["event"] == "push"
        and r["head_branch"] == tag
        and (r["path"] == DOCKER_WORKFLOW or BINARY_WORKFLOW.match(r["path"]))
    ]


def workflow_runs(repo: str, workflow: str, branch: str) -> List[Dict[str, Any]]:
    """The completed runs of one workflow on a branch, newest first."""
    runs: List[Dict[str, Any]] = []
    page = 1
    while True:
        found = github_get(
            f"repos/{repo}/actions/workflows/{quote(workflow, safe='')}/runs?branch="
            f"{quote(branch, safe='')}&status=completed&per_page={RUNS_PER_PAGE}"
            f"&page={page}"
        )["workflow_runs"]
        runs.extend(found)
        if len(found) < RUNS_PER_PAGE:
            return runs
        page += 1


def resolved_workflow_check(check: Dict[str, Any], branch: str) -> Dict[str, Any]:
    """Fill the release-branch reference used by a workflow collector check."""
    return {**check, "ref": check["ref"].replace("{branch}", branch)}


def run_started_at(run: Dict[str, Any]) -> datetime:
    return parse_time(run.get("run_started_at") or run["created_at"])


@lru_cache(maxsize=128)
def workflow_stable_version(repo: str, sha: str) -> Optional[str]:
    """Read the stable version declared at the workflow run's SHA."""
    source = github_get(
        f"repos/{repo}/contents/tools/scripts/generate_binary_build_matrix.py?ref={sha}",
        allow_404=True,
    )
    if source is None:
        return None
    contents = base64.b64decode(source["content"]).decode()
    match = re.search(
        r"""^CURRENT_STABLE_VERSION\s*=\s*["'](\d+\.\d+\.\d+)["']""",
        contents,
        re.MULTILINE,
    )
    return match[1] if match else None


def release_validation_inputs(title: str) -> Optional[Dict[str, str]]:
    """The inputs of a qualifying release-channel validation run, from its title."""
    match = VALIDATION_TITLE.match(title)
    if not match:
        return None
    inputs = dict(
        item.split("=", 1) for item in match["inputs"].split(", ") if "=" in item
    )
    if set(inputs) != set(RELEASE_VALIDATION_INPUTS) or any(
        inputs[name] not in allowed
        for name, allowed in RELEASE_VALIDATION_INPUTS.items()
    ):
        return None
    return inputs


def workflow_run_result(
    check: Dict[str, Any],
    runs: List[Dict[str, Any]],
    release: str = "",
) -> Tuple[str, str, str, Dict[str, Any]]:
    """The latest completed, non-cancelled workflow run on a release branch."""
    details: Dict[str, Any] = {
        "repo": check["repo"],
        "workflow": check["workflow"],
        "ref": check["ref"],
    }
    channel = check.get("channel")
    if channel:
        details["channel"] = channel
    dl_only = check.get("use_only_dl_pytorch_org")
    runs = sorted(
        (
            run
            for run in runs
            if run.get("status") == "completed"
            and run.get("conclusion") not in WORKFLOW_IGNORED
        ),
        key=run_started_at,
        reverse=True,
    )
    for run in runs:
        title = run.get("display_title") or ""
        if channel == "release":
            sha = run.get("head_sha")
            inputs = release_validation_inputs(title)
            if (
                inputs is None
                or (
                    dl_only is not None
                    and inputs["use-only-dl-pytorch-org"] != str(dl_only).lower()
                )
                or not sha
                or workflow_stable_version(check["repo"], sha) != release
            ):
                continue
            details["version"] = release
            details["use_only_dl_pytorch_org"] = (
                inputs["use-only-dl-pytorch-org"] == "true"
            )
        elif channel:
            match = re.search(r"\bchannel=([\w-]+)", title)
            if (match[1] if match else "test") != channel:
                continue
        break
    else:
        if channel == "release":
            source = (
                f"use-only-dl-pytorch-org={str(dl_only).lower()}"
                if dl_only is not None
                else ""
            )
            return (
                "todo",
                f"No release-channel {check['workflow']} run for {release} on "
                f"{check['ref']}{f' with {source}' if source else ''}. Dispatch Validate "
                f"binaries on that branch with channel=release, os=all"
                f"{f' and {source}' if source else ''}. Leave version, torchonly, "
                "include-torchaudio, use-wheel-variants, and use-extra-index-url at "
                "their defaults.",
                f"https://github.com/{check['repo']}/actions/workflows/{check['workflow']}",
                details,
            )
        return (
            "todo",
            f"no qualifying {check['workflow']} run on {check['ref']}",
            "",
            details,
        )

    conclusion = run.get("conclusion") or "unknown"
    details.update(
        run_id=run["id"],
        conclusion=conclusion,
        started_at=(run.get("run_started_at") or run["created_at"]),
        head_sha=run.get("head_sha", ""),
        event=run.get("event", ""),
    )
    evidence = f"{check['workflow']} run {run['id']} on {check['ref']} {conclusion}"
    if channel == "release":
        source = (
            "download.pytorch.org only"
            if details["use_only_dl_pytorch_org"]
            else "download.pytorch.org and PyPI"
        )
        evidence += f" (release channel, {release}, {source})"
    return (
        "done" if conclusion in WORKFLOW_GREEN else "blocked",
        evidence,
        run.get("html_url", ""),
        details,
    )


def is_validation_job(job: Dict[str, Any]) -> bool:
    return job["name"].startswith(VALIDATION_JOB_PREFIX)


def rc_validation_result(
    check: Dict[str, Any],
    tag: str,
    runs: List[Dict[str, Any]],
    jobs_of: Callable[[Dict[str, Any]], List[Dict[str, Any]]],
    manual_runs: List[Dict[str, Any]],
    url: str,
) -> Tuple[str, str, str, Dict[str, Any]]:
    """
    The rc_validation step of the newest release candidate. The validation jobs of the
    tag's own binary workflows are what counts: done when they ran and are green, blocked
    when one failed, in progress while they or the binary workflows run. A manual
    Validate binaries run (the check's manual_* workflow, channel test, started after the
    tag's runs) is optional: one that failed blocks, and a green one validates the
    candidate when the tag's workflows ran no validation (a release branch without
    pytorch/pytorch#210639).
    """
    details: Dict[str, Any] = {"repo": check["repo"], "tag": tag}
    if not runs:
        return "todo", f"no workflow runs on {tag}", url, details
    started = min(parse_time(r["created_at"]) for r in runs)
    jobs = [
        job
        for run in runs
        for job in jobs_of(run)
        if is_validation_job(job) and job.get("conclusion") != "skipped"
    ]
    running = [job for job in jobs if job.get("status") != "completed"]
    failed = [
        {
            "job": job["name"],
            "conclusion": job.get("conclusion") or "unknown",
            "url": job.get("html_url", ""),
        }
        for job in jobs
        if job.get("status") == "completed" and job.get("conclusion") not in GREEN
    ]
    details.update(jobs=len(jobs), failed=failed[:MAX_FAILED_LISTED])

    manual = None
    for run in sorted(manual_runs, key=run_started_at, reverse=True):
        match = re.search(r"\bchannel=([\w-]+)", run.get("display_title") or "")
        if (
            run.get("conclusion") not in WORKFLOW_IGNORED
            and (match[1] if match else "test") == "test"
            and run_started_at(run) >= started
        ):
            manual = run
            break
    manual_text = ""
    if manual is not None:
        conclusion = manual.get("conclusion") or "unknown"
        details["manual_run"] = {
            "id": manual["id"],
            "conclusion": conclusion,
            "url": manual.get("html_url", ""),
        }
        manual_text = (
            f"manual {check['manual_workflow']} run {manual['id']} {conclusion}"
        )

    if failed:
        return (
            "blocked",
            f"{len(failed)} of {len(jobs)} validation jobs failed on {tag}",
            url,
            details,
        )
    if manual is not None and manual.get("conclusion") not in WORKFLOW_GREEN:
        return (
            "blocked",
            f"{manual_text} for {tag}",
            manual.get("html_url", ""),
            details,
        )
    if running:
        return (
            "in_progress",
            f"{len(running)} of {len(jobs)} validation jobs still running on {tag}",
            url,
            details,
        )
    # A wheel workflow adds its validation jobs only after its builds are uploaded, so
    # green jobs of the finished workflows say nothing about the ones still building
    binary_runs = [r for r in runs if BINARY_WORKFLOW.match(r["path"])]
    building = [r for r in binary_runs if r.get("status") != "completed"]
    if building:
        return (
            "in_progress",
            f"{len(building)} of {len(binary_runs)} binary workflows still running on {tag}",
            url,
            details,
        )
    if jobs:
        text = f"{len(jobs)} validation jobs are green on {tag}"
        return "done", f"{text}; {manual_text}" if manual_text else text, url, details
    if manual is not None:
        return (
            "done",
            f"{tag} validated by {manual_text}",
            manual.get("html_url", ""),
            details,
        )
    text = f"the workflows of {tag} ran no validation jobs"
    if check.get("manual_workflow"):
        text += (
            f"; dispatch {check['manual_workflow']} on {check['manual_ref']} "
            "with channel=test"
        )
    return "todo", text, url, details


def workflow_step_rows(
    release: str,
    config: Dict[str, Any],
    candidates: List[Dict[str, Any]],
    runs_for: Callable[[Dict[str, Any]], List[Dict[str, Any]]],
    branch_cut: bool,
    released: bool,
    config_sha: str,
    run_id: str,
    run_url: str,
    observed_at: datetime,
) -> List[Dict[str, Any]]:
    """Rows for workflow checks, scoped to the newest candidate when configured."""
    rows = []
    for step in config["steps"]:
        check = step["check"]
        if check["type"] != WORKFLOW_RUN_CHECK_TYPE:
            continue
        rc = ""
        if step.get("rc_scoped"):
            if not candidates:
                continue
            rc = candidates[-1]["rc"]
        window = step.get("window", {})
        if window.get("opens") == "branch_cut" and not branch_cut:
            result = (
                "todo",
                "waiting for the release branch to be cut",
                "",
                {"window": "before"},
            )
        elif window.get("closes") == "ga" and released:
            result = (
                "done",
                f"window closed when v{release} was tagged",
                "",
                {"window": "after"},
            )
        else:
            result = workflow_run_result(check, runs_for(check), release)
        status, evidence, url, details = result
        details = {**details, "rc": rc}
        if step.get("depends_on"):
            details["depends_on"] = step["depends_on"]
        rows.append(
            step_row(
                release,
                step["id"],
                WORKFLOW_RUN_CHECK_TYPE,
                (status, evidence, url, details),
                config_sha,
                run_id,
                run_url,
                observed_at,
                rc,
            )
        )
    return rows


def rc_step_rows(
    release: str,
    config: Dict[str, Any],
    result_for: Callable[[str, str], Optional[Tuple[str, Tuple[str, str, str, Dict]]]],
    config_sha: str,
    run_id: str,
    run_url: str,
    observed_at: datetime,
) -> List[Dict[str, Any]]:
    """
    The rows of one scan of a release: one per rc_binaries step, for the newest release
    candidate (the step is RC-scoped, so the row is that candidate's). Nothing before the
    first release candidate tag.
    """
    rows = []
    for step in config["steps"]:
        if step["check"]["type"] != RC_CHECK_TYPE:
            continue
        found = result_for(step["check"]["repo"], release)
        if found is not None:
            rc, result = found
            rows.append(
                step_row(
                    release,
                    step["id"],
                    RC_CHECK_TYPE,
                    result,
                    config_sha,
                    run_id,
                    run_url,
                    observed_at,
                    rc,
                )
            )
    return rows


def rc_validation_step_rows(
    release: str,
    config: Dict[str, Any],
    result_for: Callable[
        [Dict[str, Any]], Optional[Tuple[str, Tuple[str, str, str, Dict]]]
    ],
    config_sha: str,
    run_id: str,
    run_url: str,
    observed_at: datetime,
) -> List[Dict[str, Any]]:
    """One row per rc_validation step, for the newest release candidate."""
    rows = []
    for step in config["steps"]:
        if step["check"]["type"] != RC_VALIDATION_CHECK_TYPE:
            continue
        found = result_for(step["check"])
        if found is not None:
            rc, result = found
            rows.append(
                step_row(
                    release,
                    step["id"],
                    RC_VALIDATION_CHECK_TYPE,
                    result,
                    config_sha,
                    run_id,
                    run_url,
                    observed_at,
                    rc,
                )
            )
    return rows


def docs_runs(repo: str, workflow: str, sha: str) -> List[Dict[str, Any]]:
    """The runs of one workflow started by the push of a commit."""
    return github_get(
        f"repos/{repo}/actions/workflows/{quote(workflow, safe='')}/runs?event=push"
        f"&head_sha={sha}&per_page={RUNS_PER_PAGE}"
    )["workflow_runs"]


def docs_published(repo: str, branch: str, path: str) -> bool:
    """Whether the path exists on the branch of the docs site repo."""
    found = github_get(
        f"repos/{repo}/contents/{quote(path)}?ref={quote(branch, safe='')}",
        allow_404=True,
    )
    return bool(found)


def docs_build_result(
    check: Dict[str, Any],
    tag: str,
    runs: List[Dict[str, Any]],
    published: bool,
) -> Tuple[str, str, str, Dict[str, Any]]:
    """
    The docs workflow on the commit of a release candidate tag, and the release's docs on
    the docs site. The tag itself does not start the workflow; the push of its commit to
    the release branch does.
    """
    workflow = check["workflow"]
    site = f"https://github.com/{check['docs_repo']}/tree/{check['docs_branch']}/{check['docs_path']}"
    details: Dict[str, Any] = {"workflow": workflow, "tag": tag, "docs": site}
    runs = [r for r in runs if r.get("conclusion") not in WORKFLOW_IGNORED]
    if not runs:
        return "todo", f"no {workflow} run on {tag} yet", "", details
    run = max(runs, key=run_started_at)
    details.update(
        run_id=run["id"],
        status=run.get("status"),
        conclusion=run.get("conclusion"),
        published=published,
    )
    on = f"{workflow} run {run['id']} on {tag}"
    if run.get("status") != "completed":
        return "in_progress", f"{on} is {run.get('status')}", run["html_url"], details
    if run.get("conclusion") not in WORKFLOW_GREEN:
        return "blocked", f"{on} {run.get('conclusion')}", run["html_url"], details
    if not published:
        return "in_progress", f"{on} green; {site} not found", run["html_url"], details
    return "done", f"{on} green; {site} exists", site, details


def docs_step_rows(
    release: str,
    config: Dict[str, Any],
    result_for: Callable[
        [Dict[str, Any]], Optional[Tuple[str, Tuple[str, str, str, Dict]]]
    ],
    config_sha: str,
    run_id: str,
    run_url: str,
    observed_at: datetime,
) -> List[Dict[str, Any]]:
    """One row per docs_build step, for the newest release candidate; none before the first."""
    rows = []
    for step in config["steps"]:
        if step["check"]["type"] != DOCS_CHECK_TYPE:
            continue
        found = result_for(step["check"])
        if found is not None:
            rc, result = found
            rows.append(
                step_row(
                    release,
                    step["id"],
                    DOCS_CHECK_TYPE,
                    result,
                    config_sha,
                    run_id,
                    run_url,
                    observed_at,
                    rc,
                )
            )
    return rows


def branch_head(repo: str, branch: str) -> Dict[str, Any]:
    """The sha and commit time of the head of a branch."""
    commit = github_get(f"repos/{repo}/commits/{quote(branch, safe='/')}")
    return {"sha": commit["sha"], "date": commit["commit"]["committer"]["date"]}


def branch_exists(repo: str, branch: str) -> bool:
    return (
        github_get(
            f"repos/{repo}/git/ref/heads/{quote(branch, safe='/')}", allow_404=True
        )
        is not None
    )


def failed_job_lines(rows: List[Dict[str, Any]]) -> List[str]:
    """The failed jobs of the nightly and of the release candidates, for the job summary."""
    lines: List[str] = []
    for row in rows:
        if row["check_type"] not in (CHECK_TYPE, RC_CHECK_TYPE):
            continue
        details = json.loads(row["details"])
        failed = details.get("failed", [])
        if not failed:
            continue
        what = (
            f"nightly {details.get('date', '')}"
            if row["check_type"] == CHECK_TYPE
            else details["branch"]
        )
        if f"Failed jobs on {what}:" in lines:  # the same for every release in flight
            continue
        lines += ["", f"Failed jobs on {what}:", ""]
        for job in failed[:MAX_FAILED_LISTED]:
            name = f"{job['workflow']} / {job['job']}: {job['conclusion']}"
            lines.append(f"- [{name}]({job['url']})" if job["url"] else f"- {name}")
    return lines[1:]


def scan_release(
    release: str,
    write: bool,
    results: Dict[Tuple[str, str], Tuple[str, str, str, Dict[str, Any]]],
    lag_results: Dict[Tuple[Any, ...], Tuple[str, str, str, Dict[str, Any]]],
    summary_rows: List[Dict[str, Any]],
    *,
    tagged_only: bool = False,
) -> bool:
    """Scan and print one release; returns False when it has no release file."""
    from torchci.release_portal_config import load_resolved, RELEASES_DIR

    if not (RELEASES_DIR / f"{release}.yml").exists():
        print(
            f"::error::{release} is in flight but has no "
            f"release/portal/config/releases/{release}.yml"
        )
        return False
    config = load_resolved(release)
    release_workflow_steps = [
        step
        for step in config["steps"]
        if step["check"]["type"] == WORKFLOW_RUN_CHECK_TYPE
        and step["check"].get("channel") == "release"
    ]
    if tagged_only and not release_workflow_steps:
        return True

    tagged = (
        github_get(f"repos/pytorch/pytorch/git/ref/tags/v{release}", allow_404=True)
        is not None
    )
    if tagged_only and not tagged:
        return True

    replace_legacy_results = set()
    if tagged:
        if not release_workflow_steps:
            return True
        events = (
            release_step_events(release)
            if os.environ.get("CLICKHOUSE_ENDPOINT")
            else {}
        )
        states = {key: event["status"] for key, event in events.items()}
        if release_outcome(config, states) == "Cancelled":
            return True
        steps = []
        for step in release_workflow_steps:
            saved = events.get((step["id"], ""), {})
            if saved.get("status") == "done":
                if saved.get("check_type") == WORKFLOW_RUN_CHECK_TYPE:
                    continue
                replace_legacy_results.add(step["id"])
            steps.append(step)
        if not steps:
            return True
        config = {**config, "steps": steps}
    types = {s["check"]["type"] for s in config["steps"]}
    before_cut = bool(types & {CHECK_TYPE, VIABLE_STRICT_CHECK_TYPE})
    workflow_steps = [
        {
            **step,
            "check": resolved_workflow_check(step["check"], config["branch"]),
        }
        for step in config["steps"]
        if step["check"]["type"] == WORKFLOW_RUN_CHECK_TYPE
    ]
    workflow_checks = bool(workflow_steps)
    workflow_needs_branch_cut = any(
        step.get("window", {}).get("opens") == "branch_cut" for step in workflow_steps
    )
    if not (
        before_cut
        or RC_CHECK_TYPE in types
        or RC_VALIDATION_CHECK_TYPE in types
        or DOCS_CHECK_TYPE in types
        or workflow_checks
    ):
        print(
            f"{release} has no nightly, viable/strict, release candidate, docs or workflow step"
        )
        return True
    branch_cut = tagged or (
        (before_cut or workflow_needs_branch_cut)
        and branch_exists("pytorch/pytorch", config["branch"])
    )
    if before_cut and branch_cut:
        print(f"{release}: {config['branch']} is cut, the last nightly result stands")
        before_cut = False

    def result_for(repo: str, branch: str) -> Tuple[str, str, str, Dict[str, Any]]:
        # the nightly is the same for every release: read it once
        if (repo, branch) not in results:
            results[(repo, branch)] = nightly_result(
                repo,
                branch,
                nightly_runs(repo, branch),
                lambda run: run_jobs(repo, run),
            )
        return results[(repo, branch)]

    def viable_strict_for(
        check: Dict[str, Any],
    ) -> Tuple[str, str, str, Dict[str, Any]]:
        key = (check["repo"], check["branch"], check["base"], check["max_hours"])
        if key not in lag_results:
            lag_results[key] = viable_strict_result(
                check["repo"],
                check["branch"],
                check["base"],
                check["max_hours"],
                lambda branch: branch_head(check["repo"], branch),
            )
        return lag_results[key]

    # Only the newest release candidate is shown on the board: older ones are not looked
    # up, because their binary jobs are the slowest pages to fetch.
    candidate_cache: Dict[Tuple[str, str], Optional[Dict[str, Any]]] = {}
    jobs_cache: Dict[int, List[Dict[str, Any]]] = {}

    def candidate_jobs(repo: str, run: Dict[str, Any]) -> List[Dict[str, Any]]:
        if run["id"] not in jobs_cache:
            jobs_cache[run["id"]] = run_jobs(repo, run)
        return jobs_cache[run["id"]]

    def newest_candidate(repo: str, version: str) -> Optional[Dict[str, Any]]:
        key = (repo, version)
        if key not in candidate_cache:
            found = latest_rc(repo, version)
            if found is None:
                candidate_cache[key] = None
            else:
                rc, tag, sha = found
                runs = rc_runs(repo, tag, sha)
                result = nightly_result(
                    repo,
                    tag,
                    runs,
                    lambda run: [
                        job
                        for job in candidate_jobs(repo, run)
                        if not is_validation_job(job)
                    ],
                    f"https://hud.pytorch.org/hud/{repo}/"
                    f"{quote(config['branch'], safe='')}/1?per_page=50",
                )
                result[3]["rc"] = rc
                candidate_cache[key] = {
                    "rc": rc,
                    "tag": tag,
                    "sha": sha,
                    "runs": runs,
                    "result": result,
                }
        return candidate_cache[key]

    def rc_for(
        repo: str, version: str
    ) -> Optional[Tuple[str, Tuple[str, str, str, Dict[str, Any]]]]:
        latest = newest_candidate(repo, version)
        if latest is None:
            print(f"{release}: no release candidate tag yet")
            return None
        return latest["rc"], latest["result"]

    def rc_validation_for(
        check: Dict[str, Any],
    ) -> Optional[Tuple[str, Tuple[str, str, str, Dict[str, Any]]]]:
        latest = newest_candidate(check["repo"], release)
        if latest is None:
            return None
        manual_runs = []
        if check.get("manual_workflow"):
            check = {
                **check,
                "manual_ref": check["manual_ref"].replace("{branch}", config["branch"]),
            }
            manual_runs = workflow_runs_for(
                {
                    "repo": check["manual_repo"],
                    "workflow": check["manual_workflow"],
                    "ref": check["manual_ref"],
                }
            )
        result = rc_validation_result(
            check,
            latest["tag"],
            latest["runs"],
            lambda run: candidate_jobs(check["repo"], run),
            manual_runs,
            f"https://hud.pytorch.org/hud/{check['repo']}/"
            f"{quote(config['branch'], safe='')}/1?per_page=50",
        )
        result[3]["rc"] = latest["rc"]
        return latest["rc"], result

    def docs_for(
        check: Dict[str, Any],
    ) -> Optional[Tuple[str, Tuple[str, str, str, Dict[str, Any]]]]:
        latest = newest_candidate(check["repo"], release)
        if latest is None:
            return None
        docs_path = fill_step_template(check["docs_path"], release, config["branch"])
        check = {**check, "docs_path": docs_path}
        runs = docs_runs(check["repo"], check["workflow"], latest["sha"])
        published = docs_published(
            check["docs_repo"], check["docs_branch"], check["docs_path"]
        )
        return latest["rc"], docs_build_result(check, latest["tag"], runs, published)

    workflow_cache: Dict[Tuple[str, str, str], List[Dict[str, Any]]] = {}

    def workflow_runs_for(check: Dict[str, Any]) -> List[Dict[str, Any]]:
        key = (check["repo"], check["workflow"], check["ref"])
        if key not in workflow_cache:
            workflow_cache[key] = workflow_runs(*key)
        return workflow_cache[key]

    run_id, run_url = workflow_run_info()
    common = (
        os.environ.get("GITHUB_SHA", "0" * 40),
        run_id,
        run_url,
        datetime.now(timezone.utc),
    )
    rows = []
    if before_cut:
        rows = nightly_step_rows(
            release, config, result_for, *common
        ) + viable_strict_step_rows(release, config, viable_strict_for, *common)
    rows += rc_step_rows(release, config, rc_for, *common)
    rows += rc_validation_step_rows(release, config, rc_validation_for, *common)
    rows += docs_step_rows(release, config, docs_for, *common)
    if workflow_checks:
        workflow_config = {**config, "steps": workflow_steps}
        latest = (
            newest_candidate("pytorch/pytorch", release)
            if any(step.get("rc_scoped") for step in workflow_steps)
            else None
        )
        rows += workflow_step_rows(
            release,
            workflow_config,
            [latest] if latest else [],
            workflow_runs_for,
            branch_cut,
            tagged,
            *common,
        )
    if tagged:
        # Replace a legacy green result with pending evidence once. Later scans
        # only need to write when there is a qualifying run.
        rows = [
            row
            for row in rows
            if row["status"] != "todo" or row["step_id"] in replace_legacy_results
        ]
    summary_rows.extend(rows)
    for row in rows:
        rc = f" {row['rc']}" if row["rc"] else ""
        print(f"step {row['step_id']}{rc}: {row['status']}: {row['evidence_text']}")
    if write and rows:
        insert_clickhouse_rows("misc.release_event", rows)
        print(f"Inserted {len(rows)} rows into misc.release_event")
    return True


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--release",
        action="append",
        help="a release to scan (X.Y.Z); repeatable. Default: releases in flight and "
        "unfinished release-channel validation after tagging",
    )
    parser.add_argument(
        "--write-to-clickhouse",
        action="store_true",
        help="record the steps in misc.release_event (CLICKHOUSE_ENDPOINT, "
        "CLICKHOUSE_USERNAME and CLICKHOUSE_PASSWORD)",
    )
    args = parser.parse_args(argv)

    from torchci.release_portal_config import RELEASES_DIR

    releases = args.release or releases_in_flight()
    # Tagged releases may have closed milestones. Check existing 4.1 state before
    # looking for new workflow evidence on any release outside the in-flight scan.
    tagged_candidates = (
        [
            path.stem
            for path in sorted(RELEASES_DIR.glob("*.yml"))
            if path.stem not in releases
        ]
        if not args.release
        else []
    )
    print(f"Releases in flight: {', '.join(releases) if releases else 'none'}")
    ok = True
    results: Dict[Tuple[str, str], Tuple[str, str, str, Dict[str, Any]]] = {}
    lag_results: Dict[Tuple[Any, ...], Tuple[str, str, str, Dict[str, Any]]] = {}
    summary_rows: List[Dict[str, Any]] = []
    for release in releases + tagged_candidates:
        print(f"::group::{release}")
        try:
            ok = (
                scan_release(
                    release,
                    args.write_to_clickhouse,
                    results,
                    lag_results,
                    summary_rows,
                    tagged_only=release in tagged_candidates,
                )
                and ok
            )
        except Exception as err:
            print(f"::error::{release}: {err}")
            ok = False
        finally:
            print("::endgroup::")
    write_step_summary(
        "Nightly binaries, viable/strict, release candidate binaries and docs, and workflow runs",
        summary_rows,
        args.write_to_clickhouse,
        failed_job_lines(summary_rows),
    )
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
