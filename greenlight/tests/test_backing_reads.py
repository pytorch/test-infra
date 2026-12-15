"""The gate check-run read of the approval-backing check (``backing_reads.gate_check_passed``)."""

from __future__ import annotations

from typing import Any

import pytest

from greenlight.backing_reads import CHECK_RUNS_PER_PAGE, gate_check_passed
from greenlight.constants import GATE_CHECK_NAME

_REPO = "pytorch/vision"
_SHA = "a" * 40
_SUCCESS = {"status": "completed", "conclusion": "success"}
_FAILURE = {"status": "completed", "conclusion": "failure"}
_RUNNING = {"status": "in_progress", "conclusion": None}


class _Client:
    """A client whose requester answers each check-runs page from ``pages`` and records the requests."""

    def __init__(self, pages: list[Any]) -> None:
        self.requester = self
        self.pages = pages
        self.calls: list[tuple[str, str, dict[str, Any] | None]] = []

    def requestJsonAndCheck(
        self, verb: str, url: str, parameters: dict[str, Any] | None = None
    ) -> tuple[dict[str, Any], Any]:
        self.calls.append((verb, url, parameters))
        return {}, self.pages[len(self.calls) - 1]


def _page(*runs: dict[str, Any]) -> dict[str, Any]:
    return {"total_count": len(runs), "check_runs": list(runs)}


@pytest.mark.parametrize(
    ("runs", "passed"),
    [
        pytest.param((), False, id="absent"),
        pytest.param((_RUNNING,), False, id="in-progress"),
        pytest.param((_FAILURE,), False, id="failed"),
        pytest.param((_FAILURE, _SUCCESS), True, id="a-rerun-passed"),
        pytest.param(({"status": "queued", "conclusion": "success"},), False, id="success-not-completed"),
    ],
)
def test_the_gate_passed_when_any_of_its_check_runs_on_the_commit_completed_with_success(runs, passed):
    client = _Client([_page(*runs)])

    assert gate_check_passed(client, _REPO, _SHA) is passed  # type: ignore[arg-type]
    assert client.calls == [
        (
            "GET",
            f"/repos/{_REPO}/commits/{_SHA}/check-runs",
            {"check_name": GATE_CHECK_NAME, "filter": "all", "per_page": CHECK_RUNS_PER_PAGE, "page": 1},
        )
    ]


def test_every_page_is_read_until_a_short_one():
    client = _Client([_page(*[_FAILURE] * CHECK_RUNS_PER_PAGE), _page(_RUNNING)])

    assert gate_check_passed(client, _REPO, _SHA) is False  # type: ignore[arg-type]
    assert [call[2]["page"] for call in client.calls if call[2] is not None] == [1, 2]


def test_a_success_on_a_later_page_passes():
    client = _Client([_page(*[_FAILURE] * CHECK_RUNS_PER_PAGE), _page(_SUCCESS)])

    assert gate_check_passed(client, _REPO, _SHA) is True  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param(["not", "an", "object"], id="not-an-object"),
        pytest.param({"total_count": 0}, id="no-check-runs"),
        pytest.param({"check_runs": "none"}, id="check-runs-not-a-list"),
        pytest.param({"check_runs": ["not a run"]}, id="a-run-not-an-object"),
    ],
)
def test_a_payload_of_an_unexpected_shape_raises(payload):
    with pytest.raises(ValueError, match="check run"):
        gate_check_passed(_Client([payload]), _REPO, _SHA)  # type: ignore[arg-type]
