from __future__ import annotations

import logging
import threading
from datetime import datetime
from typing import TYPE_CHECKING, Any, NoReturn, cast

import pytest
from github import RateLimitExceededException

from greenlight import scan_dispatch, scan_runner
from greenlight.constants import TARGET_REPO
from greenlight.guards import IterationTimeout, ScanDeadline
from greenlight.state import PRState
from tests.test_guards import FakeClock, make_deadline

if TYPE_CHECKING:
    from github import Github

# _dispatch_pending threads the client straight through to the dispatch seam and never inspects it.
_CLIENT = cast("Github", object())
_EVAL_HASH = "a" * 64


def _pr_state(number: int, run_id: int) -> PRState:
    return PRState(
        pr_number=number,
        status="LAND",
        eval_hash=_EVAL_HASH,
        head_sha=f"rec{number}",
        version=datetime(2026, 1, 1),
        run_id=run_id,
    )


def _candidate(number: int, *, run_id: int | None) -> scan_runner._Candidate:
    # run_id is None to model a never-reviewed PR (state None); an int models a recorded prior run.
    recorded = None if run_id is None else _pr_state(number, run_id)
    return scan_runner._Candidate(
        pr_number=number,
        head_sha=f"headsha{number}",
        eval_hash=_EVAL_HASH,
        state=recorded,
        reason="never_reviewed" if run_id is None else "changed",
    )


def _noop_poke(_pr_number: int) -> None:
    return None


def _boom_poke(pr_number: int) -> NoReturn:
    raise AssertionError(f"poke should not be called for PR #{pr_number}")


def _never_shadow(_pr_number: int) -> bool:
    return False


def test_dispatch_pending_emits_marker_with_next_run_id():
    dispatched: list[int] = []
    emitted: list[dict[str, object]] = []

    def dispatch(_client, number, _head_sha, _eval_hash, _ref, *, shadow, repo):
        dispatched.append(number)

    def emit(**kwargs):
        emitted.append(kwargs)

    pending = [_candidate(1, run_id=None), _candidate(2, run_id=4), _candidate(3, run_id=0)]
    failed = scan_dispatch._dispatch_pending(
        _CLIENT,
        pending,
        repo=TARGET_REPO,
        ref="main",
        max_dispatches=None,
        dispatch=dispatch,
        emit_dispatched=emit,
        poke=_noop_poke,
        shadow_for_pr=_never_shadow,
    )

    # One marker per successfully dispatched candidate: never-reviewed (None) and legacy run_id 0
    # both base at run_id 1; a prior run 4 supersedes with run_id 5.
    assert failed == []
    assert sorted(dispatched) == [1, 2, 3]
    assert {call["pr_number"]: call["run_id"] for call in emitted} == {1: 1, 2: 5, 3: 1}
    for call in emitted:
        assert call["repo"] == TARGET_REPO
        assert call["eval_hash"] == _EVAL_HASH
    assert {call["head_sha"] for call in emitted} == {"headsha1", "headsha2", "headsha3"}


def test_dispatch_pending_does_not_emit_when_dispatch_fails():
    emitted: list[dict[str, object]] = []
    poked: list[int] = []

    def boom_dispatch(_client, number, _head_sha, _eval_hash, _ref, *, shadow, repo):
        raise RuntimeError(f"dispatch boom {number}")

    def emit(**kwargs):
        emitted.append(kwargs)

    failed = scan_dispatch._dispatch_pending(
        _CLIENT,
        [_candidate(1, run_id=2)],
        repo=TARGET_REPO,
        ref="main",
        max_dispatches=None,
        dispatch=boom_dispatch,
        emit_dispatched=emit,
        poke=poked.append,
        shadow_for_pr=_never_shadow,
    )

    # A failed dispatch never fired the workflow, so no in-flight marker may be emitted for it --
    # and with no marker written there is nothing for Dr. CI to re-render, so no poke either.
    assert failed == [1]
    assert emitted == []
    assert poked == []


