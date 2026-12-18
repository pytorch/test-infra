"""The judged diff of one pull request, whichever way it landed.

The reviewer judged ``base_ref...head``, so that compare is asked first. A pull request
landed with GitHub's "Create a merge commit" leaves its head an ancestor of the base
branch, and from then on that compare is empty. The PR's base SHA, from the decision
export, still yields the diff it was judged on. An empty answer from both is refused:
a reviewer handed an empty diff returns a verdict about nothing.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from torchci.greenlight_decisions.loc import _SHA_PATTERN


__all__ = ["judged_diff"]

logger = logging.getLogger(__name__)


def judged_diff(
    repo: str,
    base_ref: str,
    base_sha: str,
    head_sha: str,
    fetch: Callable[[str, str, str], bytes],
) -> bytes:
    """``fetch(repo, base_ref, head_sha)``, else ``fetch(repo, base_sha, head_sha)``.

    The fallback is asked only when the first answer is empty and ``base_sha`` is a full
    commit SHA. Fetch errors propagate unchanged; an empty final answer raises.
    """
    diff = fetch(repo, base_ref, head_sha)
    if diff:
        return diff
    if _SHA_PATTERN.fullmatch(base_sha):
        logger.info(
            "%s compare %s...%s is empty; comparing from base SHA %s",
            repo,
            base_ref,
            head_sha,
            base_sha,
        )
        diff = fetch(repo, base_sha, head_sha)
        if diff:
            return diff
    raise RuntimeError(
        f"{repo} has no diff to review between {base_ref} (base SHA "
        f"{base_sha or '(blank)'}) and {head_sha}; refusing to review an empty diff"
    )
