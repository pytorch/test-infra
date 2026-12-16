from __future__ import annotations

import logging
import threading
from concurrent.futures import Future
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from github import RateLimitExceededException

from greenlight import merge_authz, review_finish, scan_pipeline
from greenlight.authority import Authority
from greenlight.constants import STATUS_AI_REVIEW_STARTED, STATUS_FAILED, STATUS_LAND, STATUS_NO_LAND
from greenlight.guards import IterationTimeout, ScanDeadline
from greenlight.repo_config import BUILTIN_PYTORCH
from greenlight.review_finish import PreparedScan
from greenlight.scan_memory import ScanMemory
from greenlight.state import PRState

if TYPE_CHECKING:
    from collections.abc import Callable

    from greenlight.review_gate import ReviewSkip
    from greenlight.verdict_labels import LabelPass

_NOW = datetime(2026, 11, 16, 12, 0, 0)
_QUIET = _NOW - timedelta(minutes=10)
_OLD = _NOW - timedelta(hours=3)
_HASH_A = "a" * 64
_HASH_B = "b" * 64
_RULES = (
    merge_authz.compile_rule("all", ["*"], frozenset({"alice"})),
    merge_authz.compile_rule("docs", ["docs/**"], frozenset({"carol"})),
)
_PIPELINE_THREADS = ("greenlight-dispatch", "greenlight-fingerprint")


@pytest.fixture(autouse=True)
def _every_pipeline_thread_ends():
    yield
    for thread in threading.enumerate():
        if thread.name.startswith(_PIPELINE_THREADS):
            thread.join(timeout=5)
            assert not thread.is_alive(), f"{thread.name} still running"


