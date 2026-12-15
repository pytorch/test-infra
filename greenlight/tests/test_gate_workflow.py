"""Pins ``.github/workflows/greenlight-gate.yml``, the workflow an organization ruleset requires before merging.

A ruleset runs it at a pinned commit of pytorch/test-infra whatever its triggers say, so every way it could end
green without running ``greenlight gate-check`` on the event's PR and head is pinned shut here: a skip condition,
continue-on-error, a cancelling concurrency group, a local action outside code ownership, a checkout of something
other than the gate's own commit, or an expression spliced into a shell script.
"""

from __future__ import annotations

import fnmatch
import re
import shlex
from pathlib import Path
from typing import Any

import pytest
import yaml

from greenlight import constants

ROOT = Path(__file__).resolve().parents[2]
_WORKFLOW = ROOT / constants.GATE_WORKFLOW_PATH

_DOC: dict[Any, Any] = yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))
_JOBS: dict[str, Any] = _DOC["jobs"]
_STEPS: list[dict[str, Any]] = _JOBS["gate"]["steps"]

_PR_REVIEW_WORKFLOW = ROOT / ".github/workflows/greenlight-pr-review.yml"
_SETUP_UV_ACTION = ROOT / ".github/actions/setup-uv/action.yml"


def _walk(node: Any) -> list[tuple[Any, Any]]:
    """Every (key, value) pair of every mapping in ``node``, at any depth."""
    pairs: list[tuple[Any, Any]] = []
    if isinstance(node, dict):
        for key, value in node.items():
            pairs.append((key, value))
            pairs.extend(_walk(value))
    elif isinstance(node, list):
        for item in node:
            pairs.extend(_walk(item))
    return pairs


def _uses_of(path: Path, action: str) -> set[str]:
    """Every ``uses:`` reference to ``action`` in the YAML file at ``path``."""
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    return {value for key, value in _walk(doc) if key == "uses" and str(value).startswith(f"{action}@")}


def _pinned(path: Path, action: str) -> str:
    """The one pinned ``uses:`` reference to ``action`` in ``path``, required to be a full commit sha."""
    found = _uses_of(path, action)
    assert len(found) == 1, (path, action, found)
    pinned = found.pop()
    assert re.fullmatch(rf"{re.escape(action)}@[0-9a-f]{{40}}", pinned), pinned
    return pinned


def _setup_uv_step() -> dict[str, Any]:
    action: dict[str, Any] = yaml.safe_load(_SETUP_UV_ACTION.read_text(encoding="utf-8"))
    found: list[dict[str, Any]] = [
        step for step in action["runs"]["steps"] if str(step.get("uses", "")).startswith("astral-sh/setup-uv@")
    ]
    assert len(found) == 1
    return found[0]


def _step(predicate: str) -> dict[str, Any]:
    found = [step for step in _STEPS if predicate in str(step.get("uses", "")) + str(step.get("id", ""))]
    assert len(found) == 1, predicate
    return found[0]


def _gate_step() -> dict[str, Any]:
    found = [step for step in _STEPS if "greenlight gate-check" in step.get("run", "")]
    assert len(found) == 1
    return found[0]


def test_the_workflow_path_constant_names_this_file():
    assert _WORKFLOW.is_file()
    assert constants.GATE_WORKFLOW_PATH == ".github/workflows/greenlight-gate.yml"


def test_name_and_triggers():
    assert _DOC["name"] == "GreenLight gate"
    on = _DOC.get("on", _DOC.get(True))
    assert on == {"pull_request": {"paths": [constants.GATE_WORKFLOW_PATH, "greenlight/**"]}}


@pytest.mark.parametrize("key", ["workflow_call", "concurrency", "if", "continue-on-error"])
def test_no_key_anywhere(key: str) -> None:
    assert key not in [k for k, _v in _walk(_DOC)]
    assert re.search(rf"^\s*{re.escape(key)}\s*:", _WORKFLOW.read_text(encoding="utf-8"), re.MULTILINE) is None


def test_one_job_named_as_the_gate_check():
    assert list(_JOBS) == ["gate"]
    job = _JOBS["gate"]
    assert constants.GATE_CHECK_NAME == "greenlight-gate"
    assert job["name"] == constants.GATE_CHECK_NAME
    assert job["runs-on"] == "ubuntu-latest"
    assert job["timeout-minutes"] == 350
    assert job["timeout-minutes"] > constants.GATE_TIMEOUT_MINUTES_MAX
    assert job["permissions"] == {"contents": "read", "pull-requests": "read"}
    assert "permissions" not in _DOC


