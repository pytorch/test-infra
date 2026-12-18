"""Whether GreenLight's ledger backs a live GreenLight approval on a ``gate`` repo (``approval_backing``).

``judge`` applies the rules in order; ``read_newest_version`` reads the ledger's newest row version, which
tells an approval whose LAND row may still be on its way from one the ledger has moved past. ``judge`` reads no
GitHub event log: a base is compared by name with the one the check recorded when it first saw the approval, so a
rewritten lower branch, or a retarget there and back between two reads, goes unseen.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal, NamedTuple

from greenlight import approvals, clickhouse_client, merge_authz, state
from greenlight.constants import (
    BACKING_WAIT_MAX,
    GATE_CHECK_NAME,
    IN_FLIGHT_STATUSES,
    LEDGER_MARGIN,
    RETRY_STATUSES,
    STATUS_LAND,
    STATUS_REVERTED,
    TARGET_BRANCH,
    TERMINAL_STATUSES,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from clickhouse_connect.driver.client import Client

    from greenlight.approvals import ReviewRecord
    from greenlight.gate_rules import GateRules
    from greenlight.state import PRState

_LEDGER_NEWEST_QUERY = "SELECT maxOrNull(version) AS newest FROM misc.greenlight_pr_state"
_UNSETTLED_STATUSES = IN_FLIGHT_STATUSES | TERMINAL_STATUSES | RETRY_STATUSES


class Judgement(NamedTuple):
    state: Literal["backed", "held", "waiting", "unbacked", "unknown"]
    reason: str = ""


BACKED = Judgement("backed")
HELD = Judgement("held")
WAITING = Judgement("waiting")
UNKNOWN = Judgement("unknown", "the ledger could not be read")
GATE_UNKNOWN = Judgement("unknown", f"the gate rules or the head's {GATE_CHECK_NAME} check could not be read")


def read_newest_version(*, connect: Callable[[], Client] = clickhouse_client.connect) -> datetime | None:
    """The ledger's newest row version over every repo, as naive UTC; None when it holds no row."""
    rows = state._query(connect, _LEDGER_NEWEST_QUERY, {})
    newest = rows[0]["newest"] if rows else None
    return None if newest is None else state.naive_utc(newest)


def judge(
    approval: ReviewRecord,
    *,
    repo: str,
    head: str,
    base: str,
    gate: PRState | None,
    rules: GateRules | None,
    gate_passed: Callable[[], bool | None],
    stack_on_main: Callable[[], bool | None],
    previous_base: str | None,
    ledger_newest: datetime | None,
    now: datetime,
    ledger_known: bool = True,
) -> Judgement:
    """Whether GreenLight's live ``approval`` is backed, held, waiting, unbacked or unknown; the first rule that
    applies decides.

    1. ``rules`` say GreenLight's gate is not enforced (None, unknown, skips this rule): unbacked.
    2. The base is not ``TARGET_BRANCH``: ``stack_on_main()``, called only here, says whether the PR's
       GitHub-native stack ends on ``TARGET_BRANCH`` (None: the lookup could not tell). False: unbacked; None:
       unknown.
    3. It was not given on ``head`` (``approvals.on_commit``). ``gate_passed()``, called only here, says whether a
       ``GATE_CHECK_NAME`` check run on ``head`` completed with success (None: it could not be read). With the
       rules unknown, or no answer: unknown. A passed check either never saw this approval or passed on writers'
       approvals of the head: unbacked. Otherwise held: the gate holds the merge on it until the head's own
       review approves again or revokes it.
    4. ``previous_base``, the PR's base when the check first saw this approval live (None: none recorded), is not
       ``base``: unbacked, since GreenLight reviewed the PR's diff against another base.
    5. ``ledger_known`` is False (the ledger could not be read, so ``gate`` and ``ledger_newest`` say nothing):
       unknown.
    6. ``gate``, the PR's latest non-shadow row, is a LAND on ``head``: backed.
    7. ``gate`` is a REVERTED row: unbacked, since a reverted PR is never reviewed again.
    8. ``gate`` is newer than the approval: unbacked.
    9. ``gate`` is absent, in flight, a LAND on another head, or a NO_LAND, CANCELLED or FAILED row no newer than
       the approval, the ledger's newest row (naive UTC, as ``now``) is not ``LEDGER_MARGIN`` past the approval,
       and the approval is younger than ``BACKING_WAIT_MAX``: waiting, since its LAND row may not be ingested yet.
    10. Otherwise: unbacked.
    """
    if rules is not None and not rules.enforced:
        return Judgement("unbacked", f"GreenLight's gate is not enforced on {repo}: {'; '.join(rules.problems)}")
    if not merge_authz.is_target_branch(base):
        on_main = stack_on_main()
        if on_main is None:
            return Judgement("unknown", f"the native stack of base {base} could not be looked up")
        if not on_main:
            return Judgement("unbacked", f"the base is {base}, whose stack does not end on {TARGET_BRANCH}")
    if not approvals.on_commit(approval, head):
        passed = None if rules is None else gate_passed()
        if passed is None:
            return GATE_UNKNOWN
        if not passed:
            return HELD
        given = approval.commit_id or "an unknown commit"
        return Judgement(
            "unbacked", f"it was given on {given}, not on the head {head}, whose {GATE_CHECK_NAME} check passed"
        )
    if previous_base is not None and previous_base != base:
        return Judgement("unbacked", f"its base changed from {previous_base} to {base} after GreenLight approved it")
    if not ledger_known:
        return UNKNOWN
    if gate is not None and gate.status == STATUS_LAND and approvals.same_sha(gate.head_sha, head):
        return BACKED
    if gate is not None and gate.status == STATUS_REVERTED:
        return Judgement("unbacked", f"GreenLight's latest row for the PR is {STATUS_REVERTED}")
    submitted = None if approval.submitted_at is None else state.naive_utc(approval.submitted_at)
    if gate is not None and submitted is not None and gate.version > submitted:
        return Judgement("unbacked", f"a newer {gate.status} row")
    unsettled = gate is None or gate.status in _UNSETTLED_STATUSES
    if (
        unsettled
        and submitted is not None
        and (ledger_newest is None or ledger_newest < submitted + LEDGER_MARGIN)
        and now - submitted < BACKING_WAIT_MAX
    ):
        return WAITING
    return Judgement("unbacked", "no LAND row backs it on the head")
