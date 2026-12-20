from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import threading
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from github import RateLimitExceededException

from greenlight import approval_backing, merge_authz
from greenlight.approvals import GREENLIGHT_LOGIN
from greenlight.backing_memory import Attempts, BackingKey, BackingMemory, BackingSweep
from greenlight.constants import (
    BACKING_WAIT_MAX,
    GATE_CHECK_NAME,
    LEDGER_MARGIN,
    STATUS_AI_REVIEW_DISPATCHED,
    STATUS_AI_REVIEW_STARTED,
    STATUS_CANCELLED,
    STATUS_FAILED,
    STATUS_LAND,
    STATUS_NO_LAND,
    STATUS_REVERTED,
    TERMINAL_STATUSES,
)
from greenlight.gate_rules import GateRules
from greenlight.guards import IterationTimeout
from greenlight.repo_config import RepoEntry
from greenlight.scan_memory import ScanMemory
from greenlight.state import PRState

_REPO = "pytorch/vision"
_ENFORCED = GateRules(enforced=True)
_ENTRY = RepoEntry(_REPO, "greenlight", "gate", "merge_rules", "active")
_SHADOW = RepoEntry(_REPO, "greenlight", "gate", "merge_rules", "shadow")
_BOT = GREENLIGHT_LOGIN
_HEAD = "a" * 40
_OLD = "b" * 40
_NOW = datetime(2026, 11, 17, 12, 0, 0)
_GIVEN = _NOW - timedelta(minutes=5)
_ROW_TIME = _GIVEN - timedelta(minutes=1)
_PREFIX = "GreenLight's approval no longer applies: "
_PULL_URL = re.compile(rf"/repos/{_REPO}/pulls/(\d+)$")
_REVIEWS_URL = re.compile(rf"/repos/{_REPO}/pulls/(\d+)/reviews$")
_DISMISS_URL = re.compile(rf"/repos/{_REPO}/pulls/(\d+)/reviews/(\d+)/dismissals$")
_CHECKS_URL = re.compile(rf"/repos/{_REPO}/commits/([0-9a-f]+)/check-runs$")
TICK_INTERVAL = timedelta(minutes=2)
_PASSED = [{"name": GATE_CHECK_NAME, "status": "completed", "conclusion": "success"}]
_LATE = f", whose {GATE_CHECK_NAME} check passed"


def _round_trip(memory: ScanMemory) -> ScanMemory:
    return ScanMemory.from_bytes(memory.to_bytes())


@dataclass
class _Ref:
    sha: str = ""
    ref: str = ""


@dataclass
class _Pull:
    number: int
    head: _Ref
    base: _Ref
    updated_at: datetime | None
    trunk: str | None = None

    @property
    def _rawData(self) -> dict[str, Any]:
        return _raw(self.head.ref, self.trunk)


def _raw(head_ref: str, trunk: str | None) -> dict[str, Any]:
    raw: dict[str, Any] = {"head": {"ref": head_ref, "label": f"pytorch:{head_ref}"}}
    if trunk is not None:
        raw["stack"] = {"base": {"ref": trunk}}
    return raw


def _pull(
    number: int,
    head: str = _HEAD,
    base: str = "main",
    updated_at: datetime | None = _GIVEN,
    trunk: str | None = None,
) -> _Pull:
    return _Pull(number, _Ref(sha=head, ref=f"branch-{number}"), _Ref(ref=base), updated_at, trunk)


def _review(review_id: int, *, commit: str = _HEAD, given: datetime = _GIVEN, login: str = _BOT) -> dict[str, Any]:
    return {
        "id": review_id,
        "user": {"login": login, "type": "Bot"},
        "state": "APPROVED",
        "commit_id": commit,
        "submitted_at": given.isoformat() + "Z",
    }


def _row(number: int, status: str, *, head: str = _HEAD, version: datetime = _ROW_TIME) -> PRState:
    return PRState(pr_number=number, status=status, eval_hash="e" * 64, head_sha=head, version=version, run_id=9)


class _GitHub:
    """A client and its requester: PR and review reads answer 304 to a current ETag; dismissals are recorded.

    A failing read in ``slow`` takes that many seconds before it fails (``stalled`` sums them). ``checks`` holds
    each commit's gate check runs (none by default) and ``check_errors`` a commit's failing check-run read;
    ``check_reads`` records each commit read, outside ``reads`` and the run's clock.
    """

    def __init__(self) -> None:
        self.requester = self
        self.reviews: dict[int, list[dict[str, Any]]] = {}
        self.fresh: dict[int, tuple[str, str]] = {}
        self.fresh_trunks: dict[int, str | None] = {}
        self.errors: dict[tuple[str, int], BaseException] = {}
        self.slow: dict[tuple[str, int], float] = {}
        self.stalled = 0.0
        self.reads: list[tuple[str, int, int]] = []
        self.dismissals: list[tuple[int, int, str]] = []
        self.checks: dict[str, list[dict[str, Any]]] = {}
        self.check_errors: dict[str, BaseException] = {}
        self.check_reads: list[str] = []
        self.closed = 0

    def close(self) -> None:
        self.closed += 1

    def _answer(self, kind: str, number: int, body: Any, headers: dict[str, str] | None) -> tuple[dict[str, Any], Any]:
        error = self.errors.get((kind, number))
        if error is not None:
            self.stalled += self.slow.get((kind, number), 0.0)
            raise error
        etag = '"' + hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest() + '"'
        if headers is not None and headers.get("If-None-Match") == etag:
            self.reads.append((kind, number, 304))
            return {"etag": etag}, None
        self.reads.append((kind, number, 200))
        return {"etag": etag}, body

    def requestJsonAndCheck(
        self,
        verb: str,
        url: str,
        parameters: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        input: Any | None = None,
    ) -> tuple[dict[str, Any], Any]:
        if verb == "PUT" and (match := _DISMISS_URL.match(url)):
            number, review_id = int(match[1]), int(match[2])
            error = self.errors.get(("dismiss", number))
            if error is not None:
                raise error
            assert input is not None
            assert input["event"] == "DISMISS"
            self.dismissals.append((number, review_id, input["message"]))
            for review in self.reviews[number]:
                if review["id"] == review_id:
                    review["state"] = "DISMISSED"
            return {}, {}
        if match := _CHECKS_URL.match(url):
            sha = match[1]
            assert parameters == {"check_name": GATE_CHECK_NAME, "filter": "all", "per_page": 100, "page": 1}
            self.check_reads.append(sha)
            if (error := self.check_errors.get(sha)) is not None:
                raise error
            runs = self.checks.get(sha, [])
            return {}, {"total_count": len(runs), "check_runs": runs}
        if match := _REVIEWS_URL.match(url):
            assert parameters == {"per_page": 100, "page": 1}
            number = int(match[1])
            return self._answer("reviews", number, self.reviews.get(number, []), headers)
        if match := _PULL_URL.match(url):
            number = int(match[1])
            head, base = self.fresh[number]
            raw = _raw(f"branch-{number}", self.fresh_trunks.get(number))
            body = {
                **raw,
                "number": number,
                "state": "open",
                "head": {**raw["head"], "sha": head},
                "base": {"ref": base},
            }
            return self._answer("pull", number, body, headers)
        raise AssertionError(f"unexpected {verb} {url}")

    def read_numbers(self, kind: str = "reviews") -> list[int]:
        return [number for read, number, _status in self.reads if read == kind]


class _Run:
    """Runs of the check against fakes; ``pulls`` is what the listing returns and also each PR's fresh read, and
    the gate's check passed on each commit in ``passed``.

    Its monotonic clock is the number of GitHub reads so far, each taking one second, plus the time slow failures
    took.
    """

    def __init__(
        self,
        pulls: list[_Pull],
        *,
        reviews: dict[int, list[dict[str, Any]]] | None = None,
        rows: dict[int, PRState] | None = None,
        ledger: datetime | None = _GIVEN,
        rules: GateRules | BaseException = _ENFORCED,
        entry: RepoEntry = _ENTRY,
        passed: tuple[str, ...] = (),
    ) -> None:
        self.entry = entry
        self.github = _GitHub()
        self.github.reviews = reviews or {}
        self.github.checks = dict.fromkeys(passed, _PASSED)
        self.pulls = pulls
        self.rows = rows or {}
        self.verdicts: dict[int, PRState] | None = None
        self.ledger = ledger
        self.rules = rules
        self.memory = ScanMemory()
        self.clock = _NOW
        self.gate_reads: list[list[int]] = []
        self.rule_reads = 0
        self.gates_error: BaseException | None = None
        self.ledger_error: BaseException | None = None
        self.resolver: Any = None

    def _gates(self, repo: str, numbers: list[int]) -> tuple[dict[int, PRState], dict[int, PRState]]:
        assert repo == _REPO
        self.gate_reads.append(list(numbers))
        if self.gates_error is not None:
            raise self.gates_error
        gates = {number: row for number, row in self.rows.items() if number in numbers}
        if self.verdicts is not None:
            return gates, self.verdicts
        return gates, {number: row for number, row in gates.items() if row.status in TERMINAL_STATUSES}

    def _rules(self, client: Any, repo: str) -> GateRules:
        assert (client, repo) == (self.github, _REPO)
        self.rule_reads += 1
        if isinstance(self.rules, BaseException):
            raise self.rules
        return self.rules

    def monotonic(self) -> float:
        return float(len(self.github.reads)) + self.github.stalled

    def tick(
        self,
        make_config: Any,
        *,
        cancel_event: threading.Event | None = None,
        bot_login: str = _BOT,
        reads: int | None = None,
    ) -> approval_backing.BackingReport:
        """One run; ``reads`` sets its deadline that many reads after it starts (None: no deadline)."""
        for pull in self.pulls:
            self.github.fresh.setdefault(pull.number, (pull.head.sha, pull.base.ref))
            self.github.fresh_trunks.setdefault(pull.number, pull.trunk)
        return approval_backing.check(
            make_config(github_token="t"),
            entry=self.entry,
            memory=self.memory,
            bot_login=bot_login,
            build_github=self._build,
            cancel_event=cancel_event,
            now=lambda: self.clock,
            list_prs=lambda client, repo: list(self.pulls),  # type: ignore[arg-type]
            read_gates=self._gates,  # type: ignore[arg-type]
            read_ledger_newest=self._ledger,
            read_rules=self._rules,
            deadline=None if reads is None else self.monotonic() + reads,
            monotonic=self.monotonic,
            stack_resolver=self.resolver,
        )

    def _ledger(self) -> datetime | None:
        if self.ledger_error is not None:
            raise self.ledger_error
        return self.ledger

    def _build(self, token: str) -> Any:
        assert token == "t"
        return self.github


