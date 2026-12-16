"""List a repo's open PRs the review scan considers, and hand them to it as candidates.

A full listing walks every open PR. A fast listing walks the open PRs most recently updated first,
stops at the review window's cutoff, and adds every open PR labelled ``Reverted``, which the revert
guard acts on at any age. Anything else the scan acts on waits for a full listing: an idle PR
reverted only by its recorded row; a PR whose place in GitHub's updated order lags its
``updated_at``; and a PR idle longer than the review window whose review is unfinished: a failed,
cancelled or stuck one is retried at the first full listing after its timeout, and an in-flight one
whose fingerprint changed without bumping ``updated_at`` is re-dispatched there. Every source keeps
a PR only when its author is in the evaluation cohort and it is not a draft, and every listing comes
back de-duplicated and sorted by number. A PR from the pulls endpoint also carries its base branch and
whether ``merge_authz.accepts_base``, trymerge's base rule matched by branch names, accepts it, judged
from the listing's own payload.

``select_listing`` picks each tick's source: a full GitHub listing, the GitHub fast listing, or, for
``change_source: clickhouse``, the change feed (``change_feed.read_changes``), whose PRs on a base it
cannot judge are judged on the live PR before the scan sees them; only an accepted base is kept for the
next feed tick, and a refused one is read live again on each.
"""

from __future__ import annotations

import dataclasses
import logging
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, NamedTuple

from greenlight.constants import REVERTED_LABELS
from greenlight.github_client import is_rate_limit_error
from greenlight.guards import IterationTimeout
from greenlight.merge_authz import accepts_base, is_target_branch
from greenlight.state import naive_utc

if TYPE_CHECKING:
    import threading
    from collections.abc import Callable, Iterable, Mapping
    from datetime import datetime

    from github import Github

    from greenlight.change_feed import ChangeFeed
    from greenlight.github_types import (
        _BasedPR,
        _IssueClient,
        _ListedPR,
        _PRHead,
        _PRRef,
        _PullRequest,
        _RepoClient,
    )
    from greenlight.repo_config import RepoEntry
    from greenlight.scan_memory import ScanMemory
    from greenlight.stack_lookup import ResolveTrunkForPR

    FetchFn = Callable[[Github, str, frozenset[str]], list["OpenPR"]]
    FetchUpdatedFn = Callable[[Github, str, frozenset[str], datetime], list["OpenPR"]]
    ReadFeedFn = Callable[[str, frozenset[str], datetime], ChangeFeed | None]

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class OpenPR:
    """One listed PR; ``head_sha``, ``base_accepted`` and ``base_ref`` are None from the issues endpoint.

    That endpoint carries no head and no base; the scan's files read checks the base of such a PR
    whose author no catch-all rule names, and a catch-all author's is judged by the author alone.
    ``head_ref`` is set only by the
    change feed, which keys its resolved bases on ``head_sha``, ``base_ref`` and ``head_ref``.
    """

    repo: str
    number: int
    author: str
    title: str
    url: str
    head_sha: str | None
    updated_at: datetime | None
    base_accepted: bool | None
    labels: tuple[str, ...] = ()
    base_ref: str | None = None
    head_ref: str | None = None


class _ListedRefs(NamedTuple):
    head: _PRHead
    base: _PRRef
    raw_data: Mapping[str, object]


def _lowered(authors: Iterable[str]) -> frozenset[str]:
    return frozenset(author.lower() for author in authors)


def _listed_base_accepted(pr: _PullRequest) -> bool:
    # PyGithub's raw_data completes a listed PR with one GET each; _rawData is the list payload as received.
    return accepts_base(_ListedRefs(pr.head, pr.base, pr._rawData))


def _to_open_pr(pr: _ListedPR, repo: str, cohort: frozenset[str], pull: _PullRequest | None) -> OpenPR | None:
    """``pr`` as an ``OpenPR``; ``pull`` is ``pr`` itself from the pulls endpoint, None from the issues endpoint."""
    user = pr.user
    if user is None:
        return None
    login = user.login
    if not login or login.lower() not in cohort or pr.draft:
        return None
    updated_at = pr.updated_at
    return OpenPR(
        repo=repo,
        number=pr.number,
        author=login,
        title=pr.title,
        url=pr.html_url,
        head_sha=pull.head.sha if pull is not None else None,
        updated_at=naive_utc(updated_at) if updated_at is not None else None,
        base_accepted=_listed_base_accepted(pull) if pull is not None else None,
        labels=tuple(label.name for label in pr.labels),
        base_ref=pull.base.ref if pull is not None else None,
    )


def _by_number(prs: Iterable[OpenPR | None]) -> list[OpenPR]:
    # The last copy of a PR wins. A paginated walk returns a PR twice when the list shifts between two
    # of its page requests.
    unique = {pr.number: pr for pr in prs if pr is not None}
    return sorted(unique.values(), key=lambda pr: pr.number)


