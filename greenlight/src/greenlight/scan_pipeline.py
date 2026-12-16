"""The capped listing scan as one per-PR pipeline: eligibility checks, fingerprints and dispatches overlap.

``review.run`` first checks the PRs whose latest row is a LAND (``check_land_tier``), from a start that
moves every tick, revoking each ineligible one's approval right after its check. The producer, on the
calling thread, then walks the recent PRs in tiers: those LAND PRs, then those whose latest row is an
unfinished review (in flight or retryable) in listed order until the scan cutoff, then the rest, newest
listed ``updated_at`` first, until the authority cutoff. Under a positive ``--max`` the last two tiers
also stop once that many candidates are queued; a zero ``--max`` walks on for the label pass. An eligible
PR is settled from its kept fingerprint result or waits for one of the fingerprint workers, by tier, then
the stalest first. Between PRs and after the walk each finished fingerprint is judged, and each candidate
is queued for the dispatch thread (``scan_dispatch.DispatchConsumer``) until ``--max`` are; dispatches go
out in that order while the walk goes on. Fingerprint submission closes at the cap, at a rate limit or at
the scan cutoff, deferring the PRs still waiting; the fingerprints in flight are then drained until
``_DRAIN_GRACE_SECONDS`` past the scan cutoff, never past the dispatch cutoff, and those still running
are left behind, each closing its own client. Every ``_CHECKPOINT_RESULTS`` kept results, or
``_CHECKPOINT_SECONDS`` with at least one, the memory is checkpointed until the scan cutoff, marked as a
full tick once every eligible unfinished review is evaluated or left to a cap whose dispatches all went
out, and each one queued was dispatched. Only the producer touches the authority, the cache, the states
and the main client. A zero ``--max`` or nothing to fingerprint or dispatch starts no worker, thread or
extra client.
"""

from __future__ import annotations

import hashlib
import heapq
import itertools
import logging
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING

from greenlight import scan_runner
from greenlight.constants import IN_FLIGHT_STATUSES, RETRY_STATUSES, STATUS_LAND
from greenlight.scan_dispatch import CAP_REACHED, DEADLINE_REACHED, DEFERRED, RATE_LIMITED, DispatchConsumer

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from concurrent.futures import Future

    from greenlight.authority import Authority
    from greenlight.fingerprint_cache import FingerprintCache
    from greenlight.review_finish import PreparedScan
    from greenlight.review_gate import ReviewSkip
    from greenlight.scan_runner import FingerprintResult, _Cancelled, _Candidate
    from greenlight.state import PRState

logger = logging.getLogger(__name__)

_DRAIN_GRACE_SECONDS = 15.0
_CHECKPOINT_RESULTS = 20
_CHECKPOINT_SECONDS = 30.0
_UNFINISHED = IN_FLIGHT_STATUSES | RETRY_STATUSES
_LAND = frozenset({STATUS_LAND})
_LAND_TIER, _UNFINISHED_TIER, _ACTIVE_TIER = 0, 1, 2


@dataclass(slots=True)
class PipelineOutcome:
    """How a scan's fingerprint phase ended, and what its dispatches left.

    ``walk_complete``: every recent PR was checked. ``full_tick_eligible``: every eligible unfinished
    review was evaluated, or left only to a ``--max`` cap whose dispatches were all sent, and each one
    queued for dispatch was sent; decided again once the dispatch thread is joined. ``hung``: the PRs
    whose fingerprints were left running. ``join_timed_out``: the scan stopped waiting for the dispatch
    thread.
    """

    walk_complete: bool = True
    full_tick_eligible: bool = True
    hung: list[int] = field(default_factory=list)
    dispatch_failed: list[int] = field(default_factory=list)
    join_timed_out: bool = False


def _with_status(recent: Sequence[int], states: Mapping[int, PRState], statuses: frozenset[str]) -> list[int]:
    return [number for number in recent if (row := states.get(number)) is not None and row.status in statuses]


