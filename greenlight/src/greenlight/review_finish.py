"""The review scan's optional work and its error aggregation, run on what ``review.run`` prepared.

``finish`` fingerprints each eligible PR (``scan_runner``), dispatches the candidates (``scan_dispatch``),
relabels the listed PRs (``verdict_labels``) and, on ``--pr`` for non-shadow repos, posts the recheck
refusals (``post_refusals``); then it raises one error naming every PR that failed, failed to dispatch or
was abandoned to a rate limit, the safety work's failures included. A capped listing scan (``--max``
without ``--pr``) checks, fingerprints and dispatches PR by PR instead (``scan_pipeline``), its
dispatches going out in decision order while the walk goes on. A fast tick reuses a PR's cached
fingerprint result while its listed ``updated_at``, head and event count (``event_counts``, empty for a
GitHub listing) and the approver set are unchanged, but fingerprints afresh any PR it would dispatch
(``fingerprint_cache``); ``--pr`` and ``--force`` never touch the cache. Once the fingerprints are done
the tick keeps its results, those of the PRs it never reached too when a rate limit or the soft deadline
cut it short, and counts as the last full tick unless a rate limit, a fingerprint left running or an
unevaluated unfinished review stops it; ``on_progress_checkpoint`` then saves the memory. A capped listing
scan with an unfinished review queued, or held back by the cap, before its dispatches went out decides
that again once its dispatch thread is joined: an unfinished review the thread never sent, or a cap it
did not fill, keeps the tick from counting. Every listing tick that reaches its dispatch phase without a
rate limit, a fingerprint left running, a dispatch thread it stopped waiting for or the soft deadline's
dispatch cutoff relabels the PRs it listed that are reverted, kept by the recency filter or Stale-skipped.
``optional=False`` (a safety-only repo) skips all of the optional work and only raises the safety work's
errors; a full tick whose safety work met no rate limit clears any kept fingerprints and still counts as
the last full tick, so a safety-only repo is not listed in full on every tick and never reuses pre-outage
fingerprints when served again.
"""

from __future__ import annotations

import contextlib
import logging
import queue
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from greenlight import comment_format, github_client, scan_dispatch, scan_pipeline, scan_runner, verdict_labels
from greenlight.fingerprint_cache import FingerprintCache
from greenlight.guards import IterationTimeout
from greenlight.review_gate import CHANGES_REQUESTED
from greenlight.scan_pipeline import PipelineOutcome

if TYPE_CHECKING:
    import threading
    from collections.abc import Callable, Mapping, Sequence
    from datetime import datetime, timedelta
    from typing import Protocol

    from github import Github

    from greenlight.authority import Authority
    from greenlight.github_types import VerdictPR
    from greenlight.guards import ScanDeadline
    from greenlight.repo_config import RepoEntry
    from greenlight.review_gate import ReviewSkip
    from greenlight.scan_dispatch import DispatchFn
    from greenlight.scan_memory import ScanMemory
    from greenlight.scan_runner import FingerprintFn, _Candidate
    from greenlight.state import PRState

    class BuildClient(Protocol):
        # token positional-only so injected test doubles needn't match the parameter name.
        def __call__(self, token: str, /, *, seconds_between_requests: float = 0.25) -> Github: ...

    class ProgressCheckpoint(Protocol):
        def __call__(self, memory: ScanMemory, /, *, mark_full_tick_at: datetime | None = None) -> None: ...


logger = logging.getLogger(__name__)

# Aggregate fan-out request rate is workers / seconds-between-requests: more workers or a
# shorter interval raise it. Cutting workers (8->4) and lengthening the interval (0.25s->0.5s)
# both lower it, to ~8 req/s, keeping the fan-out under GitHub's secondary (burst-rate) limit
# that the prior 8-worker / 0.25s pool tripped.
_FINGERPRINT_WORKERS = 4
_FINGERPRINT_SECONDS_BETWEEN_REQUESTS = 0.5


