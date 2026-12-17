"""The reviewer workflow, ``.github/workflows/greenlight-pr-review.yml``, as the tests pinning it read it."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ".github/workflows/greenlight-pr-review.yml"

assert (ROOT / WORKFLOW).is_file()

DOC: dict[Any, Any] = yaml.safe_load((ROOT / WORKFLOW).read_text())
JOBS: dict[str, Any] = DOC["jobs"]

BASH = shutil.which("bash") or "/bin/bash"
DIFF_PATH = "/tmp/greenlight-pr.diff"  # noqa: S108
VERDICT_PATH = "/tmp/greenlight-verdict.json"  # noqa: S108
TOKEN_ACTION = "actions/create-github-app-token@"
MODEL_ACTION = "anthropics/claude-code-action@"


def triggers() -> dict[str, Any]:
    # PyYAML resolves an unquoted `on:` key to the boolean True under YAML 1.1, so the trigger
    # block is not reachable by the name it is written under.
    block = DOC.get("on", DOC.get(True))
    assert isinstance(block, dict), f"{WORKFLOW} has no `on:` block"
    return block


def job_steps(job: str) -> list[dict[str, Any]]:
    steps = JOBS[job]["steps"]
    assert isinstance(steps, list)
    return steps


def step_field(step: dict[str, Any], key: str) -> str:
    value = step.get(key, "")
    assert isinstance(value, str), f"{WORKFLOW}: `{key}` is not a string on step {step.get('name')!r}: {value!r}"
    return value


def run_invocations(snippet: str) -> list[tuple[str, dict[str, Any]]]:
    """Every ``(job, step)`` in the workflow whose ``run:`` body invokes ``snippet``."""
    return [(job, step) for job in JOBS for step in job_steps(job) if snippet in step_field(step, "run")]


def step_label(job: str, step: dict[str, Any]) -> str:
    return f"{job} / {step_field(step, 'name')}"
