"""Ask Dr. CI to rebuild one pull request's comment so a fresh greenlight state shows up promptly.

On the repositories whose GreenLight config sets ``status_comment`` to ``drci`` (``repo_config``)
greenlight posts no status comment of its own; Dr. CI renders the recorded state inside its comment
instead. That comment is otherwise only
rebuilt by a scheduled 15-minute sweep, and the probot handler blanks its results section on every
push, so without this poke a just-pushed or just-reviewed PR shows nothing for up to a quarter of
an hour.

Dr. CI reads the state from ClickHouse, which is fed by the S3 -> replicator path the caller has
only just written to, hence the configurable pre-POST delay: poking before the row is ingested
re-renders the comment from the state the poke was meant to replace.

The poke swallows every failure. By the time it runs the merge gate has already fired and the state
row is uploaded, so a failure has nothing left to protect: raising would only turn the job that
gates auto-landing red over a cosmetic refresh, and the scheduled sweep still backstops a lost poke.
``IterationTimeout`` is carved out of that anyway, so the swallow stays a policy about poke failures
rather than about anything a caller might raise through it: it is a per-iteration watchdog signal,
and only its own caller can decide whether to abort on one. No current caller can deliver it here --
the scan pokes from a pool worker, which SIGALRM never reaches, and the ``drci-poke`` subcommand
runs outside the iteration guards entirely -- so the carve-out costs nothing and holds if either
moves back onto a guarded main thread.

A caller that cannot afford to wait on any of that pokes through ``poke_pool`` instead: a context
manager that owns a thread pool and yields a seam (``poke_submitter``) that hands each poke to it and
returns immediately. On exit it drains the pool, in full without a ``ScanDeadline`` -- ``POKE_WORKERS``
then bounds the worst case -- and only until the deadline's poke cutoff with one, giving up on the pokes
still unfinished; with a deadline each poke's request is also bounded by the time left when a worker
starts it, and one with less than ``_MIN_POKE_BUDGET_SECONDS`` left, when submitted or when started, is
skipped, as is one submitted from another thread once the drain has started.
"""

from __future__ import annotations

import concurrent.futures
import functools
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from typing import TYPE_CHECKING
from urllib.parse import urlencode

from greenlight.constants import DRCI_ENDPOINT, validate_repo
from greenlight.guards import IterationTimeout

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from concurrent.futures import Future

    from greenlight.config import Config
    from greenlight.guards import ScanDeadline

__all__ = ["POKE_WORKERS", "poke", "poke_pool", "poke_submitter"]

logger = logging.getLogger(__name__)

_FORM_CONTENT_TYPE = "application/x-www-form-urlencoded"
# Dr. CI authenticates on a raw token, not a bearer credential: prefixing "Bearer " fails auth.
_AUTHORIZATION_HEADER = "Authorization"
# Not an endpoint credential -- Dr. CI authenticates on Authorization alone. This rides along to
# clear HUD's bot challenge, the same pairing update-drci-comments.yml's curl already sends.
_INTERNAL_BOT_HEADER = "x-hud-internal-bot"

# A single-PR rebuild is a few seconds of work; these bound the worst case to well under a minute
# so a hung endpoint cannot eat a meaningful share of the 15-minute job this runs inside.
_CONNECT_TIMEOUT_SECONDS = 10.0
_READ_TIMEOUT_SECONDS = 30.0

_SUCCESS_STATUSES: frozenset[int] = frozenset(range(200, 300))

# Width, not a rate limit, and it does not need to be one: the scan submits at most one poke per
# dispatch and dispatches run one at a time, 3-8s each, so steady-state concurrency against the
# shared Dr. CI endpoint is about one. All 8 slots fill only when the endpoint is already
# answering slower than the scan dispatches -- exactly when width earns its keep, because the pool is
# drained before the scan returns and its width is what bounds that drain: a hung endpoint holds the
# scan open for ceil(queued / workers) rounds of the timeouts above.
POKE_WORKERS = 8

_MIN_POKE_BUDGET_SECONDS = 2.0


def _default_post(url: str, body: bytes, headers: dict[str, str], *, max_seconds: float | None = None) -> int:
    import urllib3

    # No retries: the worst case has to stay a small predictable slice of the calling job's budget,
    # and Dr. CI's scheduled sweep already rebuilds the comment when a single attempt is lost.
    if max_seconds is None:
        timeout = urllib3.Timeout(connect=_CONNECT_TIMEOUT_SECONDS, read=_READ_TIMEOUT_SECONDS)
    else:
        timeout = urllib3.Timeout(
            total=max_seconds,
            connect=min(_CONNECT_TIMEOUT_SECONDS, max_seconds),
            read=min(_READ_TIMEOUT_SECONDS, max_seconds),
        )
    with urllib3.PoolManager(timeout=timeout, retries=False) as http:
        return http.request("POST", url, body=body, headers=headers).status