@dataclass(slots=True)
class PreparedScan:
    """One repo's scan after its safety work: what ``finish`` needs, and the failures so far."""

    entry: RepoEntry
    client: Github
    token: str
    build_github: BuildClient
    pr: int | None
    max_dispatches: int | None
    ref: str
    force: bool
    bot_login: str
    timeout: timedelta
    memory: ScanMemory | None
    full_tick: bool
    listed_at: datetime
    evaluated_at: datetime
    states: dict[int, PRState]
    authority: Authority
    authorized_logins: frozenset[str]
    fingerprint_numbers: list[int]
    recent: list[int]
    ineligible: list[int]
    excluded: frozenset[int]
    skip_on_approval: bool
    labels_by_number: Mapping[int, tuple[str, ...]]
    head_sha_by_number: Mapping[int, str | None]
    updated_at_by_number: Mapping[int, datetime | None]
    event_counts: Mapping[int, int]
    cancel_event: threading.Event
    poke: Callable[[int], None]
    fingerprint: FingerprintFn
    dispatch: DispatchFn
    emit_dispatched: Callable[..., None]
    label_prs: Callable[[verdict_labels.LabelPass], None]
    get_pr: Callable[[Github, str, int], VerdictPR]
    upsert_comment: Callable[..., None]
    now: Callable[[], datetime]
    failed: list[int] = field(default_factory=list)
    deadline: ScanDeadline | None = None
    on_progress_checkpoint: ProgressCheckpoint | None = None
    land_checked: list[int] = field(default_factory=list)


def finish(prepared: PreparedScan, *, optional: bool = True) -> None:
    abandoned: list[int] = []
    dispatch_failed: list[int] = []
    if optional:
        dispatch_failed = _optional_work(prepared, abandoned)
    elif not prepared.cancel_event.is_set():
        if prepared.full_tick and prepared.memory is not None and prepared.pr is None:
            prepared.memory.clear_fingerprints()
        _mark_full_tick(prepared)
    # A PR can land in failed twice (files read and revert guard) and in failed and abandoned both.
    failed_prs = sorted(set(prepared.failed))
    abandoned_prs = sorted(set(abandoned).union(prepared.authority.abandoned).difference(prepared.failed))
    if failed_prs or dispatch_failed or abandoned_prs:
        errors: list[str] = []
        if failed_prs:
            errors.append(f"{len(failed_prs)} PR(s) failed during scan: {failed_prs}")
        if dispatch_failed:
            errors.append(f"failed to dispatch {len(dispatch_failed)} PR(s): {sorted(dispatch_failed)}")
        if abandoned_prs:
            errors.append(f"{len(abandoned_prs)} PR(s) abandoned due to rate limit: {abandoned_prs}")
        raise RuntimeError("; ".join(errors))


def _mark_full_tick(scan: PreparedScan) -> None:
    if scan.full_tick and scan.memory is not None and scan.pr is None:
        scan.memory.mark_full_tick(scan.listed_at)


def _mark_if_covered(scan: PreparedScan, outcome: PipelineOutcome) -> None:
    if not scan.cancel_event.is_set() and outcome.full_tick_eligible and not outcome.hung:
        _mark_full_tick(scan)


