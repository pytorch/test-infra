"""One run's reads of a ``gate`` repo's PRs for the approval-backing check (``approval_backing``).

``TickReads`` reads each PR's GreenLight reviews at most once a run, judges every live approval with
``backing_judge.judge`` on the run's ledger, rules and clock, and dismisses the unbacked ones after judging them
again on a fresh read of the PR. Every read records its attempt in the memory (``BackingMemory.attempts``). A read
whose judgement settles (backed, nothing live, or its dismissals done) stores the PR's key in the memory's; a PR
judged held, waiting or unknown joins ``waiting`` and keeps its earlier key, or none, so it is read again next run:
a held approval's key does not change when the head's gate check completes. While the rules answer is unknown no
read settles: a PR left with a live GreenLight approval joins ``waiting``, so it is judged again once the rules can
be read, and one without keeps its earlier key, or none.

An approval given on a commit other than the PR's head needs the head's ``GATE_CHECK_NAME`` check runs
(``gate_check_passed``), read at most once per head a run and only for such an approval. A rate limit on any read
sets ``cancel_event``; a check-run read that fails otherwise is logged and leaves the approval unknown.

Each live approval's base is recorded at first sight in ``BackingMemory.approval_bases``: a read whose reviews read
succeeded records the listed base for every live approval that has none and never overwrites one already recorded,
so a failed dismissal or an unknown stack lookup leaves the change for the next read to see. Each judgement, the
fresh read's included, compares the approval's recorded base with the base it judges: an approval first seen now
(never read, its memory started cold, or posted after a retarget) only records its base, so it is never dismissed
for a changed base. A read keeps the entries of its live approvals only; one whose reviews read failed changes none.

A PR on a base other than ``TARGET_BRANCH`` is judged on whether its GitHub-native stack ends there: one lookup per
read of the PR (the listed pull's own payload, ``_rawData``, and the fresh read's ``approvals.PullFacts.based``),
through ``resolver`` (``NativeStackResolver.gate``) or, without one, from that payload alone, where a missing stack
reads as not on ``TARGET_BRANCH``. A lookup is skipped once ``cancel_event`` is set or ``until`` has passed; a
skipped or failed lookup (a rate limit also sets ``cancel_event``) leaves the approval unknown, so the PR waits and
keeps its earlier key.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from greenlight import approvals, backing_judge, github_client, merge_authz
from greenlight.approvals import PullView, payload_mapping
from greenlight.constants import GATE_CHECK_NAME, IN_FLIGHT_STATUSES, TARGET_BRANCH
from greenlight.guards import IterationTimeout
from greenlight.ineligible_approvals import dismiss_each

if TYPE_CHECKING:
    import threading
    from collections.abc import Callable, Iterable
    from datetime import datetime

    from github import Github
    from github.PullRequest import PullRequest

    from greenlight.approvals import PullFacts, ReviewReader, ReviewRecord
    from greenlight.backing_judge import Judgement
    from greenlight.backing_memory import BackingKey, BackingMemory, BackingSweep
    from greenlight.gate_rules import GateRules
    from greenlight.github_types import _BasedPR
    from greenlight.stack_lookup import NativeStackResolver
    from greenlight.state import PRState

logger = logging.getLogger(__name__)

CHECK_RUNS_PER_PAGE = 100
_CHECK_COMPLETED = "completed"
_CHECK_SUCCESS = "success"
_DISMISS_MESSAGE = "GreenLight's approval no longer applies"
_UNSETTLED = frozenset({"held", "waiting", "unknown"})


def gate_check_passed(client: Github, repo: str, sha: str) -> bool:
    """Whether any ``GATE_CHECK_NAME`` check run on commit ``sha`` of ``repo`` completed with success, over every
    page; a read failure or a payload of an unexpected shape raises."""
    page = 1
    while True:
        _headers, data = client.requester.requestJsonAndCheck(
            "GET",
            f"/repos/{repo}/commits/{sha}/check-runs",
            parameters={"check_name": GATE_CHECK_NAME, "filter": "all", "per_page": CHECK_RUNS_PER_PAGE, "page": page},
        )
        runs = payload_mapping(data, f"check runs page {page} of {sha} in {repo}").get("check_runs")
        if not isinstance(runs, list):
            raise ValueError(f"check runs page {page} of {sha} in {repo} holds no check_runs list")
        if any(_succeeded(run) for run in runs):
            return True
        if len(runs) < CHECK_RUNS_PER_PAGE:
            return False
        page += 1


def _succeeded(run: Any) -> bool:
    fields = payload_mapping(run, "check run")
    return fields.get("status") == _CHECK_COMPLETED and fields.get("conclusion") == _CHECK_SUCCESS


@dataclass(frozen=True, slots=True)
class Ledger:
    """The run's ClickHouse reads: each PR's latest non-shadow row and verdict, and the ledger's newest version."""

    gates: dict[int, PRState]
    verdicts: dict[int, PRState]
    newest: datetime | None

    def drives(self, number: int) -> bool:
        """Whether ``number`` is a ledger PR: it has a verdict, or its latest row is in flight."""
        row = self.gates.get(number)
        return number in self.verdicts or (row is not None and row.status in IN_FLIGHT_STATUSES)


