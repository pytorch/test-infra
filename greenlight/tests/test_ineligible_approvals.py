from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast

import pytest
from github import RateLimitExceededException

from greenlight import ineligible_approvals
from greenlight.constants import STATUS_LAND
from greenlight.guards import IterationTimeout
from greenlight.state import PRState

_BOT = "greenlight-app[bot]"
_AT = datetime(2026, 12, 1, 3, 0, 0)


@dataclass(frozen=True)
class _Head:
    sha: str


@dataclass(frozen=True)
class _PR:
    number: int
    head: _Head


def _land(number: int) -> PRState:
    return PRState(
        pr_number=number, status=STATUS_LAND, eval_hash="0" * 64, head_sha=f"rec{number}", version=_AT, run_id=0
    )


def test_a_pr_that_moved_past_the_head_its_files_were_judged_at_keeps_its_approval(caplog):
    live_heads = {1: "judged1", 2: "pushed2"}
    dismissed: list[int] = []
    failed: list[int] = []

    repos: list[str] = []

    def get_pr(_client: Any, repo: str, number: int) -> Any:
        repos.append(repo)
        return _PR(number, _Head(live_heads.get(number, f"listed{number}")))

    def dismiss(pr: Any, *, bot_login: str, message: str) -> list[int]:
        dismissed.append(pr.number)
        return [900 + pr.number]

    with caplog.at_level(logging.INFO, logger="greenlight"):
        ineligible_approvals.revoke_ineligible_approvals(
            cast("Any", None),
            [1, 2, 3],
            repo="pytorch/vision",
            states={1: _land(1), 2: _land(2), 3: _land(3)},
            bot_login=_BOT,
            get_pr=get_pr,
            dismiss=dismiss,
            failed=failed,
            cancel_event=threading.Event(),
            assessed_head={1: "judged1", 2: "judged2"}.get,
        )

    # PR 2 was pushed after its files were judged, and a dismissal is never restored without a push,
    # so it waits for the next pass. PR 3 was judged ineligible without a files read: no head to pin.
    assert repos == ["pytorch/vision", "pytorch/vision", "pytorch/vision"]
    assert dismissed == [1, 3]
    assert failed == []
    assert "PR #2 moved past the head its files were judged at; left for the next pass" in caplog.text


def test_dismiss_each_returns_counts_and_handles_empty_bot_errors_and_timeouts():
    assert (
        ineligible_approvals.dismiss_each(
            cast("Any", None),
            [],
            repo="pytorch/vision",
            bot_login="",
            message="msg",
            why="is off",
            get_pr=cast("Any", None),
            dismiss=cast("Any", None),
            failed=[],
            cancel_event=threading.Event(),
        )
        == {}
    )

    with pytest.raises(ValueError, match="BOT_LOGIN must be the greenlight App login"):
        ineligible_approvals.dismiss_each(
            cast("Any", None),
            [1],
            repo="pytorch/vision",
            bot_login="human",
            message="msg",
            why="is off",
            get_pr=cast("Any", None),
            dismiss=cast("Any", None),
            failed=[],
            cancel_event=threading.Event(),
        )

    failed: list[int] = []
    cancel_event = threading.Event()

    def get_pr(_client: Any, _repo: str, number: int) -> Any:
        if number == 2:
            raise RateLimitExceededException(403)
        return _PR(number, _Head(f"sha{number}"))

    def dismiss(pr: Any, *, bot_login: str, message: str) -> list[int]:
        return [10] if pr.number == 1 else []

    outcomes = ineligible_approvals.dismiss_each(
        cast("Any", None),
        [1, 2, 3],
        repo="pytorch/vision",
        bot_login=_BOT,
        message="msg",
        why="is off",
        get_pr=get_pr,
        dismiss=dismiss,
        failed=failed,
        cancel_event=cancel_event,
    )
    assert outcomes == {1: 1, 3: 0}
    assert failed == [2]
    assert cancel_event.is_set()

    def timeout_pr(_client: Any, _repo: str, _number: int) -> Any:
        raise IterationTimeout

    with pytest.raises(IterationTimeout):
        ineligible_approvals.dismiss_each(
            cast("Any", None),
            [1],
            repo="pytorch/vision",
            bot_login=_BOT,
            message="msg",
            why="is off",
            get_pr=timeout_pr,
            dismiss=dismiss,
            failed=[],
            cancel_event=threading.Event(),
        )