def _dismissed(run: _Run) -> list[tuple[int, int, str]]:
    return run.github.dismissals


def _sweep_checked(run: _Run, *numbers: int) -> None:
    """Start a sweep at ``_NOW`` that has checked ``numbers`` already, so it reads every other PR first."""
    run.memory.backing.start_sweep(_NOW, recorded=frozenset()).checked.update(numbers)


def test_a_land_row_on_the_head_backs_the_approval(make_config):
    run = _Run([_pull(7)], reviews={7: [_review(1)]}, rows={7: _row(7, STATUS_LAND)})

    report = run.tick(make_config)

    assert _dismissed(run) == []
    assert (report.dismissed, report.failed, report.errors, report.rules) == (0, (), (), GateRules(enforced=True))
    assert run.github.read_numbers() == [7]
    assert run.github.read_numbers("pull") == []
    assert run.github.closed == 1


def test_unenforced_rules_dismiss_every_live_approval(make_config):
    rules = GateRules(enforced=False, problems=("a merge_queue rule applies",))
    run = _Run(
        [_pull(7)],
        reviews={7: [_review(1), _review(2), _review(3, login="someone")]},
        rows={7: _row(7, STATUS_LAND)},
        rules=rules,
    )

    report = run.tick(make_config)

    reason = "GreenLight's gate is not enforced on pytorch/vision: a merge_queue rule applies."
    assert _dismissed(run) == [(7, 1, _PREFIX + reason), (7, 2, _PREFIX + reason)]
    assert (report.dismissed, report.rules, report.errors) == (2, rules, ())


@pytest.mark.parametrize(
    ("pull", "review", "row", "reason"),
    [
        pytest.param(
            _pull(7),
            _review(1, commit=_OLD),
            _row(7, STATUS_LAND),
            f"it was given on {_OLD}, not on the head {_HEAD}{_LATE}",
            id="commit",
        ),
        pytest.param(
            _pull(7, base="release/2.9"),
            _review(1),
            _row(7, STATUS_LAND),
            "the base is release/2.9, whose stack does not end on main",
            id="base",
        ),
        pytest.param(
            _pull(7),
            _review(1),
            _row(7, STATUS_REVERTED),
            "GreenLight's latest row for the PR is REVERTED",
            id="reverted",
        ),
        *(
            pytest.param(
                _pull(7),
                _review(1),
                _row(7, status, version=_GIVEN + timedelta(seconds=1)),
                f"a newer {status} row",
                id=f"newer-{status}",
            )
            for status in (STATUS_AI_REVIEW_STARTED, STATUS_NO_LAND, STATUS_CANCELLED, STATUS_FAILED)
        ),
    ],
)
def test_an_unbacked_approval_is_dismissed_with_its_reason(make_config, pull, review, row, reason):
    run = _Run([pull], reviews={7: [review]}, rows={7: row}, passed=(_HEAD,))

    report = run.tick(make_config)

    assert _dismissed(run) == [(7, 1, f"{_PREFIX}{reason}.")]
    assert report.dismissed == 1
    assert run.github.read_numbers("pull") == [7]
    assert run.memory.backing.waiting == frozenset()


@pytest.mark.parametrize(
    "row",
    [
        pytest.param(None, id="no-row"),
        pytest.param(_row(7, STATUS_AI_REVIEW_DISPATCHED), id="in-flight"),
        pytest.param(_row(7, STATUS_LAND, head=_OLD), id="land-for-another-head"),
    ],
)
def test_an_approval_the_ledger_has_not_moved_past_waits_and_is_read_again_next_tick(make_config, row):
    run = _Run(
        [_pull(n) for n in range(1, 15)],
        reviews={7: [_review(1)]},
        rows={} if row is None else {7: row},
        ledger=_GIVEN + LEDGER_MARGIN - timedelta(seconds=1),
    )
    run.memory.backing.start_sweep(_NOW, recorded=frozenset({7}))

    first = run.tick(make_config)
    assert (_dismissed(run), first.waiting) == ([], 1)
    assert run.memory.backing.waiting == frozenset({7})
    first_reads = run.github.read_numbers()
    assert (first_reads[0], first_reads.count(7)) == (7, 1)

    run.rows[7] = _row(7, STATUS_LAND)
    run.clock += TICK_INTERVAL
    second = run.tick(make_config)

    second_reads = run.github.read_numbers()[len(first_reads) :]
    assert (second_reads[0], second_reads.count(7)) == (7, 1)
    assert (second.waiting, run.memory.backing.waiting, _dismissed(run)) == (0, frozenset(), [])


def test_an_approval_the_ledger_has_moved_past_is_dismissed(make_config):
    run = _Run([_pull(7)], reviews={7: [_review(1)]}, ledger=_GIVEN + LEDGER_MARGIN)

    run.tick(make_config)

    assert _dismissed(run) == [(7, 1, f"{_PREFIX}no LAND row backs it on the head.")]


def test_an_approval_older_than_the_wait_max_is_dismissed(make_config):
    run = _Run([_pull(7)], reviews={7: [_review(1, given=_NOW - BACKING_WAIT_MAX)]}, ledger=None)

    run.tick(make_config)

    assert _dismissed(run) == [(7, 1, f"{_PREFIX}no LAND row backs it on the head.")]


def test_unknown_rules_are_an_error_and_the_approvals_are_judged_on_the_rest(make_config, caplog):
    run = _Run(
        [_pull(7), _pull(8)],
        reviews={7: [_review(1)], 8: [_review(2, commit=_OLD)]},
        rows={7: _row(7, STATUS_LAND), 8: _row(8, STATUS_LAND)},
        rules=ValueError("rules page 1 is not a list"),
    )

    with caplog.at_level(logging.ERROR, logger="greenlight"):
        report = run.tick(make_config)

    assert report.rules is None
    assert report.errors == ("GreenLight's gate rules on pytorch/vision could not be read: rules page 1 is not a list",)
    # 8's approval on another commit waits for the rules too, without reading the head's check runs.
    assert (_dismissed(run), run.github.check_reads) == ([], [])
    assert (run.memory.backing.waiting, run.memory.backing.keys) == (frozenset({7, 8}), {})
    assert any(record.exc_info for record in caplog.records if "cannot read GreenLight's gate rules" in record.message)


def test_a_fresh_read_on_the_approvals_commit_keeps_it(make_config):
    run = _Run([_pull(7, head=_OLD)], reviews={7: [_review(1)]}, rows={7: _row(7, STATUS_LAND)}, passed=(_OLD,))
    run.github.fresh[7] = (_HEAD, "main")

    report = run.tick(make_config)

    assert run.github.read_numbers("pull") == [7]
    assert (_dismissed(run), report.dismissed, report.failed) == ([], 0, ())


def test_a_fresh_read_can_make_an_unbacked_approval_wait(make_config):
    run = _Run([_pull(7, head=_OLD)], reviews={7: [_review(1)]}, ledger=None, passed=(_OLD,))
    run.github.fresh[7] = (_HEAD, "main")

    report = run.tick(make_config)

    assert (_dismissed(run), report.waiting) == ([], 1)
    assert run.memory.backing.waiting == frozenset({7})


def test_only_the_unbacked_approvals_are_dismissed_by_id(make_config):
    run = _Run(
        [_pull(7)],
        reviews={7: [_review(1, commit=_OLD), _review(2)]},
        rows={7: _row(7, STATUS_LAND)},
        passed=(_HEAD,),
    )

    report = run.tick(make_config)

    assert _dismissed(run) == [(7, 1, f"{_PREFIX}it was given on {_OLD}, not on the head {_HEAD}{_LATE}.")]
    assert report.dismissed == 1


def test_the_ledger_prs_are_read_on_the_first_tick_and_not_again_while_unchanged(make_config):
    pulls = [_pull(n) for n in range(1, 30)]
    rows = {5: _row(5, STATUS_LAND), 9: _row(9, STATUS_NO_LAND), 20: _row(20, STATUS_AI_REVIEW_STARTED)}
    run = _Run(pulls, reviews={5: [_review(1)]}, rows=rows)
    _sweep_checked(run, 5, 9, 20)

    first = run.tick(make_config)
    run.clock += TICK_INTERVAL
    second = run.tick(make_config)

    assert (first.changed_reads, second.changed_reads) == (3, 0)
    assert run.github.read_numbers()[:3] == [5, 9, 20]
    assert [read for read in run.github.reads if read[1] in (5, 9, 20)] == [
        ("reviews", 5, 200),
        ("reviews", 9, 200),
        ("reviews", 20, 200),
    ]
    assert _dismissed(run) == []


