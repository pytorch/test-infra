"""Permanently exclude a repo's reverted PRs from review.

A PR is excluded when it carries the ``Reverted`` label OR has ever recorded a ``REVERTED`` row.
The label can be taken off again, the row cannot, so the row is what makes the exclusion
permanent. Every scan that lists an excluded PR re-runs the same steps for it -- revoke greenlight's
own approval, record the row unless one already wins, poke Dr. CI if either changed anything and the
PR is not shadow -- and then drops the PR before it is fingerprinted or dispatched. Re-running is
not redundant: a review already in flight when the revert landed can still post a LAND approval
afterwards.

A listing's labels can lag GitHub (the change feed's do), so an exclusion that rests on the label
alone is confirmed on the live PR the revocation reads anyway: when that PR carries no ``Reverted``
label, nothing is dismissed or recorded and the PR stays a candidate. A PR with a recorded
``REVERTED`` row is excluded whatever its labels, and one whose live read fails stays excluded.

Exclusion and recording deliberately ask different questions of the table. Exclusion keys on a
``REVERTED`` row *existing*, which no later row can outrank -- that is what makes it permanent.
Recording keys on the *latest* row not being ``REVERTED``, because that row is the one Dr. CI
renders: a review that lands its verdict after the exclusion was recorded carries the real
``github.run_id`` and outranks it, and only re-recording puts the exclusion back on top.

Two invariants are load-bearing:

- The row is written whatever the dismissal returns. Recording cannot suppress a retry -- an
  excluded PR is dismissed again on every scan that lists it, whatever its recorded state says --
  whereas skipping the row after a failed dismissal loses the exclusion outright the moment the
  label comes off, leaving a candidate PR still carrying the approval nothing revoked.
- A missing row is never read as "no approval". The reviewer workflow posts its approving review a
  step before it uploads the row, so a lost upload, a cancelled job, or replication lag all leave a
  live approval with nothing recorded -- hence the dismissal is attempted whatever the state says.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from greenlight import constants
from greenlight.constants import REVERTED_LABELS, STATUS_REVERTED
from greenlight.github_client import is_rate_limit_error
from greenlight.guards import IterationTimeout
from greenlight.state import next_run_id

if TYPE_CHECKING:
    import threading
    from collections.abc import Callable, Mapping, Sequence

    from github import Github

    from greenlight.github_types import LabelClient, VerdictPR
    from greenlight.state import PRState

logger = logging.getLogger(__name__)

_DISMISS_MESSAGE = "This pull request was reverted; greenlight's approval no longer applies."


def fetch_pr_labels(client: LabelClient, repo: str, pr_number: int) -> tuple[str, ...]:
    """Read one PR's label names.

    The listing scan gets every PR's labels free from the open-PR payload; the ``--pr`` path has no
    listing, so its single PR is fetched here.
    """
    return tuple(label.name for label in client.get_repo(repo).get_pull(pr_number).labels)


def _carries_reverted_label(
    client: Github,
    repo: str,
    number: int,
    known_labels: Mapping[int, Sequence[str]],
    fetch_labels: Callable[[Github, str, int], tuple[str, ...]],
) -> bool:
    labels = known_labels.get(number)
    if labels is None:
        labels = fetch_labels(client, repo, number)
    return constants.carries_any_label(labels, REVERTED_LABELS)


def _note_revoke_failure(number: int, exc: Exception, *, failed: list[int], cancel_event: threading.Event) -> None:
    if is_rate_limit_error(exc):
        cancel_event.set()
    logger.error("failed to revoke greenlight approval on reverted PR #%d: %s", number, exc, exc_info=True)
    failed.append(number)


def _revoke_and_record(
    client: Github,
    number: int,
    *,
    repo: str,
    recorded_state: PRState | None,
    shadow_for_pr: Callable[[int], bool],
    bot_login: str,
    get_pr: Callable[[Github, str, int], VerdictPR],
    dismiss: Callable[..., list[int]],
    emit: Callable[..., None],
    poke: Callable[[int], None],
    failed: list[int],
    cancel_event: threading.Event,
    label_only: bool,
) -> bool:
    """Attempt to revoke greenlight's approval on one reverted PR, then record its row unless one wins.

    Return whether the PR is excluded: False only when ``label_only`` (no ``REVERTED`` row is recorded)
    and the live PR carries no ``Reverted`` label, in which case nothing is dismissed or recorded and
    ``shadow_for_pr`` is never asked: its eligibility read is spent only on a PR confirmed excluded.

    The row is stamped with ``state.next_run_id``, so Dr. CI -- which renders a PR's latest row --
    shows the exclusion. Writing whenever the latest row is not ``REVERTED`` is self-limiting: the
    row it writes then *is* the latest, so a settled exclusion writes nothing, and one outranked by
    a later verdict is rewritten exactly once.

    A ``shadow`` PR is revoked and recorded exactly the same way -- the revocation is what makes a
    revert stick, and it is not conditional on the PR being rendered -- but Dr. CI is not poked: a
    shadow row is filtered out of the query the rebuild would run, so it would rebuild nothing.
    """
    try:
        pr = get_pr(client, repo, number)
        # The scan's client is lazy: this read is the PR's GET, so it fails here, not past the handler.
        live_labels = tuple(label.name for label in pr.labels) if label_only else ()
    except IterationTimeout:
        raise
    except Exception as exc:
        # The only failure that costs the row: its ``head_sha`` is read off this PR.
        _note_revoke_failure(number, exc, failed=failed, cancel_event=cancel_event)
        return True
    if label_only and not constants.carries_any_label(live_labels, REVERTED_LABELS):
        logger.info("PR #%d: listed as Reverted but the live PR carries no Reverted label; not excluded", number)
        return False
    shadow = shadow_for_pr(number)
    try:
        dismissed = dismiss(pr, bot_login=bot_login, message=_DISMISS_MESSAGE)
    except IterationTimeout:
        raise
    except Exception as exc:
        _note_revoke_failure(number, exc, failed=failed, cancel_event=cancel_event)
        dismissed = []
    if dismissed:
        logger.info("dismissed %d greenlight approval(s) on reverted PR #%d", len(dismissed), number)
    if recorded_state is not None and recorded_state.status == STATUS_REVERTED:
        # Dr. CI already renders this PR's REVERTED row, so a settled exclusion is worth a rebuild
        # only when an approval was actually revoked this pass.
        if dismissed and not shadow:
            poke(number)
        return True
    try:
        emit(
            repo=repo,
            pr_number=number,
            head_sha=pr.head.sha,
            run_id=next_run_id(recorded_state),
            shadow=shadow,
        )
    except IterationTimeout:
        raise
    except Exception as exc:
        logger.error("failed to record REVERTED for PR #%d: %s", number, exc, exc_info=True)
        failed.append(number)
        return True
    logger.info("recorded REVERTED for PR #%d", number)
    if not shadow:
        poke(number)
    return True


def exclude_reverted(
    client: Github,
    pr_numbers: Sequence[int],
    *,
    repo: str,
    known_labels: Mapping[int, Sequence[str]],
    states: Mapping[int, PRState],
    bot_login: str,
    read_reverted: Callable[[str, Sequence[int]], set[int]],
    fetch_labels: Callable[[Github, str, int], tuple[str, ...]],
    get_pr: Callable[[Github, str, int], VerdictPR],
    dismiss: Callable[..., list[int]],
    emit: Callable[..., None],
    poke: Callable[[int], None],
    shadow_for_pr: Callable[[int], bool],
    failed: list[int],
    cancel_event: threading.Event,
) -> frozenset[int]:
    """Act on every reverted PR in ``pr_numbers`` and return the set the caller must drop.

    ``known_labels`` holds the labels the caller already has; a PR absent from it has its labels
    read from GitHub, which is how the ``--pr`` path (no listing, so no labels) is covered too.
    ``shadow_for_pr`` returns True when the PR's row must be stamped shadow, i.e. carries no authority.
    It is the scan's own lookup: it may read the PR's changed files from GitHub, at most once per PR per
    scan, and it records its own failures instead of raising. It is asked only after the PR's live read, and
    for a label-only exclusion only once that read confirms the label. A failed revoke or record is
    collected into ``failed`` so the scan still fails closed, and a rate limit additionally trips
    ``cancel_event`` so the fingerprint fan-out does not run on a throttled token. Either way the PR is
    still dropped -- an exclusion never lapses because a step failed. A label-only exclusion the live PR
    does not confirm is left out of the returned set.
    """
    recorded = read_reverted(repo, pr_numbers)
    excluded = [
        number
        for number in pr_numbers
        if number in recorded or _carries_reverted_label(client, repo, number, known_labels, fetch_labels)
    ]
    if not excluded:
        return frozenset()
    # Dismissal matches greenlight's own reviews by login, so an empty or non-App login silently
    # dismisses nothing while reporting success -- every scan would then report a clean revocation
    # while the approval stays live on a reverted PR. Refuse the whole scan instead of writing
    # anything.
    if not constants.is_app_login(bot_login):
        raise ValueError(
            f"BOT_LOGIN must be the greenlight App login (<app-slug>{constants.BOT_LOGIN_SUFFIX}) to revoke "
            f"approvals on reverted PR(s) {excluded}; got {bot_login!r}"
        )
    logger.info("excluding %d reverted PR(s) from review: %s", len(excluded), excluded)
    confirmed = [
        number
        for number in excluded
        if _revoke_and_record(
            client,
            number,
            repo=repo,
            recorded_state=states.get(number),
            shadow_for_pr=shadow_for_pr,
            bot_login=bot_login,
            get_pr=get_pr,
            dismiss=dismiss,
            emit=emit,
            poke=poke,
            failed=failed,
            cancel_event=cancel_event,
            label_only=number not in recorded,
        )
    ]
    return frozenset(confirmed)