def poke(
    repo: str,
    pr_number: int,
    config: Config,
    *,
    sleep: Callable[[float], None] = time.sleep,
    post: Callable[..., int] = _default_post,
    max_seconds: float | None = None,
) -> None:
    """Wait out the ingestion delay, then POST one refresh request for ``repo``#``pr_number``.

    ``max_seconds`` given bounds the request to it (``post(..., max_seconds=...)``).

    Logs and swallows every failure, including a non-2xx response. ``IterationTimeout`` is excluded
    from that: it belongs to the caller's watchdog, not to the poke. Neither current call path can
    raise one here (see the module docstring).
    """
    try:
        validate_repo(repo)
    except ValueError:
        logger.error("cannot poke Dr. CI: repo %r is not in owner/name form", repo)
        return
    org, _, name = repo.partition("/")
    token = config.drci_token
    if not token:
        logger.warning("no Dr. CI token configured; skipping Dr. CI poke for %s#%d", repo, pr_number)
        return
    # prNumber MUST travel in the query string. Sent in the body it is invisible to the endpoint,
    # which then falls back to sweeping every open PR in the repo -- a ~900s job.
    url = f"{DRCI_ENDPOINT}?{urlencode({'prNumber': pr_number})}"
    # The endpoint wants the bare repo name and its org as separate fields, never "owner/name".
    body = urlencode({"repo": name, "org": org}).encode("utf-8")
    headers = {"Content-Type": _FORM_CONTENT_TYPE, _AUTHORIZATION_HEADER: token}
    if config.drci_internal_token:
        headers[_INTERNAL_BOT_HEADER] = config.drci_internal_token
    delay = config.drci_poke_delay_seconds
    try:
        if delay > 0:
            logger.info("waiting %ss for state ingestion before poking Dr. CI for %s#%d", delay, repo, pr_number)
            sleep(delay)
        status = post(url, body, headers) if max_seconds is None else post(url, body, headers, max_seconds=max_seconds)
    except IterationTimeout:
        raise
    except Exception as exc:
        logger.error("Dr. CI poke for %s#%d failed: %s", repo, pr_number, exc, exc_info=True)
        return
    if status in _SUCCESS_STATUSES:
        logger.info("poked Dr. CI for %s#%d (HTTP %d)", repo, pr_number, status)
    else:
        # The status classifies the failure: 401 a rejected credential, 403 a request the
        # endpoint refuses, 429 the per-user limit, 503 a dependency it could not reach.
        # Nothing here acts on the distinction, so log it and move on.
        logger.error("Dr. CI poke for %s#%d returned HTTP %d", repo, pr_number, status)


def _log_poke_outcome(pr_number: int, future: Future[None]) -> None:
    if future.cancelled():
        logger.info("Dr. CI poke for PR #%d cancelled before it ran: soft deadline reached", pr_number)
        return
    # Unlike asyncio, concurrent.futures never reports an unretrieved exception; a poke that fails
    # somewhere poke does not already log would otherwise leave no trace at all.
    error = future.exception()
    if error is not None:
        logger.error("Dr. CI poke for PR #%d failed: %s", pr_number, error, exc_info=error)


def _submit(pool: ThreadPoolExecutor, pr_number: int, call: Callable[[], None]) -> Future[None] | None:
    try:
        future = pool.submit(call)
    except IterationTimeout:
        # submit runs on the main thread, so the scan's own deadline can fire inside it, and
        # IterationTimeout subclasses TimeoutError -> OSError -> Exception. Absorbed below as a
        # scheduling failure it would leave the iteration running with its one-shot SIGALRM
        # already spent -- no soft deadline left, and nothing to show the watchdog signal fired.
        raise
    except Exception as exc:
        # Both callers invoke this seam outside their own try blocks, which is safe only because
        # poke swallows everything. submit does not -- a shut-down pool, or a worker thread that
        # will not start, raises -- and an escape here would halt the scan mid-loop over a
        # cosmetic refresh.
        logger.error("failed to schedule Dr. CI poke for PR #%d: %s", pr_number, exc, exc_info=True)
        return None
    future.add_done_callback(functools.partial(_log_poke_outcome, pr_number))
    return future


