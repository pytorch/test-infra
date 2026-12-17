"""List a repo's open PRs the review scan considers, and hand them to it as candidates.

A full listing walks every open PR. A fast listing walks the open PRs most recently updated first,
stops at the review window's cutoff, and adds every open PR labelled ``Reverted``, which the revert
guard acts on at any age. Anything else the scan acts on waits for a full listing: an idle PR
reverted only by its recorded row; a PR whose place in GitHub's updated order lags its
``updated_at``; and a PR idle longer than the review window whose review is unfinished: a failed,
cancelled or stuck one is retried at the first full listing after its timeout, and an in-flight one
whose fingerprint changed without bumping ``updated_at`` is re-dispatched there. Every source keeps
a PR only when its author is in the evaluation cohort and it is not a draft, and every listing comes
back de-duplicated and sorted by number. A PR from the pulls endpoint also carries its base branch, the
trunk of the GitHub-native stack its payload names, and whether ``merge_authz.accepts_base``, trymerge's
base rule matched by branch names, accepts it, judged from the listing's own payload (``pr_bases``).

``select_listing`` picks each tick's source: a full GitHub listing, the GitHub fast listing, or, for
``change_source: clickhouse``, the change feed (``change_feed.read_changes``). On a ``pytorchbot`` repo a
feed PR on a base it cannot judge is judged on the live PR before the scan sees it; only an accepted base
is kept for the next feed tick, and a refused one is read live again on each. A ``safety: gate`` repo
reads no base here: ``candidate_numbers`` hands the scan the PRs whose listed base the strict rule
proves, and ``authority.Authority`` reads every other one live.
"""

from __future__ import annotations

import dataclasses
import logging
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING

from greenlight.constants import REVERTED_LABELS
from greenlight.merge_authz import extract_stack_trunk
from greenlight.pr_bases import base_proven, base_refused, listed_base_accepted, resolve_unknown_bases
from greenlight.state import naive_utc

if TYPE_CHECKING:
    import threading
    from collections.abc import Callable, Iterable, Mapping
    from datetime import datetime

    from github import Github

    from greenlight.change_feed import ChangeFeed
    from greenlight.github_types import _BasedPR, _IssueClient, _ListedPR, _PullRequest, _RepoClient
    from greenlight.repo_config import RepoEntry
    from greenlight.scan_memory import ScanMemory
    from greenlight.stack_lookup import ResolveTrunkForPR

    FetchFn = Callable[[Github, str, frozenset[str]], list["OpenPR"]]
    FetchUpdatedFn = Callable[[Github, str, frozenset[str], datetime], list["OpenPR"]]
    ReadFeedFn = Callable[[str, frozenset[str], datetime], ChangeFeed | None]

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class OpenPR:
    """One listed PR; ``head_sha``, ``base_accepted``, ``base_ref`` and ``stack_trunk`` are None from the issues
    endpoint.

    That endpoint carries no head and no base; on a ``pytorchbot`` repo the scan's files read checks the
    base of such a PR whose author no catch-all rule names, and a catch-all author's is judged by the
    author alone; on a ``gate`` repo its base is unproven, so the scan reads it live. ``stack_trunk`` is
    the trunk of the GitHub-native stack the listing's payload names (None: none named). ``head_ref`` is
    set only by the change feed, which keys its resolved bases on ``head_sha``, ``base_ref`` and ``head_ref``.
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
    stack_trunk: str | None = None


def _lowered(authors: Iterable[str]) -> frozenset[str]:
    return frozenset(author.lower() for author in authors)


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
        base_accepted=listed_base_accepted(pull) if pull is not None else None,
        labels=tuple(label.name for label in pr.labels),
        base_ref=pull.base.ref if pull is not None else None,
        stack_trunk=extract_stack_trunk(pull._rawData) if pull is not None else None,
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
    (``pr_bases.resolve_unknown_bases``), and none on a ``gate`` repo (``strict_base``), whose unproven bases
    the scan's ``Authority`` reads live. A full listing forgets every accepted base kept, so each is read
    live again at least once per full tick.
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
            prs = (
                feed.prs
                if entry.strict_base
                else resolve_unknown_bases(
                    feed.prs,
                    memory=memory,
                    fetch_pr=fetch_pr,
                    failed=failed,
                    cancel_event=cancel_event,
                    resolve_trunk_for_pr=resolve_trunk_for_pr,
                )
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
) -> tuple[
    list[int],
    dict[int, datetime | None],
    dict[int, tuple[str, ...]],
    dict[int, str],
    dict[int, str | None],
    frozenset[int],
]:
    """Return the candidate PR numbers with their ``updated_at``, labels, author, head, and proven bases.

    ``listed``, the change feed's PRs, is used as it is; otherwise with no ``cutoff`` the listing is full
    (``fetch``) and with one it is fast (``fetch_updated``). The ``--pr`` path has no listing to read
    labels, an author or a head from, so it returns none: the one caller that needs labels
    (``revert_guard``) fetches that single PR's, and the PR's author and authority come from its gate.

    On a ``pytorchbot`` repo a PR listed on a base ``merge_authz.accepts_base`` refuses is still a
    candidate but gets no author, so the scan treats it as shadow; a PR listed with no base (the issues
    endpoint) keeps its author, as its base is judged on a live read: the scan's files read, and the
    verdict's eligibility check before any approval. The proven set is empty there.

    Under ``strict_base`` (a ``gate`` repo) every listed PR keeps its author, and the proven set holds the
    PRs listed on ``main`` or in a GitHub-native stack whose trunk is ``main`` (``pr_bases.base_proven``);
    ``authority.Authority`` reads every other PR's base live before it judges the author.
    """
    if pr is not None:
        logger.info("targeting single PR #%d in %s", pr, repo)
        return [pr], {}, {}, {}, {}, frozenset()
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
    refused = {open_pr.number for open_pr in open_prs if base_refused(open_pr, strict_base=strict_base)}
    proven = frozenset(open_pr.number for open_pr in open_prs if strict_base and base_proven(open_pr))
    for open_pr in open_prs:
        logger.debug("open PR #%d by %s: %s (%s)", open_pr.number, open_pr.author, open_pr.title, open_pr.url)
        if open_pr.number in refused:
            logger.info("PR #%d by %s: base not accepted", open_pr.number, open_pr.author)
        elif strict_base and open_pr.number not in proven:
            logger.info("PR #%d by %s: listed base unproven; read live", open_pr.number, open_pr.author)
    return (
        [open_pr.number for open_pr in open_prs],
        {open_pr.number: open_pr.updated_at for open_pr in open_prs},
        {open_pr.number: open_pr.labels for open_pr in open_prs},
        {open_pr.number: open_pr.author for open_pr in open_prs if open_pr.number not in refused},
        {open_pr.number: open_pr.head_sha for open_pr in open_prs},
        proven,
    )