def _changed_key(run: _Run, change: str) -> None:
    pull = run.pulls[6]
    if change == "updated_at":
        pull.updated_at = _NOW
    elif change == "head":
        pull.head.sha = _OLD
        run.github.fresh[7] = (_OLD, "main")
        run.github.checks[_OLD] = _PASSED
    elif change == "base":
        pull.base.ref = "release/2.9"
        run.github.fresh[7] = (_HEAD, "release/2.9")
    elif change == "gate-row":
        run.rows[7] = _row(7, STATUS_LAND, version=_ROW_TIME + timedelta(seconds=1))
    else:
        run.rules = GateRules(enforced=False, problems=("a merge_queue rule applies",))


@pytest.mark.parametrize(
    ("change", "changed"),
    [
        ("updated_at", [7]),
        ("head", [7]),
        ("base", [7]),
        ("gate-row", [7]),
        # The rules answer is in every key: every PR read before (7, and the sweep's 1 to 4) is read again.
        ("rules", [7, 1, 2, 3, 4]),
    ],
)
def test_a_ledger_pr_whose_key_changed_is_read_again(make_config, change, changed):
    run = _Run([_pull(n) for n in range(1, 15)], reviews={7: [_review(1)]}, rows={7: _row(7, STATUS_LAND)})
    _sweep_checked(run, 7)
    run.tick(make_config)
    run.clock += TICK_INTERVAL
    assert run.tick(make_config).changed_reads == 0
    _changed_key(run, change)
    run.clock += TICK_INTERVAL

    before = len(run.github.reads)

    report = run.tick(make_config)

    assert report.changed_reads == len(changed)
    assert run.github.read_numbers()[before : before + len(changed)] == changed
    assert run.github.read_numbers().count(7) == 2
    assert len(_dismissed(run)) == (0 if change in ("updated_at", "gate-row") else 1)


def test_a_pr_read_by_the_sweep_is_read_again_once_its_update_time_moves(make_config):
    run = _Run([_pull(n) for n in range(1, 15)])
    run.tick(make_config)
    assert run.github.read_numbers() == [1, 2]
    run.github.reviews[1] = [_review(1, commit=_OLD)]
    run.github.checks[_HEAD] = _PASSED
    run.pulls[0].updated_at = _NOW
    run.clock += TICK_INTERVAL

    report = run.tick(make_config)

    assert report.changed_reads == 1
    assert run.github.read_numbers() == [1, 2, 1, 3, 4]
    assert _dismissed(run) == [(1, 1, f"{_PREFIX}it was given on {_OLD}, not on the head {_HEAD}{_LATE}.")]


def test_a_pr_never_read_outside_the_ledger_waits_for_the_sweep(make_config):
    run = _Run([_pull(n) for n in range(1, 15)], reviews={14: [_review(1, commit=_OLD)]})

    report = run.tick(make_config)

    assert (report.changed_reads, run.github.read_numbers(), _dismissed(run)) == (0, [1, 2], [])


def test_a_pr_whose_latest_row_is_in_flight_is_read_each_time_its_key_changes(make_config):
    run = _Run([_pull(n) for n in range(1, 15)], rows={9: _row(9, STATUS_AI_REVIEW_STARTED)})
    run.ledger = _GIVEN + LEDGER_MARGIN
    _sweep_checked(run, 9)

    first = run.tick(make_config)
    run.clock += TICK_INTERVAL
    unchanged = run.tick(make_config)
    run.github.reviews[9] = [_review(1)]
    run.rows[9] = _row(9, STATUS_AI_REVIEW_STARTED, version=_ROW_TIME + timedelta(seconds=1))
    run.clock += TICK_INTERVAL
    approved = run.tick(make_config)

    assert (first.changed_reads, unchanged.changed_reads, approved.changed_reads) == (1, 0, 1)
    assert run.github.read_numbers()[0] == 9
    assert run.github.read_numbers().count(9) == 2
    assert _dismissed(run) == [(9, 1, f"{_PREFIX}no LAND row backs it on the head.")]


@pytest.mark.parametrize("broken", ["gates", "ledger"])
def test_a_clickhouse_failure_is_an_error_and_only_the_rules_commit_and_base_dismiss(make_config, caplog, broken):
    run = _Run(
        [_pull(7), _pull(8), _pull(9, base="release/2.9")],
        reviews={7: [_review(1)], 8: [_review(2, commit=_OLD)], 9: [_review(3)]},
        rows={7: _row(7, STATUS_NO_LAND, version=_NOW)},
        passed=(_HEAD,),
    )
    run.memory.backing.waiting = frozenset({7, 8, 9})
    error = RuntimeError("clickhouse down")
    if broken == "gates":
        run.gates_error = error
    else:
        run.ledger_error = error

    with caplog.at_level(logging.ERROR, logger="greenlight"):
        report = run.tick(make_config)

    assert report.errors == ("GreenLight's ledger on pytorch/vision could not be read: clickhouse down",)
    assert any(record.exc_info for record in caplog.records if "cannot read GreenLight's ledger" in record.message)
    assert [(number, review) for number, review, _message in _dismissed(run)] == [(8, 2), (9, 3)]
    assert (report.changed_reads, report.waiting, run.memory.backing.waiting) == (0, 1, frozenset({7}))
    assert sorted(run.memory.backing.keys) == [8, 9]

    run.clock += TICK_INTERVAL
    run.tick(make_config)

    assert run.github.read_numbers().count(7) == 2


def test_a_clickhouse_failure_keeps_each_kept_row_so_an_unchanged_pr_is_not_read(make_config):
    run = _Run(
        [_pull(n, updated_at=_GIVEN.replace(tzinfo=UTC)) for n in range(1, 15)],
        reviews={7: [_review(1)]},
        rows={7: _row(7, STATUS_LAND), 8: _row(8, STATUS_LAND)},
    )
    _sweep_checked(run, 7, 8)
    run.tick(make_config)
    assert run.memory.backing.keys[7] == BackingKey(_GIVEN, _HEAD, "main", None, (STATUS_LAND, 9, _ROW_TIME), True)
    del run.memory.backing.keys[8]
    run.gates_error = RuntimeError("clickhouse down")
    run.clock += TICK_INTERVAL
    before = len(run.github.reads)

    report = run.tick(make_config)

    assert report.changed_reads == 0
    assert 7 not in run.github.read_numbers()[before:]
    assert 8 not in run.github.read_numbers()[before:]
    assert run.memory.backing.keys[7].gate_row == (STATUS_LAND, 9, _ROW_TIME)


def test_the_sweep_reads_every_open_pr_within_its_window_then_restarts(make_config):
    run = _Run([_pull(n) for n in range(1, 15)], rows={12: _row(12, STATUS_AI_REVIEW_STARTED)})
    reads: list[list[int]] = []
    reports = []
    for _ in range(8):
        before = len(run.github.reads)
        reports.append(run.tick(make_config))
        reads.append([number for _kind, number, _status in run.github.reads[before:]])
        run.clock += TICK_INTERVAL

    # 12 is a ledger PR (its row is in flight), so it is read on the first tick ahead of the sweep's slice.
    assert reads[:7] == [[12, 1, 2], [3, 4], [5, 6], [7, 8], [9, 10], [11, 13], [14]]
    assert [report.sweep_number for report in reports] == [1, 1, 1, 1, 1, 1, 1, 2]
    assert [(report.sweep_checked, report.sweep_pending) for report in reports[5:7]] == [(13, 1), (14, 0)]
    assert all(report.errors == () for report in reports)
    assert reads[7] == [12, 1]
    assert run.memory.backing.sweep is not None
    assert run.memory.backing.sweep_started_at == _NOW + 7 * TICK_INTERVAL


def test_a_sweep_past_its_window_is_an_error_and_goes_on_at_the_steady_rate(make_config):
    run = _Run([_pull(n) for n in range(1, 15)])
    for number in range(1, 15):
        run.github.errors[("reviews", number)] = ValueError("502")
    for _ in range(8):
        run.tick(make_config)
        run.clock += TICK_INTERVAL
    run.github.errors.clear()
    before = len(run.github.reads)

    late = run.tick(make_config)

    assert "sweep 1 incomplete after 15 minutes: 14 PRs unread" in late.errors
    assert late.sweep_reads == 2
    assert len(run.github.reads) - before == 2


def test_a_check_that_did_not_run_for_a_window_starts_a_new_sweep(make_config, caplog):
    run = _Run([_pull(n) for n in range(1, 15)])
    run.tick(make_config)
    run.clock += timedelta(minutes=16)

    with caplog.at_level(logging.INFO, logger="greenlight"):
        report = run.tick(make_config)

    assert report.errors == ()
    assert report.sweep_number == 2
    assert run.memory.backing.sweep is not None
    assert run.memory.backing.sweep_started_at == run.clock
    assert any("starting a new sweep" in record.message for record in caplog.records)