def test_dispatch_pending_swallows_emit_failure_and_continues(caplog):
    dispatched: list[int] = []
    emitted: list[int] = []
    poked: list[int] = []

    def dispatch(_client, number, _head_sha, _eval_hash, _ref, *, shadow, repo):
        dispatched.append(number)

    def boom_emit(*, pr_number, **_kwargs):
        if pr_number == 1:
            raise RuntimeError("emit boom")
        emitted.append(pr_number)

    with caplog.at_level(logging.ERROR, logger="greenlight"):
        failed = scan_dispatch._dispatch_pending(
            _CLIENT,
            [_candidate(1, run_id=None), _candidate(2, run_id=None)],
            repo=TARGET_REPO,
            ref="main",
            max_dispatches=None,
            dispatch=dispatch,
            emit_dispatched=boom_emit,
            poke=poked.append,
            shadow_for_pr=_never_shadow,
        )

    # The workflow already fired, so a marker-emit failure is logged and swallowed: PR1's dispatch
    # is not counted as failed, and the remaining PR2 still dispatches and emits.
    assert failed == []
    assert dispatched == [1, 2]
    assert emitted == [2]
    # PR1 wrote no marker, so poking it would rebuild the comment from the state the marker was
    # meant to replace; only PR2's successful emit earns a poke.
    assert poked == [2]
    assert "failed to emit AI_REVIEW_DISPATCHED marker for PR #1" in caplog.text
    assert any(record.exc_info is not None for record in caplog.records)


def test_dispatch_pending_emit_iteration_timeout_propagates():
    dispatched: list[int] = []

    def dispatch(_client, number, _head_sha, _eval_hash, _ref, *, shadow, repo):
        dispatched.append(number)

    def timeout_emit(**_kwargs):
        raise IterationTimeout("iteration exceeded")

    # IterationTimeout from the marker emit is the per-iteration watchdog signal: it must propagate
    # past the swallow arm, halting the loop so PR2 is never reached.
    with pytest.raises(IterationTimeout):
        scan_dispatch._dispatch_pending(
            _CLIENT,
            [_candidate(1, run_id=None), _candidate(2, run_id=None)],
            repo=TARGET_REPO,
            ref="main",
            max_dispatches=None,
            dispatch=dispatch,
            emit_dispatched=timeout_emit,
            poke=_boom_poke,
            shadow_for_pr=_never_shadow,
        )

    assert dispatched == [1]


def test_dispatch_pending_pokes_drci_after_each_successful_emit():
    events: list[str] = []

    def dispatch(_client, number, _head_sha, _eval_hash, _ref, *, shadow, repo):
        events.append(f"dispatch:{number}")

    def emit(*, pr_number, **_kwargs):
        events.append(f"emit:{pr_number}")

    def poke(pr_number):
        events.append(f"poke:{pr_number}")

    failed = scan_dispatch._dispatch_pending(
        _CLIENT,
        [_candidate(1, run_id=None), _candidate(2, run_id=4)],
        repo=TARGET_REPO,
        ref="main",
        max_dispatches=None,
        dispatch=dispatch,
        emit_dispatched=emit,
        poke=poke,
        shadow_for_pr=_never_shadow,
    )

    # Ordering is the contract: Dr. CI re-reads the row on poke, so each PR's poke must follow its
    # own emit, and one candidate must be fully handled before the next is dispatched.
    assert failed == []
    assert events == ["dispatch:1", "emit:1", "poke:1", "dispatch:2", "emit:2", "poke:2"]


def test_dispatch_pending_does_not_poke_deferred_candidates():
    poked: list[int] = []

    def dispatch(_client, _number, _head_sha, _eval_hash, _ref, *, shadow, repo):
        return None

    def emit(**_kwargs):
        return None

    failed = scan_dispatch._dispatch_pending(
        _CLIENT,
        [_candidate(1, run_id=None), _candidate(2, run_id=None)],
        repo=TARGET_REPO,
        ref="main",
        max_dispatches=1,
        dispatch=dispatch,
        emit_dispatched=emit,
        poke=poked.append,
        shadow_for_pr=_never_shadow,
    )

    # A candidate deferred by the --max cap was never dispatched or marked, so it must not be poked.
    assert failed == []
    assert poked == [1]


