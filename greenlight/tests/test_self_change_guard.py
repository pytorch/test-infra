"""Pins the reviewer workflow's deterministic declines that come before the model.

``.github/greenlight/`` holds GreenLight's own config and the review policy the model reads, so the
``selfcheck`` step declines a PR touching it with a canned NO_LAND before the policy is staged and
before any model runs. The ``policycheck`` step then stages the reviewed repo's policy from its main,
and on a repo other than pytorch/pytorch declines with a canned NO_LAND when there is no valid
policy to stage. Both steps' own shell is run here, their canned verdicts are held to the checks the
canned too-large verdict passes, and every step that needs the model is pinned to skip on all three
deterministic declines.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
from typing import TYPE_CHECKING, Any, NamedTuple

import jsonschema
import pytest

from greenlight import constants, verdict_input
from greenlight.verdict_outline import is_outline
from tests.review_workflow import BASH, DIFF_PATH, MODEL_ACTION, ROOT, VERDICT_PATH, WORKFLOW, job_steps, step_field
from tests.test_too_large_verdict import _outline

if TYPE_CHECKING:
    from pathlib import Path

_JOB = "review"
_SIZECHECK_STEP_ID = "sizecheck"
_SELFCHECK_STEP_ID = "selfcheck"
_POLICYCHECK_STEP_ID = "policycheck"
_NOT_TOO_LARGE = "steps.sizecheck.outputs.too_large != 'true'"
_NOT_SELF_CHANGE = "steps.selfcheck.outputs.self_change != 'true'"
_NOT_POLICY_MISSING = "steps.policycheck.outputs.policy_missing != 'true'"
_HOOKS = ROOT / ".claude" / "hooks" / "greenlight"
_SCHEMA_FILE = _HOOKS / "verdict-schema.json"
_NO_POLICY_VERDICT = _HOOKS / "no-policy-verdict.json"
_STAGE_POLICY = ".claude/hooks/greenlight/stage-policy.py"
_STAGED_POLICY = ".claude/skills/greenlight-review/SKILL.md"
_TRUSTED_DIR = "trusted-main-skills"
_CANNED_COPY_RE = re.compile(r'cp "\$GITHUB_WORKSPACE/([^"]+)"')
_VALID_POLICY = "# Review policy\n\n- LAND: `clean`\n- NO_LAND: `not_trivial` or `review_error`\n"


def _drift(detail: str) -> str:
    return f"{WORKFLOW} drifted from the deterministic declines: {detail}"


def _index(predicate: Any, what: str) -> int:
    hits = [i for i, step in enumerate(job_steps(_JOB)) if predicate(step)]
    assert len(hits) == 1, _drift(f"job {_JOB} has {len(hits)} {what} steps, expected exactly one.")
    return hits[0]


def _id_index(step_id: str) -> int:
    return _index(lambda step: step_field(step, "id") == step_id, f"id {step_id}")


def _step(step_id: str) -> dict[str, Any]:
    return job_steps(_JOB)[_id_index(step_id)]


def _gated_steps() -> dict[str, int]:
    """The steps that must not run on a deterministic decline, by what they do rather than by name."""
    return {
        "budget deadlines": _index(
            lambda step: "GREENLIGHT_REVIEW_START_EPOCH=" in step_field(step, "run"), "budget deadlines"
        ),
        "model": _index(lambda step: step_field(step, "uses").startswith(MODEL_ACTION), "model"),
        "loaded-instructions detector": _index(
            lambda step: "assert-loaded-instructions.py" in step_field(step, "run"), "loaded-instructions detector"
        ),
    }


class _Run(NamedTuple):
    returncode: int
    stderr: str
    output: str
    verdict: Path


def _run_step(tmp_path: Path, step_id: str, env: dict[str, str] | None = None, path_prefix: Path | None = None) -> _Run:
    """Run a review-job step's own shell the way the runner does, with ``tmp_path`` as the workspace cwd.

    The fixed /tmp paths move into ``tmp_path`` (test_land_reason_guard.py writes
    /tmp/greenlight-verdict.json from other xdist workers), and stage-policy.py is run from this tree.
    """
    run = step_field(_step(step_id), "run")
    for literal in (VERDICT_PATH, _STAGE_POLICY):
        assert literal in run, _drift(f"the {step_id} step no longer names {literal}, which this test rewrites.")
    verdict_path = tmp_path / "greenlight-verdict.json"
    output_path = tmp_path / "github-output"
    output_path.touch()
    script = tmp_path / f"{step_id}.sh"
    script.write_text(
        run.replace(DIFF_PATH, shlex.quote(str(tmp_path / "greenlight-pr.diff")))
        .replace(VERDICT_PATH, shlex.quote(str(verdict_path)))
        .replace(_STAGE_POLICY, shlex.quote(str(ROOT / _STAGE_POLICY))),
        encoding="utf-8",
    )
    path = os.environ["PATH"] if path_prefix is None else f"{path_prefix}{os.pathsep}{os.environ['PATH']}"
    full_env = {"GITHUB_WORKSPACE": str(ROOT), "GITHUB_OUTPUT": str(output_path), "PATH": path} | (env or {})
    # `bash -e` is how the runner invokes a step that sets no `shell:`.
    result = subprocess.run(  # noqa: S603
        [BASH, "-e", str(script)], capture_output=True, text=True, check=False, env=full_env, cwd=tmp_path
    )
    return _Run(result.returncode, result.stderr, output_path.read_text(encoding="utf-8"), verdict_path)


def _python3_shim(tmp_path: Path, stdout: str) -> Path:
    """A directory whose ``python3`` prints ``stdout`` and exits 0, whatever it is asked."""
    shim = tmp_path / "shim"
    shim.mkdir()
    python3 = shim / "python3"
    python3.write_text(f"#!/bin/sh\necho {shlex.quote(stdout)}\n", encoding="utf-8")
    python3.chmod(0o755)
    return shim


def _run_selfcheck(tmp_path: Path, diff: str | None, path_prefix: Path | None = None) -> _Run:
    """Run the selfcheck step on ``diff`` (``None``: no diff file)."""
    assert DIFF_PATH in step_field(_step(_SELFCHECK_STEP_ID), "run"), _drift(
        f"the {_SELFCHECK_STEP_ID} step no longer names {DIFF_PATH}, which this test rewrites."
    )
    if diff is not None:
        (tmp_path / "greenlight-pr.diff").write_text(diff, encoding="utf-8")
    return _run_step(tmp_path, _SELFCHECK_STEP_ID, path_prefix=path_prefix)


def _file_diff(old: str, new: str) -> str:
    return f"diff --git a/{old} b/{new}\nindex 1111111..2222222 100644\n--- a/{old}\n+++ b/{new}\n@@ -1 +1 @@\n-a\n+b\n"


def _rename_diff(old: str, new: str) -> str:
    return f"diff --git a/{old} b/{new}\nsimilarity index 100%\nrename from {old}\nrename to {new}\n"


_CASES = {
    "edits-the-policy": (_file_diff(".github/greenlight/SKILL.md", ".github/greenlight/SKILL.md"), True),
    "edits-the-config": (_file_diff(".github/greenlight/config.yml", ".github/greenlight/config.yml"), True),
    "edits-a-file-named-like-the-directory": (_file_diff(".github/greenlight", ".github/greenlight"), True),
    "renames-out-of-it": (_rename_diff(".github/greenlight/SKILL.md", "docs/x.md"), True),
    "renames-into-it": (_rename_diff("docs/x.md", ".github/greenlight/SKILL.md"), True),
    "adds-a-file-to-it": (
        "diff --git a/.github/greenlight/x b/.github/greenlight/x\nnew file mode 100644\nindex 0000000..1111111\n"
        "--- /dev/null\n+++ b/.github/greenlight/x\n@@ -0,0 +1 @@\n+a\n",
        True,
    ),
    "deletes-a-file-from-it": (
        "diff --git a/.github/greenlight/x b/.github/greenlight/x\ndeleted file mode 100644\nindex 1111111..0000000\n"
        "--- a/.github/greenlight/x\n+++ /dev/null\n@@ -1 +0,0 @@\n-a\n",
        True,
    ),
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
    # `diff --git` cannot tell where an unquoted name with a space ends, and one reading of this
    # header names .github/greenlight/, so it is declined rather than guessed at.
    "space-in-a-name-that-reads-as-the-directory": (
        _file_diff("docs b/.github/greenlight/example.txt", "docs b/.github/greenlight/example.txt"),
        True,
    ),
    "space-in-an-unrelated-name": (_file_diff("docs/a b.md", "docs/a b.md"), False),
    "renames-out-of-it-with-a-space": (_rename_diff(".github/greenlight/a b.md", "docs/a b.md"), True),
    "copies-into-it": (
        "diff --git a/docs/x.md b/.github/greenlight/x.md\nsimilarity index 100%\n"
        "copy from docs/x.md\ncopy to .github/greenlight/x.md\n",
        True,
    ),
    "shares-the-prefix": (_file_diff(".github/greenlightx/a", ".github/greenlightx/a"), False),
    "space-suffixed-sibling": (_file_diff(".github/greenlight notes.md", ".github/greenlight notes.md"), False),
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


def test_selfcheck_fails_on_an_answer_that_is_neither_true_nor_false(tmp_path: Path) -> None:
    run = _run_selfcheck(tmp_path, _CASES["edits-the-policy"][0], path_prefix=_python3_shim(tmp_path, "maybe"))
    assert run.returncode != 0, "the guard read an unknown answer as one of its two outcomes"
    assert run.output == "", f"the guard wrote {run.output!r} on an unknown answer"
    assert not run.verdict.exists()


@pytest.fixture
def canned_verdict(tmp_path: Path) -> Path:
    run = _run_selfcheck(tmp_path, _CASES["edits-the-policy"][0])
    assert run.returncode == 0, run.stderr
    return run.verdict


def _assert_valid_no_land(path: Path, reason: str) -> None:
    data = json.loads(path.read_text(encoding="utf-8"))
    jsonschema.validate(instance=data, schema=json.loads(_SCHEMA_FILE.read_text(encoding="utf-8")))
    doc = verdict_input._load_verdict_file(str(path))
    assert doc.status == constants.STATUS_NO_LAND
    assert doc.reason == reason
    constants.validate_reason(doc.status, doc.reason)
    assert doc.message.strip()


def _assert_bullet_outline(path: Path) -> None:
    message = json.loads(path.read_text(encoding="utf-8"))["message"]
    assert is_outline(message)
    groups = _outline(message)
    assert 1 <= len(groups) <= 4, f"the skill asks for at most 4 topic bullets, this has {len(groups)}"
    for topic, details in groups:
        assert 1 <= len(details) <= 3, f"{topic!r} carries {len(details)} detail bullets, not 1 to 3"


def test_canned_verdict_is_a_valid_no_land(canned_verdict: Path) -> None:
    # The policy's reason for a hard stop outside user-facing surface and code ownership; merge
    # authorization, which .github/greenlight/ falls under, is one.
    _assert_valid_no_land(canned_verdict, "not_trivial")


def test_canned_verdict_message_is_a_bullet_outline(canned_verdict: Path) -> None:
    _assert_bullet_outline(canned_verdict)


def test_no_policy_verdict_is_a_valid_no_land() -> None:
    _assert_valid_no_land(_NO_POLICY_VERDICT, "review_error")
    _assert_bullet_outline(_NO_POLICY_VERDICT)


def test_every_canned_verdict_the_review_job_copies_exists() -> None:
    copied = sorted({match for step in job_steps(_JOB) for match in _CANNED_COPY_RE.findall(step_field(step, "run"))})
    assert ".claude/hooks/greenlight/no-policy-verdict.json" in copied, copied
    missing = [path for path in copied if not (ROOT / path).is_file()]
    assert not missing, _drift(f"the review job copies canned verdicts that do not exist: {missing}")


def _write_policy(tmp_path: Path, text: str | None) -> None:
    """A trusted checkout of the reviewed repo's main, with ``text`` as its policy (``None``: none)."""
    greenlight_dir = tmp_path / _TRUSTED_DIR / ".github" / "greenlight"
    greenlight_dir.mkdir(parents=True)
    if text is not None:
        (greenlight_dir / "SKILL.md").write_text(text, encoding="utf-8")


