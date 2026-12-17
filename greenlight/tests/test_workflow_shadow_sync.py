"""Pins the shadow wiring in the reviewer workflow, which nothing at run time holds together.

``greenlight verdict`` takes ``--shadow`` as a bare flag, so leaving it off means ``shadow=False``
and nothing fails. The terminal verdict ORs ``request.shadow`` with its own ``has_eligible_author``
check, but that catches a forgotten flag only for a PR that check finds ineligible: for an eligible
one, the flag alone withholds the approval. The three marker calls take
``request.shadow`` verbatim -- deliberately, since deriving a marker fail-closed would hide a trusted
author's in-flight review from a reader that filters shadow out. A marker written without the flag
therefore records a shadow PR as an ordinary one, and Dr. CI renders it: greenlight state shown on
a PR whose evaluation carries no authority. So every one of the four call sites is pinned.

The four call sites in ``.github/workflows/greenlight-pr-review.yml`` are separate shell bodies
with nothing linking them, and one added later inherits the same silent default. These tests are
that link -- they fail when a verdict call, a per-job validation step, or a Dr. CI poke guard
stops matching the others.

The workflow's own end of the wire is pinned against ``greenlight.dispatch``: the literals its
validator branches on are probed out of ``dispatch_review`` rather than restated here, because a
validator that accepts spellings the dispatcher never sends aborts every real run.

The App tokens those jobs mint are pinned as well. The terminal verdict's lookup needs the record
token to read the repo's merge rules and expand their teams, and the in-flight marker's needs the
announce_start token to read the repo's GreenLight config; a token that writes pull requests gets
nothing beyond that, and no repository beyond the one ``greenlight target`` validated.
"""

from __future__ import annotations

import re
from typing import Any

import pytest

from greenlight import cli, dispatch
from tests.review_workflow import (
    JOBS,
    TOKEN_ACTION,
    WORKFLOW,
    job_steps,
    run_invocations,
    step_field,
    step_label,
    triggers,
)

_DISPATCH = "greenlight/src/greenlight/dispatch.py"

_VERDICT_CALL = "greenlight verdict"
_POKE_CALL = "greenlight drci-poke"
_SHADOW_FLAG = "SHADOW_FLAG"
# `--shadow` is a bare flag, so the false case must pass NO argument, and only the `:+` form
# expands to nothing. `--shadow "$SHADOW_FLAG"` passes an empty option-argument and a bare
# `"$SHADOW_FLAG"` passes an empty positional; both reach the CLI and both fail there.
_SHADOW_EXPANSION = f'${{{_SHADOW_FLAG}:+"${_SHADOW_FLAG}"}}'
_SHADOW_INPUT = "${{ github.event.inputs.shadow }}"
_POKE_GUARD = "github.event.inputs.shadow != 'true'"
_DRCI_POKE_GATE = "steps.target.outputs.drci_poke == 'true'"

_CASE_FALLBACK_ARM = "*"
_CASE_RE = re.compile(r'case\s+"\$SHADOW"\s+in\b(.*?)\besac\b', re.DOTALL)
_CASE_ARM_RE = re.compile(r"^[^\S\n]*([^)\s]+)\)", re.MULTILINE)
_NONZERO_EXIT_RE = re.compile(r"\bexit\s+[1-9]\d*\b")
_SHADOW_ASSIGNMENT_RE = re.compile(rf'{_SHADOW_FLAG}=([^"]*)"')

# announce_start writes the in-flight marker; record writes the terminal verdict and both the
# cancelled and failed markers. The review job runs the model and writes no state row at all.
_ROW_WRITING_JOBS = ("announce_start", "record")
_VERDICT_CALL_SITES = 4
_POKE_CALL_SITES = 2


def _drift(detail: str) -> str:
    return f"{WORKFLOW} drifted from the shadow contract: {detail}"


def _writes_shadow_flag(step: dict[str, Any]) -> bool:
    run = step_field(step, "run")
    return f"{_SHADOW_FLAG}=" in run and "$GITHUB_ENV" in run


def _validator(job: str) -> dict[str, Any]:
    validators = [step for step in job_steps(job) if _writes_shadow_flag(step)]
    assert len(validators) == 1, _drift(
        f"job {job} has {len(validators)} steps writing {_SHADOW_FLAG} to $GITHUB_ENV, expected exactly one."
    )
    return validators[0]


