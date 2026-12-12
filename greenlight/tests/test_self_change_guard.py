"""Pins the reviewer workflow's deterministic decline of PRs that touch ``.github/greenlight/``.

That directory holds GreenLight's own config and the review policy the model reads, so the
``selfcheck`` step declines such a PR with a canned NO_LAND before the policy is staged and before
any model runs. The step's own shell is run here on diffs either side of the path, its canned
verdict is held to the checks the canned too-large verdict passes, and every step that needs the
model is pinned to skip on both deterministic declines.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
from typing import TYPE_CHECKING, Any, NamedTuple

import jsonschema
import pytest

from greenlight import constants, verdict_input
from greenlight.verdict_outline import is_outline
from tests.test_too_large_verdict import _outline
from tests.test_workflow_shadow_sync import _BASH, _DIFF_PATH, _VERDICT_PATH, _WORKFLOW, ROOT, _field, _steps

if TYPE_CHECKING:
    from pathlib import Path

_JOB = "review"
_SELFCHECK_STEP_ID = "selfcheck"
_SIZECHECK_STEP_ID = "sizecheck"
_NOT_TOO_LARGE = "steps.sizecheck.outputs.too_large != 'true'"
_NOT_SELF_CHANGE = "steps.selfcheck.outputs.self_change != 'true'"
_SCHEMA_FILE = ROOT / ".claude" / "hooks" / "greenlight" / "verdict-schema.json"
_STAGED_POLICY = ".claude/skills/greenlight-review/SKILL.md"
_MODEL_ACTION = "anthropics/claude-code-action@"


def _drift(detail: str) -> str:
    return f"{_WORKFLOW} drifted from the self-change guard: {detail}"


def _index(predicate: Any, what: str) -> int:
    hits = [i for i, step in enumerate(_steps(_JOB)) if predicate(step)]
    assert len(hits) == 1, _drift(f"job {_JOB} has {len(hits)} {what} steps, expected exactly one.")
    return hits[0]


def _selfcheck_index() -> int:
    return _index(lambda step: _field(step, "id") == _SELFCHECK_STEP_ID, f"id {_SELFCHECK_STEP_ID}")


def _selfcheck_step() -> dict[str, Any]:
    return _steps(_JOB)[_selfcheck_index()]


def _gated_steps() -> dict[str, int]:
    """The steps that must not run on a deterministic decline, by what they do rather than by name."""
    return {
        "policy staging": _index(lambda step: _STAGED_POLICY in _field(step, "run"), "policy staging"),
        "budget deadlines": _index(
            lambda step: "GREENLIGHT_REVIEW_START_EPOCH=" in _field(step, "run"), "budget deadlines"
        ),
        "model": _index(lambda step: _field(step, "uses").startswith(_MODEL_ACTION), "model"),
        "loaded-instructions detector": _index(
            lambda step: "assert-loaded-instructions.py" in _field(step, "run"), "loaded-instructions detector"
        ),
    }


class _Run(NamedTuple):
    returncode: int
    stderr: str
    output: str
    verdict: Path


def _run_selfcheck(tmp_path: Path, diff: str | None) -> _Run:
    """Run the selfcheck step's own shell on ``diff`` (``None``: no diff file) the way the runner does.

    Both fixed paths move into ``tmp_path``: test_land_reason_guard.py writes
    /tmp/greenlight-verdict.json from other xdist workers.
    """
    run = _field(_selfcheck_step(), "run")
    for literal in (_DIFF_PATH, _VERDICT_PATH):
        assert literal in run, _drift(
            f"the {_SELFCHECK_STEP_ID} step no longer names {literal}, which this test rewrites."
        )
    diff_path = tmp_path / "greenlight-pr.diff"
    if diff is not None:
        diff_path.write_text(diff, encoding="utf-8")
    verdict_path = tmp_path / "greenlight-verdict.json"
    output_path = tmp_path / "github-output"
    output_path.touch()
    script = tmp_path / "selfcheck.sh"
    script.write_text(
        run.replace(_DIFF_PATH, shlex.quote(str(diff_path))).replace(_VERDICT_PATH, shlex.quote(str(verdict_path))),
        encoding="utf-8",
    )
    env = {"GITHUB_WORKSPACE": str(ROOT), "GITHUB_OUTPUT": str(output_path), "PATH": os.environ["PATH"]}
    # `bash -e` is how the runner invokes a step that sets no `shell:`.
    result = subprocess.run(  # noqa: S603
        [_BASH, "-e", str(script)], capture_output=True, text=True, check=False, env=env
    )
    return _Run(result.returncode, result.stderr, output_path.read_text(encoding="utf-8"), verdict_path)


def _file_diff(old: str, new: str) -> str:
    return f"diff --git a/{old} b/{new}\nindex 1111111..2222222 100644\n--- a/{old}\n+++ b/{new}\n@@ -1 +1 @@\n-a\n+b\n"


def _rename_diff(old: str, new: str) -> str:
    return f"diff --git a/{old} b/{new}\nsimilarity index 100%\nrename from {old}\nrename to {new}\n"


_CASES = {
    "edits-the-policy": (_file_diff(".github/greenlight/SKILL.md", ".github/greenlight/SKILL.md"), True),
    "edits-the-config": (_file_diff(".github/greenlight/config.yml", ".github/greenlight/config.yml"), True),
    "renames-out-of-it": (_rename_diff(".github/greenlight/SKILL.md", "docs/x.md"), True),
    "renames-into-it": (_rename_diff("docs/x.md", ".github/greenlight/SKILL.md"), True),
    "second-of-two-files": (
        _file_diff("a.py", "a.py") + _file_diff(".github/greenlight/x", ".github/greenlight/x"),
        True,
    ),
    "quoted-path": (
        'diff --git "a/.github/greenlight/\\303\\251.md" "b/.github/greenlight/\\303\\251.md"\n'
        "new file mode 100644\nindex 0000000..e69de29\n",
        True,
    ),
    "unrelated": (_file_diff("torch/foo.py", "torch/foo.py"), False),
    "space-in-an-unrelated-name": (
        _file_diff("docs b/.github/greenlight/example.txt", "docs b/.github/greenlight/example.txt"),
        False,
    ),
    "renames-out-of-it-with-a-space": (_rename_diff(".github/greenlight/a b.md", "docs/a b.md"), True),
    "copies-into-it": (
        "diff --git a/docs/x.md b/.github/greenlight/x.md\nsimilarity index 100%\n"
        "copy from docs/x.md\ncopy to .github/greenlight/x.md\n",
        True,
    ),
    "shares-the-prefix": (_file_diff(".github/greenlightx/a", ".github/greenlightx/a"), False),
    "greenlight-script": (_file_diff(".github/scripts/greenlight_x.py", ".github/scripts/greenlight_x.py"), False),
    "path-only-in-a-hunk": (
        "diff --git a/README.md b/README.md\n--- a/README.md\n+++ b/README.md\n@@ -1 +1 @@\n"
        "-old\n+diff --git a/.github/greenlight/SKILL.md b/.github/greenlight/SKILL.md\n",
        False,
    ),
    "empty-diff": ("", False),
}


@pytest.mark.parametrize(("diff", "self_change"), list(_CASES.values()), ids=list(_CASES))
def test_selfcheck_declines_exactly_the_diffs_touching_greenlight_config(
    tmp_path: Path, diff: str, self_change: bool
) -> None:
    run = _run_selfcheck(tmp_path, diff)
    assert run.returncode == 0, f"exit {run.returncode}, stderr: {run.stderr}"
    assert run.output == f"self_change={'true' if self_change else 'false'}\n", run.stderr
    assert run.verdict.exists() is self_change


def test_selfcheck_fails_when_the_diff_cannot_be_read(tmp_path: Path) -> None:
    run = _run_selfcheck(tmp_path, None)
    assert run.returncode != 0, "the guard passed without reading the diff, which disables it"
    assert run.output == "", f"the guard wrote {run.output!r} without reading the diff"
    assert not run.verdict.exists()


@pytest.fixture
def canned_verdict(tmp_path: Path) -> Path:
    run = _run_selfcheck(tmp_path, _CASES["edits-the-policy"][0])
    assert run.returncode == 0, run.stderr
    return run.verdict


def test_canned_verdict_is_a_valid_no_land(canned_verdict: Path) -> None:
    data = json.loads(canned_verdict.read_text(encoding="utf-8"))
    jsonschema.validate(instance=data, schema=json.loads(_SCHEMA_FILE.read_text(encoding="utf-8")))
    doc = verdict_input._load_verdict_file(str(canned_verdict))
    assert doc.status == constants.STATUS_NO_LAND
    # The policy's reason for a hard stop outside user-facing surface and code ownership; merge
    # authorization, which .github/greenlight/ falls under, is one.
    assert doc.reason == "not_trivial"
    constants.validate_reason(doc.status, doc.reason)
    assert doc.message.strip()


def test_canned_verdict_message_is_a_bullet_outline(canned_verdict: Path) -> None:
    message = json.loads(canned_verdict.read_text(encoding="utf-8"))["message"]
    assert is_outline(message)
    groups = _outline(message)
    assert 1 <= len(groups) <= 4, f"the skill asks for at most 4 topic bullets, this has {len(groups)}"
    for topic, details in groups:
        assert 1 <= len(details) <= 3, f"{topic!r} carries {len(details)} detail bullets, not 1 to 3"


def test_selfcheck_runs_after_the_size_gate_and_is_skipped_by_it() -> None:
    step = _selfcheck_step()
    sizecheck = _index(lambda s: _field(s, "id") == _SIZECHECK_STEP_ID, f"id {_SIZECHECK_STEP_ID}")
    assert sizecheck < _selfcheck_index(), _drift("the selfcheck step runs before the size gate it reads.")
    assert _field(step, "if") == _NOT_TOO_LARGE, _drift(f"the selfcheck step's `if:` is {step.get('if')!r}.")
    assert "continue-on-error" not in step, _drift("a failing selfcheck step must fail the job, not let the model run.")


@pytest.mark.parametrize("what", ["policy staging", "budget deadlines", "model", "loaded-instructions detector"])
def test_model_dependent_steps_skip_on_both_deterministic_declines(what: str) -> None:
    index = _gated_steps()[what]
    condition = _field(_steps(_JOB)[index], "if")
    assert _selfcheck_index() < index, _drift(
        f"the {what} step runs before selfcheck, so it cannot read selfcheck's output and runs on a self-change."
    )
    expected = f"{_NOT_TOO_LARGE} && {_NOT_SELF_CHANGE}"
    if what == "loaded-instructions detector":
        expected = f"always() && {expected}"
    assert condition == expected, _drift(
        f"the {what} step's `if:` is `{condition}`, not `{expected}`. On a deterministic decline no model runs, so "
        f"that step either fails the canned path or spends a model run on a PR already declined."
    )