def _optional_work(scan: PreparedScan, abandoned: list[int]) -> list[int]:
    """Fan out, dispatch, label and post refusals; return the PRs whose dispatch failed."""
    repo = scan.entry.repo
    skips: list[tuple[int, ReviewSkip]] = []
    cache = (
        None
        if scan.memory is None or scan.pr is not None or scan.force
        else FingerprintCache(
            scan.memory,
            reuse=not scan.full_tick,
            authorized_logins=scan.authorized_logins,
            updated_at=scan.updated_at_by_number,
            head_sha=scan.head_sha_by_number,
            now=scan.evaluated_at,
            event_counts=scan.event_counts,
        )
    )
    if scan.pr is None and scan.max_dispatches is not None:
        outcome = scan_pipeline.run(
            scan,
            cache=cache,
            abandoned=abandoned,
            skips=skips,
            workers=_FINGERPRINT_WORKERS,
            pace=_FINGERPRINT_SECONDS_BETWEEN_REQUESTS,
            after_fingerprints=lambda walked: _after_fingerprints(scan, cache, walked),
        )
        _mark_if_covered(scan, outcome)
        dispatch_failed = outcome.dispatch_failed
        if scan.cancel_event.is_set():
            logger.warning(
                "rate limit hit: abandoned %d fingerprint(s) (not evaluated); nothing dispatched after it this "
                "pass; will retry next scan",
                len(abandoned),
            )
        relabel = not outcome.hung and not outcome.join_timed_out
    else:
        pending = _fingerprint(scan, cache, abandoned, skips)
        _after_fingerprints(scan, cache, PipelineOutcome())
        pending = scan.authority.dispatchable(pending)
        dispatch_failed = []
        if scan.cancel_event.is_set():
            # A rate limit tripped the fan-out. The completed candidates are deferred, not lost: no
            # state row is written for them, so the next scan re-fingerprints and dispatches them once
            # the limit clears. Firing workflow_dispatch POSTs now on the same throttled token is what
            # GitHub's secondary-rate-limit detection punishes most, so skip the dispatch phase.
            logger.warning(
                "rate limit hit: abandoned %d of %d fingerprint(s) (not evaluated); "
                "skipping dispatch of %d completed candidate(s) this pass; will retry next scan",
                len(abandoned),
                len(scan.fingerprint_numbers),
                len(pending),
            )
        else:
            dispatch_failed = scan_dispatch._dispatch_pending(
                scan.client,
                pending,
                repo=repo,
                ref=scan.ref,
                max_dispatches=scan.max_dispatches,
                dispatch=scan.dispatch,
                emit_dispatched=scan.emit_dispatched,
                poke=scan.poke,
                shadow_for_pr=scan.authority.shadow,
            )
        relabel = True
    past_dispatch = scan.deadline is not None and scan.deadline.dispatch_expired()
    if scan.pr is None and relabel and not scan.cancel_event.is_set() and not past_dispatch:
        scan.label_prs(
            verdict_labels.LabelPass(
                repo=repo,
                fetch_pr=lambda number: scan.get_pr(scan.client, repo, number),
                reverted=scan.excluded,
                recent=scan.recent,
                eligible=scan.fingerprint_numbers,
                ineligible=scan.ineligible,
                skips=skips,
                labels=scan.labels_by_number,
                heads=scan.head_sha_by_number,
                listed_at=scan.listed_at,
                clock=scan.now,
                timeout=scan.timeout,
            )
        )
    # Only the --pr recheck path on non-shadow repos posts refusals; a listing-scan skip gets no
    # refusal (already logged), and a shadow repo stays silent on public PR comments. skips can hold
    # a refusal only when skip_on_approval is False (--pr), so this can never comment on a listing-scan
    # approval.
    if scan.pr is not None and scan.entry.mode != "shadow":
        post_refusals(
            scan.client, repo, skips, bot_login=scan.bot_login, get_pr=scan.get_pr, upsert_comment=scan.upsert_comment
        )
    return dispatch_failed


def _after_fingerprints(scan: PreparedScan, cache: FingerprintCache | None, walked: PipelineOutcome) -> None:
    """Keep the tick's fingerprint results, mark a full tick that covered its full-only work, save the memory."""
    rate_limited = scan.cancel_event.is_set()
    if cache is not None:
        cache.commit(preserve_unvisited=rate_limited or not walked.walk_complete)
    # Marked before the per-PR failures below can raise: one failing PR must not hold every later tick
    # to a full listing.
    _mark_if_covered(scan, walked)
    if scan.on_progress_checkpoint is not None and scan.memory is not None and scan.pr is None:
        scan.on_progress_checkpoint(scan.memory)