def _case_arms(job: str) -> dict[str, str]:
    """The validator's ``case "$SHADOW"`` arms, mapped from pattern to the body it guards."""
    match = _CASE_RE.search(step_field(_validator(job), "run"))
    assert match is not None, _drift(f'job {job} validates $SHADOW without a `case "$SHADOW" in ... esac`.')
    body = match.group(1)
    hits = list(_CASE_ARM_RE.finditer(body))
    assert hits, _drift(f"job {job} has a `case` on $SHADOW with no arms.")
    arms = {
        hit.group(1): body[hit.end() : hits[index + 1].start() if index + 1 < len(hits) else len(body)]
        for index, hit in enumerate(hits)
    }
    patterns = [hit.group(1) for hit in hits]
    assert len(arms) == len(hits), _drift(f"job {job} repeats a `case` pattern on $SHADOW: {patterns}")
    return arms


class _CapturingDispatchClient:
    """Minimal ``workflow_dispatch`` sink: records the ``inputs`` payload and dispatches nothing."""

    def __init__(self) -> None:
        self.inputs: dict[str, str] = {}

    def get_repo(self, full_name_or_id: str) -> _CapturingDispatchClient:
        return self

    def get_workflow(self, id_or_file_name: str) -> _CapturingDispatchClient:
        return self

    def create_dispatch(self, ref: str, inputs: dict[str, str], throw: bool) -> bool:
        self.inputs = inputs
        return True


def _dispatched_shadow_literals() -> dict[bool, str]:
    """The ``shadow`` input literal ``dispatch_review`` puts on the wire, per cohort."""
    literals = {}
    for shadow in (True, False):
        sink = _CapturingDispatchClient()
        dispatch.dispatch_review(sink, 1, "b" * 40, "a" * 64, shadow=shadow)
        literals[shadow] = sink.inputs["shadow"]
    assert len(set(literals.values())) == 2, f"{_DISPATCH} sends one literal for both cohorts: {literals}"
    return literals


def _parsed_shadow(assigned: str) -> bool:
    """What ``greenlight verdict`` makes of a ``SHADOW_FLAG`` holding ``assigned``."""
    argv = ["verdict", "--pr", "1", "--head-sha", "b" * 40]
    # `${SHADOW_FLAG:+"$SHADOW_FLAG"}` contributes one argument when the value is non-empty and none
    # at all when it is empty; reproduce exactly that rather than the shape of the assignment.
    if assigned:
        argv.append(assigned)
    try:
        return bool(cli.build_parser().parse_args(argv).shadow)
    except SystemExit as exc:
        raise AssertionError(_drift(f"the verdict CLI rejects `{assigned}` outright.")) from exc


def test_every_verdict_call_site_passes_shadow() -> None:
    unwired = sorted(
        step_label(job, step)
        for job, step in run_invocations(_VERDICT_CALL)
        if _SHADOW_EXPANSION not in step_field(step, "run")
    )
    assert not unwired, _drift(
        f"these `{_VERDICT_CALL}` steps do not pass shadow as `{_SHADOW_EXPANSION}`: {unwired}. Merely "
        f"naming {_SHADOW_FLAG} is not enough -- the flag is a bare one, so the false case must expand to "
        f"no argument at all, and any other form either passes an empty argument the CLI rejects or "
        f"records the row as non-shadow, which Dr. CI renders and the merge gate honours."
    )


def test_verdict_call_site_count_is_pinned() -> None:
    found = sorted(step_label(job, step) for job, step in run_invocations(_VERDICT_CALL))
    assert len(found) == _VERDICT_CALL_SITES, _drift(
        f"expected {_VERDICT_CALL_SITES} `{_VERDICT_CALL}` steps, found {len(found)}: {found}. "
        f"Wire the new one for shadow and raise the pin, or drop the stale one and lower it."
    )


@pytest.mark.parametrize("job", _ROW_WRITING_JOBS)
def test_row_writing_job_reads_the_shadow_input(job: str) -> None:
    env = JOBS[job].get("env", {})
    assert env.get("SHADOW") == _SHADOW_INPUT, _drift(
        f"job {job} sets SHADOW to {env.get('SHADOW')!r} rather than {_SHADOW_INPUT}. Reading the input "
        f"through a job-level env var is what keeps the raw expression out of every `run:` body."
    )


