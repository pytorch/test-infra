"""The review scan's two authz gates: who may request a review, and whose PR ``--pr`` may name.

Both run once the merge rules are resolved. The ``@greenlight recheck`` requester must be in the
evaluation cohort; the ``--pr`` target's author must be eligible for that PR, so a request carries
authority only for a PR on a base the repo's rule accepts (on a ``safety: gate`` repo ``main`` or a
GitHub-native stack whose trunk is ``main``) whose author one valid merge rule names and whose changed
files that rule covers. A refusal is logged and dispatches nothing, but a refused PR whose
author GitHub can name still goes through the revert guard, and a failure there fails the pass.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from greenlight.authority import Target
from greenlight.cohort import assess_coverage
from greenlight.merge_authz import accepts_base_for, changed_files

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from github import Github

    from greenlight.cohort import CoveringRule
    from greenlight.github_types import VerdictPR
    from greenlight.repo_config import RepoEntry
    from greenlight.stack_lookup import ResolveTrunkForPR

logger = logging.getLogger(__name__)


def requester_allowed(requester: str, evaluable: frozenset[str]) -> bool:
    if requester.lower() not in evaluable:
        logger.warning("refusing review: requester %r is not in the evaluation cohort", requester)
        return False
    logger.info("review requested by evaluation-cohort member %s", requester)
    return True


def admit_target(
    client: Github,
    pr: int,
    *,
    entry: RepoEntry,
    rules: Sequence[CoveringRule],
    get_pr: Callable[[Github, str, int], VerdictPR],
    allow_untrusted_author: bool,
    resolve_trunk_for_pr: ResolveTrunkForPR | None = None,
) -> Target | None:
    """Judge the ``--pr`` target, or return None when the run must refuse it outright.

    ``--pr`` names an arbitrary PR, so it is refused unless its base passes the repo's base rule
    (``merge_authz.accepts_base_for``, strict on a ``gate`` repo, whose ``resolve_trunk_for_pr`` the caller
    builds from ``stack_lookup.NativeStackResolver.gate``) and one valid merge rule names its author and
    covers every file it changes (``cohort.assess_coverage``, files from ``merge_authz.changed_files``
    under the same rule), or greenlight would review/approve any PR on request. A refused PR
    whose author GitHub can name comes back as a ``refused`` target instead, for the revert guard
    alone: an author outside every merge rule is outside the cohort the scheduled scan lists, so
    nothing else would revoke it.
    ``allow_untrusted_author`` (local iteration; never a workflow input) waives ONLY the refusal, never
    the lookup: a shadow LAND dismisses greenlight's live approval, so a skipped lookup would let a
    local flag revoke a real one. A failed read propagates, failing the pass before the revert guard
    runs for the target, and so does a native-stack lookup (``resolve_trunk_for_pr``) that raises.
    """
    target = get_pr(client, entry.repo, pr)
    user = target.user
    author = user.login if user is not None else None
    resolve = None if resolve_trunk_for_pr is None else resolve_trunk_for_pr(pr)
    if not accepts_base_for(target, strict=entry.strict_base, resolve_trunk=resolve):
        logger.info("--pr %d by %s: its base %r is not accepted", pr, author, target.base.ref)
    else:
        rule, reason = assess_coverage(author, rules, lambda: changed_files(target, resolve, strict=entry.strict_base))
        logger.info("--pr %d by %s: %s", pr, author, reason)
        if rule is not None:
            return Target(pr, author, False)
    if allow_untrusted_author:
        logger.warning("--allow-untrusted-author: reviewing --pr %d by ineligible %r in shadow", pr, author)
        return Target(pr, author, True)
    logger.warning("refusing --pr %d by %r: not eligible for it", pr, author)
    return Target(pr, author, True, refused=True) if author is not None else None
