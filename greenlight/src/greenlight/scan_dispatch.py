"""Dispatch the review scan's candidates and record each dispatch.

``_dispatch_pending`` gives the ``--max`` cap to the stalest candidates first. ``DispatchConsumer``
dispatches the capped listing scan's candidates on a thread of its own, in the order ``scan_pipeline``
queues them, deferring each one still queued once a rate limit, the dispatch cutoff or the scan giving up
on it stops it. A dispatched PR gets an ``AI_REVIEW_DISPATCHED`` marker row and, once that row is written
and unless the PR is shadow, a Dr. CI poke.
"""

from __future__ import annotations

import logging
import queue
import threading
from typing import TYPE_CHECKING, Protocol

from greenlight import github_client
from greenlight.guards import IterationTimeout
from greenlight.scan_runner import _staleness_key_for_state
from greenlight.state import next_run_id

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from github import Github

    from greenlight.guards import ScanDeadline
    from greenlight.scan_runner import _Candidate

    class DispatchFn(Protocol):
        # Everything but shadow and repo is positional-only so injected test doubles needn't match the
        # parameter names; shadow and repo are keyword-only with no default, so no caller can dispatch a
        # review without stating which cohort and repo the PR belongs to.
        def __call__(
            self, client: Github, pr_number: int, head_sha: str, eval_hash: str, ref: str, /, *, shadow: bool, repo: str
        ) -> None: ...


logger = logging.getLogger(__name__)

DEFERRED = "deferred PR #%d dispatch: %s"
CAP_REACHED = "--max cap reached"
DEADLINE_REACHED = "soft deadline reached"
RATE_LIMITED = "rate limit hit"
_ABANDONED = "the scan stopped waiting for its dispatches"

_ABORT_JOIN_SECONDS = 30.0


def _emit_dispatch_marker(
    candidate: _Candidate,
    emit_dispatched: Callable[..., None],
    poke: Callable[[int], None],
    *,
    repo: str,
    shadow: bool,
) -> None:
    # The workflow was already fired, so an emit failure is logged and swallowed: a missing marker
    # self-heals (next scan re-dispatches, the reviewer's per-PR concurrency group cancels the dup),
    # and must not fail the scan or block dispatching the remaining candidates.
    try:
        emit_dispatched(
            repo=repo,
            pr_number=candidate.pr_number,
            head_sha=candidate.head_sha,
            eval_hash=candidate.eval_hash,
            run_id=next_run_id(candidate.state),
            shadow=shadow,
        )
    except IterationTimeout:
        raise
    except Exception as exc:
        logger.error(
            "failed to emit AI_REVIEW_DISPATCHED marker for PR #%d: %s", candidate.pr_number, exc, exc_info=True
        )
    else:
        # Success arm only: Dr. CI rebuilds its comment from the row this emit just wrote, so poking
        # after a failed emit would re-render the very state the marker was meant to replace. A
        # shadow row is filtered out of that query, so a rebuild has nothing to pick up and the poke
        # is skipped.
        if not shadow:
            poke(candidate.pr_number)


def _dispatch_candidate(
    client: Github,
    candidate: _Candidate,
    *,
    repo: str,
    ref: str,
    shadow: bool,
    dispatch: DispatchFn,
    emit_dispatched: Callable[..., None],
    poke: Callable[[int], None],
    cancel_event: threading.Event | None = None,
    fenced: Callable[[], bool] | None = None,
) -> bool:
    """Dispatch ``candidate`` and record it; False when the dispatch failed.

    A failure on a rate limit sets ``cancel_event`` when one is given. When ``fenced`` answers True once
    the dispatch returned, nothing is recorded or poked.
    """
    try:
        dispatch(client, candidate.pr_number, candidate.head_sha, candidate.eval_hash, ref, shadow=shadow, repo=repo)
    except IterationTimeout:
        raise
    except Exception as exc:
        if cancel_event is not None and github_client.is_rate_limit_error(exc):
            cancel_event.set()
        logger.error("failed to dispatch review for PR #%d: %s", candidate.pr_number, exc, exc_info=True)
        return False
    logger.info("dispatched review for PR #%d (%s)", candidate.pr_number, candidate.reason)
    if fenced is not None and fenced():
        logger.warning(
            "PR #%d: dispatched after the scan stopped waiting for it; no marker row and no Dr. CI poke",
            candidate.pr_number,
        )
        return True
    _emit_dispatch_marker(candidate, emit_dispatched, poke, repo=repo, shadow=shadow)
    return True


def _staleness_key(candidate: _Candidate) -> tuple[bool, datetime]:
    return _staleness_key_for_state(candidate.state)


def _dispatch_pending(
    client: Github,
    pending: list[_Candidate],
    *,
    repo: str,
    ref: str,
    max_dispatches: int | None,
    dispatch: DispatchFn,
    emit_dispatched: Callable[..., None],
    poke: Callable[[int], None],
    shadow_for_pr: Callable[[int], bool],
) -> list[int]:
    ordered = sorted(pending, key=_staleness_key)
    limit = len(ordered) if max_dispatches is None else max(0, max_dispatches)
    dispatch_failed: list[int] = []
    for candidate in ordered[:limit]:
        # Resolved once per candidate so the workflow input, the marker row, and the poke decision
        # can never disagree about which cohort this PR is in.
        shadow = shadow_for_pr(candidate.pr_number)
        dispatched = _dispatch_candidate(
            client,
            candidate,
            repo=repo,
            ref=ref,
            shadow=shadow,
            dispatch=dispatch,
            emit_dispatched=emit_dispatched,
            poke=poke,
        )
        if not dispatched:
            dispatch_failed.append(candidate.pr_number)
    for candidate in ordered[limit:]:
        logger.info(DEFERRED, candidate.pr_number, CAP_REACHED)
    return dispatch_failed