class _Clock:
    def __init__(self, now: float = 100.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def _deadline(clock: _Clock) -> ScanDeadline:
    """Cutoffs at 220 (authority), 225 (scan), 260 (dispatch), 280 (pokes) and 300 (hard)."""
    return ScanDeadline(
        authority_at=220.0, scan_at=225.0, dispatch_at=260.0, hard_at=300.0, poke_tail_reserve=20.0, monotonic=clock
    )


def _row(number: int, status: str, version: datetime = _OLD, eval_hash: str = _HASH_A) -> PRState:
    return PRState(
        pr_number=number, status=status, eval_hash=eval_hash, head_sha=f"rec{number}", version=version, run_id=1
    )


@dataclass(frozen=True)
class _Ref:
    ref: str
    sha: str = ""


@dataclass(frozen=True)
class _File:
    filename: str
    previous_filename: str | None = None


@dataclass
class _FilesPR:
    files: tuple[str, ...]
    head: _Ref
    base: _Ref = field(default_factory=lambda: _Ref("main"))
    raw_data: dict[str, object] = field(default_factory=dict)

    @property
    def changed_files(self) -> int:
        return len(self.files)

    def get_files(self) -> list[_File]:
        return [_File(name) for name in self.files]


class _Client:
    def __init__(self, kwargs: dict[str, object]) -> None:
        self.kwargs = kwargs
        self.closed = 0

    def close(self) -> None:
        self.closed += 1


class _InlineExecutor:
    """Runs each fingerprint as it is submitted, on the producer's thread, so completion order is fixed."""

    def __init__(self, max_workers: int, thread_name_prefix: str = "") -> None:
        self.max_workers = max_workers

    def submit(self, fn: Callable[..., Any], /, *args: Any) -> Future[Any]:
        future: Future[Any] = Future()
        try:
            future.set_result(fn(*args))
        except BaseException as exc:
            future.set_exception(exc)
        return future

    def shutdown(self, wait: bool = True, *, cancel_futures: bool = False) -> None:
        return None


@dataclass
class _Tick:
    """One scan's fakes and what they saw; each hook runs inside the seam it is named after."""

    results: dict[int, tuple[str, str] | ReviewSkip] = field(default_factory=dict)
    files: dict[int, tuple[str, ...]] = field(default_factory=dict)
    files_errors: dict[int, Exception] = field(default_factory=dict)
    on_files: Callable[[int], None] | None = None
    on_fingerprint: Callable[[int], None] | None = None
    on_dispatch: Callable[[int], None] | None = None
    poke_error: BaseException | None = None
    events: list[str] = field(default_factory=list)
    fingerprinted: list[int] = field(default_factory=list)
    dispatched: list[int] = field(default_factory=list)
    emitted: list[int] = field(default_factory=list)
    poked: list[int] = field(default_factory=list)
    clients: list[_Client] = field(default_factory=list)
    passes: list[LabelPass] = field(default_factory=list)

    def build(self, _token: str, **kwargs: object) -> Any:
        client = _Client(kwargs)
        self.clients.append(client)
        return client

    def fetch_pr(self, number: int) -> Any:
        self.events.append(f"check:{number}")
        if self.on_files is not None:
            self.on_files(number)
        error = self.files_errors.get(number)
        if error is not None:
            raise error
        return _FilesPR(self.files.get(number, ("docs/a.md",)), head=_Ref("feature", f"h{number}"))

    def fingerprint(self, _client: object, _repo: str, number: int, _logins: object, _skip: bool) -> Any:
        self.fingerprinted.append(number)
        if self.on_fingerprint is not None:
            self.on_fingerprint(number)
        return self.results.get(number, (f"h{number}", _HASH_B))

    def dispatch(
        self, _client: object, number: int, _head: str, _hash: str, _ref: str, *, shadow: bool, repo: str
    ) -> None:
        self.events.append(f"dispatch:{number}")
        if self.on_dispatch is not None:
            self.on_dispatch(number)
        self.dispatched.append(number)

    def emit(self, *, pr_number: int, **_kwargs: object) -> None:
        self.emitted.append(pr_number)

    def poke(self, pr_number: int) -> None:
        if self.poke_error is not None:
            raise self.poke_error
        self.poked.append(pr_number)


def _prepare(
    tick: _Tick,
    authors: dict[int, str],
    *,
    states: dict[int, PRState] | None = None,
    updated: dict[int, datetime | None] | None = None,
    max_dispatches: int = 5,
    deadline: ScanDeadline | None = None,
    memory: ScanMemory | None = None,
    full_tick: bool = True,
    checkpoint: Any = None,
) -> PreparedScan:
    """A capped listing scan of ``authors``'s PRs (alice: catch-all, carol: docs only), its LAND tier checked."""
    recent = list(authors)
    states = states or {}
    failed: list[int] = []
    cancel_event = threading.Event()
    authority = Authority(
        rules=_RULES,
        authors=authors,
        fetch_pr=tick.fetch_pr,
        failed=failed,
        cancel_event=cancel_event,
        recorded=states.keys(),
    )
    land_checked = scan_pipeline.check_land_tier(recent, states, authority, deadline)
    return PreparedScan(
        entry=BUILTIN_PYTORCH,
        client=tick.build("t"),
        token="t",
        build_github=tick.build,
        pr=None,
        max_dispatches=max_dispatches,
        ref="main",
        force=False,
        bot_login="",
        timeout=timedelta(minutes=45),
        memory=memory,
        full_tick=full_tick,
        listed_at=_NOW,
        evaluated_at=_NOW,
        states=states,
        authority=authority,
        authorized_logins=frozenset({"alice", "carol"}),
        fingerprint_numbers=[],
        recent=recent,
        ineligible=[n for n in land_checked if authority.revocable(n)],
        excluded=frozenset(),
        skip_on_approval=True,
        labels_by_number=dict.fromkeys(recent, ()),
        head_sha_by_number={n: f"h{n}" for n in recent},
        updated_at_by_number=updated if updated is not None else dict.fromkeys(recent, _QUIET),
        event_counts={},
        cancel_event=cancel_event,
        poke=tick.poke,
        fingerprint=tick.fingerprint,
        dispatch=tick.dispatch,
        emit_dispatched=tick.emit,
        label_prs=tick.passes.append,
        get_pr=lambda _client, _repo, number: tick.fetch_pr(number),
        upsert_comment=lambda *_args, **_kwargs: None,
        now=lambda: _NOW,
        failed=failed,
        deadline=deadline,
        on_progress_checkpoint=checkpoint,
        land_checked=land_checked,
    )


def _blocks(number: int, event: threading.Event) -> Callable[[int], None]:
    """A hook that, for PR ``number`` only, waits until ``event`` is set."""

    def hook(seen: int) -> None:
        if seen == number:
            assert event.wait(timeout=5)

    return hook


@pytest.fixture
def inline(monkeypatch):
    monkeypatch.setattr(scan_pipeline, "ThreadPoolExecutor", _InlineExecutor)


@pytest.fixture
def one_worker(monkeypatch):
    monkeypatch.setattr(review_finish, "_FINGERPRINT_WORKERS", 1)


def test_the_first_dispatch_goes_out_before_the_last_eligibility_check(inline):
    tick = _Tick()
    dispatched = threading.Event()
    tick.on_dispatch = lambda _number: dispatched.set()

    def on_files(number: int) -> None:
        if number == 3:
            # Released only by a dispatch: a scan that dispatched after its walk would never get here.
            assert dispatched.wait(timeout=5)
            tick.events.append("checked:3")

    tick.on_files = on_files
    scan = _prepare(
        tick,
        {1: "alice", 2: "carol", 3: "carol"},
        updated={1: _QUIET, 2: _QUIET - timedelta(minutes=1), 3: _QUIET - timedelta(minutes=2)},
    )

    review_finish.finish(scan)

    assert tick.events.index("dispatch:1") < tick.events.index("checked:3")
    assert sorted(tick.dispatched) == [1, 2, 3]
    assert tick.emitted == tick.dispatched
    assert len(tick.passes) == 1


def test_the_walk_goes_land_then_unfinished_reviews_then_newest_activity_first():
    tick = _Tick()
    states = {
        11: _row(11, STATUS_FAILED),
        12: _row(12, STATUS_LAND),
        14: _row(14, STATUS_AI_REVIEW_STARTED, version=_NOW),
    }
    updated: dict[int, datetime | None] = {10: _OLD, 11: _OLD, 12: _QUIET, 13: None, 14: _OLD, 15: _QUIET, 16: _QUIET}
    scan = _prepare(tick, dict.fromkeys(updated, "carol"), states=states, updated=updated, max_dispatches=0)

    review_finish.finish(scan)

    # The LAND PR first, then the unfinished reviews in listed order, then the rest: no updated_at first,
    # then newest first, ties by number.
    assert [event for event in tick.events if event.startswith("check:")] == [
        "check:12",
        "check:11",
        "check:14",
        "check:13",
        "check:15",
        "check:16",
        "check:10",
    ]
    assert list(scan.fingerprint_numbers) == [10, 11, 12, 13, 14, 15, 16]


def test_waiting_prs_are_fingerprinted_stalest_first(one_worker):
    tick = _Tick()
    walked = threading.Event()
    tick.on_fingerprint = _blocks(1, walked)
    tick.on_files = lambda number: walked.set() if number == 4 else None
    states = {1: _row(1, STATUS_LAND, version=_NOW), 2: _row(2, STATUS_NO_LAND, version=_NOW)}
    updated: dict[int, datetime | None] = {1: _QUIET, 2: _QUIET, 3: _OLD, 4: _OLD - timedelta(minutes=1)}
    scan = _prepare(tick, {1: "alice", 2: "alice", 3: "alice", 4: "carol"}, states=states, updated=updated)

    review_finish.finish(scan)

    # PR1 holds the one worker until the walk is over; the never-reviewed PRs 3 and 4 then go before the
    # recorded PR2, and the dispatches follow that decision order.
    assert tick.fingerprinted == [1, 3, 4, 2]
    assert tick.dispatched == [1, 3, 4, 2]


def test_the_cap_counts_queued_candidates_and_ends_the_walk(inline, caplog):
    tick = _Tick()
    scan = _prepare(
        tick, {1: "alice", 2: "carol"}, updated={1: _QUIET, 2: _QUIET - timedelta(minutes=1)}, max_dispatches=1
    )

    with caplog.at_level(logging.INFO, logger="greenlight"):
        review_finish.finish(scan)

    # PR1 fills the cap, so PR2's files are never read: its check could only feed the label pass.
    assert tick.dispatched == [1]
    assert "check:2" not in tick.events
    assert list(scan.fingerprint_numbers) == [1]
    assert "--max cap reached: 1 PR(s) left unchecked until the next tick" in caplog.text


@pytest.mark.parametrize("case", ["zero-cap", "nothing-listed", "all-settled"])
def test_no_worker_thread_or_extra_client_starts_when_nothing_needs_one(monkeypatch, case):
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("a worker pool or a dispatch thread was started")

    tick = _Tick()
    memory = ScanMemory()
    authors = {} if case == "nothing-listed" else {1: "alice", 2: "carol"}
    states = {n: _row(n, STATUS_LAND) for n in authors}
    if case == "all-settled":
        _warm(memory, {n: (f"h{n}", _HASH_A) for n in authors})
    monkeypatch.setattr(scan_pipeline, "ThreadPoolExecutor", refuse)
    monkeypatch.setattr(scan_pipeline, "DispatchConsumer", refuse)
    scan = _prepare(
        tick,
        authors,
        states=states,
        max_dispatches=0 if case == "zero-cap" else 5,
        memory=memory,
        full_tick=case != "all-settled",
    )

    review_finish.finish(scan)

    # Only the scan's own main client was built; a zero cap still checks every PR for the label pass.
    assert len(tick.clients) == 1
    assert list(scan.fingerprint_numbers) == list(authors)
    assert len(tick.passes) == 1
    assert tick.fingerprinted == tick.dispatched == []


def _warm(memory: ScanMemory, results: dict[int, tuple[str, str] | ReviewSkip]) -> None:
    """Keep ``results`` in ``memory`` as a full tick at ``_NOW`` listing those PRs quiet would."""
    tick = _Tick(results=results)
    scan = _prepare(
        tick,
        dict.fromkeys(results, "alice"),
        states={n: _row(n, STATUS_LAND) for n in results},
        memory=memory,
        full_tick=True,
    )
    review_finish.finish(scan)
    assert not memory.full_tick_due(_NOW)


def test_the_land_tier_stops_at_the_dispatch_cutoff(caplog):
    clock = _Clock()
    seen: list[int] = []
    states = {n: _row(n, STATUS_LAND) for n in (1, 2, 3)}

    class _Authority:
        def eligible(self, number: int) -> bool:
            seen.append(number)
            clock.now = 260.0
            return True

    with caplog.at_level(logging.WARNING, logger="greenlight"):
        checked = scan_pipeline.check_land_tier([1, 4, 2, 3], states, _Authority(), _deadline(clock))  # type: ignore[arg-type]

    assert checked == [1]
    assert seen == [1]
    assert "soft deadline reached: 2 LAND PR(s) left unchecked until the next tick" in caplog.text
    assert scan_pipeline.check_land_tier([1, 4, 2], states, _Authority(), None) == [1, 2]  # type: ignore[arg-type]


def test_the_unfinished_reviews_stop_at_the_scan_cutoff_and_the_full_tick_is_not_marked(caplog):
    clock = _Clock()
    tick = _Tick()
    tick.on_files = lambda number: setattr(clock, "now", 226.0) if number == 1 else None
    memory = ScanMemory()
    states = {1: _row(1, STATUS_FAILED), 2: _row(2, STATUS_FAILED)}
    scan = _prepare(tick, {1: "carol", 2: "carol", 3: "carol"}, states=states, deadline=_deadline(clock), memory=memory)

    with caplog.at_level(logging.WARNING, logger="greenlight"):
        review_finish.finish(scan)

    # PR1 was checked but the scan cutoff closed fingerprinting before it got a worker; PRs 2 and 3
    # were never checked. The full-only work is not covered, so the tick does not count as full.
    assert [event for event in tick.events if event.startswith("check:")] == ["check:1"]
    assert tick.fingerprinted == []
    assert "soft deadline reached: 1 PR(s) left unchecked until the next tick" in caplog.text
    assert "soft deadline reached: 1 PR(s) left unfingerprinted" in caplog.text
    assert memory.full_tick_due(_NOW)


def test_an_unfinished_review_the_scan_cutoff_left_unfingerprinted_keeps_the_tick_from_counting_as_full(inline, caplog):
    clock = _Clock()
    tick = _Tick()
    tick.on_files = lambda number: setattr(clock, "now", 245.0) if number == 2 else None
    memory = ScanMemory()
    states = {1: _row(1, STATUS_FAILED), 2: _row(2, STATUS_FAILED)}
    scan = _prepare(tick, {1: "carol", 2: "carol"}, states=states, deadline=_deadline(clock), memory=memory)

    with caplog.at_level(logging.WARNING, logger="greenlight"):
        review_finish.finish(scan)

    # Both unfinished reviews were checked, but the scan cutoff closed fingerprinting before PR2 got a
    # worker, so a later fast tick, which never lists an idle PR2, must not take this tick as full.
    assert tick.fingerprinted == [1]
    assert tick.dispatched == [1]
    assert "soft deadline reached: 1 PR(s) left unfingerprinted" in caplog.text
    assert memory.full_tick_due(_NOW)


def test_newer_prs_stop_at_the_authority_cutoff_and_keep_their_kept_results():
    memory = ScanMemory()
    _warm(memory, {3: ("h3", _HASH_A)})
    clock = _Clock()
    tick = _Tick()
    tick.on_files = lambda number: setattr(clock, "now", 221.0) if number == 1 else None
    updated: dict[int, datetime | None] = {1: _QUIET, 2: _QUIET - timedelta(minutes=1), 3: _OLD}
    scan = _prepare(
        tick,
        {1: "carol", 2: "carol", 3: "carol"},
        updated=updated,
        deadline=_deadline(clock),
        memory=memory,
        full_tick=False,
    )

    review_finish.finish(scan)

    # PR1 is checked and dispatched; PRs 2 and 3 are left for the next tick, and PR3's kept result
    # survives this tick although the tick never looked it up.
    assert tick.dispatched == [1]
    assert 3 in memory.fingerprints()
    assert 1 in memory.fingerprints()


def test_a_full_tick_is_marked_once_every_unfinished_review_is_evaluated_or_left_to_the_cap(inline):
    memory = ScanMemory()
    tick = _Tick()
    states = {1: _row(1, STATUS_FAILED), 2: _row(2, STATUS_FAILED)}
    scan = _prepare(tick, {1: "alice", 2: "alice"}, states=states, memory=memory, max_dispatches=1)

    review_finish.finish(scan)

    # PR1 fills the cap, so PR2's fingerprint is left to the next tick by the cap alone: the tick counts.
    assert tick.dispatched == [1]
    assert tick.fingerprinted == [1]
    assert not memory.full_tick_due(_NOW)


def test_periodic_checkpoints_carry_the_full_tick_mark_only_after_the_unfinished_reviews(inline):
    clock = _Clock(0.0)
    deadline = ScanDeadline(
        authority_at=10_000.0,
        scan_at=10_000.0,
        dispatch_at=10_000.0,
        hard_at=10_000.0,
        poke_tail_reserve=0.0,
        monotonic=clock,
    )
    saved: list[tuple[datetime | None, int]] = []

    def checkpoint(memory: ScanMemory, /, *, mark_full_tick_at: datetime | None = None) -> None:
        saved.append((mark_full_tick_at, len(memory.fingerprints())))

    def advance(_number: int) -> None:
        clock.now += 31.0

    tick = _Tick(on_fingerprint=advance)
    states = {1: _row(1, STATUS_FAILED), 2: _row(2, STATUS_FAILED)}
    scan = _prepare(
        tick,
        {1: "alice", 2: "alice", 3: "alice"},
        states=states,
        deadline=deadline,
        memory=ScanMemory(),
        checkpoint=checkpoint,
    )

    review_finish.finish(scan)

    # PR1's checkpoint comes while PR2, an unfinished review, still waits: no mark. PR2's comes once
    # both are evaluated, so it carries the listing time; the last save follows the in-memory mark.
    assert saved == [(None, 1), (_NOW, 2), (_NOW, 3), (None, 3)]


def test_twenty_kept_results_checkpoint_the_memory_and_none_after_the_scan_cutoff(inline):
    clock = _Clock()
    saved: list[int] = []

    def checkpoint(memory: ScanMemory, /, *, mark_full_tick_at: datetime | None = None) -> None:
        saved.append(len(memory.fingerprints()))

    def at(number: int) -> None:
        if number == 21:
            clock.now = 225.0

    tick = _Tick(on_fingerprint=at)
    authors = dict.fromkeys(range(1, 24), "alice")
    scan = _prepare(
        tick, authors, deadline=_deadline(clock), memory=ScanMemory(), checkpoint=checkpoint, max_dispatches=30
    )

    review_finish.finish(scan)

    # One periodic save after the twentieth kept result, none past the scan cutoff, then the final save.
    assert saved == [20, 21]


def test_a_second_invocation_built_from_a_mid_tick_checkpoint_reuses_its_fingerprints(inline, caplog):
    clock = _Clock(0.0)
    deadline = ScanDeadline(
        authority_at=10_000.0,
        scan_at=10_000.0,
        dispatch_at=10_000.0,
        hard_at=10_000.0,
        poke_tail_reserve=0.0,
        monotonic=clock,
    )
    blobs: list[bytes] = []

    def checkpoint(memory: ScanMemory, /, *, mark_full_tick_at: datetime | None = None) -> None:
        blobs.append(memory.to_bytes(mark_full_tick_at=mark_full_tick_at))

    def advance(number: int) -> None:
        clock.now += 31.0
        if number == 2:
            raise IterationTimeout("the invocation was killed")

    states = {n: _row(n, STATUS_NO_LAND) for n in (1, 2)}
    first = _Tick(results={1: ("h1", _HASH_A), 2: ("h2", _HASH_A)}, on_fingerprint=advance)
    with pytest.raises(IterationTimeout):
        review_finish.finish(
            _prepare(
                first,
                {1: "alice", 2: "alice"},
                states=states,
                deadline=deadline,
                memory=ScanMemory(),
                checkpoint=checkpoint,
            )
        )

    memory = ScanMemory.from_bytes(blobs[0])
    assert not memory.full_tick_due(_NOW + timedelta(minutes=2))
    second = _Tick(results={2: ("h2", _HASH_A)})
    with caplog.at_level(logging.INFO, logger="greenlight"):
        review_finish.finish(_prepare(second, {1: "alice", 2: "alice"}, states=states, memory=memory, full_tick=False))

    # The killed tick's checkpoint held PR1's result and the full-tick mark, so the next tick is fast
    # and settles PR1 on it; only PR2, which the killed tick never finished, is fingerprinted.
    assert second.fingerprinted == [2]
    assert "PR #1: SKIP (decided, cached)" in caplog.text


def test_the_memory_is_saved_while_the_dispatch_thread_still_works():
    saved = threading.Event()
    tick = _Tick()
    tick.on_dispatch = lambda _number: tick.events.append(f"saved-before-dispatch-returned:{saved.wait(timeout=5)}")

    def checkpoint(_memory: ScanMemory, /, *, mark_full_tick_at: datetime | None = None) -> None:
        saved.set()

    scan = _prepare(tick, {1: "alice"}, memory=ScanMemory(), checkpoint=checkpoint)

    review_finish.finish(scan)

    assert "saved-before-dispatch-returned:True" in tick.events
    assert tick.dispatched == [1]


def test_queued_dispatches_left_at_the_dispatch_cutoff_are_deferred_and_the_label_pass_is_skipped(inline, caplog):
    clock = _Clock()
    all_queued = threading.Event()

    def on_dispatch(number: int) -> None:
        if number == 1:
            assert all_queued.wait(timeout=5)
            clock.now = 260.0

    def checkpoint(_memory: ScanMemory, /, *, mark_full_tick_at: datetime | None = None) -> None:
        all_queued.set()

    tick = _Tick(on_dispatch=on_dispatch)
    updated: dict[int, datetime | None] = {1: _QUIET, 2: _QUIET - timedelta(minutes=1), 3: _OLD}
    scan = _prepare(
        tick,
        dict.fromkeys(updated, "alice"),
        updated=updated,
        deadline=_deadline(clock),
        memory=ScanMemory(),
        checkpoint=checkpoint,
    )

    with caplog.at_level(logging.INFO, logger="greenlight"):
        review_finish.finish(scan)

    # Every PR was decided before the cutoff, but only PR1 was dispatched by then: PRs 2 and 3 get no row
    # and are not failed, so the next tick decides them again.
    assert tick.dispatched == tick.emitted == [1]
    assert "deferred PR #2 dispatch: soft deadline reached" in caplog.text
    assert "deferred PR #3 dispatch: soft deadline reached" in caplog.text
    assert tick.passes == []


def test_a_rate_limited_eligibility_check_stops_every_dispatch_after_it_and_keeps_unreached_results(inline):
    memory = ScanMemory()
    _warm(memory, {3: ("h3", _HASH_A)})
    first_dispatched = threading.Event()
    tick = _Tick(files_errors={2: RateLimitExceededException(403)})
    tick.on_dispatch = lambda _number: first_dispatched.set()
    tick.on_files = _blocks(2, first_dispatched)
    updated: dict[int, datetime | None] = {1: _QUIET, 2: _QUIET - timedelta(minutes=1), 3: _OLD, 4: _OLD}
    scan = _prepare(
        tick, {1: "alice", 2: "carol", 3: "carol", 4: "alice"}, updated=updated, memory=memory, full_tick=False
    )

    with pytest.raises(RuntimeError) as excinfo:
        review_finish.finish(scan)

    # PR1 went out before the token was throttled; PR2's files read tripped the limit, so PR3's is
    # skipped (abandoned, its kept result untouched) and the catch-all PR4 is never fingerprinted.
    assert tick.dispatched == [1]
    assert tick.fingerprinted == [1]
    assert str(excinfo.value) == "1 PR(s) failed during scan: [2]; 1 PR(s) abandoned due to rate limit: [3]"
    assert 3 in memory.fingerprints()
    assert tick.passes == []


def test_a_rate_limited_dispatch_stops_every_dispatch_after_it(one_worker, caplog):
    tick = _Tick()

    def on_dispatch(_number: int) -> None:
        raise RateLimitExceededException(403)

    tick.on_dispatch = on_dispatch
    updated: dict[int, datetime | None] = {1: _QUIET, 2: _QUIET - timedelta(minutes=1), 3: _OLD}
    scan = _prepare(tick, dict.fromkeys(updated, "alice"), updated=updated)
    tick.on_fingerprint = _blocks(2, scan.cancel_event)

    with caplog.at_level(logging.INFO, logger="greenlight"), pytest.raises(RuntimeError) as excinfo:
        review_finish.finish(scan)

    # Depending on when the limit lands, PR2 is never submitted, abandoned when its task starts, or
    # fingerprinted and deferred; whichever, nothing goes out after PR1's rate-limited dispatch, and PR2
    # holding the one worker until the limit keeps PR3 from ever being submitted.
    assert str(excinfo.value).startswith("failed to dispatch 1 PR(s): [1]")
    assert tick.dispatched == []
    assert 3 not in tick.fingerprinted
    assert "rate limit hit" in caplog.text
    assert tick.passes == []


def test_a_fingerprint_left_running_at_the_deadline_is_left_behind_closing_its_own_client(one_worker, caplog):
    clock = _Clock()
    release = threading.Event()
    tick = _Tick()
    tick.on_fingerprint = _blocks(1, release)
    tick.on_files = lambda number: setattr(clock, "now", 250.0) if number == 2 else None
    memory = ScanMemory()
    scan = _prepare(
        tick, {1: "alice", 2: "carol"}, updated={1: _QUIET, 2: _OLD}, deadline=_deadline(clock), memory=memory
    )

    try:
        with caplog.at_level(logging.WARNING, logger="greenlight"):
            review_finish.finish(scan)
        worker = tick.clients[1]
        assert worker.closed == 0
    finally:
        release.set()
    for thread in threading.enumerate():
        if thread.name.startswith("greenlight-fingerprint"):
            thread.join(timeout=5)

    # PR1 is neither failed nor dispatched, the label pass and the full-tick mark are skipped, and its
    # worker closes its own client once it returns.
    assert "fingerprints of PR(s) [1] still running; left behind" in caplog.text
    assert tick.dispatched == []
    assert tick.passes == []
    assert memory.full_tick_due(_NOW)
    assert worker.closed == 1


def test_a_hung_dispatch_is_failed_fenced_and_skips_the_label_pass(caplog):
    clock = _Clock()
    in_flight = threading.Event()
    release = threading.Event()

    def on_dispatch(_number: int) -> None:
        clock.now = 290.0
        in_flight.set()
        assert release.wait(timeout=5)

    def checkpoint(_memory: ScanMemory, /, *, mark_full_tick_at: datetime | None = None) -> None:
        assert in_flight.wait(timeout=5)

    tick = _Tick(on_dispatch=on_dispatch)
    scan = _prepare(tick, {1: "alice"}, deadline=_deadline(clock), memory=ScanMemory(), checkpoint=checkpoint)

    try:
        with caplog.at_level(logging.WARNING, logger="greenlight"), pytest.raises(RuntimeError) as excinfo:
            review_finish.finish(scan)
    finally:
        release.set()
    for thread in threading.enumerate():
        if thread.name == "greenlight-dispatch":
            thread.join(timeout=5)

    # Whether PR1's dispatch went out is unknown when the scan stops waiting, so it fails the scan; the
    # POST that returns afterwards writes no marker and pokes nothing.
    assert str(excinfo.value) == "failed to dispatch 1 PR(s): [1]"
    assert tick.emitted == tick.poked == []
    assert tick.passes == []
    assert "PR #1: dispatched after the scan stopped waiting for it" in caplog.text


def test_a_dispatch_thread_crash_is_raised_on_the_scan(inline):
    tick = _Tick(poke_error=RuntimeError("poke boom"))
    scan = _prepare(tick, {1: "alice", 2: "alice"})

    with pytest.raises(RuntimeError, match="poke boom"):
        review_finish.finish(scan)

    assert tick.passes == []


def test_a_producer_failure_aborts_the_dispatch_thread_and_raises(inline):
    tick = _Tick()

    def on_fingerprint(number: int) -> None:
        if number == 3:
            raise IterationTimeout("iteration exceeded")

    tick.on_fingerprint = on_fingerprint
    updated: dict[int, datetime | None] = {1: _QUIET, 2: _QUIET - timedelta(minutes=1), 3: _OLD}
    scan = _prepare(tick, dict.fromkeys(updated, "alice"), updated=updated)

    with pytest.raises(IterationTimeout):
        review_finish.finish(scan)

    assert not any(thread.name == "greenlight-dispatch" for thread in threading.enumerate())
    assert 3 not in tick.dispatched
    assert tick.passes == []


def test_a_candidate_fingerprinted_past_the_head_its_files_were_read_at_is_never_queued(inline, monkeypatch, caplog):
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("a dispatch thread was started")

    monkeypatch.setattr(scan_pipeline, "DispatchConsumer", refuse)
    tick = _Tick(results={1: ("pushed", _HASH_B)})
    scan = _prepare(tick, {1: "carol"})

    with caplog.at_level(logging.WARNING, logger="greenlight"):
        review_finish.finish(scan)

    assert "PR #1: fingerprinted at pushed but its files were read at h1; deferred to the next pass" in caplog.text
    assert tick.dispatched == []


def test_worker_clients_are_paced_and_closed_once_the_pipeline_ends():
    tick = _Tick()
    scan = _prepare(tick, {1: "alice", 2: "alice"}, updated={1: _QUIET, 2: _OLD})

    review_finish.finish(scan)

    main, *rest = tick.clients
    workers = [client for client in rest if client.kwargs]
    consumer = [client for client in rest if not client.kwargs]
    assert main.closed == 0
    assert [client.kwargs for client in workers] == [
        {"seconds_between_requests": review_finish._FINGERPRINT_SECONDS_BETWEEN_REQUESTS}
    ] * 2
    assert len(consumer) == 1
    assert all(client.closed == 1 for client in rest)
