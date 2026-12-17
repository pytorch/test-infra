"""Read a repo's fast-tick review candidates from the HUD ClickHouse webhook tables instead of GitHub.

pytorchbot's webhooks land every PR, review, inline review comment and issue comment event in
``default.pull_request``, ``default.pull_request_review``, ``default.pull_request_review_comment`` and
``default.issue_comment``. ``read_changes`` lists the same PRs ``pr_listing.default_fetch_updated``
does (open, not draft, by a cohort author, updated since the cutoff or labelled ``Reverted``) plus
the PRs with a review or comment event since the cutoff, the PRs whose recorded review is in flight
or awaiting a retry, and the PRs that ever recorded a ``REVERTED`` row. A review dismissal and an
inline-comment edit or delete advance the event's ``pull_request.updated_at`` without bumping the
PR's own row, and an issue comment writes no ``default.pull_request`` row at all, hence the
secondary tables. Each PR's newest ``default.pull_request`` row by GitHub's ``updated_at`` (a ready
row winning a same-second tie with a draft one) decides whether it is listed.

It returns None, so the caller lists from GitHub, when any webhook table's newest row lags past its
``CHANGE_FEED_*_MAX_LAG``, when ``default.pull_request`` has no row for the repo, or when any read
fails; only ``IterationTimeout`` propagates.

Each PR carries its ``stack.base.ref`` as ``stack_trunk`` (an empty one reads as none), which proves a
``safety: gate`` repo's base (``pr_bases.base_proven``); ``base_accepted`` is set only where trymerge's rule
accepts the base by branch names, and left unknown otherwise.

Known limits, left to the next full GitHub sweep: a deleted issue comment whose payload keeps its
old ``updated_at`` (torchci's webhookToDynamo keys issue comments by comment id and drops the
action); a PR whose close ClickHouse never received keeps reading as open; a PR with no
``default.pull_request`` row is never listed here.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC
from typing import TYPE_CHECKING, Any

from greenlight import clickhouse_client, state
from greenlight.constants import (
    CHANGE_FEED_COMMENT_MAX_LAG,
    CHANGE_FEED_CONNECT_TIMEOUT_SECONDS,
    CHANGE_FEED_PR_MAX_LAG,
    CHANGE_FEED_QUERY_TIMEOUT_SECONDS,
    CHANGE_FEED_REVIEW_MAX_LAG,
    REVERTED_LABELS,
    TARGET_BRANCH,
)
from greenlight.guards import IterationTimeout
from greenlight.merge_authz import is_ghstack_head
from greenlight.pr_listing import OpenPR

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime, timedelta

    from clickhouse_connect.driver.client import Client

__all__ = ["ChangeFeed", "read_changes"]

logger = logging.getLogger(__name__)

_MAX_LAG: dict[str, timedelta] = {
    "pull_request": CHANGE_FEED_PR_MAX_LAG,
    "issue_comment": CHANGE_FEED_COMMENT_MAX_LAG,
    "pull_request_review": CHANGE_FEED_REVIEW_MAX_LAG,
    "pull_request_review_comment": CHANGE_FEED_REVIEW_MAX_LAG,
}
_COVERAGE = "coverage"
_LAG = "dateDiff('second', maxIf(ts, ts <= now() + INTERVAL 5 MINUTE), now())"
_FRESHNESS_QUERY = (
    f"SELECT 'pull_request' AS t, {_LAG} AS lag"  # noqa: S608 -- only module constants are spliced in
    " FROM (SELECT parseDateTimeBestEffortOrNull(updated_at) AS ts FROM default.pull_request)"
    f" UNION ALL SELECT 'issue_comment', {_LAG} FROM (SELECT toDateTime(updated_at) AS ts FROM default.issue_comment)"
    f" UNION ALL SELECT 'pull_request_review', {_LAG} FROM (SELECT"
    " toDateTime(greatest(review.submitted_at, pull_request.updated_at)) AS ts FROM default.pull_request_review)"
    f" UNION ALL SELECT 'pull_request_review_comment', {_LAG} FROM (SELECT"
    " toDateTime(greatest(comment.updated_at, pull_request.updated_at)) AS ts FROM default.pull_request_review_comment)"
    f" UNION ALL SELECT '{_COVERAGE}', toInt64(count()) FROM (SELECT 1 FROM default.pull_request"
    " WHERE base.repo.full_name = %(repo)s LIMIT 1)"
)
_SECONDARY_QUERY = (
    "SELECT number, max(ts) AS ts FROM ("
    "SELECT pull_request.number AS number, toDateTime(greatest(review.submitted_at, pull_request.updated_at)) AS ts"
    " FROM default.pull_request_review WHERE repository.full_name = %(repo)s"
    " AND greatest(review.submitted_at, pull_request.updated_at) >= toDateTime(%(cutoff)s)"
    " UNION ALL SELECT pull_request.number, toDateTime(greatest(comment.updated_at, pull_request.updated_at))"
    " FROM default.pull_request_review_comment WHERE repository.full_name = %(repo)s"
    " AND greatest(comment.updated_at, pull_request.updated_at) >= toDateTime(%(cutoff)s)"
    " UNION ALL SELECT toInt64OrZero(extract(issue_url, '/issues/([0-9]+)$')), toDateTime(updated_at)"
    " FROM default.issue_comment WHERE startsWith(issue_url, %(issue_prefix)s)"
    " AND updated_at >= toDateTime(%(cutoff)s)"
    ") WHERE number > 0 GROUP BY number"
)
_OPEN_QUERY = (
    "SELECT number, author, title, html_url, head_sha, head_ref, base_ref, stack_base_ref, updated_at, label_names"
    " FROM ("
    "SELECT number, user.login AS author, title, html_url, head.sha AS head_sha, head.ref AS head_ref,"
    " base.ref AS base_ref, stack.base.ref AS stack_base_ref, state, draft,"
    " parseDateTimeBestEffortOrNull(updated_at) AS updated_at,"
    " arrayMap(l -> tupleElement(l, 'name'), labels) AS label_names"
    " FROM default.pull_request WHERE base.repo.full_name = %(repo)s AND number IN ("
    "SELECT DISTINCT number FROM default.pull_request WHERE base.repo.full_name = %(repo)s"
    " AND (parseDateTimeBestEffortOrNull(updated_at) >= toDateTime(%(cutoff)s)"
    " OR (state = 'open' AND hasAny(arrayMap(l -> lower(tupleElement(l, 'name')), labels), %(reverted)s)))"
    " UNION DISTINCT SELECT arrayJoin(CAST(%(extra)s, 'Array(Int64)')))"
    " ORDER BY number, updated_at DESC, draft ASC LIMIT 1 BY number"
    ") WHERE state = 'open' AND NOT draft AND (updated_at >= toDateTime(%(cutoff)s)"
    " OR hasAny(arrayMap(x -> lower(x), label_names), %(reverted)s) OR has(CAST(%(extra)s, 'Array(Int64)'), number))"
)
_EVENTS_QUERY = (
    "SELECT number, sum(c) AS events FROM ("
    "SELECT pull_request.number AS number, count() AS c FROM default.pull_request_review"
    " WHERE pull_request.number IN %(prs)s AND repository.full_name = %(repo)s GROUP BY number"
    " UNION ALL SELECT pull_request.number, count() FROM default.pull_request_review_comment"
    " WHERE pull_request.number IN %(prs)s AND repository.full_name = %(repo)s GROUP BY pull_request.number"
    " UNION ALL SELECT toInt64(extract(issue_url, '([0-9]+)$')), uniqExact(id) FROM default.issue_comment"
    " WHERE issue_url IN %(issue_urls)s GROUP BY issue_url"
    ") GROUP BY number"
)


@dataclass(frozen=True, slots=True)
class ChangeFeed:
    """``prs`` deduped and sorted by number; ``event_counts`` is each listed PR's all-time review and comment events.

    Reviews and inline review comments count rows, one per webhook event; issue comments count distinct
    comment ids, because ``default.issue_comment`` keeps one row per comment id only after a background
    merge collapses its edits. The counts do not drop as events age out of the cutoff or as merges run,
    so a new event stamped in the same second as the previous one still changes them.
    """

    prs: list[OpenPR]
    event_counts: dict[int, int]


def _connect() -> Client:
    return clickhouse_client.connect(
        connect_timeout=CHANGE_FEED_CONNECT_TIMEOUT_SECONDS, send_receive_timeout=CHANGE_FEED_QUERY_TIMEOUT_SECONDS
    )


def read_changes(
    repo: str,
    authors: frozenset[str],
    cutoff: datetime,
    *,
    connect: Callable[[], Client] = _connect,
    read_non_terminal: Callable[..., set[int]] = state.read_non_terminal_pr_numbers,
    read_reverted: Callable[..., set[int]] = state.read_reverted_pr_numbers,
) -> ChangeFeed | None:
    """Return ``repo``'s fast-tick candidates since ``cutoff`` (naive UTC), or None to list from GitHub instead."""
    try:
        client = connect()
        try:
            return _read(client, repo, authors, cutoff, connect, read_non_terminal, read_reverted)
        finally:
            client.close()
    except IterationTimeout:
        raise
    except Exception:
        logger.error("change feed for %s failed; listing from GitHub", repo, exc_info=True)
        return None