def check_land_tier(
    recent: Sequence[int],
    states: Mapping[int, PRState],
    authority: Authority,
    *,
    stop: Callable[[], bool] | None,
    listed_at: datetime,
    revoke: Callable[[int], None],
) -> list[int]:
    """Check ``recent``'s PRs whose latest row is a LAND, revoking each revocable one; return those checked.

    The walk starts at an index hashed from ``listed_at``, so a tick cut short leaves a different tail
    each time whatever the tick cadence. Once ``stop`` answers True it stops before the next PR and its
    revocation: the PRs left unchecked are inside the review window, so the next tick checks them.
    """
    land = _with_status(recent, states, _LAND)
    if land:
        digest = hashlib.blake2b(listed_at.isoformat().encode(), digest_size=4).digest()
        start = int.from_bytes(digest, "big") % len(land)
        land = land[start:] + land[:start]
    for index, number in enumerate(land):
        if stop is not None and stop():
            logger.warning("%s: %d LAND PR(s) left unchecked until the next tick", DEADLINE_REACHED, len(land) - index)
            return land[:index]
        if not authority.eligible(number) and authority.revocable(number):
            revoke(number)
    return land


class _Producer:
    def __init__(
        self,
        scan: PreparedScan,
        *,
        cache: FingerprintCache | None,
        abandoned: list[int],
        skips: list[tuple[int, ReviewSkip]],
        workers: int,
        pace: float,
    ) -> None:
        self.outcome = PipelineOutcome()
        self._scan, self._cache, self._abandoned, self._skips, self._pace = scan, cache, abandoned, skips, pace
        self._deadline = scan.deadline
        self._clock = time.monotonic if scan.deadline is None else scan.deadline.monotonic
        self._limit = max(0, scan.max_dispatches or 0)
        land = _with_status(scan.recent, scan.states, _LAND)
        self._land_cut = len(scan.land_checked) < len(land)
        self._unfinished = _with_status(scan.recent, scan.states, _UNFINISHED)
        self._unfinished_numbers = frozenset(self._unfinished)
        walked = set(land) | self._unfinished_numbers
        updated = scan.updated_at_by_number
        self._active = sorted(number for number in scan.recent if number not in walked)
        self._active.sort(key=lambda n: (updated.get(n) is None, updated.get(n) or datetime.min), reverse=True)
        self._workers = min(workers, len(scan.land_checked) + len(self._unfinished) + len(self._active))
        self._checked: set[int] = set()
        self._ready: list[tuple[int, tuple[bool, datetime], int, int]] = []
        self._order = itertools.count()
        self._in_flight: dict[Future[FingerprintResult | _Cancelled], int] = {}
        self._executor: ThreadPoolExecutor | None = None
        self._clients: scan_runner.WorkerClients | None = None
        self._consumer: DispatchConsumer | None = None
        self._queued = 0
        self._unfinished_queued: set[int] = set()
        self._closed_by: str | None = CAP_REACHED if self._limit == 0 else None
        self._drain_until: float | None = None
        self._unevaluated: set[int] = set()
        self._unfinished_walked = False
        self._unfinished_capped = False
        self._last_checkpoint = self._clock()

    def walk(self) -> None:
        scan = self._scan
        self._walk(scan.land_checked, lambda: None, _LAND_TIER)
        unfinished_stop = self._walk(self._unfinished, self._unfinished_stop, _UNFINISHED_TIER)
        self._unfinished_walked = unfinished_stop in (None, CAP_REACHED)
        self._unfinished_capped = unfinished_stop == CAP_REACHED
        active_stop = self._walk(self._active, self._active_stop, _ACTIVE_TIER)
        self.outcome.walk_complete = not self._land_cut and unfinished_stop is None and active_stop is None
        authority = scan.authority
        scan.fingerprint_numbers = [n for n in scan.recent if n in self._checked and authority.eligible(n)]
        scan.ineligible = [n for n in scan.recent if n in self._checked and authority.revocable(n)]

    def drain(self) -> None:
        while self._in_flight or self._ready:
            self._pump(self._wait_seconds())
            if self._in_flight and self._drain_until is not None and self._wait_seconds() == 0.0:
                hung = sorted(self._in_flight.values())
                logger.warning("%s: fingerprints of PR(s) %s still running; left behind", DEADLINE_REACHED, hung)
                self.outcome.hung = hung
                self._in_flight.clear()
        self.outcome.full_tick_eligible = self._full_tick_eligible()

    def release_workers(self, *, aborting: bool) -> None:
        leaving = aborting or bool(self.outcome.hung or self._in_flight)
        if self._executor is not None:
            self._executor.shutdown(wait=not leaving, cancel_futures=leaving)
        if self._clients is not None:
            self._clients.close_idle()

    def finish_consumer(self) -> None:
        if self._consumer is not None:
            self.outcome.join_timed_out = not self._consumer.finish()
            self.outcome.dispatch_failed = self._consumer.failed
            self.outcome.full_tick_eligible = self._full_tick_eligible()

    def abort_consumer(self) -> None:
        if self._consumer is not None:
            self._consumer.abort()

    def _walk(self, numbers: Sequence[int], stop: Callable[[], str | None], tier: int) -> str | None:
        """Check ``numbers`` in order until ``stop`` names a reason; return it, or None once all are checked."""
        for index, number in enumerate(numbers):
            self._pump(0.0)
            reason = stop()
            if reason is not None:
                level = logging.WARNING if reason == DEADLINE_REACHED else logging.INFO
                logger.log(level, "%s: %d PR(s) left unchecked until the next tick", reason, len(numbers) - index)
                return reason
            self._check(number, tier)
        return None

    def _unfinished_stop(self) -> str | None:
        if self._deadline is not None and self._deadline.scan_expired():
            return DEADLINE_REACHED
        return CAP_REACHED if 0 < self._limit <= self._queued else None

    def _active_stop(self) -> str | None:
        if self._deadline is not None and self._deadline.authority_expired():
            return DEADLINE_REACHED
        return CAP_REACHED if 0 < self._limit <= self._queued else None

    def _check(self, number: int, tier: int) -> None:
        scan = self._scan
        self._checked.add(number)
        if not scan.authority.eligible(number):
            return
        settled = not scan_runner._settle_from_cache(
            [number], scan.states, cache=self._cache, now=scan.evaluated_at, timeout=scan.timeout, skips=self._skips
        )
        if settled:
            return
        if tier == _UNFINISHED_TIER:
            self._unevaluated.add(number)
        if self._closed_by is None and self._workers:
            key = scan_runner._staleness_key_for_state(scan.states.get(number))
            heapq.heappush(self._ready, (tier, key, next(self._order), number))

    def _pump(self, wait_seconds: float | None) -> None:
        self._top_up()
        if self._in_flight:
            done, _ = wait(list(self._in_flight), timeout=wait_seconds, return_when=FIRST_COMPLETED)
            for future in [future for future in self._in_flight if future in done]:
                self._evaluate(future)
        self._top_up()

    def _wait_seconds(self) -> float | None:
        if self._deadline is None:
            return None
        if self._drain_until is None:
            return self._deadline.remaining_scan()
        return max(0.0, self._drain_until - self._clock())

    def _top_up(self) -> None:
        while self._ready and len(self._in_flight) < self._workers:
            self._close_if_due()
            if self._closed_by is not None:
                return
            _tier, _key, _order, number = heapq.heappop(self._ready)
            self._submit(number)
        self._close_if_due()

    def _close_if_due(self) -> None:
        if self._closed_by is not None:
            return
        if self._queued >= self._limit:
            self._closed_by = CAP_REACHED
        elif self._scan.cancel_event.is_set():
            self._closed_by = RATE_LIMITED
        elif self._deadline is not None and self._deadline.scan_expired():
            self._closed_by = DEADLINE_REACHED
            if self._ready:
                logger.warning("%s: %d PR(s) left unfingerprinted", DEADLINE_REACHED, len(self._ready))
        else:
            return
        self._ready.clear()
        if self._deadline is not None:
            self._drain_until = min(self._deadline.scan_at + _DRAIN_GRACE_SECONDS, self._deadline.dispatch_at)

    def _submit(self, number: int) -> None:
        scan = self._scan
        if self._executor is None or self._clients is None:
            self._clients = scan_runner.WorkerClients(
                lambda: scan.build_github(scan.token, seconds_between_requests=self._pace)
            )
            for _ in range(self._workers):
                self._clients.add()
            self._executor = ThreadPoolExecutor(max_workers=self._workers, thread_name_prefix="greenlight-fingerprint")
        future = self._executor.submit(
            scan_runner._fingerprint_task,
            scan.fingerprint,
            self._clients.pool,
            scan.entry.repo,
            number,
            scan.authorized_logins,
            scan.skip_on_approval,
            scan.cancel_event,
            self._clients.release,
            self._clients.borrow,
        )
        self._in_flight[future] = number

    def _evaluate(self, future: Future[FingerprintResult | _Cancelled]) -> None:
        scan = self._scan
        number = self._in_flight.pop(future)
        candidate = scan_runner._evaluate_pr(
            number,
            future,
            scan.states,
            now=scan.evaluated_at,
            timeout=scan.timeout,
            failed=scan.failed,
            abandoned=self._abandoned,
            skips=self._skips,
            force=scan.force,
            cache=self._cache,
        )
        self._unevaluated.discard(number)
        if candidate is not None:
            self._offer(candidate)
        self._checkpoint_if_due()

    def _offer(self, candidate: _Candidate) -> None:
        scan = self._scan
        if not scan.authority.dispatchable([candidate]):
            return
        number = candidate.pr_number
        if scan.cancel_event.is_set():
            logger.info(DEFERRED, number, RATE_LIMITED)
            return
        if self._queued >= self._limit:
            logger.info(DEFERRED, number, CAP_REACHED)
            return
        if self._consumer is None:
            self._consumer = DispatchConsumer(
                scan.build_github(scan.token),
                repo=scan.entry.repo,
                ref=scan.ref,
                dispatch=scan.dispatch,
                emit_dispatched=scan.emit_dispatched,
                poke=scan.poke,
                cancel_event=scan.cancel_event,
                deadline=self._deadline,
            )
        self._consumer.put(candidate, scan.authority.shadow(number))
        self._queued += 1
        if number in self._unfinished_numbers:
            self._unfinished_queued.add(number)

    def _checkpoint_if_due(self) -> None:
        scan, cache = self._scan, self._cache
        if scan.on_progress_checkpoint is None or scan.memory is None or cache is None:
            return
        if self._deadline is not None and self._deadline.scan_expired():
            return
        kept = cache.unflushed
        if kept < _CHECKPOINT_RESULTS and (kept == 0 or self._clock() - self._last_checkpoint < _CHECKPOINT_SECONDS):
            return
        cache.flush()
        marked = scan.full_tick and self._full_tick_eligible() and not scan.cancel_event.is_set()
        scan.on_progress_checkpoint(scan.memory, mark_full_tick_at=scan.listed_at if marked else None)
        self._last_checkpoint = self._clock()

    def _full_tick_eligible(self) -> bool:
        sent = frozenset() if self._consumer is None else self._consumer.sent
        covered = not self._unevaluated or self._closed_by == CAP_REACHED
        filled = not (self._unfinished_capped or self._unevaluated) or len(sent) >= self._limit
        return self._unfinished_walked and covered and filled and self._unfinished_queued <= sent


