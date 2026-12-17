"""Judge the base of each listed PR before the scan sees it.

On a ``pytorchbot`` repo a PR from the pulls endpoint carries whether ``merge_authz.accepts_base``, trymerge's
base rule matched by branch names, accepts its base, judged from the listing's own payload
(``listed_base_accepted``), and a PR listed on a refused base gets no author (``base_refused``). A change feed
PR whose base it cannot judge is judged on the live PR (``resolve_unknown_bases``).

On a ``safety: gate`` repo nothing is refused from a listing: a PR listed on ``main``, or in a GitHub-native
stack whose trunk is ``main``, has its base **proven** (``base_proven``), and every other PR's base is unknown
until ``authority.Authority`` reads it live with the strict rule (``merge_authz.accepts_base_for``).
"""

from __future__ import annotations

import dataclasses
import logging
from typing import TYPE_CHECKING, NamedTuple

from greenlight.github_client import is_rate_limit_error
from greenlight.guards import IterationTimeout
from greenlight.merge_authz import accepts_base, is_target_branch

if TYPE_CHECKING:
    import threading
    from collections.abc import Callable, Mapping

    from greenlight.github_types import _BasedPR, _PRHead, _PRRef, _PullRequest
    from greenlight.pr_listing import OpenPR
    from greenlight.scan_memory import ScanMemory
    from greenlight.stack_lookup import ResolveTrunkForPR

logger = logging.getLogger(__name__)


class _ListedRefs(NamedTuple):
    head: _PRHead
    base: _PRRef
    raw_data: Mapping[str, object]


def listed_base_accepted(pr: _PullRequest) -> bool:
    """Whether ``merge_authz.accepts_base`` accepts a pulls-listing PR's base, read from the listing alone."""
    # PyGithub's raw_data completes a listed PR with one GET each; _rawData is the list payload as received.
    return accepts_base(_ListedRefs(pr.head, pr.base, pr._rawData))


def base_proven(open_pr: OpenPR) -> bool:
    """Whether a ``gate`` repo's strict rule accepts the listed base: ``main``, or a native stack on ``main``."""
    return is_target_branch(open_pr.base_ref) or is_target_branch(open_pr.stack_trunk)


def base_refused(open_pr: OpenPR, *, strict_base: bool) -> bool:
    """Whether the listing alone refuses the PR's base; a ``gate`` repo (``strict_base``) refuses none from it."""
    return not strict_base and open_pr.base_accepted is False


def resolve_unknown_bases(
    prs: list[OpenPR],
    *,
    memory: ScanMemory,
    fetch_pr: Callable[[int], _BasedPR],
    failed: list[int],
    cancel_event: threading.Event,
    resolve_trunk_for_pr: ResolveTrunkForPR | None = None,
) -> list[OpenPR]:
    """``prs`` with each unknown ``base_accepted`` judged on the live PR by ``merge_authz.accepts_base``, and its
    ``base_ref`` then the live one.

    A PR whose read fails, or is skipped once a rate limit tripped ``cancel_event``, is dropped from the
    listing and recorded in ``failed``: kept with its author and an unknown base, a catch-all author
    would be dispatched with its base never checked, and kept without its author it would read as
    revocable on a transient error. A rate limit also trips ``cancel_event``.

    A PR listed with the head SHA, base ref and head ref of an earlier accepted read reuses that answer
    from ``memory`` without a read. Only an accepted base is kept, and only when the live PR's head SHA,
    base ref and head ref are the ones listed: a refusal is read live again on every feed tick, since a
    native stack's trunk can move onto main without changing the PR's own key, and a live PR that moved
    since the feed listed it is not kept under the listing's lagging key; a cache miss drops the
    PR's earlier answer. ``memory`` keeps answers only for the PRs in ``prs`` whose base the feed left
    unknown. ``resolve_trunk_for_pr`` finds a native stack's trunk the live PR's payload lacks; a lookup
    that raises counts as a failed read.
    """
    resolved: list[OpenPR] = []
    for open_pr in prs:
        if open_pr.base_accepted is not None:
            resolved.append(open_pr)
            continue
        key = _base_key(open_pr)
        if key is not None and memory.base_accepted(open_pr.number, key):
            resolved.append(dataclasses.replace(open_pr, base_accepted=True))
            continue
        memory.forget_base(open_pr.number)
        if cancel_event.is_set():
            logger.warning("PR #%d: base read skipped after a rate limit; not listed this tick", open_pr.number)
            failed.append(open_pr.number)
            continue
        try:
            live = fetch_pr(open_pr.number)
            resolve = None if resolve_trunk_for_pr is None else resolve_trunk_for_pr(open_pr.number)
            accepted = accepts_base(live, resolve)
        except IterationTimeout:
            raise
        except Exception as exc:
            if is_rate_limit_error(exc):
                cancel_event.set()
            logger.error(
                "failed to read the base of PR #%d; not listed this tick: %s", open_pr.number, exc, exc_info=True
            )
            failed.append(open_pr.number)
            continue
        if accepted and key is not None and key == (live.head.sha, live.base.ref, live.head.ref):
            memory.remember_base(open_pr.number, key)
        resolved.append(dataclasses.replace(open_pr, base_accepted=accepted, base_ref=live.base.ref))
    memory.keep_bases({open_pr.number for open_pr in prs if open_pr.base_accepted is None})
    return resolved


def _base_key(open_pr: OpenPR) -> tuple[str, str, str] | None:
    if open_pr.head_sha is None or open_pr.base_ref is None or open_pr.head_ref is None:
        return None
    return open_pr.head_sha, open_pr.base_ref, open_pr.head_ref