class DispatchConsumer:
    """One ``greenlight-dispatch`` daemon thread dispatching queued ``(candidate, shadow)`` items in order.

    It owns ``client``, built by the caller, and closes it when it ends. A candidate still queued once
    ``cancel_event`` (a rate limit) is set, the scan aborts it, or ``deadline``'s dispatch cutoff passes is
    deferred: no row, not failed. A dispatch failing on a rate limit sets ``cancel_event``. Once aborted, a
    dispatch whose POST returns writes no marker and pokes nothing. The failed PRs, the PRs sent and the PR
    in flight sit under one lock, and an exception escaping the per-item handling ends the thread and is
    raised again by ``finish``.
    """

    def __init__(
        self,
        client: Github,
        *,
        repo: str,
        ref: str,
        dispatch: DispatchFn,
        emit_dispatched: Callable[..., None],
        poke: Callable[[int], None],
        cancel_event: threading.Event,
        deadline: ScanDeadline | None,
    ) -> None:
        self._client = client
        self._repo = repo
        self._ref = ref
        self._dispatch = dispatch
        self._emit_dispatched = emit_dispatched
        self._poke = poke
        self._cancel_event = cancel_event
        self._deadline = deadline
        self._items: queue.Queue[tuple[_Candidate, bool] | None] = queue.Queue()
        self._abort = threading.Event()
        self._lock = threading.Lock()
        self._failed: list[int] = []
        self._sent: set[int] = set()
        self._dispatching: int | None = None
        self._error: BaseException | None = None
        self._thread = threading.Thread(target=self._run, name="greenlight-dispatch", daemon=True)
        self._thread.start()

    @property
    def failed(self) -> list[int]:
        with self._lock:
            return list(self._failed)

    @property
    def sent(self) -> frozenset[int]:
        """The PRs whose dispatch returned while the scan still waited for it, failed ones included."""
        with self._lock:
            return frozenset(self._sent)

    def put(self, candidate: _Candidate, shadow: bool) -> None:
        self._items.put((candidate, shadow))

    def finish(self) -> bool:
        """Dispatch what is queued and wait: without a deadline until done, else until its poke cutoff.

        True when the thread ended or, at the timeout, had no dispatch in flight; it raises what ended the
        thread, once the thread recorded it. At the timeout the thread is aborted, and a PR in flight is
        counted failed, since whether that dispatch went out is unknown.
        """
        ended = self._join(None if self._deadline is None else self._deadline.remaining_poke())
        with self._lock:
            error = self._error
        if error is not None:
            raise error
        return ended

    def abort(self) -> None:
        """Defer everything still queued and wait at most ``_ABORT_JOIN_SECONDS``, or until the poke cutoff.

        Once aborted, a join already ran out or was interrupted, so it returns without waiting again.
        """
        if self._abort.is_set():
            return
        self._abort.set()
        timeout = _ABORT_JOIN_SECONDS
        if self._deadline is not None:
            timeout = min(timeout, self._deadline.remaining_poke())
        self._join(timeout)

    def _join(self, timeout: float | None) -> bool:
        """Wait for the thread; an interrupted wait aborts it before raising, a timed-out one aborts it.

        False only when the timed-out thread still had a dispatch in flight; an idle one defers whatever
        it has not started and ends on the sentinel.
        """
        self._items.put(None)
        try:
            self._thread.join(timeout)
        except BaseException:
            self._abort.set()
            raise
        if not self._thread.is_alive():
            return True
        with self._lock:
            self._abort.set()
            stuck, self._dispatching = self._dispatching, None
            if stuck is None:
                return True
            self._failed.append(stuck)
        logger.warning("stopped waiting for the dispatch thread; PR in flight: %s (outcome unknown)", stuck)
        return False

    def _run(self) -> None:
        try:
            while (item := self._items.get()) is not None:
                self._handle(*item)
        except BaseException as exc:
            with self._lock:
                self._error = exc
            logger.error("the dispatch thread failed: %s", exc, exc_info=True)
        finally:
            github_client.close_client(self._client)

    def _handle(self, candidate: _Candidate, shadow: bool) -> None:
        number = candidate.pr_number
        with self._lock:
            reason = self._deferral()
            if reason is None:
                self._dispatching = number
        if reason is not None:
            logger.info(DEFERRED, number, reason)
            return
        dispatched: bool | None = None
        try:
            dispatched = _dispatch_candidate(
                self._client,
                candidate,
                repo=self._repo,
                ref=self._ref,
                shadow=shadow,
                dispatch=self._dispatch,
                emit_dispatched=self._emit_dispatched,
                poke=self._poke,
                cancel_event=self._cancel_event,
                fenced=self._abort.is_set,
            )
        finally:
            with self._lock:
                owned = self._dispatching == number
                self._dispatching = None
                if owned and dispatched is not None:
                    self._sent.add(number)
                    if not dispatched:
                        self._failed.append(number)

    def _deferral(self) -> str | None:
        if self._abort.is_set():
            return _ABANDONED
        if self._cancel_event.is_set():
            return RATE_LIMITED
        if self._deadline is not None and self._deadline.dispatch_expired():
            return DEADLINE_REACHED
        return None
