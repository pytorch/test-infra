"""The record job's eligibility check: whose verdict carries authority, decided live for one PR."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, assert_never

from greenlight import cohort, constants, github_client, merge_authz, writers
from greenlight.stack_lookup import NativeStackResolver

if TYPE_CHECKING:
    from greenlight.merge_authz import MergeRule
    from greenlight.repo_config import Eligibility, MinimumRole

__all__ = ["STACK_RESOLVER", "has_eligible_author"]

logger = logging.getLogger(__name__)

# The record job runs once per PR with no access to the scan's shared store, so its sticky
# native-stack fallback lives in this process; land_approval's re-read shares it.
STACK_RESOLVER = NativeStackResolver()


def has_eligible_author(
    token: str,
    repo: str,
    pr_number: int,
    head_sha: str,
    author: str | None,
    *,
    eligibility: Eligibility = "merge_rules",
    minimum_role: MinimumRole = "write",
    author_type: str | None = None,
    strict_base: bool,
    stack_resolver: NativeStackResolver = STACK_RESOLVER,
) -> bool:
    """True when ``repo``'s eligibility source qualifies ``author`` and covers the PR as reviewed.

    Every failure raises.

    ``merge_rules``: ``cohort.assess_rules`` decides on the author against ``repo``'s merge rules,
    and after the first PR read ``cohort.assess_coverage`` decides on the files: for an author no
    ``covers_all`` rule names, ``merge_authz.changed_files`` lists them from that read and a second
    read must find the same head commit and base branch name on a base the repo's rule still
    accepts; ``changed_files`` leaves them unknown past ``constants.MAX_DIFF_FILES``.
    ``write_permission``: ``writers.author_holds_role`` decides on the author's live permission
    against ``minimum_role`` and on ``author_type``, the account type on the PR the caller read.
    In both modes one fresh read of the PR must find its head still at ``head_sha``, the reviewed
    commit, on a base the repo's rule accepts (``merge_authz.accepts_base_for``, ``strict_base`` on
    a ``gate`` repo): a PR reviewed for its native stack on main must still be in one; on a ``gate``
    repo the base is ``main`` or a native stack whose trunk is ``main``, never a ghstack, and that same
    read must report ``main`` as the repo's default branch. A push to the base branch is not caught.
    Each read finds its native stack's trunk through ``stack_resolver`` when its payload lacks it, on a
    ``gate`` repo through its confirmed-answer child (``NativeStackResolver.gate``); a lookup that raises
    fails the check.
    """
    constants.validate_repo(repo)
    client = github_client.build_authz_client(token)
    moved: str | None = None
    rules: tuple[MergeRule, ...] = ()
    try:
        match eligibility:
            case "write_permission":
                label = f"{minimum_role}-permission"
                rule, reason = writers.author_holds_role(
                    client, repo, author, author_type=author_type, minimum_role=minimum_role
                )
            case "merge_rules":
                label = "merge-rule"
                rules = merge_authz.resolve_merge_rules(client, repo).rules
                rule, reason = cohort.assess_rules(author, rules)
            case _:
                assert_never(eligibility)
        if rule is not None:
            pull = client.get_repo(repo).get_pull(pr_number)
            resolver = stack_resolver.gate if strict_base else stack_resolver
            resolve_pull = resolver.for_pr(client, repo, pr_number)

            def files() -> tuple[str, ...] | None:
                nonlocal moved
                listing = merge_authz.changed_files(pull, resolve_pull, strict=strict_base)
                if listing is None:
                    return None
                fresh = client.get_repo(repo).get_pull(pr_number)
                if (
                    fresh.head.sha != pull.head.sha
                    or fresh.base.ref != pull.base.ref
                    or not merge_authz.accepts_base_for(
                        fresh, strict=strict_base, resolve_trunk=resolver.for_pr(client, repo, pr_number)
                    )
                ):
                    moved = "head or base moved"
                    return None
                return listing

            if pull.head.sha != head_sha:
                rule, reason = None, "head moved"
            elif not merge_authz.accepts_base_for(pull, strict=strict_base, resolve_trunk=resolve_pull):
                rule, reason = None, "base not accepted"
            elif rules:
                rule, reason = cohort.assess_coverage(author, rules, files)
    finally:
        github_client.close_client(client)
    # The record job's log is public: the reason names no rule, team or file, and none may be added.
    logger.info(
        "%s eligibility on %s#%d: author %r is %s",
        label,
        repo,
        pr_number,
        author,
        "eligible" if rule is not None else f"not eligible: {moved or reason}",
    )
    return rule is not None