def _rows(client: Client, sql: str, params: dict[str, object]) -> list[dict[str, Any]]:
    return list(client.query(sql, parameters=params).named_results())


def _read(
    client: Client,
    repo: str,
    authors: frozenset[str],
    cutoff: datetime,
    connect: Callable[[], Client],
    read_non_terminal: Callable[..., set[int]],
    read_reverted: Callable[..., set[int]],
) -> ChangeFeed | None:
    if not _usable(_rows(client, _FRESHNESS_QUERY, {"repo": repo}), repo):
        return None
    params: dict[str, object] = {"repo": repo, "cutoff": int(cutoff.replace(tzinfo=UTC).timestamp())}
    issue_prefix = f"https://api.github.com/repos/{repo}/issues/"
    secondary = {
        int(row["number"]): state.naive_utc(row["ts"])
        for row in _rows(client, _SECONDARY_QUERY, {**params, "issue_prefix": issue_prefix})
    }
    extra = sorted(set(secondary) | read_non_terminal(repo, connect=connect) | read_reverted(repo, connect=connect))
    reverted = sorted(label.lower() for label in REVERTED_LABELS)
    rows = _rows(client, _OPEN_QUERY, {**params, "extra": extra, "reverted": reverted})
    cohort = frozenset(author.lower() for author in authors)
    prs = sorted(
        (_to_open_pr(row, repo, secondary.get(int(row["number"]))) for row in rows if row["author"].lower() in cohort),
        key=lambda pr: pr.number,
    )
    counts: dict[int, int] = {}
    if prs:
        numbers = tuple(pr.number for pr in prs)
        events_params: dict[str, object] = {
            "repo": repo,
            "prs": numbers,
            "issue_urls": tuple(f"{issue_prefix}{n}" for n in numbers),
        }
        counts = {int(row["number"]): int(row["events"]) for row in _rows(client, _EVENTS_QUERY, events_params)}
    logger.info(
        "change feed for %s: %d PR(s) listed, %d with a review or comment since the cutoff, %d extra candidate(s)",
        repo,
        len(prs),
        len(secondary),
        len(extra),
    )
    return ChangeFeed(prs=prs, event_counts={pr.number: counts.get(pr.number, 0) for pr in prs})