def _run_policycheck(tmp_path: Path, repo: str, policy: str | None, path_prefix: Path | None = None) -> _Run:
    assert _TRUSTED_DIR in step_field(_step(_POLICYCHECK_STEP_ID), "run")
    _write_policy(tmp_path, policy)
    return _run_step(tmp_path, _POLICYCHECK_STEP_ID, env={"REPO": repo}, path_prefix=path_prefix)


@pytest.mark.parametrize("repo", ["pytorch/pytorch", "pytorch/test-infra"])
def test_policycheck_stages_a_valid_policy(tmp_path: Path, repo: str) -> None:
    run = _run_policycheck(tmp_path, repo, _VALID_POLICY)
    assert run.returncode == 0, f"exit {run.returncode}, stderr: {run.stderr}"
    assert run.output == "policy_missing=false\n", run.stderr
    assert (tmp_path / _STAGED_POLICY).read_text(encoding="utf-8") == _VALID_POLICY
    assert not run.verdict.exists()


_BAD_POLICIES = {"missing": None, "empty": "", "no-land-bullet": "# Review policy\n\n- NO_LAND: `not_trivial`\n"}


@pytest.mark.parametrize("policy", list(_BAD_POLICIES.values()), ids=list(_BAD_POLICIES))
def test_policycheck_declines_another_repo_without_a_valid_policy(tmp_path: Path, policy: str | None) -> None:
    run = _run_policycheck(tmp_path, "pytorch/test-infra", policy)
    assert run.returncode == 0, f"exit {run.returncode}, stderr: {run.stderr}"
    assert run.output == "policy_missing=true\n", run.stderr
    assert run.verdict.read_bytes() == _NO_POLICY_VERDICT.read_bytes()
    assert not (tmp_path / _STAGED_POLICY).exists()