@pytest.mark.parametrize("job", _ROW_WRITING_JOBS)
def test_row_writing_job_validates_shadow_before_every_verdict_call(job: str) -> None:
    steps = job_steps(job)
    validators = [i for i, step in enumerate(steps) if _writes_shadow_flag(step)]
    callers = [i for i, step in enumerate(steps) if _VERDICT_CALL in step_field(step, "run")]
    assert validators, _drift(f"job {job} has no step writing {_SHADOW_FLAG} to $GITHUB_ENV.")
    assert callers, _drift(f"job {job} makes no `{_VERDICT_CALL}` call, so its shadow wiring is dead.")
    assert max(validators) < min(callers), _drift(
        f"job {job} writes {_SHADOW_FLAG} at step index {max(validators)} but calls verdict at "
        f"{min(callers)}. $GITHUB_ENV reaches only SUBSEQUENT steps, so a validation step that does not "
        f"precede every call leaves {_SHADOW_FLAG} unset and the `:+` guard expands to nothing -- the "
        f"call then reads as non-shadow with nothing failing."
    )


@pytest.mark.parametrize("job", _ROW_WRITING_JOBS)
def test_shadow_validation_step_is_unconditional(job: str) -> None:
    step = _validator(job)
    assert "if" not in step, _drift(
        f"job {job}'s {step_field(step, 'name')!r} step carries `if: {step['if']}`. Preceding every verdict "
        f"call is only half the contract: a skipped validator leaves {_SHADOW_FLAG} unset, and "
        f"`{_SHADOW_EXPANSION}` then expands to nothing WITHOUT tripping `set -u` -- so every call in the "
        f"job silently records a non-shadow row instead of failing."
    )


@pytest.mark.parametrize("job", _ROW_WRITING_JOBS)
def test_shadow_case_arms_match_what_dispatch_sends(job: str) -> None:
    matched = set(_case_arms(job)) - {_CASE_FALLBACK_ARM}
    dispatched = set(_dispatched_shadow_literals().values())
    assert matched == dispatched, _drift(
        f"job {job} branches on {sorted(matched)} but {_DISPATCH} sends {sorted(dispatched)}. The two are "
        f"one contract with nothing between them: rename an arm and every arm still parses, every test "
        f"that only counts them still passes, and every real dispatch falls through to the abort arm."
    )


@pytest.mark.parametrize("job", _ROW_WRITING_JOBS)
def test_shadow_case_arms_set_the_flag_their_cohort_needs(job: str) -> None:
    arms = _case_arms(job)
    for shadow, literal in _dispatched_shadow_literals().items():
        assert literal in arms, _drift(f"job {job} has no `{literal})` arm; it branches on {sorted(arms)}.")
        assigned = _SHADOW_ASSIGNMENT_RE.search(arms[literal])
        assert assigned is not None, _drift(
            f"job {job}'s `{literal})` arm assigns no {_SHADOW_FLAG}: {arms[literal]!r}"
        )
        parsed = _parsed_shadow(assigned.group(1))
        assert parsed is shadow, _drift(
            f"job {job} maps the dispatcher's `{literal}` (shadow={shadow}) to "
            f"`{_SHADOW_FLAG}={assigned.group(1)}`, which `{_VERDICT_CALL}` parses as shadow={parsed}. "
            f"Swapping the two arm bodies leaves every arm parsing, every pattern matching and every "
            f"count intact -- while approving exactly the PRs shadow mode exists to hold back."
        )


@pytest.mark.parametrize("job", _ROW_WRITING_JOBS)
def test_shadow_case_fallback_arm_aborts(job: str) -> None:
    arms = _case_arms(job)
    assert _CASE_FALLBACK_ARM in arms, _drift(
        f"job {job} has no `{_CASE_FALLBACK_ARM})` arm on $SHADOW: {sorted(arms)}."
    )
    assert _NONZERO_EXIT_RE.search(arms[_CASE_FALLBACK_ARM]) is not None, _drift(
        f"job {job}'s `{_CASE_FALLBACK_ARM})` arm does not exit non-zero: {arms[_CASE_FALLBACK_ARM]!r}. An "
        f"unrecognized value must abort, because falling through leaves {_SHADOW_FLAG} unset -- which reads "
        f"as visible-and-approvable, the one wrong answer for a value nobody could parse."
    )