def poke_submitter(
    pool: ThreadPoolExecutor, repo: str, poke_drci: Callable[[str, int, Config], None], config: Config
) -> Callable[[int], None]:
    """Build the scan's poke seam: hand each poke to ``pool`` and return without waiting for it.

    Off the main thread a poke is out of ``guards.iteration_timeout``'s reach -- SIGALRM is delivered
    to the main thread only -- and the pool is drained on the way out, so an unresponsive endpoint
    overruns the deadline by however long the whole queue takes to clear: ceil(queued / workers)
    rounds of the connect plus read timeout, not one poke's. Every local path pays that;
    ``runner._bounded_iteration`` arms both guards for ``execute_once`` as well as ``run_forever``.
    Only a ``poke_pool`` given a ``ScanDeadline`` escapes it.
    """

    def submit(pr_number: int) -> None:
        _submit(pool, pr_number, functools.partial(poke_drci, repo, pr_number, config))

    return submit


@contextmanager
def poke_pool(
    repo: str, config: Config, poke_drci: Callable[..., None], *, deadline: ScanDeadline | None = None
) -> Iterator[Callable[[int], None]]:
    """Own the scan's poke pool for ``repo`` and yield its submit seam; drain the pool on exit.

    Without ``deadline`` the seam is ``poke_submitter``'s and the exit waits for every poke. With one,
    each poke gets the time left before the deadline's poke cutoff when a worker starts it as its
    ``max_seconds``, a poke with less than ``_MIN_POKE_BUDGET_SECONDS`` left when submitted or started
    is skipped (Dr. CI's scheduled sweep rebuilds its comment), and the exit waits only until that
    cutoff, then cancels and abandons the rest. The seam is
    safe to call from another thread: a poke submitted once the exit's drain has started is skipped
    and logged.
    """
    pool = ThreadPoolExecutor(max_workers=POKE_WORKERS, thread_name_prefix="greenlight-poke")
    bounded = None if deadline is None else _BoundedPokes(pool, repo, poke_drci, config, deadline)
    try:
        if bounded is None:
            yield poke_submitter(pool, repo, poke_drci, config)
        else:
            yield bounded.submit
    finally:
        # AWS Lambda freezes the execution environment the instant the handler returns, so an
        # unjoined poke thread would not finish in this invocation -- it would thaw and log its
        # outcome inside some later one. A deadline gives up on it anyway: past the deadline the
        # function timeout kills the whole invocation, saved state included.
        if bounded is None:
            pool.shutdown(wait=True)
        else:
            bounded.drain()


class _BoundedPokes:
    def __init__(
        self,
        pool: ThreadPoolExecutor,
        repo: str,
        poke_drci: Callable[..., None],
        config: Config,
        deadline: ScanDeadline,
    ) -> None:
        self._pool = pool
        self._repo = repo
        self._poke_drci = poke_drci
        self._config = config
        self._deadline = deadline
        self._lock = threading.Lock()
        self._closed = False
        self._futures: list[Future[None]] = []

    def _budget(self, pr_number: int) -> float | None:
        budget = self._deadline.remaining_poke()
        if budget < _MIN_POKE_BUDGET_SECONDS:
            logger.info(
                "skipped Dr. CI poke for %s#%d: %.1fs left before the soft deadline; its sweep backstops it",
                self._repo,
                pr_number,
                budget,
            )
            return None
        return budget

    def _run(self, pr_number: int) -> None:
        budget = self._budget(pr_number)
        if budget is not None:
            self._poke_drci(self._repo, pr_number, self._config, max_seconds=budget)

    def submit(self, pr_number: int) -> None:
        if self._budget(pr_number) is None:
            return
        call = functools.partial(self._run, pr_number)
        with self._lock:
            if self._closed:
                logger.warning(
                    "skipped Dr. CI poke for %s#%d: submitted after the poke pool started draining; its sweep "
                    "backstops it",
                    self._repo,
                    pr_number,
                )
                return
            future = _submit(self._pool, pr_number, call)
            if future is not None:
                self._futures.append(future)

    def drain(self) -> None:
        with self._lock:
            self._closed = True
            futures = list(self._futures)
        _, unfinished = concurrent.futures.wait(futures, timeout=self._deadline.remaining_poke())
        if unfinished:
            logger.warning(
                "abandoning %d unfinished Dr. CI poke(s) at the soft deadline; Dr. CI's sweep backstops them",
                len(unfinished),
            )
            self._pool.shutdown(wait=False, cancel_futures=True)
        else:
            self._pool.shutdown(wait=True)