@pytest.mark.parametrize(
    ("shadow", "expected_pokes"),
    [
        pytest.param(True, [], id="shadow-author"),
        pytest.param(False, [1], id="trusted-author"),
    ],
)
def test_dispatch_pending_stamps_shadow_on_the_input_and_the_marker(shadow, expected_pokes):
    dispatch_kwargs: list[dict[str, object]] = []
    emitted: list[dict[str, object]] = []
    poked: list[int] = []

    def dispatch(_client, _number, _head_sha, _eval_hash, _ref, **kwargs):
        dispatch_kwargs.append(kwargs)

    def emit(**kwargs):
        emitted.append(kwargs)

    failed = scan_dispatch._dispatch_pending(
        _CLIENT,
        [_candidate(1, run_id=None)],
        repo=TARGET_REPO,
        ref="main",
        max_dispatches=None,
        dispatch=dispatch,
        emit_dispatched=emit,
        poke=poked.append,
        shadow_for_pr=lambda _number: shadow,
    )

    # One lookup drives all three: the reviewer workflow input that withholds the approval, the row
    # the merge gate and Dr. CI read, and whether a rebuild is worth requesting at all.
    assert failed == []
    assert dispatch_kwargs == [{"shadow": shadow, "repo": TARGET_REPO}]
    assert [call["shadow"] for call in emitted] == [shadow]
    assert poked == expected_pokes


def test_dispatch_pending_resolves_shadow_per_candidate():
    seen: list[tuple[int, object]] = []
    poked: list[int] = []

    def dispatch(_client, _number, _head_sha, _eval_hash, _ref, *, shadow, repo):
        return None

    def emit(*, pr_number, shadow, **_kwargs):
        seen.append((pr_number, shadow))

    scan_dispatch._dispatch_pending(
        _CLIENT,
        [_candidate(1, run_id=None), _candidate(2, run_id=None)],
        repo=TARGET_REPO,
        ref="main",
        max_dispatches=None,
        dispatch=dispatch,
        emit_dispatched=emit,
        poke=poked.append,
        shadow_for_pr=lambda number: number == 2,
    )

    # A mixed batch must not collapse to one answer -- the cohort is per author, and a single scan
    # routinely carries both.
    assert seen == [(1, False), (2, True)]
    assert poked == [1]


def test_dispatch_pending_does_not_poke_a_shadow_pr_whose_emit_failed(caplog):
    def dispatch(_client, _number, _head_sha, _eval_hash, _ref, *, shadow, repo):
        return None

    def boom_emit(**_kwargs):
        raise RuntimeError("emit boom")

    with caplog.at_level(logging.ERROR, logger="greenlight"):
        failed = scan_dispatch._dispatch_pending(
            _CLIENT,
            [_candidate(1, run_id=None)],
            repo=TARGET_REPO,
            ref="main",
            max_dispatches=None,
            dispatch=dispatch,
            emit_dispatched=boom_emit,
            poke=_boom_poke,
            shadow_for_pr=lambda _number: True,
        )

    # Both suppressions apply at once, and the shadow one must not resurrect the failed-emit one:
    # _boom_poke asserts if either is dropped.
    assert failed == []
    assert "failed to emit AI_REVIEW_DISPATCHED marker for PR #1" in caplog.text


def test_dispatch_pending_dispatches_and_records_on_the_scanned_repo():
    dispatched: list[str] = []
    emitted: list[str] = []

    def dispatch(_client, _number, _head_sha, _eval_hash, _ref, *, shadow, repo):
        dispatched.append(repo)

    def emit(*, repo, **_kwargs):
        emitted.append(repo)

    scan_dispatch._dispatch_pending(
        _CLIENT,
        [_candidate(1, run_id=None)],
        repo="pytorch/vision",
        ref="main",
        max_dispatches=None,
        dispatch=dispatch,
        emit_dispatched=emit,
        poke=_noop_poke,
        shadow_for_pr=_never_shadow,
    )

    assert dispatched == emitted == ["pytorch/vision"]


class _Client:
    def __init__(self) -> None:
        self.closed = 0

    def close(self) -> None:
        self.closed += 1