def test_drci_poke_is_suppressed_for_shadow() -> None:
    pokes = run_invocations(_POKE_CALL)
    found = sorted(step_label(job, step) for job, step in pokes)
    assert len(found) == _POKE_CALL_SITES, _drift(
        f"expected {_POKE_CALL_SITES} `{_POKE_CALL}` steps, found {len(found)}: {found}."
    )
    unguarded = sorted(step_label(job, step) for job, step in pokes if _POKE_GUARD not in step_field(step, "if"))
    assert not unguarded, _drift(
        f"these `{_POKE_CALL}` steps carry no `{_POKE_GUARD}` guard: {unguarded}. The Dr. CI query drops "
        f"shadow rows in its WHERE, so poking for one only spends a refresh that renders nothing new."
    )


def test_drci_poke_runs_only_where_drci_renders_the_status() -> None:
    expected = f"{_POKE_GUARD} && {_DRCI_POKE_GATE}"
    wrong = sorted(
        f"{step_label(job, step)}: {step_field(step, 'if')!r}"
        for job, step in run_invocations(_POKE_CALL)
        if step_field(step, "if") != expected
    )
    assert not wrong, _drift(
        f"these `{_POKE_CALL}` steps are not gated by exactly `{expected}`: {wrong}. Only a repo whose entry "
        f"says `status_comment: drci` has a Dr. CI render to refresh, and a status function in the guard would "
        f"drop the implicit success() that ties the poke to the row upload before it."
    )


def test_shadow_input_defaults_to_not_shadow() -> None:
    declared = triggers()["workflow_dispatch"]["inputs"]["shadow"]
    assert declared.get("default") is False, _drift(
        f"the `shadow` input declares default {declared.get('default')!r}. A dispatcher that omits the "
        f"input gets this value, so `true` silently shadows every review, and a boolean input with no "
        f"default makes the REST API reject the dispatch outright."
    )


_TOKEN_OWNER = "${{ steps.target.outputs.owner }}"
_TOKEN_REPOSITORIES = "${{ steps.target.outputs.name }}"
_TOKEN_PERMISSIONS = {
    # The in-flight marker reads the repo's .github/greenlight/config.yml.
    "announce_start": {"permission-pull-requests": "write", "permission-contents": "read"},
    # The terminal verdict's eligibility lookup reads merge_rules.yaml and expands its team refs.
    "record": {"permission-pull-requests": "write", "permission-contents": "read", "permission-members": "read"},
}


def _token_inputs(job: str) -> dict[str, Any]:
    minting = [step for step in job_steps(job) if step_field(step, "uses").startswith(TOKEN_ACTION)]
    assert len(minting) == 1, _drift(f"job {job} has {len(minting)} `{TOKEN_ACTION}` steps, expected exactly one.")
    inputs = minting[0]["with"]
    assert isinstance(inputs, dict)
    return inputs


@pytest.mark.parametrize("job", sorted(_TOKEN_PERMISSIONS))
def test_app_token_scope_is_pinned(job: str) -> None:
    inputs = _token_inputs(job)
    assert (inputs.get("owner"), inputs.get("repositories")) == (_TOKEN_OWNER, _TOKEN_REPOSITORIES), _drift(
        f"job {job} mints its App token for owner {inputs.get('owner')!r} and repositories "
        f"{inputs.get('repositories')!r}. The token writes pull requests, so it must name exactly the repository "
        f"`greenlight target` validated: any other is one more it can approve on."
    )
    permissions = {key: value for key, value in inputs.items() if key.startswith("permission-")}
    assert permissions == _TOKEN_PERMISSIONS[job], _drift(
        f"job {job} mints its App token with {permissions}, expected {_TOKEN_PERMISSIONS[job]}. Anything wider is "
        f"privilege on a job that holds the App key; anything narrower breaks the job's own verdict calls, and on "
        f"the record job the merge-rule check that every authoritative review depends on."
    )