def list_open_prs_by_authors(client: _RepoClient, repo: str, authors: Iterable[str]) -> list[OpenPR]:
    cohort = _lowered(authors)
    pulls = client.get_repo(repo).get_pulls(state="open")
    return _by_number(_to_open_pr(pr, repo, cohort, pr) for pr in pulls)


def list_recently_updated_prs(
    client: _RepoClient, repo: str, authors: Iterable[str], *, cutoff: datetime
) -> list[OpenPR]:
    """List the open PRs updated after ``cutoff`` (naive UTC), walking the most recently updated first.

    The walk stops at the first PR updated at or before ``cutoff``; PyGithub requests each page only
    when the walk reaches it, so no later page is fetched. A PR with no ``updated_at`` never stops it.
    """
    cohort = _lowered(authors)
    listed: list[OpenPR | None] = []
    # GitHub sorts by updated ascending unless asked for descending.
    for pr in client.get_repo(repo).get_pulls(state="open", sort="updated", direction="desc"):
        updated_at = pr.updated_at
        if updated_at is not None and naive_utc(updated_at) <= cutoff:
            break
        listed.append(_to_open_pr(pr, repo, cohort, pr))
    return _by_number(listed)


def list_reverted_prs(client: _IssueClient, repo: str, authors: Iterable[str]) -> list[OpenPR]:
    """List the open PRs carrying a label the revert guard matches, at any age.

    One issues-endpoint listing per label in ``REVERTED_LABELS``. The endpoint matches a label
    case-insensitively, as the guard does. Its payload carries each PR's author, labels,
    ``updated_at`` and draft flag but no head or base, so ``head_sha``, ``base_accepted`` and ``base_ref`` are None.
    """
    cohort = _lowered(authors)
    repo_obj = client.get_repo(repo)
    return _by_number(
        _to_open_pr(issue, repo, cohort, None)
        for label in sorted(REVERTED_LABELS)
        for issue in repo_obj.get_issues(state="open", labels=[label])
        if issue.pull_request is not None
    )


def default_fetch(client: Github, repo: str, authors: frozenset[str]) -> list[OpenPR]:
    return list_open_prs_by_authors(client, repo, authors)


def default_fetch_updated(client: Github, repo: str, authors: frozenset[str], cutoff: datetime) -> list[OpenPR]:
    """The PRs updated after ``cutoff``, plus the open ``Reverted`` PRs that walk missed.

    A PR in both keeps the ``Reverted`` listing's copy: read after the walk, its labels are fresher.
    """
    walked = list_recently_updated_prs(client, repo, authors, cutoff=cutoff)
    reverted = list_reverted_prs(client, repo, authors)
    walked_numbers = {pr.number for pr in walked}
    added = sum(pr.number not in walked_numbers for pr in reverted)
    logger.info("fast tick: %d PR(s) updated since the cutoff, plus %d labelled Reverted", len(walked), added)
    return _by_number([*walked, *reverted])


@dataclass(frozen=True, slots=True)
class TickListing:
    """How one tick lists: ``full_tick`` for a full GitHub listing, else ``feed`` (the change feed's PRs) or None.

    ``event_counts`` holds the change feed's per-PR event counts, empty for a GitHub listing.
    """

    full_tick: bool
    feed: list[OpenPR] | None = None
    event_counts: Mapping[int, int] = dataclasses.field(default_factory=dict)


def select_listing(
    entry: RepoEntry,
    *,
    memory: ScanMemory | None,
    pr: int | None,
    authors: frozenset[str],
    listed_at: datetime,
    window: timedelta,
    read_feed: ReadFeedFn,
    fetch_reverted: Callable[[], list[OpenPR]],
    fetch_pr: Callable[[int], _BasedPR],
    failed: list[int],
    cancel_event: threading.Event,
    resolve_trunk_for_pr: ResolveTrunkForPR | None = None,
) -> TickListing:
    """Pick the tick's listing: a full GitHub listing, the GitHub fast listing, or the change feed.

    Without ``memory`` every tick is full. ``change_source: github`` and the ``--pr`` path list in full
    once ``ScanMemory.full_tick_due``, else fast. ``change_source: clickhouse`` lists in full once its
    ``full_tick_minutes`` are due, else reads the change feed since the review window's cutoff; when the
    feed is unavailable it lists from GitHub, in full when the default full tick is due. A feed listing
    also takes GitHub's open ``Reverted`` PRs (``fetch_reverted``, read before any base read so a rate
    limit there cannot stop it, as a GitHub fast tick does), so a label whose webhook never reached the
    feed still reaches the revert guard this tick; only the feed's own unknown bases are resolved
    (``resolve_unknown_bases``). A full listing forgets every accepted base kept, so each is read live
    again at least once per full tick.
    """
    if memory is None:
        return TickListing(full_tick=True)
    if pr is not None:
        return TickListing(full_tick=memory.full_tick_due(listed_at))
    if entry.change_source == "github":
        full_tick = memory.full_tick_due(listed_at)
    elif memory.full_tick_due(listed_at, interval=timedelta(minutes=entry.full_tick_minutes)):
        full_tick = True
    else:
        feed = read_feed(entry.repo, authors, listed_at - window)
        if feed is not None:
            reverted = fetch_reverted()
            prs = resolve_unknown_bases(
                feed.prs,
                memory=memory,
                fetch_pr=fetch_pr,
                failed=failed,
                cancel_event=cancel_event,
                resolve_trunk_for_pr=None if entry.strict_base else resolve_trunk_for_pr,
            )
            return TickListing(full_tick=False, feed=_with_reverted(prs, reverted), event_counts=feed.event_counts)
        full_tick = memory.full_tick_due(listed_at)
        logger.warning("change feed unavailable for %s; listing from GitHub (%s)", entry.repo, _kind(full_tick))
    if full_tick:
        memory.clear_bases()
    return TickListing(full_tick=full_tick)