class _Consumed:
    """Dispatch, emit and poke doubles for a ``DispatchConsumer``; records which thread each ran on."""

    def __init__(self, *, fail: dict[int, Exception] | None = None) -> None:
        self.fail = fail or {}
        self.events: list[str] = []
        self.threads: set[str] = set()

    def dispatch(
        self, _client: object, number: int, _head_sha: str, _eval_hash: str, _ref: str, *, shadow: bool, repo: str
    ) -> None:
        self.threads.add(threading.current_thread().name)
        self.events.append(f"dispatch:{number}")
        if number in self.fail:
            raise self.fail[number]

    def emit(self, *, pr_number, **_kwargs):
        self.events.append(f"emit:{pr_number}")

    def poke(self, pr_number: int) -> None:
        self.events.append(f"poke:{pr_number}")


def _consumer(
    run: _Consumed,
    *,
    client: _Client | None = None,
    cancel_event: threading.Event | None = None,
    deadline: ScanDeadline | None = None,
    dispatch: scan_dispatch.DispatchFn | None = None,
    emit: Any = None,
    poke: Any = None,
) -> scan_dispatch.DispatchConsumer:
    return scan_dispatch.DispatchConsumer(
        cast("Github", client or _Client()),
        repo=TARGET_REPO,
        ref="main",
        dispatch=dispatch or run.dispatch,
        emit_dispatched=emit or run.emit,
        poke=poke or run.poke,
        cancel_event=cancel_event or threading.Event(),
        deadline=deadline,
    )


def test_the_consumer_dispatches_in_queue_order_on_its_own_thread_and_closes_its_client():
    run = _Consumed()
    client = _Client()
    consumer = _consumer(run, client=client)
    consumer.put(_candidate(2, run_id=None), False)
    consumer.put(_candidate(1, run_id=None), True)

    assert consumer.finish() is True

    # FIFO, not staleness order; the shadow PR gets its marker but no poke.
    assert run.events == ["dispatch:2", "emit:2", "poke:2", "dispatch:1", "emit:1"]
    assert run.threads == {"greenlight-dispatch"}
    assert consumer.failed == []
    assert client.closed == 1


def test_a_failed_dispatch_is_counted_and_the_consumer_goes_on():
    run = _Consumed(fail={1: RuntimeError("dispatch boom")})
    cancel_event = threading.Event()
    consumer = _consumer(run, cancel_event=cancel_event)
    consumer.put(_candidate(1, run_id=None), False)
    consumer.put(_candidate(2, run_id=None), False)

    assert consumer.finish() is True

    assert consumer.failed == [1]
    assert consumer.sent == {1, 2}
    assert run.events == ["dispatch:1", "dispatch:2", "emit:2", "poke:2"]
    assert not cancel_event.is_set()


def test_a_rate_limited_dispatch_sets_the_cancel_event_and_defers_everything_after_it(caplog):
    run = _Consumed(fail={1: RateLimitExceededException(403)})
    cancel_event = threading.Event()
    consumer = _consumer(run, cancel_event=cancel_event)
    consumer.put(_candidate(1, run_id=None), False)
    consumer.put(_candidate(2, run_id=None), False)

    with caplog.at_level(logging.INFO, logger="greenlight"):
        assert consumer.finish() is True

    assert cancel_event.is_set()
    assert consumer.failed == [1]
    assert run.events == ["dispatch:1"]
    assert "deferred PR #2 dispatch: rate limit hit" in caplog.text


def test_the_consumer_defers_whatever_is_still_queued_at_the_dispatch_cutoff(caplog):
    clock = FakeClock(100.0)
    run = _Consumed()

    def dispatch(client, number, head_sha, eval_hash, ref, *, shadow, repo):
        run.dispatch(client, number, head_sha, eval_hash, ref, shadow=shadow, repo=repo)
        clock.now = 260.0

    consumer = _consumer(run, deadline=make_deadline(clock), dispatch=dispatch)
    for number in (1, 2, 3):
        consumer.put(_candidate(number, run_id=None), False)

    with caplog.at_level(logging.INFO, logger="greenlight"):
        assert consumer.finish() is True

    # PR1's dispatch went out before the cutoff passed, so it is marked and poked; PRs 2 and 3 are left
    # for the next tick: no marker, not failed.
    assert run.events == ["dispatch:1", "emit:1", "poke:1"]
    assert consumer.failed == []
    assert consumer.sent == {1}
    assert "deferred PR #2 dispatch: soft deadline reached" in caplog.text
    assert "deferred PR #3 dispatch: soft deadline reached" in caplog.text


