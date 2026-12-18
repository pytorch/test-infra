"""Pins how the review job points its read confinement and instruction-file guards at the checkout.

``greenlight target`` picks the directory the reviewed repo is checked out into. 'Set up review
hooks' writes settings naming ./pytorch, and 'Point the review hooks at the checkout' rewrites
restrict-read.py's argument and the claudeMdExcludes globs to that directory. The sanitize step and
the loaded-instructions detector take the same directory from the target step's outputs.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from typing import TYPE_CHECKING, Any

import pytest

from greenlight.workflow_target import OTHER_CHECKOUT, PRIMARY_CHECKOUT
from tests.review_workflow import BASH, MODEL_ACTION, WORKFLOW, job_steps, step_field

if TYPE_CHECKING:
    from pathlib import Path

_SETUP = "Set up review hooks"
_POINT = "Point the review hooks at the checkout"
_SANITIZE = "Sanitize the untrusted checkout"
_DETECTOR = "Assert no untrusted instructions were loaded"
_CHECKOUT_ENV = "${{ steps.target.outputs.checkout }}"
_RESTRICT_READ = "python3 .claude/hooks/greenlight/restrict-read.py"
_RESTRICT_WRITE = ".claude/hooks/greenlight/restrict-write.sh"
_SETTINGS = ".claude/settings.local.json"
_SANITIZE_RUN = 'bash .claude/hooks/greenlight/sanitize-untrusted-checkout.sh "$CHECKOUT_DIR" trusted-main-skills'
_DETECTOR_ROOT = '--untrusted-root "$GITHUB_WORKSPACE/$CHECKOUT_DIR"'
_JQ = shutil.which("jq")

needs_jq = pytest.mark.skipif(_JQ is None, reason="jq is not on PATH")


def _hooks_drift(detail: str) -> str:
    return f"{WORKFLOW} drifted from the review-hooks contract: {detail}"


def _index(name: str) -> int:
    hits = [i for i, step in enumerate(job_steps("review")) if step_field(step, "name") == name]
    assert len(hits) == 1, _hooks_drift(f"the review job has {len(hits)} steps named {name!r}, expected one.")
    return hits[0]


def _step(name: str) -> dict[str, Any]:
    return job_steps("review")[_index(name)]


def _run_steps(tmp_path: Path, names: tuple[str, ...], checkout: str) -> subprocess.CompletedProcess[str]:
    """Run the named review steps in order, in ``tmp_path``, as Actions runs a bash ``run:``."""
    script = tmp_path / "steps.sh"
    script.write_text("\n".join(step_field(_step(name), "run") for name in names), encoding="utf-8")
    env = {"PATH": os.environ["PATH"], "CHECKOUT_DIR": checkout}
    return subprocess.run(  # noqa: S603
        [BASH, "--noprofile", "--norc", "-eo", "pipefail", str(script)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )


def _settings(tmp_path: Path) -> dict[str, Any]:
    loaded = json.loads((tmp_path / _SETTINGS).read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _pre_tool_commands(settings: dict[str, Any]) -> list[str]:
    return [hook["command"] for entry in settings["hooks"]["PreToolUse"] for hook in entry["hooks"]]


def _excludes(checkout: str) -> list[str]:
    return [
        f"**/{checkout}/CLAUDE.md",
        f"**/{checkout}/**/CLAUDE.md",
        f"**/{checkout}/**/CLAUDE.local.md",
        f"**/{checkout}/**/.claude/rules/**",
    ]


def test_point_step_runs_after_setup_and_before_the_model() -> None:
    model = [i for i, s in enumerate(job_steps("review")) if step_field(s, "uses").startswith(MODEL_ACTION)]
    assert len(model) == 1, _hooks_drift(f"the review job has {len(model)} model steps, expected one.")
    assert _index(_SETUP) + 1 == _index(_POINT) < model[0], _hooks_drift(
        f"{_POINT!r} must directly follow {_SETUP!r} and precede the model step."
    )
    assert "if" not in _step(_POINT), _hooks_drift(f"{_POINT!r} carries `if: {_step(_POINT).get('if')}`.")


@pytest.mark.parametrize("name", [_POINT, _SANITIZE, _DETECTOR])
def test_step_takes_the_checkout_from_the_target_step(name: str) -> None:
    env = _step(name).get("env", {})
    assert env.get("CHECKOUT_DIR") == _CHECKOUT_ENV, _hooks_drift(f"{name!r} binds CHECKOUT_DIR to {env}.")


def test_sanitize_step_strips_the_checkout() -> None:
    run = step_field(_step(_SANITIZE), "run")
    assert run == _SANITIZE_RUN, _hooks_drift(f"{_SANITIZE!r} runs {run!r}, not {_SANITIZE_RUN!r}.")


def test_detector_treats_the_checkout_as_untrusted() -> None:
    run = step_field(_step(_DETECTOR), "run")
    assert _DETECTOR_ROOT in run, _hooks_drift(f"{_DETECTOR!r} runs {run!r}, which lacks `{_DETECTOR_ROOT}`.")


@needs_jq
@pytest.mark.parametrize("checkout", [PRIMARY_CHECKOUT, OTHER_CHECKOUT])
def test_point_step_confines_reads_and_excludes_to_the_checkout(tmp_path: Path, checkout: str) -> None:
    result = _run_steps(tmp_path, (_SETUP, _POINT), checkout)
    assert result.returncode == 0, result.stderr
    settings = _settings(tmp_path)
    assert _pre_tool_commands(settings) == [_RESTRICT_WRITE, f"{_RESTRICT_READ} {checkout}"]
    assert settings["claudeMdExcludes"] == _excludes(checkout)


@needs_jq
def test_point_step_fails_without_a_checkout(tmp_path: Path) -> None:
    result = _run_steps(tmp_path, (_SETUP, _POINT), "")
    assert result.returncode != 0
    assert "the review target names no checkout directory" in result.stderr
    assert _RESTRICT_READ in _pre_tool_commands(_settings(tmp_path))


@needs_jq
def test_point_step_fails_on_a_second_restrict_read_hook(tmp_path: Path) -> None:
    assert _run_steps(tmp_path, (_SETUP,), OTHER_CHECKOUT).returncode == 0
    settings = _settings(tmp_path)
    settings["hooks"]["PreToolUse"].append(
        {"matcher": "Bash", "hooks": [{"type": "command", "command": f"{_RESTRICT_READ} {PRIMARY_CHECKOUT}"}]}
    )
    (tmp_path / _SETTINGS).write_text(json.dumps(settings), encoding="utf-8")
    assert _run_steps(tmp_path, (_POINT,), OTHER_CHECKOUT).returncode != 0