def _with_reverted(feed: list[OpenPR], reverted: list[OpenPR]) -> list[OpenPR]:
    """``feed`` with the labels of GitHub's open ``Reverted`` listing, plus that listing's PRs the feed missed.

    A PR in both keeps the feed's head, base and ``updated_at`` and takes the listing's labels, read live.
    A PR only the listing has carries no head or base, as on a GitHub fast tick: the revert guard, which
    reads it live, excludes it.
    """
    labels = {pr.number: pr.labels for pr in reverted}
    listed = {pr.number for pr in feed}
    added = [pr for pr in reverted if pr.number not in listed]
    if added:
        logger.warning(
            "%d open Reverted PR(s) missing from the change feed: %s", len(added), [pr.number for pr in added]
        )
    merged = [dataclasses.replace(pr, labels=labels[pr.number]) if pr.number in labels else pr for pr in feed]
    return _by_number([*merged, *added])


def _kind(full_tick: bool) -> str:
    return "full tick" if full_tick else "fast tick"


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
    ``base_ref`` then the live one, which a ``gate`` repo's strict rule reads.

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


def _base_refused(open_pr: OpenPR, *, strict_base: bool) -> bool:
    if strict_base:
        return open_pr.base_ref is not None and not is_target_branch(open_pr.base_ref)
    return open_pr.base_accepted is False


def candidate_numbers(
    client: Github,
    *,
    repo: str,
    pr: int | None,
    authors: frozenset[str],
    fetch: FetchFn,
    cutoff: datetime | None,
    fetch_updated: FetchUpdatedFn,
    listed: list[OpenPR] | None = None,
    strict_base: bool = False,
) -> tuple[list[int], dict[int, datetime | None], dict[int, tuple[str, ...]], dict[int, str], dict[int, str | None]]:
    """Return the candidate PR numbers with their ``updated_at``, labels, author, and head.

    ``listed``, the change feed's PRs, is used as it is; otherwise with no ``cutoff`` the listing is full
    (``fetch``) and with one it is fast (``fetch_updated``). The ``--pr`` path has no listing to read
    labels, an author or a head from, so it returns none: the one caller that needs labels
    (``revert_guard``) fetches that single PR's, and the PR's author and authority come from its gate. A
    PR listed on a base the repo's rule refuses is still a candidate but gets no author, so the scan
    treats it as shadow. The rule is ``merge_authz.accepts_base``, or under ``strict_base`` (a ``gate``
    repo) ``merge_authz.is_target_branch`` on the listed ``base_ref``. A PR listed with no base (the
    issues endpoint) keeps its author under either rule, as its base is judged on a live read: the scan's
    files read, and the verdict's eligibility check before any approval.
    """
    if pr is not None:
        logger.info("targeting single PR #%d in %s", pr, repo)
        return [pr], {}, {}, {}, {}
    if listed is not None:
        open_prs = listed
        tick = "ClickHouse fast tick"
    elif cutoff is None:
        open_prs = fetch(client, repo, authors)
        tick = "full tick"
    else:
        open_prs = fetch_updated(client, repo, authors, cutoff)
        tick = f"fast tick, updated since {cutoff:%Y-%m-%d %H:%M:%S} UTC"
    logger.info("found %d open PR(s) from %d author(s) in %s (%s)", len(open_prs), len(authors), repo, tick)
    refused = {open_pr.number for open_pr in open_prs if _base_refused(open_pr, strict_base=strict_base)}
    for open_pr in open_prs:
        logger.debug("open PR #%d by %s: %s (%s)", open_pr.number, open_pr.author, open_pr.title, open_pr.url)
        if open_pr.number in refused:
            logger.info("PR #%d by %s: base not accepted", open_pr.number, open_pr.author)
    return (
        [open_pr.number for open_pr in open_prs],
        {open_pr.number: open_pr.updated_at for open_pr in open_prs},
        {open_pr.number: open_pr.labels for open_pr in open_prs},
        {open_pr.number: open_pr.author for open_pr in open_prs if open_pr.number not in refused},
        {open_pr.number: open_pr.head_sha for open_pr in open_prs},
    )
