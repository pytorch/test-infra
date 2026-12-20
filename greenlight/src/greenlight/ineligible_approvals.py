"""Revoke greenlight's approval on a listed PR that is no longer eligible for a greenlight review.

Before each dismissal the PR is read fresh, and left for the next pass when it moved past the head it was
judged at or, given ``still_refused``, when that read no longer bears out the refusal: a ``safety: gate``
repo's scan re-judges a PR it refused on its base (``base_recheck``), so a base accepted meanwhile keeps
its approval.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from greenlight import github_client
from greenlight.constants import BOT_LOGIN_SUFFIX, STATUS_LAND, is_app_login
from greenlight.guards import IterationTimeout
from greenlight.merge_authz import accepts_base_for

if TYPE_CHECKING:
    import threading
    from collections.abc import Callable, Mapping, Sequence

    from github import Github

    from greenlight.github_types import VerdictPR
    from greenlight.stack_lookup import ResolveTrunkForPR
    from greenlight.state import PRState

    StillRefused = Callable[[int, VerdictPR], bool]

logger = logging.getLogger(__name__)

_NO_LONGER_ELIGIBLE_MESSAGE = (
    "This pull request is no longer eligible for a greenlight review: no single merge_rules.yaml rule "
    "naming its author covers every file it changes, or trymerge does not accept its base branch; "
    "greenlight's approval no longer applies."
)


def dismiss_each(
    client: Github,
    numbers: Sequence[int],
    *,
    repo: str,
    bot_login: str,
    message: str,
    why: str,
    get_pr: Callable[[Github, str, int], VerdictPR],
    dismiss: Callable[..., list[int]],
    failed: list[int],
    cancel_event: threading.Event,
    assessed_head: Callable[[int], str | None] | None = None,
    still_refused: StillRefused | None = None,
) -> dict[int, int]:
    """Dismiss greenlight's live approval on each PR in ``numbers``; return how many each PR that was read had.

    ``why`` completes the log lines ("PR #N, <why>"). An empty or non-App ``bot_login`` matches no
    review, so it would dismiss nothing while reporting success: it raises before any write. When
    ``assessed_head`` is given and names a head different from the PR's current head, the PR is left
    for the next pass rather than dismissed. ``still_refused`` is asked about each PR with that same fresh
    read: when it answers False the PR is left for the next pass too, and when it raises the PR counts as
    a failure. A failure on a PR is logged and the PR appended to ``failed``; a rate limit also trips
    ``cancel_event``. ``IterationTimeout`` propagates.
    """
    if not numbers:
        return {}
    if not is_app_login(bot_login):
        raise ValueError(
            f"BOT_LOGIN must be the greenlight App login (<app-slug>{BOT_LOGIN_SUFFIX}) to revoke approvals "
            f"on PR(s) {list(numbers)}, {why}; got {bot_login!r}"
        )
    outcomes: dict[int, int] = {}
    for number in numbers:
        try:
            pr = get_pr(client, repo, number)
            if assessed_head is not None:
                judged_at = assessed_head(number)
                if judged_at is not None and pr.head.sha != judged_at:
                    logger.info("PR #%d moved past the head its files were judged at; left for the next pass", number)
                    continue
            if still_refused is not None and not still_refused(number, pr):
                logger.info("PR #%d is no longer refused on a fresh read; left for the next pass", number)
                continue
            dismissed = dismiss(pr, bot_login=bot_login, message=message)
        except IterationTimeout:
            raise
        except Exception as exc:
            if github_client.is_rate_limit_error(exc):
                cancel_event.set()
            logger.error("failed to revoke greenlight approval on PR #%d, %s: %s", number, why, exc, exc_info=True)
            failed.append(number)
            continue
        outcomes[number] = len(dismissed)
        if dismissed:
            logger.info("dismissed %d greenlight approval(s) on PR #%d, %s", len(dismissed), number, why)
    return outcomes


def revoke_ineligible_approvals(
    client: Github,
    ineligible: Sequence[int],
    *,
    repo: str,
    states: Mapping[int, PRState],
    bot_login: str,
    get_pr: Callable[[Github, str, int], VerdictPR],
    dismiss: Callable[..., list[int]],
    failed: list[int],
    cancel_event: threading.Event,
    assessed_head: Callable[[int], str | None],
    still_refused: StillRefused | None = None,
) -> None:
    """Dismiss greenlight's approval on each PR in ``ineligible`` whose latest recorded row is a LAND.

    A PR is ineligible when no valid merge rule naming its author covers every file it changes, or it
    was listed on a base trymerge refuses. Under merge_rules.yaml's wildcard Greenlight Review Bot
    rule, an approval greenlight gave while the PR was eligible still authorizes a merge, and the scan
    dispatches no review that would revoke it.
    ``assessed_head`` names the head whose files made a PR ineligible; a PR whose head has moved since
    is left for the next pass, which judges the new head, since a dismissal is never restored without
    a push. ``still_refused`` (``dismiss_each``'s) re-judges each PR on its fresh read. Nothing is
    recorded, dispatched or poked. A failure is accounted as the revert guard accounts its own: a rate
    limit trips ``cancel_event``, and the PR fails the pass.
    """
    due = [number for number in ineligible if (row := states.get(number)) is not None and row.status == STATUS_LAND]
    dismiss_each(
        client,
        due,
        repo=repo,
        bot_login=bot_login,
        message=_NO_LONGER_ELIGIBLE_MESSAGE,
        why="which is no longer eligible",
        get_pr=get_pr,
        dismiss=dismiss,
        failed=failed,
        cancel_event=cancel_event,
        assessed_head=assessed_head,
        still_refused=still_refused,
    )


def base_recheck(
    refused_for_base: Callable[[int], bool], resolve_trunk_for_pr: ResolveTrunkForPR | None
) -> StillRefused:
    """A ``gate`` repo's ``still_refused``: a PR its scan refused on its base (``refused_for_base``) is still
    refused only while the strict rule (``merge_authz.accepts_base_for``) refuses its fresh read; any other
    PR is still refused. ``resolve_trunk_for_pr`` finds a native stack's trunk; a lookup that raises propagates.
    """

    def still_refused(number: int, pr: VerdictPR) -> bool:
        if not refused_for_base(number):
            return True
        resolve = None if resolve_trunk_for_pr is None else resolve_trunk_for_pr(number)
        return not accepts_base_for(pr, strict=True, resolve_trunk=resolve)

    return still_refused