def _fingerprint(
    scan: PreparedScan, cache: FingerprintCache | None, abandoned: list[int], skips: list[tuple[int, ReviewSkip]]
) -> list[_Candidate]:
    """Fingerprint ``scan``'s eligible PRs on the uncapped listing and ``--pr`` paths; return the candidates."""
    worker_count = min(_FINGERPRINT_WORKERS, len(scan.fingerprint_numbers))
    # PyGithub is not thread-safe, so each concurrent task borrows a client for its
    # exclusive use; sizing the pool to the worker count keeps queue.get non-blocking
    # and guarantees no two running tasks ever share one.
    client_pool: queue.Queue[Github] = queue.Queue()
    with contextlib.ExitStack() as worker_clients:
        for _ in range(worker_count):
            worker_client = scan.build_github(
                scan.token, seconds_between_requests=_FINGERPRINT_SECONDS_BETWEEN_REQUESTS
            )
            worker_clients.callback(github_client.close_client, worker_client)
            client_pool.put(worker_client)
        if scan.max_dispatches is None:
            return scan_runner._fingerprint_all(
                scan.fingerprint_numbers,
                scan.states,
                repo=scan.entry.repo,
                fingerprint=scan.fingerprint,
                client_pool=client_pool,
                worker_count=worker_count,
                authorized_logins=scan.authorized_logins,
                skip_on_approval=scan.skip_on_approval,
                now=scan.evaluated_at,
                timeout=scan.timeout,
                failed=scan.failed,
                abandoned=abandoned,
                skips=skips,
                force=scan.force,
                cancel_event=scan.cancel_event,
                cache=cache,
            )
        return scan_runner._fingerprint_until_dispatchable(
            scan.fingerprint_numbers,
            scan.states,
            repo=scan.entry.repo,
            fingerprint=scan.fingerprint,
            client_pool=client_pool,
            worker_count=worker_count,
            authorized_logins=scan.authorized_logins,
            skip_on_approval=scan.skip_on_approval,
            limit=max(0, scan.max_dispatches),
            now=scan.evaluated_at,
            timeout=scan.timeout,
            failed=scan.failed,
            abandoned=abandoned,
            skips=skips,
            force=scan.force,
            cancel_event=scan.cancel_event,
            cache=cache,
        )


def post_refusals(
    client: Github,
    repo: str,
    skips: Sequence[tuple[int, ReviewSkip]],
    *,
    bot_login: str,
    get_pr: Callable[[Github, str, int], VerdictPR],
    upsert_comment: Callable[..., None],
) -> None:
    """Post one recheck-refusal comment per collected skip on the ``--pr`` path.

    Runs on the main thread after the concurrent fingerprint loop (PyGithub clients are not
    thread-safe). A refusal is a courtesy comment, not the scan's product, so a per-PR post
    failure is logged and swallowed rather than failing the scan; ``IterationTimeout`` still
    propagates so the per-iteration watchdog can abort. With no ``bot_login`` the write cannot be
    author-scoped, so posting is skipped with an error rather than crashing the scan.
    """
    if not skips:
        return
    if not bot_login:
        logger.error("cannot post %d recheck refusal comment(s): BOT_LOGIN is required to post", len(skips))
        return
    for pr_number, skip in skips:
        if skip.reason != CHANGES_REQUESTED:
            logger.warning("not posting refusal for PR #%d: unexpected skip reason %r", pr_number, skip.reason)
            continue
        try:
            pr = get_pr(client, repo, pr_number)
            upsert_comment(
                pr,
                marker=comment_format.RECHECK_REFUSAL_MARKER,
                body=comment_format.recheck_changes_requested_body(skip.detail),
                author_login=bot_login,
            )
        except IterationTimeout:
            raise
        except Exception as exc:
            logger.error("failed to post recheck refusal for PR #%d: %s", pr_number, exc, exc_info=True)
            continue
        logger.info("posted recheck refusal for PR #%d (%s)", pr_number, skip.reason)