def test_an_aborted_consumer_defers_everything_still_queued(caplog):
    run = _Consumed()
    client = _Client()
    started = threading.Event()
    release = threading.Event()

    def dispatch(client_, number, head_sha, eval_hash, ref, *, shadow, repo):
        started.set()
        assert release.wait(timeout=5)
        run.dispatch(client_, number, head_sha, eval_hash, ref, shadow=shadow, repo=repo)

    consumer = _consumer(run, client=client, dispatch=dispatch)
    try:
        consumer.put(_candidate(1, run_id=None), False)
        consumer.put(_candidate(2, run_id=None), False)
        assert started.wait(timeout=5)
        release.set()
        with caplog.at_level(logging.INFO, logger="greenlight"):
            consumer.abort()
    finally:
        release.set()

    # PR1's POST was already out when the scan gave up, so it is fenced: no marker, no poke.
    assert run.events == ["dispatch:1"]
    assert "deferred PR #2 dispatch: the scan stopped waiting for its dispatches" in caplog.text
    assert client.closed == 1


def test_a_hung_dispatch_times_the_join_out_and_its_late_return_is_fenced(caplog):
    clock = FakeClock(100.0)
    run = _Consumed()
    client = _Client()
    in_flight = threading.Event()
    release = threading.Event()

    def dispatch(client_, number, head_sha, eval_hash, ref, *, shadow, repo):
        run.dispatch(client_, number, head_sha, eval_hash, ref, shadow=shadow, repo=repo)
        clock.now = 290.0
        in_flight.set()
        assert release.wait(timeout=5)

    consumer = _consumer(run, client=client, deadline=make_deadline(clock), dispatch=dispatch)
    try:
        consumer.put(_candidate(1, run_id=None), False)
        consumer.put(_candidate(2, run_id=None), False)
        assert in_flight.wait(timeout=5)
        with caplog.at_level(logging.INFO, logger="greenlight"):
            # Past the poke cutoff the join gives up at once: PR1's outcome is unknown, so it is failed.
            assert consumer.finish() is False
            assert consumer.failed == [1]
            release.set()
            consumer._thread.join(timeout=5)
    finally:
        release.set()

    assert not consumer._thread.is_alive()
    assert run.events == ["dispatch:1"]
    assert consumer.failed == [1]
    assert consumer.sent == frozenset()
    assert "PR #1: dispatched after the scan stopped waiting for it" in caplog.text
    assert "deferred PR #2 dispatch: the scan stopped waiting for its dispatches" in caplog.text
    assert client.closed == 1


def test_a_dispatch_failing_after_the_join_timed_out_is_counted_once():
    clock = FakeClock(100.0)
    run = _Consumed()
    in_flight = threading.Event()
    release = threading.Event()

    def dispatch(_client, _number, _head_sha, _eval_hash, _ref, *, shadow, repo):
        clock.now = 290.0
        in_flight.set()
        assert release.wait(timeout=5)
        raise RuntimeError("dispatch boom")

    consumer = _consumer(run, deadline=make_deadline(clock), dispatch=dispatch)
    try:
        consumer.put(_candidate(1, run_id=None), False)
        assert in_flight.wait(timeout=5)
        assert consumer.finish() is False
        release.set()
        consumer._thread.join(timeout=5)
    finally:
        release.set()

    assert consumer.failed == [1]


@pytest.mark.parametrize(
    "error", [IterationTimeout("iteration exceeded"), RuntimeError("poke boom")], ids=["timeout", "crash"]
)
def test_an_exception_escaping_an_item_ends_the_thread_and_finish_raises_it(error, caplog):
    run = _Consumed()
    client = _Client()

    def poke(_pr_number: int) -> None:
        raise error

    consumer = _consumer(run, client=client, poke=poke)
    consumer.put(_candidate(1, run_id=None), False)
    consumer.put(_candidate(2, run_id=None), False)

    with caplog.at_level(logging.ERROR, logger="greenlight"), pytest.raises(type(error)):
        consumer.finish()

    assert run.events == ["dispatch:1", "emit:1"]
    assert "the dispatch thread failed" in caplog.text
    assert client.closed == 1