def test_a_failed_read_is_reported_and_stays_pending_in_the_sweep(make_config, caplog):
    run = _Run([_pull(1), _pull(2)])
    run.github.errors[("reviews", 1)] = ValueError("502")

    with caplog.at_level(logging.ERROR, logger="greenlight"):
        report = run.tick(make_config)

    assert report.failed == (1,)
    assert report.errors == ("the approval-backing check failed on 1 PR(s): [1]",)
    sweep = run.memory.backing.sweep
    assert sweep is not None
    assert sweep.pending([1, 2]) == [2, 1]
    assert any(record.exc_info for record in caplog.records if "PR #1" in record.message)
    del run.github.errors[("reviews", 1)]
    for _ in range(2):
        run.clock += TICK_INTERVAL
        assert run.tick(make_config).failed == ()
    assert run.github.read_numbers() == [2, 1]
    assert run.memory.backing.sweep is None


def test_a_failed_dismissal_is_reported_and_its_pr_stays_pending(make_config):
    run = _Run([_pull(7)], reviews={7: [_review(1, commit=_OLD)]}, passed=(_HEAD,))
    run.github.errors[("dismiss", 7)] = ValueError("422")

    report = run.tick(make_config)

    assert (report.failed, report.dismissed) == ((7,), 0)
    assert run.memory.backing.sweep is not None
    assert run.memory.backing.sweep.pending([7]) == [7]


def test_a_failed_read_of_a_waiting_pr_keeps_it_waiting(make_config):
    run = _Run([_pull(7)], reviews={7: [_review(1)]}, ledger=None)
    run.tick(make_config)
    run.github.errors[("reviews", 7)] = ValueError("502")
    run.clock += TICK_INTERVAL

    report = run.tick(make_config)

    assert report.failed == (7,)
    assert run.memory.backing.waiting == frozenset({7})


def test_a_rate_limit_on_a_review_read_sets_the_latch_and_ends_the_check(make_config):
    run = _Run([_pull(n) for n in range(1, 15)], rows={1: _row(1, STATUS_LAND), 2: _row(2, STATUS_LAND)})
    run.github.errors[("reviews", 1)] = RateLimitExceededException(403, {"message": "rate limit"}, {})
    latch = threading.Event()

    report = run.tick(make_config, cancel_event=latch)

    assert latch.is_set()
    assert run.github.read_numbers() == []
    assert (report.failed, report.changed_reads, report.sweep_reads) == ((1,), 1, 0)


def test_a_rate_limit_on_a_dismissal_sets_the_latch_and_ends_the_check(make_config):
    run = _Run(
        [_pull(1), _pull(2)], reviews={1: [_review(1, commit=_OLD)], 2: [_review(2, commit=_OLD)]}, passed=(_HEAD,)
    )
    run.github.errors[("dismiss", 1)] = RateLimitExceededException(403, {"message": "rate limit"}, {})
    latch = threading.Event()

    report = run.tick(make_config, cancel_event=latch)

    assert latch.is_set()
    assert run.github.read_numbers() == [1]
    assert report.failed == (1,)


def test_a_rate_limit_on_the_rules_read_sets_the_latch_and_ends_the_check(make_config):
    run = _Run([_pull(1)], reviews={1: [_review(1, commit=_OLD)]})
    run.rules = RateLimitExceededException(403, {"message": "rate limit"}, {})
    latch = threading.Event()

    report = run.tick(make_config, cancel_event=latch)

    assert latch.is_set()
    assert (report.rules, report.open_prs, report.sweep_number) == (None, 1, 0)
    assert report.errors[0].startswith("GreenLight's gate rules on pytorch/vision could not be read: 403")
    assert (run.gate_reads, run.github.reads) == ([], [])


def test_a_latch_already_set_reads_no_reviews(make_config):
    run = _Run([_pull(1)], reviews={1: [_review(1, commit=_OLD)]})
    latch = threading.Event()
    latch.set()

    report = run.tick(make_config, cancel_event=latch)

    assert run.github.reads == []
    assert report.errors == ()


def test_an_iteration_timeout_propagates_and_closes_the_client(make_config):
    run = _Run([_pull(1)])
    run.github.errors[("reviews", 1)] = IterationTimeout("late")

    with pytest.raises(IterationTimeout):
        run.tick(make_config)
    assert run.github.closed == 1

    run.github.errors.clear()
    run.rules = IterationTimeout("late")
    with pytest.raises(IterationTimeout):
        run.tick(make_config)


def test_an_empty_repo_reads_its_rules_and_starts_a_new_sweep_each_tick(make_config, caplog):
    run = _Run([])

    with caplog.at_level(logging.INFO, logger="greenlight"):
        first = run.tick(make_config)
    run.clock += TICK_INTERVAL
    second = run.tick(make_config)

    assert (first.open_prs, first.sweep_number, second.sweep_number, first.errors) == (0, 1, 2, ())
    assert (run.rule_reads, run.gate_reads, run.github.reads) == (2, [[], []], [])
    assert run.memory.backing.sweep is None
    assert re.search(
        r"pytorch/vision: approval backing: 0 open PR\(s\), 0 changed, sweep 1 \(0 checked, 0 pending, 0 read\), "
        r"0 waiting, 0 dismissed, 0 failed, in \d+\.\d s, gate rules enforced$",
        caplog.text,
        re.MULTILINE,
    )


def test_a_closed_prs_key_is_forgotten_so_it_is_read_again_once_reopened(make_config):
    run = _Run([_pull(7)], rows={7: _row(7, STATUS_LAND)})
    run.tick(make_config)
    run.pulls = []
    run.tick(make_config)
    run.pulls = [_pull(7)]

    run.tick(make_config)

    assert run.github.reads == [("reviews", 7, 200), ("reviews", 7, 200)]


def test_each_run_reads_through_a_reader_of_its_own(make_config):
    run = _Run([_pull(7)], rows={7: _row(7, STATUS_LAND)})
    run.tick(make_config)
    first = run.github
    run.github = _GitHub()
    run.github.reviews = first.reviews
    run.pulls[0].updated_at = _NOW
    run.clock += TICK_INTERVAL

    run.tick(make_config)

    assert (first.reads, run.github.reads) == ([("reviews", 7, 200)], [("reviews", 7, 200)])


def test_clearing_the_drain_keeps_the_backing_check_going(make_config):
    run = _Run([_pull(n) for n in range(1, 15)])
    run.tick(make_config)
    sweep = run.memory.backing.sweep

    run.memory.clear_drain()
    run.clock += TICK_INTERVAL
    report = run.tick(make_config)

    assert run.memory.backing.sweep is sweep
    assert report.sweep_number == 1


@pytest.mark.parametrize("bot_login", ["", "greenlight-app", "greenlight-app[bot]", GREENLIGHT_LOGIN.upper()])
def test_a_bot_login_other_than_greenlights_raises_before_any_read(make_config, bot_login):
    run = _Run([_pull(1)])

    with pytest.raises(ValueError, match=re.escape(f"BOT_LOGIN must be {GREENLIGHT_LOGIN}, the account the merge")):
        run.tick(make_config, bot_login=bot_login)
    assert run.rule_reads == 0


def test_a_check_needs_a_token(make_config):
    with pytest.raises(ValueError, match="PYTORCH_GREENLIGHT_GITHUB_TOKEN"):
        approval_backing.check(make_config(), entry=_ENTRY, memory=ScanMemory(), bot_login=_BOT)


def test_a_listing_failure_raises(make_config):
    run = _Run([_pull(1)])

    def broken(*_args: Any) -> Any:
        raise RuntimeError("listing down")

    with pytest.raises(RuntimeError, match="listing down"):
        approval_backing.check(
            make_config(github_token="t"),
            entry=_ENTRY,
            memory=run.memory,
            bot_login=_BOT,
            build_github=run._build,
            list_prs=broken,
            read_rules=run._rules,
        )
    assert run.github.closed == 1


def test_an_iteration_timeout_reading_the_ledger_propagates(make_config):
    run = _Run([_pull(1)])
    run.gates_error = IterationTimeout("late")

    with pytest.raises(IterationTimeout):
        run.tick(make_config)
    assert run.github.closed == 1


@pytest.mark.parametrize(
    ("rules", "answer"),
    [
        (_ENFORCED, "gate rules enforced"),
        (
            GateRules(enforced=False, problems=("a merge_queue rule applies", "bypass actors")),
            "gate rules not enforced: a merge_queue rule applies; bypass actors",
        ),
        (ValueError("rules page 1 is not a list"), "gate rules unread"),
    ],
    ids=["enforced", "not-enforced", "unread"],
)
def test_each_runs_line_ends_with_the_rules_answer(make_config, caplog, rules, answer):
    run = _Run([_pull(1)], rules=rules, entry=_SHADOW)

    with caplog.at_level(logging.INFO, logger="greenlight"):
        run.tick(make_config)

    [line] = [record.getMessage() for record in caplog.records if "approval backing:" in record.getMessage()]
    assert line.endswith(f" s, {answer}")