def test_step_order():
    uses = [step.get("uses", "").split("@")[0] for step in _STEPS]
    assert uses == ["", "actions/checkout", "actions/setup-python", "astral-sh/setup-uv", ""]
    assert _STEPS[0]["id"] == "self"
    assert _STEPS[-1] is _gate_step()


def test_self_check_reads_the_job_context_and_pins_repository_path_and_sha():
    step = _step("self")
    assert step["env"] == {"JOB_CONTEXT": "${{ toJSON(job) }}"}
    script = step["run"]
    assert script.lstrip().startswith("set -euo pipefail")
    for field in ("workflow_repository", "workflow_file_path", "workflow_sha"):
        assert f".{field}" in script
    assert '"$repository" != "pytorch/test-infra"' in script
    assert f'"$file_path" != "{constants.GATE_WORKFLOW_PATH}"' in script
    assert "=~ ^[0-9a-f]{40}$ ]]" in script
    assert script.count("exit 1") == 3
    assert 'echo "sha=$sha" >>"$GITHUB_OUTPUT"' in script
    assert constants.DISPATCH_REPO == "pytorch/test-infra"


def test_checkout_takes_greenlight_at_the_gate_commit():
    step = _step("actions/checkout")
    assert step["uses"] == _pinned(_PR_REVIEW_WORKFLOW, "actions/checkout")
    assert step["with"] == {
        "repository": constants.DISPATCH_REPO,
        "ref": "${{ steps.self.outputs.sha }}",
        "persist-credentials": False,
        "fetch-depth": 1,
        "sparse-checkout": "greenlight",
    }


def test_python_and_uv_are_pinned_as_the_review_workflow_and_setup_uv_pin_them():
    assert _step("actions/setup-python") == {
        "name": "Set up Python 3.13",
        "uses": _pinned(_PR_REVIEW_WORKFLOW, "actions/setup-python"),
        "with": {"python-version": "3.13"},
    }
    uv = _step("astral-sh/setup-uv")
    reference = _setup_uv_step()
    assert uv["uses"] == _pinned(_SETUP_UV_ACTION, "astral-sh/setup-uv") == reference["uses"]
    assert uv["with"] == {"version": reference["with"]["version"], "enable-cache": False}
    assert re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", uv["with"]["version"])


def test_no_local_action():
    assert all(not str(step.get("uses", "")).startswith("./") for step in _STEPS)
    assert "uses: ./" not in _WORKFLOW.read_text(encoding="utf-8")


def test_no_expression_inside_any_run():
    runs = [value for key, value in _walk(_DOC) if key == "run"]
    assert len(runs) == 2
    assert all("${{" not in run for run in runs)


def test_gate_check_step_env_and_command():
    step = _gate_step()
    assert step["env"] == {
        "PYTORCH_GREENLIGHT_GITHUB_TOKEN": "${{ github.token }}",
        "GATE_REPO": "${{ github.repository }}",
        "GATE_PR": "${{ github.event.pull_request.number }}",
        "GATE_HEAD_SHA": "${{ github.event.pull_request.head.sha }}",
    }
    command = shlex.split(step["run"].replace("\\\n", " "))
    assert command == [
        "uv",
        "run",
        "--project",
        "greenlight",
        "--frozen",
        "--no-dev",
        "greenlight",
        "gate-check",
        "--repo",
        "$GATE_REPO",
        "--pr",
        "$GATE_PR",
        "--head-sha",
        "$GATE_HEAD_SHA",
    ]


def test_tests_workflow_runs_on_gate_changes():
    tests = yaml.safe_load((ROOT / ".github/workflows/greenlight-tests.yml").read_text(encoding="utf-8"))
    on = tests.get("on", tests.get(True))
    assert constants.GATE_WORKFLOW_PATH in on["pull_request"]["paths"]
    assert constants.GATE_WORKFLOW_PATH in on["push"]["paths"]


def _owners(path: str) -> list[str]:
    """The owners of ``path`` by the last matching root-anchored CODEOWNERS pattern, as GitHub picks them."""
    owners: list[str] = []
    for line in (ROOT / "CODEOWNERS").read_text(encoding="utf-8").splitlines():
        if not line.startswith("/"):
            continue
        pattern, *names = line.split()
        anchored = pattern[1:]
        if path.startswith(anchored) if anchored.endswith("/") else fnmatch.fnmatchcase(path, anchored):
            owners = names
    return owners


def test_codeowners_owns_the_gate_like_greenlight():
    gate_owners = _owners(constants.GATE_WORKFLOW_PATH)
    assert gate_owners
    assert gate_owners == _owners("greenlight/src/greenlight/gate_check.py")
