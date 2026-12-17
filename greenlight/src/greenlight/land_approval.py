"""GreenLight's approval of an authoritative LAND: pinned to the reviewed head, and on a gate repo withdrawn when the PR
moved.

The approval is posted on the reviewed commit, never on whatever the head is by then.

On a ``pytorchbot`` repo GreenLight's approval stands as it is whenever its counted review
(``approvals.counted_review``, the one review per author pytorchbot's trymerge counts) is an approval, on whatever
commit; otherwise a pinned one is posted, with nothing dismissed, and the PR is not read again. trymerge's land guard
lands a PR that only GreenLight authorizes only on a LAND row for the exact head it lands, so an approval left on a
commit the PR moved off authorizes nothing, and a failed post simply fails.

On a ``gate`` repo an approval on an older commit holds the merge gate, so only a completed verdict for the current head
takes it away: nothing is dismissed before the pinned approval is posted. The record job names the base the review
diffed against (``reviewed_base``, from ``verdict --base-ref``): without one the approval raises, and when the PR's base
is no longer it, nothing is posted, as a withdrawal posts nothing. Right after posting, a fresh read of the PR must
still find the reviewed head on the reviewed base, which ``merge_authz.accepts_base_for`` (strict, its native stack
looked up through ``stack_resolver``'s ``NativeStackResolver.gate``) accepts. When the head and base are unchanged,
every live GreenLight approval older than it (GitHub's review ids grow) is dismissed, so the new one postdates the
review it records and a newer record job's approval stands. When the head or base moved onto an accepted base, only the
approval just posted is dismissed: the new head's gate check may already have seen the older approvals, and holds on
them. On a refused base, the approval just posted goes, then every other live GreenLight approval. When the fresh read
fails, the approval just posted is dismissed before the error propagates. When the approval fails, a fresh read
decides: on a refused base every live GreenLight approval is dismissed; otherwise none, since an approval GitHub may
have applied before failing cannot be told from one already there, and the scan's approval-backing check dismisses it
once the head's gate check has passed without it.

Every dismissal and approval raises on failure: they are what the merge gate reads.

``gate_backs`` decides whether a ``gate`` repo's LAND may be approved at all: given as ``approvals.GREENLIGHT_LOGIN``,
the account the merge gate and the scan judge, on a repo whose branch rules enforce the gate (``gate_rules``).
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, cast

from greenlight import approvals, github_client, merge_authz
from greenlight.gate_rules import read_gate_rules

if TYPE_CHECKING:
    from collections.abc import Callable

    from greenlight.github_types import DismissibleReview, PostedReview, VerdictClient, VerdictPR, _VerdictReview
    from greenlight.merge_authz import ResolveTrunk
    from greenlight.stack_lookup import NativeStackResolver, StackClient

logger = logging.getLogger(__name__)

# The APPROVE review is the merge gate; its body is intentionally empty so it adds no text on
# top of the canonical verdict comment, which already states the outcome.
LAND_REVIEW_BODY = ""
SUPERSEDED_MESSAGE = "Superseded by a newer greenlight verdict."
MOVED_MESSAGE = "The PR's head or base changed after greenlight approved it."
UNCONFIRMED_MESSAGE = "greenlight could not confirm the PR's head and base after approving it."
UNPOSTED_MESSAGE = "greenlight could not approve the PR's reviewed head; this approval is on a base the gate refuses."


def dismiss_prior(pr: VerdictPR, *, repo: str, number: int, bot_login: str, message: str = SUPERSEDED_MESSAGE) -> None:
    """Dismiss every live greenlight approval on ``pr`` (``approvals.dismiss_prior_greenlight_approvals``)."""
    dismissed = approvals.dismiss_prior_greenlight_approvals(pr, bot_login=bot_login, message=message)
    if dismissed:
        logger.info("dismissed %d prior greenlight approval(s) on %s#%d", len(dismissed), repo, number)
    else:
        logger.info("no prior greenlight approval to dismiss on %s#%d", repo, number)


def gate_backs(token: str, repo: str, *, bot_login: str) -> bool:
    """Whether a ``gate`` repo's LAND by ``bot_login`` can take its approval; a failed rules read raises."""
    if bot_login != approvals.GREENLIGHT_LOGIN:
        logger.warning(
            "%s: --bot-login %r is not %s, whom the gate judges", repo, bot_login, approvals.GREENLIGHT_LOGIN
        )
        return False
    client = github_client.build_authz_client(token)
    try:
        rules = read_gate_rules(client, repo)
    finally:
        github_client.close_client(client)
    if not rules.enforced:
        logger.warning("%s does not enforce the gate: %s", repo, "; ".join(rules.problems))
    return rules.enforced


