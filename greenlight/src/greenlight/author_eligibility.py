"""The record job's eligibility check: whose verdict carries authority, decided live for one PR."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from greenlight import cohort, github_client, merge_authz, repo_config

if TYPE_CHECKING:
    from greenlight.repo_config import Eligibility

__all__ = ["has_eligible_author"]

logger = logging.getLogger(__name__)


def has_eligible_author(
    token: str,
    repo: str,
    pr_number: int,
    head_sha: str,
    author: str | None,
    *,
    eligibility: Eligibility = "merge_rules",
) -> bool:
    """True when one valid merge rule in ``repo`` names ``author`` and covers the PR as reviewed.

    Every failure raises. Any ``eligibility`` other than ``merge_rules`` raises: this release
    supports no other.

    ``cohort.assess_rules`` decides on the author first. One fresh read of the PR must then find
    its head still at ``head_sha``, the reviewed commit, on a base ``merge_authz.accepts_base``
    accepts, so a PR reviewed for its native stack on main must still be in one.
    ``cohort.assess_coverage`` then decides on the files: for an author no ``covers_all`` rule
    names, ``merge_authz.changed_files`` lists them from that read, and a second read must find
    the same head commit and base branch name on a base ``accepts_base`` still accepts;
    ``changed_files`` leaves them unknown past ``constants.MAX_DIFF_FILES``. A push to the base
    branch is not caught.
    """
    if eligibility != "merge_rules":
        raise ValueError(repo_config.WRITE_PERMISSION_UNSUPPORTED)
    client = github_client.build_authz_client(token)
    moved: str | None = None
    try:
        rules = merge_authz.resolve_merge_rules(client, repo).rules
        rule, reason = cohort.assess_rules(author, rules)
        if rule is not None:
            pull = client.get_repo(repo).get_pull(pr_number)

            def files() -> tuple[str, ...] | None:
                nonlocal moved
                listing = merge_authz.changed_files(pull)
                if listing is None:
                    return None
                fresh = client.get_repo(repo).get_pull(pr_number)
                if (
                    fresh.head.sha != pull.head.sha
                    or fresh.base.ref != pull.base.ref
                    or not merge_authz.accepts_base(fresh)
                ):
                    moved = "head or base moved"
                    return None
                return listing

            if pull.head.sha != head_sha:
                rule, reason = None, "head moved"
            elif not merge_authz.accepts_base(pull):
                rule, reason = None, "base not accepted"
            else:
                rule, reason = cohort.assess_coverage(author, rules, files)
    finally:
        github_client.close_client(client)
    # The record job's log is public: the reason names no rule, team or file, and none may be added.
    logger.info(
        "merge-rule eligibility on %s#%d: author %r is %s",
        repo,
        pr_number,
        author,
        "eligible" if rule is not None else f"not eligible: {moved or reason}",
    )
    return rule is not None