def test_a_shadow_repo_reads_only_its_ledger_and_waiting_prs_and_runs_no_sweep(make_config, caplog):
    run = _Run(
        [_pull(n) for n in range(1, 15)],
        reviews={3: [_review(1, commit=_OLD)], 7: [_review(2, commit=_OLD)], 9: [_review(3)]},
        rows={7: _row(7, STATUS_LAND), 9: _row(9, STATUS_AI_REVIEW_STARTED)},
        ledger=_GIVEN + LEDGER_MARGIN - timedelta(seconds=1),
        entry=_SHADOW,
        passed=(_HEAD,),
    )
    run.memory.backing.start_sweep(_NOW - TICK_INTERVAL, recorded=frozenset())

    with caplog.at_level(logging.INFO, logger="greenlight"):
        first = run.tick(make_config)
    run.clock += TICK_INTERVAL
    second = run.tick(make_config)

    # 3's unbacked approval has no ledger row: only an active repo's sweep finds it.
    assert run.github.read_numbers() == [7, 9, 9]
    assert [(number, review) for number, review, _message in _dismissed(run)] == [(7, 2)]
    assert (first.sweep_number, first.sweep_reads, first.changed_reads, first.waiting) == (0, 0, 2, 1)
    # 9 waits, so its key is not kept: as a ledger PR it is read again as a changed one.
    assert (second.changed_reads, second.waiting, second.errors) == (1, 1, ())
    backing = run.memory.backing
    assert (backing.sweep, backing.sweep_started_at, backing.sweeps, backing.waiting) == (None, None, 1, frozenset({9}))
    assert "pytorch/vision: a shadow gate repo runs no sweep; dropping sweep 1" in caplog.text


def test_a_shadow_repo_never_rereads_a_pr_outside_the_ledger(make_config):
    run = _Run([_pull(n) for n in range(1, 4)], entry=_SHADOW)
    run.memory.backing.keys[2] = BackingKey(None, _HEAD, "main", None, None, True)

    run.tick(make_config)

    assert run.github.reads == []


def test_a_sweep_stored_without_its_start_is_started_again(make_config):
    run = _Run([_pull(1)])
    run.memory.backing = BackingMemory(sweep=BackingSweep(4))

    report = run.tick(make_config)

    assert (report.sweep_number, run.memory.backing.sweep, run.memory.backing.sweeps) == (1, None, 1)


def test_the_changed_reads_take_half_the_time_left_then_the_sweep_then_the_rest(make_config):
    pulls = [_pull(n) for n in range(1, 21)]
    run = _Run(pulls, rows={n: _row(n, STATUS_LAND) for n in range(11, 21)})
    _sweep_checked(run, *range(11, 21))

    first = run.tick(make_config, reads=6)

    assert run.github.read_numbers() == [11, 12, 13, 1, 2, 14]
    assert (first.changed_reads, first.sweep_reads) == (4, 2)
    assert first.errors == ("the deadline left 6 changed or waiting PR(s) unread: [15, 16, 17, 18, 19, 20]",)
    assert sorted(run.memory.backing.keys) == [1, 2, 11, 12, 13, 14]

    run.clock += TICK_INTERVAL
    second = run.tick(make_config)

    assert run.github.read_numbers()[6:] == [15, 16, 17, 18, 19, 20, 3, 4]
    assert (second.changed_reads, second.errors) == (6, ())


def test_a_sweep_slice_the_deadline_cut_is_no_error_and_stays_pending(make_config):
    run = _Run([_pull(n) for n in range(1, 15)])

    first = run.tick(make_config, reads=1)
    run.clock += TICK_INTERVAL
    run.tick(make_config, reads=3)

    assert (first.sweep_reads, first.errors) == (1, ())
    assert run.github.read_numbers() == [1, 2, 3, 4]


def test_a_waiting_pr_the_deadline_left_unread_is_an_error_and_stays_waiting(make_config):
    in_flight = {number: _row(number, STATUS_AI_REVIEW_DISPATCHED) for number in (7, 8)}
    run = _Run([_pull(7), _pull(8)], reviews={7: [_review(1)], 8: [_review(2)]}, rows=in_flight, ledger=None)
    run.tick(make_config)
    assert run.memory.backing.waiting == frozenset({7, 8})
    run.clock += TICK_INTERVAL
    before = len(run.github.reads)

    report = run.tick(make_config, reads=0)

    assert len(run.github.reads) == before
    assert report.errors == ("the deadline left 2 changed or waiting PR(s) unread: [7, 8]",)
    assert (report.waiting, run.memory.backing.waiting) == (2, frozenset({7, 8}))


def test_a_rate_limit_leaves_unread_prs_to_the_latch_not_the_deadline(make_config):
    run = _Run([_pull(1), _pull(2)], rows={1: _row(1, STATUS_LAND), 2: _row(2, STATUS_LAND)})
    run.github.errors[("reviews", 1)] = RateLimitExceededException(403, {"message": "rate limit"}, {})

    report = run.tick(make_config, cancel_event=threading.Event(), reads=10)

    assert report.errors == ("the approval-backing check failed on 1 PR(s): [1]",)


def test_every_run_out_of_time_still_reaches_the_last_pending_pr_across_stored_memories(make_config):
    pulls = [_pull(n) for n in range(1, 31)]
    run = _Run(pulls, reviews={30: [_review(1)]}, rows={1: _row(1, STATUS_LAND)}, ledger=_GIVEN + LEDGER_MARGIN)
    reports = []
    for number in range(15):
        run.rows[1] = _row(1, STATUS_LAND, version=_ROW_TIME + timedelta(seconds=number))
        before = len(run.github.reads)
        reports.append(run.tick(make_config, reads=3))
        assert len(run.github.reads) - before == 3
        run.memory = _round_trip(run.memory)
        run.clock += TICK_INTERVAL

    assert [report.changed_reads for report in reports] == [1] * 15
    assert run.github.read_numbers()[-2:] == [1, 30]
    assert run.github.read_numbers("pull") == [30]
    assert _dismissed(run) == [(30, 1, f"{_PREFIX}no LAND row backs it on the head.")]
    assert [len(report.errors) for report in reports] == [0] * 8 + [1] * 7
    assert reports[8].errors == ("sweep 1 incomplete after 15 minutes: 13 PRs unread",)
    assert run.memory.backing.sweep is None
    assert reports[-1].sweep_number == 1


def _rules_outage(make_config: Any, recovered: GateRules) -> _Run:
    """Run 1 reads 7 and the sweep's 1 and 2 under enforced rules; run 2 cannot read the rules, while 7 gets a new
    approval, and reads 7 and the sweep's 3 and 4, without approvals, so only 7 waits and none stores a key; run 3
    reads the rules as ``recovered``."""
    run = _Run([_pull(n) for n in range(1, 15)], rows={7: _row(7, STATUS_LAND)})
    _sweep_checked(run, 7)
    run.tick(make_config)
    run.clock += TICK_INTERVAL
    run.rules = ValueError("rules down")
    run.github.reviews[7] = [_review(1)]
    run.pulls[6].updated_at = _NOW
    outage = run.tick(make_config)
    assert run.github.read_numbers() == [7, 1, 2, 7, 3, 4]
    assert _dismissed(run) == []
    assert (outage.rules, run.memory.backing.waiting) == (None, frozenset({7}))
    assert {number: key.rules_state for number, key in run.memory.backing.keys.items()} == {1: True, 2: True, 7: True}
    run.rules = recovered
    run.clock += TICK_INTERVAL
    return run


def test_after_a_rules_outage_only_the_prs_with_an_approval_read_during_it_are_read_again(make_config):
    run = _rules_outage(make_config, _ENFORCED)

    report = run.tick(make_config)

    assert run.github.read_numbers()[6:] == [7, 5, 6]
    assert (report.waiting, report.errors, _dismissed(run)) == (0, (), [])
    assert run.memory.backing.keys[7].updated_at == _NOW
    assert {key.rules_state for key in run.memory.backing.keys.values()} == {True}


def test_an_approval_given_during_a_rules_outage_is_judged_with_the_rules_once_read(make_config):
    rules = GateRules(enforced=False, problems=("a merge_queue rule applies",))
    run = _rules_outage(make_config, rules)

    run.tick(make_config)

    # The rules answer is in every key: the ledger PR 7 is read before 1 and 2.
    assert run.github.read_numbers()[6:11] == [7, 1, 2, 5, 6]
    reason = "GreenLight's gate is not enforced on pytorch/vision: a merge_queue rule applies."
    assert _dismissed(run) == [(7, 1, _PREFIX + reason)]


def test_a_decode_error_of_the_stored_memory_is_one_error_of_the_next_report(make_config):
    note = "its stored approval-backing memory did not decode (KeyError('sweep')); it started cold"
    run = _Run([_pull(1)])
    run.memory.backing = BackingMemory(decode_error=note)

    first = run.tick(make_config)
    run.clock += TICK_INTERVAL
    second = run.tick(make_config)

    assert (first.errors, second.errors, run.memory.backing.decode_error) == ((note,), (), None)


def test_a_run_records_when_it_ran_unless_a_rate_limit_ends_it_before_the_ledger_read(make_config):
    run = _Run([_pull(1)])
    run.tick(make_config)
    assert run.memory.backing.checked_at == _NOW
    run.clock += TICK_INTERVAL
    run.rules = RateLimitExceededException(403, {"message": "rate limit"}, {})

    run.tick(make_config, cancel_event=threading.Event())

    assert run.memory.backing.checked_at == _NOW