def approve(
    client: VerdictClient,
    pr: VerdictPR,
    *,
    repo: str,
    number: int,
    head_sha: str,
    bot_login: str,
    gate: bool,
    reviewed_base: str | None = None,
    stack_resolver: NativeStackResolver | None = None,
) -> bool:
    """Approve ``pr`` at ``head_sha``; whether greenlight's approval stands.

    Without ``gate`` (a ``pytorchbot`` repo) greenlight's approval is left as it is when its counted review is an
    approval, on any commit, and a posted one is not confirmed; ``reviewed_base`` and ``stack_resolver`` go unused.
    With it ``reviewed_base`` is required (its absence raises), nothing is posted while ``pr``'s base is not it, and
    otherwise the approval is always posted, then confirmed by a fresh read, and only a confirmed approval dismisses
    the older ones. Nothing is dismissed before posting on either.

    Returns True when the approval was kept standing, posted on a ``pytorchbot`` repo, or posted and confirmed;
    False when nothing was posted for a moved base, or the fresh read found the PR moved and the approval just
    posted was withdrawn. Every failure raises.
    """
    if gate:
        if not reviewed_base:
            raise ValueError(f"{repo}#{number}: a gate repo's LAND needs the reviewed base (--base-ref)")
        if pr.base.ref != reviewed_base:
            logger.warning(
                "%s#%d: the base is %r, not the reviewed %r; posting no approval",
                repo,
                number,
                pr.base.ref,
                reviewed_base,
            )
            return False
    elif _counts_as_approved(pr, bot_login):
        logger.info("already approved %s#%d; skipping re-approval", repo, number)
        return True
    commit = client.get_repo(repo).get_commit(head_sha)
    try:
        review = github_client.post_review(
            pr, event=github_client.REVIEW_EVENT_APPROVE, body=LAND_REVIEW_BODY, commit=commit
        )
    except Exception:
        if gate:
            _clear_after_failed_post(client, repo=repo, number=number, bot_login=bot_login, resolver=stack_resolver)
        raise
    logger.info("approved %s#%d at %s", repo, number, head_sha)
    if not gate or reviewed_base is None:
        return True
    return _confirm(
        client,
        review,
        repo=repo,
        number=number,
        head_sha=head_sha,
        reviewed_base=reviewed_base,
        bot_login=bot_login,
        resolver=stack_resolver,
    )


def _resolve_trunk(
    client: VerdictClient, resolver: NativeStackResolver | None, repo: str, number: int
) -> ResolveTrunk | None:
    """The gate stack lookup for one read of PR ``number``; None leaves the trunk to the PR's own payload."""
    if resolver is None:
        return None
    return resolver.gate.for_pr(cast("StackClient", client), repo, number)


def _counts_as_approved(pr: VerdictPR, bot_login: str) -> bool:
    counted = approvals.counted_review(pr.get_reviews(), bot_login)
    return counted is not None and counted.state == approvals.REVIEW_STATE_APPROVED