@pytest.mark.parametrize("policy", list(_BAD_POLICIES.values()), ids=list(_BAD_POLICIES))
def test_policycheck_fails_pytorch_without_a_valid_policy(tmp_path: Path, policy: str | None) -> None:
    run = _run_policycheck(tmp_path, "pytorch/pytorch", policy)
    assert run.returncode != 0, "pytorch/pytorch reviewed without a valid policy instead of failing the job"
    assert run.output == "", f"the step wrote {run.output!r} on a failed staging"
    assert not run.verdict.exists()
    assert not (tmp_path / _STAGED_POLICY).exists()


def test_policycheck_fails_on_an_answer_it_does_not_know(tmp_path: Path) -> None:
    shim = _python3_shim(tmp_path, "policy_missing=maybe")
    run = _run_policycheck(tmp_path, "pytorch/test-infra", _VALID_POLICY, path_prefix=shim)
    assert run.returncode != 0, "the step read an unknown answer as one of its two outcomes"
    assert run.output == "", f"the step wrote {run.output!r} on an unknown answer"
    assert not run.verdict.exists()


def test_declines_run_in_order_each_skipped_by_the_ones_before() -> None:
    sizecheck, selfcheck, policycheck = (
        _id_index(step_id) for step_id in (_SIZECHECK_STEP_ID, _SELFCHECK_STEP_ID, _POLICYCHECK_STEP_ID)
    )
    assert sizecheck < selfcheck < policycheck, _drift(
        f"the declines run at indexes sizecheck={sizecheck}, selfcheck={selfcheck}, policycheck={policycheck}; "
        f"each reads the outputs of the ones before it."
    )
    expected = {
        _SIZECHECK_STEP_ID: "",
        _SELFCHECK_STEP_ID: _NOT_TOO_LARGE,
        _POLICYCHECK_STEP_ID: f"{_NOT_TOO_LARGE} && {_NOT_SELF_CHANGE}",
    }
    for step_id, condition in expected.items():
        step = _step(step_id)
        assert step_field(step, "if") == condition, _drift(f"the {step_id} step's `if:` is {step.get('if')!r}.")
        assert "continue-on-error" not in step, _drift(f"a failing {step_id} step must fail the job.")


@pytest.mark.parametrize("what", ["budget deadlines", "model", "loaded-instructions detector"])
def test_model_dependent_steps_skip_on_every_deterministic_decline(what: str) -> None:
    index = _gated_steps()[what]
    condition = step_field(job_steps(_JOB)[index], "if")
    assert _id_index(_POLICYCHECK_STEP_ID) < index, _drift(
        f"the {what} step runs before policycheck, so it cannot read the declines' outputs."
    )
    expected = f"{_NOT_TOO_LARGE} && {_NOT_SELF_CHANGE} && {_NOT_POLICY_MISSING}"
    if what == "loaded-instructions detector":
        expected = f"always() && {expected}"
    assert condition == expected, _drift(
        f"the {what} step's `if:` is `{condition}`, not `{expected}`. On a deterministic decline no model runs, so "
        f"that step either fails the canned path or spends a model run on a PR already declined."
    )