def test_a_decode_note_outlives_a_run_that_raises_and_is_carried_by_a_run_the_latch_ends(make_config):
    note = "its stored approval-backing memory did not decode (KeyError('sweep')); it started cold"
    run = _Run([_pull(1)])
    run.memory.backing = BackingMemory(decode_error=note)
    run.github.errors[("reviews", 1)] = IterationTimeout("late")
    with pytest.raises(IterationTimeout):
        run.tick(make_config)
    assert run.memory.backing.decode_error == note
    run.github.errors.clear()
    latch = threading.Event()
    latch.set()

    report = run.tick(make_config, cancel_event=latch)

    backing = run.memory.backing
    assert (report.errors, backing.decode_error) == ((note,), None)


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("base", "the base is release/2.9, whose stack does not end on main"),
        ("rules", "GreenLight's gate is not enforced on pytorch/vision: a merge_queue rule applies"),
        ("head", f"it was given on {_HEAD}, not on the head {_OLD}{_LATE}"),
        ("updated_at", None),
    ],
)
def test_a_shadow_repo_whose_ledger_is_down_still_withdraws_an_approval_kept_from_an_active_period(
    make_config, change, reason
):
    run = _Run([_pull(n) for n in range(1, 15)], reviews={7: [_review(1)]}, rows={7: _row(7, STATUS_LAND)})
    run.tick(make_config)
    kept = run.memory.backing.keys[7]
    assert kept.gate_row == (STATUS_LAND, 9, _ROW_TIME)
    assert run.github.read_numbers() == [7, 1, 2]
    run.entry = _SHADOW
    run.gates_error = RuntimeError("clickhouse down")
    _changed_key(run, change)
    run.clock += TICK_INTERVAL

    report = run.tick(make_config)

    assert run.github.read_numbers()[3:] == [7]
    assert (report.changed_reads, report.sweep_number) == (1, 0)
    assert report.errors == ("GreenLight's ledger on pytorch/vision could not be read: clickhouse down",)
    if reason is None:
        # Nothing moved that dismisses it, and no kept row backs it: it waits, its kept key untouched.
        assert (_dismissed(run), run.memory.backing.waiting, run.memory.backing.keys[7]) == ([], frozenset({7}), kept)
    else:
        assert _dismissed(run) == [(7, 1, f"{_PREFIX}{reason}.")]
        assert run.memory.backing.waiting == frozenset()


def test_prs_whose_reads_keep_failing_slowly_cannot_starve_a_later_changed_pr(make_config):
    # A shadow repo runs no sweep, so only the changed reads can reach 7.
    rows = {number: _row(number, STATUS_LAND) for number in (1, 2, 3, 7)}
    run = _Run(
        [_pull(n) for n in (1, 2, 3, 7)],
        reviews={7: [_review(1, commit=_OLD)]},
        rows=rows,
        entry=_SHADOW,
        passed=(_HEAD,),
    )
    for number in (1, 2, 3):
        run.github.errors[("reviews", number)] = ValueError("502 after 30 s")
        run.github.slow[("reviews", number)] = 30.0
    reports = []
    for _ in range(2):
        reports.append(run.tick(make_config, reads=50))
        run.memory = _round_trip(run.memory)
        run.clock += TICK_INTERVAL

    assert [report.failed for report in reports] == [(1, 2), (3, 1)]
    assert reports[0].errors[0] == "the deadline left 2 changed or waiting PR(s) unread: [3, 7]"
    assert _dismissed(run) == [(7, 1, f"{_PREFIX}it was given on {_OLD}, not on the head {_HEAD}{_LATE}.")]
    assert run.memory.backing.attempts.last == {1: 5, 2: 2, 3: 3, 7: 4}
    assert run.memory.backing.reading_order([1, 2, 3]) == [2, 3, 1]


def test_a_closed_prs_attempt_is_forgotten(make_config):
    run = _Run([_pull(7), _pull(8)], rows={7: _row(7, STATUS_LAND), 8: _row(8, STATUS_LAND)}, entry=_SHADOW)
    run.tick(make_config)
    assert run.memory.backing.attempts == Attempts({7: 1, 8: 2}, 2)
    run.pulls = [_pull(8)]

    run.tick(make_config)

    assert run.memory.backing.attempts == Attempts({8: 2}, 2)


def test_a_rules_outage_waits_only_on_the_prs_with_an_approval_so_its_reads_stay_bounded(make_config):
    pulls = [_pull(n) for n in range(1, 41)]
    rows = {5: _row(5, STATUS_LAND), 30: _row(30, STATUS_LAND)}
    run = _Run(pulls, reviews={5: [_review(1)], 30: [_review(2)]}, rows=rows, rules=ValueError("rules down"))
    reads = []
    for _ in range(7):
        before = len(run.github.reads)
        report = run.tick(make_config)
        reads.append(len(run.github.reads) - before)
        assert (report.changed_reads, report.waiting) == (2, 2)
        assert reads[-1] == 2 + report.sweep_reads <= 2 + math.ceil(len(pulls) / 7)
        assert (run.memory.backing.waiting, run.memory.backing.keys) == (frozenset({5, 30}), {})
        run.memory = _round_trip(run.memory)
        run.clock += TICK_INTERVAL

    assert sum(reads) == 2 * 7 + 38
    assert _dismissed(run) == []


def test_a_pr_without_an_approval_read_while_the_rules_are_unknown_keeps_its_earlier_key(make_config):
    run = _Run([_pull(7)], rows={7: _row(7, STATUS_LAND)}, entry=_SHADOW)
    run.tick(make_config)
    kept = run.memory.backing.keys[7]
    run.pulls[0].updated_at = _NOW
    run.rules = ValueError("rules down")
    run.clock += TICK_INTERVAL

    report = run.tick(make_config)

    assert run.github.read_numbers() == [7, 7]
    assert (report.waiting, run.memory.backing.waiting, run.memory.backing.keys) == (0, frozenset(), {7: kept})


@pytest.mark.parametrize(
    "runs",
    [
        pytest.param([], id="absent"),
        pytest.param([{"status": "in_progress", "conclusion": None}], id="in-progress"),
        pytest.param([{"status": "completed", "conclusion": "failure"}], id="failed"),
        pytest.param([{"status": "completed", "conclusion": "cancelled"}], id="cancelled"),
    ],
)
def test_an_approval_on_an_older_commit_is_held_while_the_gate_has_not_passed_on_the_head(make_config, runs):
    run = _Run([_pull(7)], reviews={7: [_review(1, commit=_OLD), _review(2, commit=_OLD)]}, rows={})
    run.github.checks[_HEAD] = runs

    report = run.tick(make_config)

    assert (_dismissed(run), report.dismissed, report.waiting, report.errors) == ([], 0, 1, ())
    assert run.github.check_reads == [_HEAD]
    assert (run.memory.backing.waiting, run.memory.backing.keys) == (frozenset({7}), {})


def test_a_held_approval_on_a_shadow_repo_is_read_again_each_run_and_dismissed_once_the_gate_passed(make_config):
    run = _Run([_pull(7)], reviews={7: [_review(1, commit=_OLD)]}, rows={7: _row(7, STATUS_LAND)}, entry=_SHADOW)
    run.tick(make_config)
    run.clock += TICK_INTERVAL
    again = run.tick(make_config)
    assert (run.github.read_numbers(), run.github.check_reads, _dismissed(run)) == ([7, 7], [_HEAD, _HEAD], [])
    assert (again.waiting, run.memory.backing.waiting, run.memory.backing.keys) == (1, frozenset({7}), {})
    run.github.checks[_HEAD] = _PASSED
    run.clock += TICK_INTERVAL

    report = run.tick(make_config)

    assert run.github.read_numbers() == [7, 7, 7]
    assert _dismissed(run) == [(7, 1, f"{_PREFIX}it was given on {_OLD}, not on the head {_HEAD}{_LATE}.")]
    assert (report.waiting, run.memory.backing.waiting, list(run.memory.backing.keys)) == (0, frozenset(), [7])


def test_a_held_pr_keeps_its_earlier_key_and_stays_waiting_until_the_run_that_sees_the_gate_passed(make_config):
    run = _Run([_pull(7)], rows={})
    _sweep_checked(run)
    run.tick(make_config)
    earlier = run.memory.backing.keys[7]
    run.github.reviews[7] = [_review(1, commit=_OLD)]
    run.pulls[0].updated_at = _NOW
    for _ in range(2):
        run.clock += TICK_INTERVAL
        held = run.tick(make_config)
        assert (held.waiting, run.memory.backing.waiting, run.memory.backing.keys) == (1, frozenset({7}), {7: earlier})
    assert (run.github.read_numbers(), run.github.check_reads, _dismissed(run)) == ([7, 7, 7], [_HEAD, _HEAD], [])
    run.github.checks[_HEAD] = _PASSED
    run.clock += TICK_INTERVAL

    report = run.tick(make_config)

    assert [(number, review) for number, review, _message in _dismissed(run)] == [(7, 1)]
    assert (report.waiting, run.memory.backing.waiting) == (0, frozenset())
    assert run.memory.backing.keys[7].updated_at == _NOW


def test_a_held_approval_beside_a_dismissed_one_keeps_its_pr_waiting(make_config):
    run = _Run([_pull(7)], reviews={7: [_review(1, commit=_OLD), _review(2)]}, ledger=_GIVEN + LEDGER_MARGIN)

    report = run.tick(make_config)

    assert _dismissed(run) == [(7, 2, f"{_PREFIX}no LAND row backs it on the head.")]
    assert (report.waiting, run.memory.backing.waiting, run.memory.backing.keys) == (1, frozenset({7}), {})


def test_an_approval_on_the_head_never_reads_the_gates_check_runs(make_config):
    run = _Run([_pull(7)], reviews={7: [_review(1)]}, rows={7: _row(7, STATUS_LAND)})

    run.tick(make_config)

    assert run.github.check_reads == []


