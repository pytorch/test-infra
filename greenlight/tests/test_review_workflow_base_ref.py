"""Pins how the reviewer workflow hands the record job the base its review diffed against.

``greenlight verdict --base-ref`` compares the reviewed base with the live one on a ``safety: gate`` repo, and a gate
LAND without it fails. The value is computed once, by the review job's diff step, and travels as a job output into
the record job's verdict call; nothing at run time links the two ends, so these tests do.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from greenlight import cli

ROOT = Path(__file__).resolve().parents[2]
_WORKFLOW = ROOT / ".github" / "workflows" / "greenlight-pr-review.yml"
_JOBS: dict[str, Any] = yaml.safe_load(_WORKFLOW.read_text())["jobs"]
_DIFF_STEP = "Produce PR diff pinned to head_sha"
_RECORD_STEP = "Record verdict"


def _step(job: str, name: str) -> dict[str, Any]:
    [step] = [step for step in _JOBS[job]["steps"] if step.get("name") == name]
    assert isinstance(step, dict)
    return step


def test_the_diff_step_writes_the_validated_base_ref_to_its_outputs():
    step = _step("review", _DIFF_STEP)
    run = step["run"]

    assert step["id"] == "diff"
    assert 'echo "base_ref=$base_ref" >>"$GITHUB_OUTPUT"' in run
    assert run.index("exit 1") < run.index("$GITHUB_OUTPUT")


def test_the_review_job_exposes_the_diff_steps_base_ref():
    assert _JOBS["review"]["outputs"] == {"base_ref": "${{ steps.diff.outputs.base_ref }}"}


def test_the_record_job_passes_the_review_jobs_base_ref_to_the_verdict_through_the_environment():
    step = _step("record", _RECORD_STEP)

    assert step["env"]["BASE_REF"] == "${{ needs.review.outputs.base_ref }}"
    assert '--base-ref "$BASE_REF"' in step["run"]
    assert "${{" not in step["run"]
    assert "review" in _JOBS["record"]["needs"]


def test_only_the_verdict_call_that_records_a_land_or_no_land_passes_a_base_ref():
    calls = [
        (job, step["name"])
        for job, spec in _JOBS.items()
        for step in spec["steps"]
        if "greenlight verdict" in step.get("run", "") and "--base-ref" in step["run"]
    ]

    assert calls == [("record", _RECORD_STEP)]


def test_the_verdict_cli_accepts_the_names_the_diff_step_lets_through():
    parser = cli.build_parser()
    for name in ("main", "alice/part-1", "release/2.10", "gh/user/1/base"):
        args = parser.parse_args(["verdict", "--pr", "1", "--head-sha", "a" * 40, "--base-ref", name])
        assert args.base_ref == name