def _dismiss_where(
    fresh: VerdictPR, *, bot_login: str, doomed: Callable[[_VerdictReview], bool], skip: int | None, message: str
) -> int:
    """Dismiss ``bot_login``'s live approvals on ``fresh`` that are ``doomed``, but ``skip``."""
    stale = [
        review
        for review in approvals.live_approvals(fresh.get_reviews(), bot_login)
        if review.id != skip and doomed(review)
    ]
    return len(approvals.dismiss_approvals(stale, message))


def _every(_review: _VerdictReview) -> bool:
    return True


def _clear_after_failed_post(
    client: VerdictClient, *, repo: str, number: int, bot_login: str, resolver: NativeStackResolver | None
) -> None:
    try:
        fresh = github_client.get_pr(client, repo, number)
        dismissed = 0
        if not merge_authz.accepts_base_for(
            fresh, strict=True, resolve_trunk=_resolve_trunk(client, resolver, repo, number)
        ):
            dismissed = _dismiss_where(fresh, bot_login=bot_login, doomed=_every, skip=None, message=UNPOSTED_MESSAGE)
    except Exception:
        logger.error(
            "cannot clear greenlight's approvals on %s#%d after its approval failed", repo, number, exc_info=True
        )
    else:
        logger.warning(
            "greenlight's approval of %s#%d failed; dismissed %d approval(s) on a base its rule refuses",
            repo,
            number,
            dismissed,
        )


def _confirm(
    client: VerdictClient,
    review: PostedReview,
    *,
    repo: str,
    number: int,
    head_sha: str,
    reviewed_base: str,
    bot_login: str,
    resolver: NativeStackResolver | None,
) -> bool:
    try:
        fresh = github_client.get_pr(client, repo, number)
        fresh_head = fresh.head.sha
        fresh_base = fresh.base.ref
        accepted = merge_authz.accepts_base_for(
            fresh, strict=True, resolve_trunk=_resolve_trunk(client, resolver, repo, number)
        )
    except Exception:
        _withdraw(review, repo=repo, number=number)
        raise
    if approvals.same_sha(fresh_head, head_sha) and fresh_base == reviewed_base and accepted:
        _supersede_others(fresh, review, repo=repo, number=number, bot_login=bot_login)
        return True
    logger.warning(
        "%s#%d moved after greenlight approved it: head %s -> %s, base %r -> %r (%s)",
        repo,
        number,
        head_sha,
        fresh_head,
        reviewed_base,
        fresh_base,
        "accepted" if accepted else "refused",
    )
    review.dismiss(MOVED_MESSAGE)
    if accepted:
        logger.info(
            "dismissed the approval just posted on %s#%d; greenlight's approvals on other commits stand", repo, number
        )
        return False
    try:
        dismissed = _dismiss_where(fresh, bot_login=bot_login, doomed=_every, skip=review.id, message=MOVED_MESSAGE)
    except Exception:
        logger.error(
            "dismissed the approval just posted on %s#%d, but not every other one", repo, number, exc_info=True
        )
        raise
    logger.info(
        "dismissed the approval just posted on %s#%d and %d other greenlight approval(s) on a base its rule refuses",
        repo,
        number,
        dismissed,
    )
    return False


def _supersede_others(fresh: VerdictPR, review: PostedReview, *, repo: str, number: int, bot_login: str) -> None:
    try:
        dismissed = _dismiss_where(
            fresh,
            bot_login=bot_login,
            doomed=lambda other: other.id < review.id,
            skip=review.id,
            message=SUPERSEDED_MESSAGE,
        )
    except Exception:
        logger.error(
            "approved %s#%d, but could not dismiss every other greenlight approval", repo, number, exc_info=True
        )
        raise
    logger.info("dismissed %d other greenlight approval(s) on %s#%d", dismissed, repo, number)


def _withdraw(review: DismissibleReview, *, repo: str, number: int) -> None:
    try:
        review.dismiss(UNCONFIRMED_MESSAGE)
    except Exception:
        logger.error("cannot dismiss the approval just posted on %s#%d", repo, number, exc_info=True)
    else:
        logger.warning("dismissed the approval just posted on %s#%d: the PR could not be read after it", repo, number)