def test_a_check_run_read_failure_leaves_the_approval_waiting_and_is_logged(make_config, caplog):
    run = _Run([_pull(7)], reviews={7: [_review(1, commit=_OLD)]})
    run.github.check_errors[_HEAD] = ValueError("502")

    with caplog.at_level(logging.ERROR, logger="greenlight"):
        report = run.tick(make_config)

    assert (_dismissed(run), report.failed, report.waiting) == ([], (), 1)
    assert (run.memory.backing.waiting, run.memory.backing.keys) == (frozenset({7}), {})
    assert any(
        record.exc_info
        for record in caplog.records
        if f"cannot read the {GATE_CHECK_NAME} check runs" in record.message
    )
    del run.github.check_errors[_HEAD]
    run.github.checks[_HEAD] = _PASSED
    run.clock += TICK_INTERVAL

    run.tick(make_config)

    assert [(number, review) for number, review, _message in _dismissed(run)] == [(7, 1)]


def test_a_rate_limit_on_the_check_runs_sets_the_latch_and_ends_the_check(make_config):
    run = _Run(
        [_pull(1), _pull(2)],
        reviews={1: [_review(1, commit=_OLD)]},
        rows={1: _row(1, STATUS_LAND), 2: _row(2, STATUS_LAND)},
    )
    run.github.check_errors[_HEAD] = RateLimitExceededException(403, {"message": "rate limit"}, {})
    latch = threading.Event()

    report = run.tick(make_config, cancel_event=latch)

    assert latch.is_set()
    assert run.github.read_numbers() == [1]
    assert (_dismissed(run), run.memory.backing.waiting, report.failed) == ([], frozenset({1}), ())


def test_the_rejudge_on_a_head_moved_since_the_listing_reads_the_new_heads_check_runs(make_config):
    new = "c" * 40
    run = _Run([_pull(7)], reviews={7: [_review(1, commit=_OLD)]}, passed=(_HEAD,))
    run.github.fresh[7] = (new, "main")

    report = run.tick(make_config)

    assert run.github.check_reads == [_HEAD, new]
    assert (_dismissed(run), report.dismissed, report.failed) == ([], 0, ())
    assert run.github.read_numbers("pull") == [7]


def test_the_rejudge_on_a_moved_head_whose_gate_passed_dismisses_with_the_new_head(make_config):
    new = "c" * 40
    run = _Run([_pull(7)], reviews={7: [_review(1, commit=_OLD)]}, passed=(_HEAD, new))
    run.github.fresh[7] = (new, "main")

    run.tick(make_config)

    assert _dismissed(run) == [(7, 1, f"{_PREFIX}it was given on {_OLD}, not on the head {new}{_LATE}.")]


def test_a_retargeted_pr_drops_an_approval_on_an_older_commit_without_reading_the_check_runs(make_config):
    run = _Run([_pull(7, base="release/2.9")], reviews={7: [_review(1, commit=_OLD)]})

    run.tick(make_config)

    assert _dismissed(run) == [(7, 1, f"{_PREFIX}the base is release/2.9, whose stack does not end on main.")]
    assert run.github.check_reads == []


def test_an_iteration_timeout_reading_the_check_runs_propagates(make_config):
    run = _Run([_pull(7)], reviews={7: [_review(1, commit=_OLD)]})
    run.github.check_errors[_HEAD] = IterationTimeout("late")

    with pytest.raises(IterationTimeout):
        run.tick(make_config)
    assert run.github.closed == 1


class _Lookups:
    """A ``NativeStackResolver`` whose ``gate`` child answers each PR's trunk from ``trunks`` (an exception raises;
    None: the trunk the PR's payload names) and records what each lookup was given: the PR's number, base, head SHA
    and raw payload."""

    def __init__(self, trunks: dict[int, str | BaseException | None] | None) -> None:
        self.trunks = trunks
        self.calls: list[tuple[int, str, str, dict[str, Any]]] = []
        self.clients: list[Any] = []

    @property
    def gate(self) -> _Lookups:
        return self

    def trunk(self, client: Any, repo: str, number: int, pr: Any) -> str | None:
        assert repo == _REPO
        self.clients.append(client)
        self.calls.append((number, pr.base.ref, pr.head.sha, dict(pr.raw_data)))
        if self.trunks is None:
            return merge_authz.native_stack_trunk(pr)
        answer = self.trunks[number]
        if isinstance(answer, BaseException):
            raise answer
        return answer


def test_an_approval_in_a_native_stack_on_main_is_backed_by_its_land_row_from_the_listed_payload(make_config):
    run = _Run([_pull(7, base="part-1", trunk="main")], reviews={7: [_review(1)]}, rows={7: _row(7, STATUS_LAND)})

    run.tick(make_config)

    assert (_dismissed(run), run.memory.backing.waiting) == ([], frozenset())
    assert run.memory.backing.keys[7].stack_trunk == "main"
    assert run.memory.backing.approval_bases == {7: {1: "part-1"}}


def test_without_a_resolver_a_listed_pr_on_another_base_with_no_stack_is_dismissed(make_config):
    run = _Run([_pull(7, base="part-1")], reviews={7: [_review(1)]}, rows={7: _row(7, STATUS_LAND)})

    run.tick(make_config)

    assert _dismissed(run) == [(7, 1, f"{_PREFIX}the base is part-1, whose stack does not end on main.")]


def test_the_gate_lookup_reads_the_listed_payload_then_the_fresh_read_once_each(make_config):
    run = _Run(
        [_pull(7, base="part-1", trunk="release/2.9")], reviews={7: [_review(1)]}, rows={7: _row(7, STATUS_LAND)}
    )
    run.github.fresh_trunks[7] = "main"
    lookups = run.resolver = _Lookups(None)

    run.tick(make_config)

    assert _dismissed(run) == []
    raw_listed = _raw("branch-7", "release/2.9")
    assert lookups.calls == [
        (7, "part-1", _HEAD, raw_listed),
        (
            7,
            "part-1",
            _HEAD,
            {"head": {"ref": "branch-7", "label": "pytorch:branch-7"}, "stack": {"base": {"ref": "main"}}},
        ),
    ]
    assert run.memory.backing.keys[7].stack_trunk == "release/2.9"


def test_one_lookup_answers_every_approval_of_a_read(make_config):
    run = _Run([_pull(7, base="part-1")], reviews={7: [_review(1), _review(2)]}, rows={7: _row(7, STATUS_LAND)})
    lookups = run.resolver = _Lookups({7: "main"})

    run.tick(make_config)

    assert (_dismissed(run), [call[0] for call in lookups.calls]) == ([], [7])
    assert lookups.clients == [run.github]


def test_a_pr_on_main_is_never_looked_up(make_config):
    run = _Run([_pull(7)], reviews={7: [_review(1)]}, rows={7: _row(7, STATUS_LAND)})
    lookups = run.resolver = _Lookups({})

    run.tick(make_config)

    assert (_dismissed(run), lookups.calls) == ([], [])


@pytest.mark.parametrize(
    "error",
    [pytest.param(ValueError("the pulls listing does not list PR #7"), id="error"), pytest.param(None, id="unknown")],
)
def test_a_lookup_that_cannot_tell_leaves_the_pr_waiting_with_its_earlier_key(make_config, error, caplog):
    run = _Run([_pull(7, base="part-1")], reviews={7: [_review(1)]}, rows={7: _row(7, STATUS_LAND)})
    run.resolver = _Lookups({7: error if error is not None else RuntimeError("graphql and head listing failed")})
    run.memory.backing.keys[7] = kept = BackingKey(None, _HEAD, "part-1", None, None, True)

    with caplog.at_level(logging.ERROR, logger="greenlight.backing_reads"):
        report = run.tick(make_config)

    assert (_dismissed(run), report.waiting, run.memory.backing.keys[7]) == ([], 1, kept)
    assert run.memory.backing.waiting == frozenset({7})
    assert "cannot look up PR #7's native stack on base part-1" in caplog.text
    assert any(record.exc_info for record in caplog.records)


def test_a_rate_limited_lookup_sets_the_latch_and_leaves_the_pr_waiting(make_config):
    run = _Run([_pull(7, base="part-1"), _pull(8, base="part-1")], reviews={7: [_review(1)], 8: [_review(2)]})
    run.resolver = _Lookups({7: RateLimitExceededException(403, {}, {}), 8: "main"})
    latch = threading.Event()

    run.tick(make_config, cancel_event=latch)

    assert latch.is_set()
    assert (_dismissed(run), run.memory.backing.waiting) == ([], frozenset({7}))
    assert run.github.read_numbers() == [7]


def test_an_iteration_timeout_in_a_lookup_propagates(make_config):
    run = _Run([_pull(7, base="part-1")], reviews={7: [_review(1)]})
    run.resolver = _Lookups({7: IterationTimeout("late")})

    with pytest.raises(IterationTimeout):
        run.tick(make_config)
    assert run.github.closed == 1


def test_a_lookup_is_skipped_past_the_deadline_and_the_pr_waits(make_config):
    run = _Run([_pull(7, base="part-1")], reviews={7: [_review(1)]})
    lookups = run.resolver = _Lookups({7: "main"})

    run.tick(make_config, reads=1)

    assert (lookups.calls, _dismissed(run), run.memory.backing.waiting) == ([], [], frozenset({7}))