def test_an_aborted_consumer_logs_but_does_not_raise_what_ended_its_thread(caplog):
    run = _Consumed()
    crashing = threading.Event()

    def poke(_pr_number: int) -> None:
        crashing.set()
        raise RuntimeError("poke boom")

    with caplog.at_level(logging.ERROR, logger="greenlight"):
        consumer = _consumer(run, poke=poke)
        consumer.put(_candidate(1, run_id=None), False)
        assert crashing.wait(timeout=5)
        consumer.abort()

    assert not consumer._thread.is_alive()
    assert "the dispatch thread failed: poke boom" in caplog.text


def test_an_abort_with_a_deadline_waits_no_longer_than_the_poke_cutoff():
    clock = FakeClock(100.0)
    in_flight = threading.Event()
    release = threading.Event()

    def dispatch(client_, number, head_sha, eval_hash, ref, *, shadow, repo):
        clock.now = 300.0
        in_flight.set()
        assert release.wait(timeout=5)

    consumer = _consumer(_Consumed(), deadline=make_deadline(clock), dispatch=dispatch)
    try:
        consumer.put(_candidate(1, run_id=None), False)
        assert in_flight.wait(timeout=5)
        # Past the poke cutoff the abort's join gives up at once instead of waiting out its 30 s.
        consumer.abort()
        assert consumer._thread.is_alive()
        assert consumer.failed == [1]
    finally:
        release.set()
    consumer._thread.join(timeout=5)
    assert not consumer._thread.is_alive()


def test_a_join_timing_out_with_nothing_in_flight_counts_as_ended_and_fails_no_pr(monkeypatch, caplog):
    clock = FakeClock(290.0)
    busy = threading.Event()
    release = threading.Event()
    consumer = _consumer(_Consumed(), deadline=make_deadline(clock))

    def stuck_between_items(_candidate: object, _shadow: bool) -> None:
        busy.set()
        assert release.wait(timeout=5)

    monkeypatch.setattr(consumer, "_handle", stuck_between_items)
    try:
        consumer.put(_candidate(1, run_id=None), False)
        assert busy.wait(timeout=5)
        with caplog.at_level(logging.WARNING, logger="greenlight"):
            assert consumer.finish() is True
    finally:
        release.set()
    consumer._thread.join(timeout=5)

    # Nothing was in flight when the join gave up, so no PR fails and no dispatch is reported stuck.
    assert consumer.failed == []
    assert "stopped waiting for the dispatch thread" not in caplog.text


def test_an_interrupted_join_aborts_the_consumer_and_defers_what_is_still_queued(monkeypatch, caplog):
    run = _Consumed()
    in_flight = threading.Event()
    release = threading.Event()

    def dispatch(client_, number, head_sha, eval_hash, ref, *, shadow, repo):
        in_flight.set()
        assert release.wait(timeout=5)
        run.dispatch(client_, number, head_sha, eval_hash, ref, shadow=shadow, repo=repo)

    def alarm(_timeout: float | None = None) -> None:
        raise IterationTimeout("iteration exceeded")

    consumer = _consumer(run, dispatch=dispatch)
    join = consumer._thread.join
    try:
        consumer.put(_candidate(1, run_id=None), False)
        consumer.put(_candidate(2, run_id=None), False)
        assert in_flight.wait(timeout=5)
        monkeypatch.setattr(consumer._thread, "join", alarm)
        with pytest.raises(IterationTimeout):
            consumer.finish()
    finally:
        release.set()
    with caplog.at_level(logging.INFO, logger="greenlight"):
        join(timeout=5)

    # The SIGALRM-style interruption left the join, so the thread must not keep dispatching for a scan
    # that unwound: PR1's POST is fenced and the queued PR2 is deferred, not dispatched.
    assert run.events == ["dispatch:1"]
    assert "deferred PR #2 dispatch: the scan stopped waiting for its dispatches" in caplog.text