def _usable(rows: list[dict[str, Any]], repo: str) -> bool:
    values = {row["t"]: row["lag"] for row in rows}
    for table, max_lag in _MAX_LAG.items():
        lag = values.get(table)
        if lag is None or lag > max_lag.total_seconds():
            logger.warning(
                "change feed: default.%s lags %s s (max %d s); listing from GitHub", table, lag, max_lag.total_seconds()
            )
            return False
    if not values.get(_COVERAGE):
        logger.warning("change feed: no webhook coverage for %s; listing from GitHub", repo)
        return False
    return True


def _to_open_pr(row: dict[str, Any], repo: str, secondary_ts: datetime | None) -> OpenPR:
    stamps = [stamp for stamp in (row["updated_at"], secondary_ts) if stamp is not None]
    return OpenPR(
        repo=repo,
        number=int(row["number"]),
        author=row["author"],
        title=row["title"],
        url=row["html_url"],
        head_sha=row["head_sha"],
        updated_at=max(state.naive_utc(stamp) for stamp in stamps) if stamps else None,
        base_accepted=True
        if TARGET_BRANCH in (row["base_ref"], row["stack_base_ref"]) or is_ghstack_head(row["head_ref"])
        else None,
        labels=tuple(row["label_names"]),
        base_ref=row["base_ref"],
        head_ref=row["head_ref"],
        stack_trunk=row["stack_base_ref"] or None,
    )