def test_a_base_change_after_the_approval_on_the_head_dismisses_it(make_config):
    run = _Run([_pull(7)], reviews={7: [_review(1)]}, rows={7: _row(7, STATUS_LAND)})
    run.tick(make_config)
    assert run.memory.backing.approval_bases == {7: {1: "main"}}
    run.pulls[0].base.ref = "part-1"
    run.pulls[0].trunk = "main"
    run.github.fresh[7] = (_HEAD, "part-1")
    run.github.fresh_trunks[7] = "main"
    run.clock += TICK_INTERVAL

    run.tick(make_config)

    assert _dismissed(run) == [(7, 1, f"{_PREFIX}its base changed from main to part-1 after GreenLight approved it.")]
    assert run.memory.backing.approval_bases == {7: {1: "main"}}
    assert run.memory.backing.keys[7].base_ref == "part-1"


@pytest.mark.parametrize("cold", [pytest.param(False, id="never-read"), pytest.param(True, id="memory-started-cold")])
def test_an_approval_first_seen_after_a_retarget_only_records_its_base(make_config, cold):
    run = _Run([_pull(7, base="part-1", trunk="main")], reviews={7: [_review(1)]}, rows={7: _row(7, STATUS_LAND)})
    if cold:
        run.memory.backing.keys[7] = BackingKey(None, _HEAD, "main", None, None, True)

    run.tick(make_config)

    assert (_dismissed(run), run.memory.backing.approval_bases) == ([], {7: {1: "part-1"}})


def test_a_retarget_with_a_held_approval_keeps_its_base_and_the_next_heads_approval_records_its_own(make_config):
    run = _Run([_pull(7, base="part-1", trunk="main")], reviews={7: [_review(1)]}, rows={7: _row(7, STATUS_LAND)})
    run.tick(make_config)
    kept = run.memory.backing.keys[7]
    run.pulls[0] = _pull(7, head=_OLD, base="main", updated_at=_NOW)
    run.github.fresh[7] = (_OLD, "main")
    run.clock += TICK_INTERVAL

    run.tick(make_config)

    backing = run.memory.backing
    assert (_dismissed(run), backing.waiting, backing.keys[7]) == ([], frozenset({7}), kept)
    assert backing.approval_bases == {7: {1: "part-1"}}
    run.github.reviews[7] = [{**_review(1), "state": "DISMISSED"}, _review(2, commit=_OLD, given=_NOW)]
    run.rows[7] = _row(7, STATUS_LAND, head=_OLD, version=_NOW - timedelta(seconds=30))
    run.ledger = _NOW
    run.clock += TICK_INTERVAL

    run.tick(make_config)

    assert (_dismissed(run), backing.waiting, backing.keys[7].base_ref) == ([], frozenset(), "main")
    assert backing.approval_bases == {7: {2: "main"}}


def test_a_failed_dismissal_leaves_the_recorded_base_so_the_next_read_still_sees_the_change(make_config):
    run = _Run([_pull(7)], reviews={7: [_review(1)]}, rows={7: _row(7, STATUS_LAND)})
    run.tick(make_config)
    run.pulls[0] = _pull(7, base="part-1", updated_at=_NOW, trunk="main")
    run.github.fresh[7] = (_HEAD, "part-1")
    run.github.fresh_trunks[7] = "main"
    run.github.errors[("dismiss", 7)] = RuntimeError("dismissal refused")
    run.clock += TICK_INTERVAL

    report = run.tick(make_config)

    assert (report.failed, run.memory.backing.approval_bases) == ((7,), {7: {1: "main"}})
    del run.github.errors[("dismiss", 7)]
    run.clock += TICK_INTERVAL

    run.tick(make_config)

    assert _dismissed(run) == [(7, 1, f"{_PREFIX}its base changed from main to part-1 after GreenLight approved it.")]


def test_the_recorded_bases_are_kept_for_the_open_prs_and_live_approvals_only(make_config):
    run = _Run([_pull(7)], reviews={7: [_review(1)]}, rows={7: _row(7, STATUS_LAND)})
    run.memory.backing.approval_bases = {7: {1: "main", 3: "part-1"}, 9: {2: "part-1"}}

    run.tick(make_config)

    assert run.memory.backing.approval_bases == {7: {1: "main"}}


def test_a_failed_reviews_read_keeps_the_prs_recorded_bases(make_config):
    run = _Run([_pull(7, base="part-1", trunk="main")], reviews={7: [_review(1)]}, rows={7: _row(7, STATUS_LAND)})
    run.memory.backing.approval_bases = {7: {1: "main", 3: "part-1"}}
    run.github.errors[("reviews", 7)] = RuntimeError("reviews read refused")

    report = run.tick(make_config)

    assert (report.failed, _dismissed(run)) == ((7,), [])
    assert run.memory.backing.approval_bases == {7: {1: "main", 3: "part-1"}}


def test_a_pr_left_with_no_live_approval_records_no_base(make_config):
    run = _Run([_pull(7)], reviews={7: [{**_review(1), "state": "DISMISSED"}]})
    run.memory.backing.approval_bases = {7: {1: "main"}}

    run.tick(make_config)

    assert run.memory.backing.approval_bases == {}


@pytest.mark.parametrize(
    "earlier", [pytest.param(False, id="no-earlier-approval"), pytest.param(True, id="earlier-dismissed")]
)
def test_a_fresh_approval_posted_on_the_new_base_after_a_retarget_stands(make_config, earlier):
    run = _Run([_pull(7)], reviews={7: [_review(1)] if earlier else []}, rows={7: _row(7, STATUS_LAND)})
    run.tick(make_config)
    assert run.memory.backing.approval_bases == ({7: {1: "main"}} if earlier else {})
    new = "c" * 40
    run.pulls[0] = _pull(7, head=new, base="part-1", updated_at=_NOW, trunk="main")
    run.github.fresh[7] = (new, "part-1")
    run.github.fresh_trunks[7] = "main"
    dismissed = [{**_review(1), "state": "DISMISSED"}] if earlier else []
    run.github.reviews[7] = [*dismissed, _review(2, commit=new, given=_NOW)]
    run.rows[7] = _row(7, STATUS_LAND, head=new, version=_NOW - timedelta(seconds=30))
    run.ledger = _NOW
    run.clock += TICK_INTERVAL

    run.tick(make_config)

    backing = run.memory.backing
    assert (_dismissed(run), backing.waiting, backing.keys[7].base_ref) == ([], frozenset(), "part-1")
    assert backing.approval_bases == {7: {2: "part-1"}}


@pytest.mark.parametrize(
    ("trunk", "reads"),
    [
        pytest.param(RuntimeError("graphql and head listing failed"), None, id="failed"),
        pytest.param("main", 1, id="skipped"),
    ],
)
def test_a_retarget_whose_stack_lookup_cannot_tell_keeps_the_base_so_the_next_read_dismisses(make_config, trunk, reads):
    run = _Run([_pull(7)], reviews={7: [_review(1)]}, rows={7: _row(7, STATUS_LAND)})
    lookups = run.resolver = _Lookups({7: trunk})
    run.tick(make_config)
    run.pulls[0] = _pull(7, base="part-1", updated_at=_NOW)
    run.github.fresh[7] = (_HEAD, "part-1")
    run.clock += TICK_INTERVAL

    run.tick(make_config, reads=reads)

    assert (_dismissed(run), run.memory.backing.waiting) == ([], frozenset({7}))
    assert run.memory.backing.approval_bases == {7: {1: "main"}}
    run.memory = _round_trip(run.memory)
    lookups.trunks = {7: "main"}
    run.clock += TICK_INTERVAL

    run.tick(make_config)

    assert _dismissed(run) == [(7, 1, f"{_PREFIX}its base changed from main to part-1 after GreenLight approved it.")]


def test_a_retarget_seen_only_by_the_fresh_read_whose_lookup_fails_keeps_the_base(make_config):
    run = _Run([_pull(7)], reviews={7: [_review(1)]}, rows={7: _row(7, STATUS_LAND)}, passed=(_HEAD,))
    lookups = run.resolver = _Lookups({7: RuntimeError("graphql and head listing failed")})
    run.tick(make_config)
    run.pulls[0] = _pull(7, updated_at=_NOW)
    run.github.reviews[7] = [_review(1), _review(2, commit=_OLD, given=_NOW)]
    run.github.fresh[7] = (_HEAD, "part-1")
    run.clock += TICK_INTERVAL

    run.tick(make_config)

    assert (_dismissed(run), run.memory.backing.waiting) == ([], frozenset({7}))
    assert run.memory.backing.approval_bases == {7: {1: "main", 2: "main"}}
    run.pulls[0] = _pull(7, base="part-1", updated_at=_NOW)
    lookups.trunks = {7: "main"}
    run.clock += TICK_INTERVAL

    run.tick(make_config)

    assert _dismissed(run) == [
        (7, 1, f"{_PREFIX}its base changed from main to part-1 after GreenLight approved it."),
        (7, 2, f"{_PREFIX}it was given on {_OLD}, not on the head {_HEAD}{_LATE}."),
    ]


def test_a_trunk_move_changes_the_key_so_the_pr_is_read_again(make_config):
    run = _Run([_pull(7, base="part-1", trunk="main")], reviews={7: [_review(1)]}, rows={7: _row(7, STATUS_LAND)})
    run.tick(make_config)
    run.pulls[0].trunk = "release/2.9"
    run.github.fresh_trunks[7] = "release/2.9"
    run.clock += TICK_INTERVAL

    run.tick(make_config)

    assert run.github.read_numbers() == [7, 7]
    assert _dismissed(run) == [(7, 1, f"{_PREFIX}the base is part-1, whose stack does not end on main.")]
