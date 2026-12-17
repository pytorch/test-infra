"""Pins the reviewer workflow's size gate to ``constants.MAX_DIFF_FILES`` and runs the gate's own shell.

The gate declines a diff past its line, byte or file cap with the canned too-large verdict before any
model runs. Its file cap is one cap with greenlight's: past it the verdict cannot list a path-scoped
author's files. The step's shell is run on diffs either side of the cap.
"""

from __future__ import annotations

import os
import shlex
import subprocess
from typing import TYPE_CHECKING, Any, NamedTuple

import pytest

from greenlight import constants
from tests.review_workflow import BASH, DIFF_PATH, JOBS, ROOT, VERDICT_PATH, WORKFLOW, job_steps, step_field

if TYPE_CHECKING:
    from pathlib import Path


_SIZECHECK_STEP_ID = "sizecheck"
_FILE_CAP_ENV = "MAX_DIFF_FILES"
_FILE_CAP_COMPARISON = f'"$files" -gt "${_FILE_CAP_ENV}"'
_TOO_LARGE_VERDICT = ROOT / ".claude" / "hooks" / "greenlight" / "too-large-verdict.json"


def _file_cap_drift(detail: str) -> str:
    return f"{WORKFLOW} drifted from greenlight's file cap: {detail}"


def _sizecheck_step() -> dict[str, Any]:
    gates = [step for job in JOBS for step in job_steps(job) if step_field(step, "id") == _SIZECHECK_STEP_ID]
    assert len(gates) == 1, _file_cap_drift(
        f"found {len(gates)} steps with id {_SIZECHECK_STEP_ID}, expected exactly one."
    )
    return gates[0]


def test_size_gate_file_cap_matches_max_diff_files() -> None:
    gate = _sizecheck_step()
    cap = gate.get("env", {}).get(_FILE_CAP_ENV)
    assert str(cap) == str(constants.MAX_DIFF_FILES), _file_cap_drift(
        f"the {_SIZECHECK_STEP_ID} step sets {_FILE_CAP_ENV} to {cap!r}, but constants.MAX_DIFF_FILES is "
        f"{constants.MAX_DIFF_FILES}. They are one cap: past it the verdict cannot list a path-scoped author's "
        f"files, and for an author a catch-all rule names this gate is the only file cap."
    )
    assert _FILE_CAP_COMPARISON in step_field(gate, "run"), _file_cap_drift(
        f"the {_SIZECHECK_STEP_ID} step's run: body no longer contains `{_FILE_CAP_COMPARISON}`, so the cap pinned "
        f"above may be one the gate never compares against. A rewrite of that comparison must update this test."
    )


class _SizecheckRun(NamedTuple):
    returncode: int
    stderr: str
    output: str
    verdict: Path


def _new_files_diff(count: int) -> str:
    """A diff adding ``count`` empty files, three lines each, as git writes them."""
    return "".join(f"diff --git a/f{i} b/f{i}\nnew file mode 100644\nindex 0000000..e69de29\n" for i in range(count))


def _run_sizecheck(tmp_path: Path, diff: str, path_prefix: Path | None = None) -> _SizecheckRun:
    """Run the sizecheck step's own shell on ``diff`` the way the runner does, under ``tmp_path``.

    Both fixed paths move into ``tmp_path``: test_land_reason_guard.py writes
    /tmp/greenlight-verdict.json from other xdist workers.
    """
    gate = _sizecheck_step()
    run = step_field(gate, "run")
    for literal in (DIFF_PATH, VERDICT_PATH):
        assert literal in run, _file_cap_drift(
            f"the {_SIZECHECK_STEP_ID} step no longer names {literal}, which this test rewrites to run the step; "
            f"point the rewrite at the new path."
        )
    diff_path = tmp_path / "greenlight-pr.diff"
    diff_path.write_text(diff, encoding="utf-8")
    verdict_path = tmp_path / "greenlight-verdict.json"
    output_path = tmp_path / "github-output"
    output_path.touch()
    script = tmp_path / "sizecheck.sh"
    script.write_text(
        run.replace(DIFF_PATH, shlex.quote(str(diff_path))).replace(VERDICT_PATH, shlex.quote(str(verdict_path))),
        encoding="utf-8",
    )
    path = os.environ["PATH"] if path_prefix is None else f"{path_prefix}{os.pathsep}{os.environ['PATH']}"
    env = {name: str(value) for name, value in gate["env"].items()}
    env |= {"GITHUB_WORKSPACE": str(ROOT), "GITHUB_OUTPUT": str(output_path), "PATH": path}
    # `bash -e` is how the runner invokes a step that sets no `shell:`.
    result = subprocess.run(  # noqa: S603
        [BASH, "-e", str(script)], capture_output=True, text=True, check=False, env=env
    )
    return _SizecheckRun(result.returncode, result.stderr, output_path.read_text(encoding="utf-8"), verdict_path)


@pytest.mark.parametrize(
    ("files", "too_large"),
    [(0, False), (constants.MAX_DIFF_FILES, False), (constants.MAX_DIFF_FILES + 1, True)],
    ids=["empty-diff", "at-the-cap", "one-over-the-cap"],
)
def test_size_gate_declines_a_diff_over_the_file_cap(tmp_path: Path, files: int, too_large: bool) -> None:
    diff = _new_files_diff(files)
    caps = _sizecheck_step()["env"]
    # Inside the line and byte caps, so the file count alone decides.
    assert diff.count("\n") <= int(caps["MAX_DIFF_LINES"])
    assert len(diff.encode()) <= int(caps["MAX_DIFF_BYTES"])
    run = _run_sizecheck(tmp_path, diff)
    assert run.returncode == 0, f"exit {run.returncode}, stderr: {run.stderr}"
    assert run.output == f"too_large={'true' if too_large else 'false'}\n", run.stderr
    if too_large:
        assert run.verdict.read_bytes() == _TOO_LARGE_VERDICT.read_bytes()
    else:
        assert not run.verdict.exists()


def test_size_gate_aborts_when_grep_cannot_read_the_diff(tmp_path: Path) -> None:
    shim = tmp_path / "shim"
    shim.mkdir()
    grep = shim / "grep"
    grep.write_text("#!/bin/sh\necho 'grep: read error' >&2\nexit 2\n", encoding="utf-8")
    grep.chmod(0o755)
    run = _run_sizecheck(tmp_path, _new_files_diff(1), path_prefix=shim)
    assert run.returncode != 0, "the gate kept going without a file count, which disables the cap"
    assert run.output == "", f"the gate wrote {run.output!r} without a file count"
    assert not run.verdict.exists()