def test_a_crash_the_join_timed_out_on_is_raised_and_fails_no_dispatched_pr():
    clock = FakeClock(100.0)
    run = _Consumed()
    closing = threading.Event()
    release = threading.Event()

    class _SlowClose(_Client):
        def close(self) -> None:
            closing.set()
            assert release.wait(timeout=5)
            super().close()

    def poke(_pr_number: int) -> None:
        clock.now = 290.0
        raise RuntimeError("poke boom")

    consumer = _consumer(run, client=_SlowClose(), deadline=make_deadline(clock), poke=poke)
    try:
        consumer.put(_candidate(1, run_id=None), False)
        assert closing.wait(timeout=5)
        # The thread recorded its crash but is still closing its client when the join gives up: the
        # crash is raised, and PR1, whose dispatch went out, is not reported as a failed dispatch.
        with pytest.raises(RuntimeError, match="poke boom"):
            consumer.finish()
        assert consumer.failed == []
    finally:
        release.set()
    consumer._thread.join(timeout=5)
    assert not consumer._thread.is_alive()


def test_an_idle_consumer_past_the_poke_cutoff_is_not_waited_for_and_counts_as_ended(monkeypatch, caplog):
    consumer = _consumer(_Consumed(), deadline=make_deadline(FakeClock(290.0)))
    join = consumer._thread.join
    timeouts: list[float | None] = []

    def returns_before_the_thread_ends(timeout: float | None = None) -> None:
        timeouts.append(timeout)

    monkeypatch.setattr(consumer._thread, "join", returns_before_the_thread_ends)

    # No time is left, so the join waits nothing past the hard timeout; the thread had nothing in
    # flight, so the scan counts it as ended and it leaves on its sentinel.
    with caplog.at_level(logging.WARNING, logger="greenlight"):
        assert consumer.finish() is True
    join(timeout=5)
    assert timeouts == [0.0]
    assert consumer.failed == []
    assert "stopped waiting for the dispatch thread" not in caplog.text


@pytest.mark.parametrize("how", ["interrupted", "timed-out"])
def test_an_abort_after_the_finish_join_gave_up_does_not_join_again(monkeypatch, how):
    clock = FakeClock(100.0)
    in_flight = threading.Event()
    release = threading.Event()

    def dispatch(client_, number, head_sha, eval_hash, ref, *, shadow, repo):
        clock.now = 290.0
        in_flight.set()
        assert release.wait(timeout=5)

    consumer = _consumer(_Consumed(), deadline=make_deadline(clock), dispatch=dispatch)
    join = consumer._thread.join
    joins: list[float | None] = []

    def recording_join(timeout: float | None = None) -> None:
        joins.append(timeout)
        if how == "interrupted":
            raise IterationTimeout("iteration exceeded")
        join(timeout)

    monkeypatch.setattr(consumer._thread, "join", recording_join)
    try:
        consumer.put(_candidate(1, run_id=None), False)
        assert in_flight.wait(timeout=5)
        if how == "interrupted":
            with pytest.raises(IterationTimeout):
                consumer.finish()
        else:
            assert consumer.finish() is False
        # The scan's error path aborts the consumer after that; a second join of up to 30 s would eat
        # into the CLI watchdog's grace period.
        consumer.abort()
    finally:
        release.set()
    join(timeout=5)

    assert joins == [0.0]


def test_a_crash_is_raised_even_when_the_join_gives_up_while_the_thread_still_logs_it(monkeypatch):
    clock = FakeClock(100.0)
    logging_it = threading.Event()
    release = threading.Event()
    log_error = scan_dispatch.logger.error

    def stalled_error(message: str, *args: object, **kwargs: Any) -> None:
        if message.startswith("the dispatch thread failed"):
            logging_it.set()
            assert release.wait(timeout=5)
        log_error(message, *args, **kwargs)

    def poke(_pr_number: int) -> None:
        clock.now = 290.0
        raise RuntimeError("poke boom")

    monkeypatch.setattr(scan_dispatch.logger, "error", stalled_error)
    consumer = _consumer(_Consumed(), deadline=make_deadline(clock), poke=poke)
    try:
        consumer.put(_candidate(1, run_id=None), False)
        assert logging_it.wait(timeout=5)
        with pytest.raises(RuntimeError, match="poke boom"):
            consumer.finish()
    finally:
        release.set()
    consumer._thread.join(timeout=5)
    assert not consumer._thread.is_alive()
