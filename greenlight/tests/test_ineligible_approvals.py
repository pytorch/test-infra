from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast

from greenlight import ineligible_approvals
from greenlight.constants import STATUS_LAND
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

    def get_pr(_client: Any, _repo: str, number: int) -> Any:
        return _PR(number, _Head(live_heads.get(number, f"listed{number}")))

    def dismiss(pr: Any, *, bot_login: str, message: str) -> list[int]:
        dismissed.append(pr.number)
        return [900 + pr.number]

    with caplog.at_level(logging.INFO, logger="greenlight"):
        ineligible_approvals.revoke_ineligible_approvals(
            cast("Any", None),
            [1, 2, 3],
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
    assert dismissed == [1, 3]
    assert failed == []
    assert "PR #2 moved past the head its files were judged at; left for the next pass" in caplog.text