def run(
    scan: PreparedScan,
    *,
    cache: FingerprintCache | None,
    abandoned: list[int],
    skips: list[tuple[int, ReviewSkip]],
    workers: int,
    pace: float,
    after_fingerprints: Callable[[PipelineOutcome], None],
) -> PipelineOutcome:
    """Run ``scan``'s pipeline, filling its ``fingerprint_numbers`` and ``ineligible`` in listed order.

    At most ``workers`` fingerprints run at once, each worker client paced ``pace`` seconds between
    requests. ``after_fingerprints`` runs once the fingerprints are drained, while the dispatch thread
    still works; the thread is then joined, without a deadline until it is done, else until the poke
    cutoff, and the outcome's ``full_tick_eligible`` is decided again on what it sent. When anything
    raises before the join ends, the join included, the dispatch thread is aborted and waited on briefly.
    """
    producer = _Producer(scan, cache=cache, abandoned=abandoned, skips=skips, workers=workers, pace=pace)
    try:
        try:
            producer.walk()
            producer.drain()
        except BaseException:
            producer.release_workers(aborting=True)
            raise
        producer.release_workers(aborting=False)
        after_fingerprints(producer.outcome)
        producer.finish_consumer()
    except BaseException:
        producer.abort_consumer()
        raise
    return producer.outcome
