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


def _revoke_with(still_refused: Any, numbers: list[int], failed: list[int]) -> list[int]:
    dismissed: list[int] = []

    def dismiss(pr: Any, *, bot_login: str, message: str) -> list[int]:
        dismissed.append(pr.number)
        return [900 + pr.number]

    ineligible_approvals.revoke_ineligible_approvals(
        cast("Any", None),
        numbers,
        repo="pytorch/vision",
        states={number: _land(number) for number in numbers},
        bot_login=_BOT,
        get_pr=lambda _client, _repo, number: cast("Any", _PR(number, _Head(f"sha{number}"))),
        dismiss=dismiss,
        failed=failed,
        cancel_event=threading.Event(),
        assessed_head=lambda _number: None,
        still_refused=still_refused,
    )
    return dismissed


def test_a_pr_no_longer_refused_on_its_fresh_read_keeps_its_approval(caplog):
    asked: list[tuple[int, int]] = []

    def still_refused(number: int, pr: Any) -> bool:
        asked.append((number, pr.number))
        return number != 2

    failed: list[int] = []
    with caplog.at_level(logging.INFO, logger="greenlight"):
        dismissed = _revoke_with(still_refused, [1, 2], failed)

    assert asked == [(1, 1), (2, 2)]
    assert dismissed == [1]
    assert failed == []
    assert "PR #2 is no longer refused on a fresh read; left for the next pass" in caplog.text


def test_a_refusal_that_cannot_be_rechecked_keeps_the_approval_and_fails_the_pr(caplog):
    def still_refused(number: int, pr: Any) -> bool:
        raise RuntimeError("lookup down")

    failed: list[int] = []
    with caplog.at_level(logging.ERROR, logger="greenlight"):
        dismissed = _revoke_with(still_refused, [1], failed)

    assert dismissed == []
    assert failed == [1]
    assert "failed to revoke greenlight approval on PR #1" in caplog.text


@dataclass(frozen=True)
class _BaseRepo:
    default_branch: str = "main"


@dataclass(frozen=True)
class _Base:
    ref: str
    repo: _BaseRepo = _BaseRepo()


@dataclass(frozen=True)
class _LivePR:
    base: _Base
    head: _Head = _Head("sha")
    raw_data: dict[str, object] | None = None


def _live(base: str, trunk: str | None = None) -> Any:
    return _LivePR(_Base(base), raw_data={} if trunk is None else {"stack": {"base": {"ref": trunk}}})


@pytest.mark.parametrize(
    ("pr", "refused"),
    [
        pytest.param(_live("main"), False, id="now-on-main"),
        pytest.param(_live("part-1", "main"), False, id="now-in-a-native-stack-on-main"),
        pytest.param(_live("part-1", "release/2.9"), True, id="stack-on-another-trunk"),
        pytest.param(_LivePR(_Base("gh/a/1/base"), _Head("sha"), {}), True, id="ghstack"),
    ],
)
def test_base_recheck_rejudges_only_a_pr_refused_on_its_base_under_the_strict_rule(pr, refused):
    check = ineligible_approvals.base_recheck({1}.__contains__, None)

    assert check(1, pr) is refused
    assert check(2, pr) is True


def test_base_recheck_asks_the_resolver_and_lets_its_failure_through():
    asked: list[int] = []

    def resolve_for(number: int) -> Any:
        asked.append(number)

        def resolve(_pr: object) -> str | None:
            raise RuntimeError("lookup down")

        return resolve

    check = ineligible_approvals.base_recheck(lambda _number: True, resolve_for)

    with pytest.raises(RuntimeError, match="lookup down"):
        check(7, _live("part-1"))
    assert asked == [7]
    assert check(8, _live("main")) is False
