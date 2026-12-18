"""Pins how the reviewer workflow validates the repo, PR and head SHA it reviews before using them.

Every job runs ``greenlight target`` before it mints a token or checks anything out: announce_start
and review with ``--strict``, record offline against the review job's outputs when it has them,
else announce_start's, else strictly. The step takes the dispatch inputs only through ``env:``;
every later step reads the reviewed repo, PR and head SHA only from its outputs, and no ``run:``
script interpolates an expression. The App tokens are scoped to the validated repo, the review job
checks out only it, and pytorch/pytorch keeps its concurrency group while other repos get one keyed
by their name.
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
from typing import TYPE_CHECKING, Any, NamedTuple

import pytest
import yaml

from tests.review_workflow import (
    BASH,
    DOC,
    JOBS,
    TOKEN_ACTION,
    WORKFLOW,
    job_steps,
    step_field,
    step_label,
    triggers,
)

if TYPE_CHECKING:
    from pathlib import Path

_TARGET_STEP_ID = "target"
_TARGET_CALL = "uv run --project greenlight greenlight target"
_TARGET_GITHUB_OUTPUT = '--github-output "$GITHUB_OUTPUT"'
_TARGET_OUTPUTS = frozenset({"repo", "owner", "name", "pr_number", "head_sha", "checkout", "drci_poke"})
_TARGET_REF_RE = re.compile(r"steps\.target\.(?:outputs|outcome)")
_TARGET_OUTPUT_RE = re.compile(r"steps\.target\.outputs\.([A-Za-z0-9_-]+)")
_NEEDS_OUTPUT_RE = re.compile(r"needs\.([A-Za-z0-9_-]+)\.outputs\.([A-Za-z0-9_-]+)")
_TARGET_INPUT_RE = re.compile(r"\binputs\.(?:repo|pr_number|head_sha)\b")
_GITHUB_TOKEN = "${{ secrets.GITHUB_TOKEN }}"
_APP_TOKEN = "${{ steps.app-token.outputs.token }}"
_GREENLIGHT_TOKEN_ENV = "PYTORCH_GREENLIGHT_GITHUB_TOKEN"
_STRICT_JOBS = ("announce_start", "review")
_MINTING_JOBS = ("announce_start", "record")
_TARGET_INPUT_ENV = {
    "INPUT_REPO": "${{ github.event.inputs.repo }}",
    "INPUT_PR_NUMBER": "${{ github.event.inputs.pr_number }}",
    "INPUT_HEAD_SHA": "${{ github.event.inputs.head_sha }}",
}
_EXPORTED_OUTPUTS = {"repo": "${{ steps.target.outputs.repo }}", "drci_poke": "${{ steps.target.outputs.drci_poke }}"}
_EXPORTING_JOBS = ("announce_start", "review")
_RECORD_MINT_GATE = "always() && steps.target.outcome == 'success'"
_CONCURRENCY_GROUP = (
    "${{ (github.event.inputs.repo == '' || github.event.inputs.repo == 'pytorch/pytorch') && "
    "format('greenlight-pr-review-{0}', github.event.inputs.pr_number) || "
    "format('greenlight-pr-review-{0}:{1}', github.event.inputs.repo, github.event.inputs.pr_number) }}"
)
_CHECKOUT_ACTION = "actions/checkout@"
_REVIEWED_CHECKOUT = {
    "repository": "${{ steps.target.outputs.repo }}",
    "ref": "${{ steps.target.outputs.head_sha }}",
    "path": "${{ steps.target.outputs.checkout }}",
    "fetch-depth": 1,
    "persist-credentials": False,
}
_TRUSTED_CHECKOUT = {
    "repository": "${{ steps.target.outputs.repo }}",
    "ref": "main",
    "path": "trusted-main-skills",
    "sparse-checkout": ".claude/skills\n.github/greenlight\n",
    "fetch-depth": 1,
    "persist-credentials": False,
}
_PRIMARY_REPO = "pytorch/pytorch"


def _target_drift(detail: str) -> str:
    return f"{WORKFLOW} drifted from the review-target contract: {detail}"


def _text(value: Any) -> str:
    return yaml.safe_dump(value, sort_keys=True)


def _target_index(job: str) -> int:
    hits = [i for i, step in enumerate(job_steps(job)) if step_field(step, "id") == _TARGET_STEP_ID]
    assert len(hits) == 1, _target_drift(f"job {job} has {len(hits)} steps with id {_TARGET_STEP_ID}, expected one.")
    return hits[0]


def _target_step(job: str) -> dict[str, Any]:
    return job_steps(job)[_target_index(job)]


def _mint_index(job: str) -> int:
    hits = [i for i, step in enumerate(job_steps(job)) if step_field(step, "uses").startswith(TOKEN_ACTION)]
    assert len(hits) == 1, _target_drift(f"job {job} has {len(hits)} `{TOKEN_ACTION}` steps, expected one.")
    return hits[0]


def test_repo_input_is_optional_and_empty_means_pytorch() -> None:
    declared = triggers()["workflow_dispatch"]["inputs"]["repo"]
    assert declared == {
        "description": "Repository to review as owner/name (empty = pytorch/pytorch)",
        "required": False,
        "default": "",
        "type": "string",
    }, _target_drift(f"the `repo` input is declared as {declared}. dispatch.py omits it for pytorch/pytorch.")


def test_concurrency_group_keeps_pytorch_and_keys_other_repos() -> None:
    assert DOC["concurrency"] == {"group": _CONCURRENCY_GROUP, "cancel-in-progress": True}, _target_drift(
        f"the concurrency block is {DOC['concurrency']}. pytorch/pytorch, named or empty, keeps "
        f"greenlight-pr-review-<pr>; every other repo must carry its name, or equal PR numbers in two repos "
        f"cancel each other's reviews."
    )


def test_run_name_names_the_repo_and_pr() -> None:
    expected = (
        "GreenLight review ${{ github.event.inputs.repo || 'pytorch/pytorch' }}#${{ github.event.inputs.pr_number }}"
    )
    assert DOC.get("run-name") == expected, _target_drift(
        f"run-name is {DOC.get('run-name')!r}; it must name the reviewed repo (pytorch/pytorch when empty) and PR."
    )


@pytest.mark.parametrize("job", sorted(JOBS))
def test_every_job_validates_the_target_through_env_before_anything_uses_it(job: str) -> None:
    steps = job_steps(job)
    index = _target_index(job)
    step = steps[index]
    run = step_field(step, "run")
    for expected in (_TARGET_CALL, _TARGET_GITHUB_OUTPUT):
        assert expected in run, _target_drift(f"job {job}'s target step runs {run!r}, which lacks `{expected}`.")
    assert "if" not in step, _target_drift(f"job {job}'s target step carries `if: {step.get('if')}`.")
    env = step.get("env", {})
    assert {key: env.get(key) for key in _TARGET_INPUT_ENV} == _TARGET_INPUT_ENV, _target_drift(
        f"job {job}'s target step reads the dispatch inputs as {env}, not {_TARGET_INPUT_ENV}."
    )
    for before in steps[:index]:
        label = step_label(job, before)
        assert not _TARGET_REF_RE.search(_text(before)), _target_drift(f"{label} reads the target before it exists.")
        assert not step_field(before, "uses").startswith(TOKEN_ACTION), _target_drift(
            f"{label} mints before validation."
        )
        if step_field(before, "uses").startswith(_CHECKOUT_ACTION):
            assert "repository" not in before.get("with", {}), _target_drift(f"{label} checks out before validation.")


@pytest.mark.parametrize("job", _STRICT_JOBS)
def test_strict_jobs_validate_with_the_read_only_job_token(job: str) -> None:
    step = _target_step(job)
    run = step_field(step, "run")
    assert "--strict" in run, _target_drift(f"job {job} validates with {run!r}.")
    assert "--offline" not in run, _target_drift(f"job {job} validates with {run!r}.")
    assert step["env"].get(_GREENLIGHT_TOKEN_ENV) == _GITHUB_TOKEN, _target_drift(
        f"job {job}'s target step sets {_GREENLIGHT_TOKEN_ENV} to {step['env'].get(_GREENLIGHT_TOKEN_ENV)!r}; the "
        f"strict read of another repo's identity and config must use the job's read-only {_GITHUB_TOKEN}."
    )


def test_only_the_target_steps_hand_greenlight_the_job_token() -> None:
    expected = {True: _GITHUB_TOKEN, False: _APP_TOKEN}
    wrong = sorted(
        f"{step_label(job, step)}: {step['env'][_GREENLIGHT_TOKEN_ENV]!r}"
        for job in JOBS
        for step in job_steps(job)
        if _GREENLIGHT_TOKEN_ENV in step.get("env", {})
        and step["env"][_GREENLIGHT_TOKEN_ENV] != expected[step_field(step, "id") == _TARGET_STEP_ID]
    )
    assert not wrong, _target_drift(f"these steps hand greenlight an unexpected token: {wrong}")


@pytest.mark.parametrize("job", _MINTING_JOBS)
def test_app_token_is_minted_after_the_target_step(job: str) -> None:
    assert _target_index(job) < _mint_index(job), _target_drift(f"job {job} mints its App token before validation.")


def test_review_job_holds_no_app_token() -> None:
    minting = [step_label("review", s) for s in job_steps("review") if step_field(s, "uses").startswith(TOKEN_ACTION)]
    assert not minting, _target_drift(f"the model's job mints an App token: {minting}")


def test_record_mints_only_after_a_successful_validation() -> None:
    step = job_steps("record")[_mint_index("record")]
    assert step_field(step, "if") == _RECORD_MINT_GATE, _target_drift(
        f"record's mint runs on `if: {step.get('if')}`, not `{_RECORD_MINT_GATE}`. An empty `repositories` "
        f"mints a token for every repo of the installation."
    )


def test_review_checks_out_only_the_validated_repo() -> None:
    steps = job_steps("review")
    checkouts = [
        (i, step["with"])
        for i, step in enumerate(steps)
        if step_field(step, "uses").startswith(_CHECKOUT_ACTION) and "repository" in step.get("with", {})
    ]
    assert [inputs for _, inputs in checkouts] == [_REVIEWED_CHECKOUT, _TRUSTED_CHECKOUT], _target_drift(
        f"the review job checks out {[inputs for _, inputs in checkouts]}."
    )
    assert all(i > _target_index("review") for i, _ in checkouts), _target_drift("a checkout precedes validation.")


@pytest.mark.parametrize("job", _EXPORTING_JOBS)
def test_job_exports_the_validated_target(job: str) -> None:
    outputs = JOBS[job].get("outputs") or {}
    exported = {key: outputs.get(key) for key in _EXPORTED_OUTPUTS}
    assert exported == _EXPORTED_OUTPUTS, _target_drift(f"job {job} exports {outputs}, not {_EXPORTED_OUTPUTS}.")


def test_every_target_output_read_is_one_the_target_step_writes() -> None:
    text = _text(JOBS)
    unknown = sorted(set(_TARGET_OUTPUT_RE.findall(text)) - _TARGET_OUTPUTS)
    assert not unknown, _target_drift(f"steps read target outputs it never writes: {unknown}")
    unexported = sorted(
        f"{job}.{output}"
        for job, output in set(_NEEDS_OUTPUT_RE.findall(text))
        if output not in JOBS.get(job, {}).get("outputs", {})
    )
    assert not unexported, _target_drift(f"steps read job outputs no job exports: {unexported}")


def test_dispatch_inputs_reach_only_the_target_steps() -> None:
    leaks = sorted(
        step_label(job, step)
        for job in JOBS
        for step in job_steps(job)
        if step_field(step, "id") != _TARGET_STEP_ID and _TARGET_INPUT_RE.search(_text(step))
    )
    leaks += sorted(f"job {job} env" for job in JOBS if _TARGET_INPUT_RE.search(_text(JOBS[job].get("env", {}))))
    assert not leaks, _target_drift(f"these read the raw repo, pr_number or head_sha input: {leaks}")


def test_no_run_script_interpolates_an_expression() -> None:
    interpolated = sorted(
        step_label(job, step) for job in JOBS for step in job_steps(job) if "${{" in step_field(step, "run")
    )
    assert not interpolated, _target_drift(
        f"these `run:` scripts interpolate an expression into shell source: {interpolated}. Pass it through `env:`."
    )


def test_no_step_names_pytorch_pytorch() -> None:
    literal = sorted(
        f"{step_label(job, step)} {key}"
        for job in JOBS
        for step in job_steps(job)
        for key in ("run", "with", "env")
        if _PRIMARY_REPO in _text(step.get(key, ""))
    )
    assert not literal, _target_drift(f"these steps hardcode {_PRIMARY_REPO} instead of the target: {literal}")


_GH_TARGET_ENV = {
    "REPO": "${{ steps.target.outputs.repo }}",
    "PR_NUMBER": "${{ steps.target.outputs.pr_number }}",
}
_GRAPHQL_REPOSITORY = "repository(owner: $owner, name: $name)"
_GRAPHQL_VARIABLES = '-f owner="$OWNER" -f name="$NAME"'


def test_every_gh_call_reads_the_validated_target() -> None:
    gh_steps = [(job, step) for job in JOBS for step in job_steps(job) if "gh pr view" in step_field(step, "run")]
    assert gh_steps, _target_drift("no step reads the PR with `gh pr view`.")
    wrong = sorted(
        step_label(job, step)
        for job, step in gh_steps
        if {key: step.get("env", {}).get(key) for key in _GH_TARGET_ENV} != _GH_TARGET_ENV
        or '--repo "$REPO"' not in step_field(step, "run")
    )
    assert not wrong, _target_drift(f"these steps read a PR other than the validated target's: {wrong}")
    graphql = [(job, step) for job, step in gh_steps if "gh api graphql" in step_field(step, "run")]
    assert len(graphql) == 1, _target_drift(f"expected one GraphQL stack query, found {len(graphql)}.")
    step = graphql[0][1]
    assert (step["env"].get("OWNER"), step["env"].get("NAME")) == (
        "${{ steps.target.outputs.owner }}",
        "${{ steps.target.outputs.name }}",
    ), _target_drift(f"the stack query reads owner and name from {step['env']}.")
    run = step_field(step, "run")
    for expected in (_GRAPHQL_REPOSITORY, _GRAPHQL_VARIABLES):
        assert expected in run, _target_drift(f"the stack query does not take the repository through `{expected}`.")


class _TargetRun(NamedTuple):
    returncode: int
    argv: list[str]


def _run_record_target(tmp_path: Path, review: tuple[str, str], announce: tuple[str, str] = ("", "")) -> _TargetRun:
    """Run record's target step, given each job's exported ``(repo, drci_poke)``, with a ``uv`` that
    records its arguments, one per line."""
    shim = tmp_path / "shim"
    shim.mkdir()
    argv_path = tmp_path / "argv"
    uv = shim / "uv"
    uv.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" >{shlex.quote(str(argv_path))}\n', encoding="utf-8")
    uv.chmod(0o755)
    env = {
        "PATH": f"{shim}{os.pathsep}{os.environ['PATH']}",
        "GITHUB_OUTPUT": str(tmp_path / "github-output"),
        "INPUT_REPO": "pytorch/test-infra",
        "INPUT_PR_NUMBER": "5",
        "INPUT_HEAD_SHA": "b" * 40,
        "REVIEW_REPO": review[0],
        "REVIEW_DRCI_POKE": review[1],
        "ANNOUNCE_REPO": announce[0],
        "ANNOUNCE_DRCI_POKE": announce[1],
    }
    script = tmp_path / "target.sh"
    script.write_text(step_field(_target_step("record"), "run"), encoding="utf-8")
    result = subprocess.run(  # noqa: S603
        [BASH, "-e", str(script)], capture_output=True, text=True, check=False, env=env
    )
    return _TargetRun(result.returncode, argv_path.read_text(encoding="utf-8").splitlines())


_RECORD_TARGET_TAIL = ("--pr", "5", "--head-sha", "b" * 40, "--github-output")


def test_record_target_reads_the_review_then_the_announce_outputs() -> None:
    env = _target_step("record")["env"]
    read = {key: env.get(key) for key in ("REVIEW_REPO", "REVIEW_DRCI_POKE", "ANNOUNCE_REPO", "ANNOUNCE_DRCI_POKE")}
    assert read == {
        "REVIEW_REPO": "${{ needs.review.outputs.repo }}",
        "REVIEW_DRCI_POKE": "${{ needs.review.outputs.drci_poke }}",
        "ANNOUNCE_REPO": "${{ needs.announce_start.outputs.repo }}",
        "ANNOUNCE_DRCI_POKE": "${{ needs.announce_start.outputs.drci_poke }}",
    }, _target_drift(f"record's target step reads {env}.")
    assert env.get(_GREENLIGHT_TOKEN_ENV) == _GITHUB_TOKEN, _target_drift("record's strict fallback has no token.")
    assert JOBS["record"]["needs"] == ["announce_start", "review"], _target_drift("record no longer needs both jobs.")


def _offline_argv(tmp_path: Path, repo: str, drci_poke: str) -> list[str]:
    target = ["--repo", "pytorch/test-infra", "--review-repo", repo, "--drci-poke", drci_poke]
    rest = [*_RECORD_TARGET_TAIL, str(tmp_path / "github-output")]
    return [*_TARGET_CALL.split()[1:], "--offline", *target, *rest]


def test_record_target_rechecks_the_review_offline(tmp_path: Path) -> None:
    run = _run_record_target(tmp_path, ("pytorch/test-infra", "false"), ("pytorch/announced", "true"))
    assert run.returncode == 0
    assert run.argv == _offline_argv(tmp_path, "pytorch/test-infra", "false")


def test_record_target_rechecks_announce_start_offline_without_a_review(tmp_path: Path) -> None:
    run = _run_record_target(tmp_path, ("", ""), ("pytorch/test-infra", "false"))
    assert run.returncode == 0
    assert run.argv == _offline_argv(tmp_path, "pytorch/test-infra", "false")


def test_record_target_validates_strictly_without_a_review_or_announce(tmp_path: Path) -> None:
    run = _run_record_target(tmp_path, ("", ""))
    assert run.returncode == 0
    rest = [*_RECORD_TARGET_TAIL, str(tmp_path / "github-output")]
    assert run.argv == [*_TARGET_CALL.split()[1:], "--strict", "--repo", "pytorch/test-infra", *rest]