@dataclass
class TickReads:
    """One run's reads and dismissals on a gate repo; every judgement uses the run's ledger, rules and clock.

    ``sweep`` is None when the run sweeps nothing (a ``shadow`` entry). ``ledger`` is None when it could not be
    read, ``rules`` when they could not. ``keys`` holds each open PR's key this run; ``backing`` is the memory a
    settled read stores its PR's key in and every read its attempt. ``monotonic`` is the clock ``read_all``'s
    ``until`` is on. ``gate_checks`` holds each head's ``read_gate_check`` answer this run (None: it failed).
    ``resolver`` looks up a native stack's trunk (None: the PR's payload alone answers).
    """

    repo: str
    client: Github
    reader: ReviewReader
    sweep: BackingSweep | None
    pulls: dict[int, PullRequest]
    ledger: Ledger | None
    rules: GateRules | None
    keys: dict[int, BackingKey]
    backing: BackingMemory
    now: datetime
    bot_login: str
    cancel_event: threading.Event
    monotonic: Callable[[], float]
    read_gate_check: Callable[[Github, str, str], bool] = gate_check_passed
    resolver: NativeStackResolver | None = None
    gate_checks: dict[str, bool | None] = field(default_factory=dict)
    tried: set[int] = field(default_factory=set)
    checked: set[int] = field(default_factory=set)
    waiting: set[int] = field(default_factory=set)
    failed: list[int] = field(default_factory=list)
    dismissed: int = 0

    def judge(
        self,
        approval: ReviewRecord,
        number: int,
        head: str,
        base: str,
        *,
        stack_on_main: Callable[[], bool | None],
        previous_base: str | None,
    ) -> Judgement:
        ledger = self.ledger
        return backing_judge.judge(
            approval,
            repo=self.repo,
            head=head,
            base=base,
            gate=None if ledger is None else ledger.gates.get(number),
            rules=self.rules,
            gate_passed=lambda: self.gate_passed(head),
            stack_on_main=stack_on_main,
            previous_base=previous_base,
            ledger_newest=None if ledger is None else ledger.newest,
            now=self.now,
            ledger_known=ledger is not None,
        )

    def gate_passed(self, head: str) -> bool | None:
        """Whether the gate's check passed on ``head``, read once a run; None when the read failed."""
        if head in self.gate_checks:
            return self.gate_checks[head]
        try:
            passed: bool | None = self.read_gate_check(self.client, self.repo, head)
        except IterationTimeout:
            raise
        except Exception as exc:
            if github_client.is_rate_limit_error(exc):
                self.cancel_event.set()
            logger.error(
                "%s: cannot read the %s check runs on %s: %s", self.repo, GATE_CHECK_NAME, head, exc, exc_info=True
            )
            passed = None
        self.gate_checks[head] = passed
        return passed

    def stack_on_main(self, number: int, pr: _BasedPR, until: float | None) -> Callable[[], bool | None]:
        """Whether ``pr``'s native stack ends on ``TARGET_BRANCH``, looked up once on the first call; None when the
        lookup failed or was skipped."""
        found: list[bool | None] = []

        def answer() -> bool | None:
            if not found:
                found.append(self._look_up_stack(number, pr, until))
            return found[0]

        return answer

    def _look_up_stack(self, number: int, pr: _BasedPR, until: float | None) -> bool | None:
        if self.cancel_event.is_set() or (until is not None and self.monotonic() >= until):
            logger.warning(
                "%s: PR #%d's native stack lookup skipped past the deadline or a rate limit", self.repo, number
            )
            return None
        try:
            if self.resolver is None:
                trunk = merge_authz.native_stack_trunk(pr)
            else:
                trunk = self.resolver.trunk(self.client, self.repo, number, pr)
        except IterationTimeout:
            raise
        except Exception as exc:
            if github_client.is_rate_limit_error(exc):
                self.cancel_event.set()
            logger.error(
                "%s: cannot look up PR #%d's native stack on base %s: %s",
                self.repo,
                number,
                pr.base.ref,
                exc,
                exc_info=True,
            )
            return None
        if not merge_authz.is_target_branch(trunk):
            logger.info("%s: PR #%d's native stack trunk is %r, not %s", self.repo, number, trunk, TARGET_BRANCH)
        return merge_authz.is_target_branch(trunk)

    def read_all(self, numbers: Iterable[int], *, until: float | None = None) -> list[int]:
        """Check each PR in ``numbers`` not tried yet this run, until a rate limit, or until ``monotonic`` reaches
        ``until`` (None: no limit) before a read; the PRs it tried, in order."""
        tried: list[int] = []
        for number in numbers:
            if self.cancel_event.is_set() or (until is not None and self.monotonic() >= until):
                break
            if number in self.tried:
                continue
            self.read(number, until=until)
            tried.append(number)
        return tried

    def read(self, number: int, *, until: float | None = None) -> None:
        self.tried.add(number)
        self.backing.attempts.record(number)
        if self.sweep is not None:
            self.sweep.attempts.record(number)
        try:
            reviews = self.reader.reviews(self.repo, number)
        except IterationTimeout:
            raise
        except Exception as exc:
            if github_client.is_rate_limit_error(exc):
                self.cancel_event.set()
            logger.error("%s: cannot read GreenLight's reviews on PR #%d: %s", self.repo, number, exc, exc_info=True)
            self.failed.append(number)
            return
        pull = self.pulls[number]
        live = approvals.live_approvals(reviews, self.bot_login)
        recorded = self._record_bases(number, live, pull.base.ref)
        dismissed_before = self.dismissed
        listed = self.stack_on_main(number, PullView(pull.head, pull.base, pull._rawData), until)
        judged = {
            self.judge(
                approval,
                number,
                pull.head.sha,
                pull.base.ref,
                stack_on_main=listed,
                previous_base=recorded[approval.id],
            ).state
            for approval in live
        }
        if "unbacked" in judged:
            if not self.dismiss(number, reviews, recorded=recorded, until=until):
                return
        elif judged & _UNSETTLED:
            self.waiting.add(number)
        if self.rules is None and len(live) > self.dismissed - dismissed_before:
            self.waiting.add(number)
        if number not in self.waiting and self.rules is not None:
            self.backing.keys[number] = self.keys[number]
        self.checked.add(number)
        if self.sweep is not None:
            self.sweep.checked.add(number)

    def _record_bases(self, number: int, live: list[ReviewRecord], base: str) -> dict[int, str]:
        """Each of ``live``'s recorded bases, ``base`` recorded for those with none; the PR's entries of approvals no
        longer live are dropped."""
        earlier = self.backing.approval_bases.get(number, {})
        recorded = {approval.id: earlier.get(approval.id, base) for approval in live}
        if recorded:
            self.backing.approval_bases[number] = recorded
        else:
            self.backing.approval_bases.pop(number, None)
        return recorded

    def dismiss(
        self, number: int, reviews: list[ReviewRecord], *, recorded: dict[int, str], until: float | None
    ) -> bool:
        """Judge the live approvals again on a fresh read of the PR, each against its base in ``recorded``, and dismiss
        the unbacked ones; whether the read and its dismissals succeeded."""

        def dismiss_unbacked(fresh: PullFacts, *, bot_login: str, message: str) -> list[int]:
            on_main = self.stack_on_main(number, fresh.based(), until)
            dismissed: list[int] = []
            for approval in approvals.live_approvals(reviews, bot_login):
                judgement = self.judge(
                    approval,
                    number,
                    fresh.head_sha,
                    fresh.base_ref,
                    stack_on_main=on_main,
                    previous_base=recorded.get(approval.id),
                )
                if judgement.state in _UNSETTLED:
                    self.waiting.add(number)
                elif judgement.state == "unbacked":
                    approvals.dismiss_review(
                        self.client.requester, self.repo, number, approval.id, f"{message}: {judgement.reason}."
                    )
                    self.dismissed += 1
                    dismissed.append(approval.id)
            return dismissed

        outcome = dismiss_each(
            self.client,
            [number],
            repo=self.repo,
            bot_login=self.bot_login,
            message=_DISMISS_MESSAGE,
            why=f"in {self.repo}, as no LAND row backs it",
            get_pr=lambda _client, repo, pr: self.reader.pull(repo, pr),  # type: ignore[arg-type,return-value]
            dismiss=dismiss_unbacked,
            failed=self.failed,
            cancel_event=self.cancel_event,
        )
        return number in outcome
