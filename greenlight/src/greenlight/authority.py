"""Whose evaluation in one scan carries authority: the rule the verdict applies, judged before dispatch.

``eligible_rule`` asks ``cohort.assess_coverage`` about one PR and logs the answer. ``Authority``
answers eligibility and ``shadow_for_pr`` for one pass, lazily and at most once per PR: a listed PR
is eligible when its base passes the repo's rule and one valid merge rule naming its author covers every
file it changes. ``eligible`` picks who is fingerprinted; ``revocable`` picks conclusively ineligible PRs
whose live approval may be dismissed; ``shadow`` is the stamp, which a repo in shadow mode
(``forced_shadow``) puts on every PR. On a ``pytorchbot`` repo the listing judges the base, and on a
``safety: gate`` repo a base the listing did not prove (``pr_bases.base_proven``) is read live first, for
every author. A catch-all author on a judged or proven base and a PR nobody asks about cost no GitHub
call; any other author costs one PR read, which its files read reuses. The scan therefore never dispatches
a review the verdict would record as shadow, though the verdict (``author_eligibility.has_eligible_author``)
still decides authority at the reviewed head. ``Authority`` also answers the stamp for a REVERTED
row, the one row that denies, keeping it visible on every recorded PR, and it defers a candidate
whose head moved after its files were read. The memo is unlocked and the files read borrows the
scan's main client, so it is asked from the main thread only.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, NamedTuple, Protocol

from greenlight import cohort
from greenlight.constants import MAX_DIFF_FILES
from greenlight.github_client import is_rate_limit_error
from greenlight.guards import IterationTimeout
from greenlight.merge_authz import accepts_base_for, changed_files

if TYPE_CHECKING:
    import threading
    from collections.abc import Callable, Collection, Mapping, Sequence

    from greenlight.cohort import CoveringRule, EligibilityRule
    from greenlight.github_types import _FilesPR
    from greenlight.stack_lookup import ResolveTrunkForPR

logger = logging.getLogger(__name__)


class _ReadSkipped(Exception):
    """A files read not attempted because a rate limit already tripped the pass's cancel event."""


class _Fingerprinted(Protocol):
    @property
    def pr_number(self) -> int: ...
    @property
    def head_sha(self) -> str: ...


class Target(NamedTuple):
    """The ``--pr`` target as its gate judged it.

    A ``refused`` target is never fingerprinted or dispatched; it only reaches the revert guard.
    """

    number: int
    author: str | None
    shadow: bool
    refused: bool = False


def eligible_rule(
    number: int,
    login: str | None,
    rules: Sequence[CoveringRule],
    files: Callable[[], Sequence[str] | None],
) -> EligibilityRule | None:
    """``cohort.assess_coverage`` for PR ``number``, logging its reason."""
    rule, reason = cohort.assess_coverage(login, rules, files)
    logger.info("PR #%d by %s: %s", number, login, reason)
    return rule


class Authority:
    """The scan's eligibility and ``shadow_for_pr``: a PR is shadow when forced or when its author is not eligible.

    ``authors`` maps each listed PR to its author, except a PR listed on a base the repo's rule refuses
    (``pr_listing.candidate_numbers``); a number outside it is not eligible. ``strict_base`` (a ``gate``
    repo) holds every PR to the strict rule (``merge_authz.accepts_base_for``: ``main``, or a GitHub-native
    stack whose trunk is ``main``, on a repo whose default branch is ``main``). A PR outside
    ``proven_bases`` (the listing proved its base) is read live before its coverage is assessed, whatever
    its author, and the same read serves its files; a refused base makes it firmly ineligible and
    ``refused_for_base``. ``target`` seeds the
    ``--pr`` gate's answer, which is never re-judged. A PR whose files read fails is ineligible and
    undetermined, and recorded in ``failed`` so the pass still fails; a rate limit also trips
    ``cancel_event``, after which reads are skipped and the PR is undetermined and ``abandoned``
    instead. An empty listing, or one whose count disagrees with the PR's, is ineligible but
    inconclusive. Ineligibility keeps a PR out of fingerprint and dispatch; only ``revocable`` lets
    the caller dismiss its approval, and ``forced_shadow`` never makes an eligible PR revocable.
    ``resolve_trunk_for_pr`` finds a native stack's trunk the PR's payload lacks; a read or lookup that
    raises leaves the PR undetermined, as a failed files read does.
    """

    def __init__(
        self,
        *,
        rules: Sequence[CoveringRule],
        authors: Mapping[int, str | None],
        fetch_pr: Callable[[int], _FilesPR],
        failed: list[int],
        cancel_event: threading.Event,
        recorded: Collection[int],
        target: Target | None = None,
        forced_shadow: bool = False,
        strict_base: bool = False,
        resolve_trunk_for_pr: ResolveTrunkForPR | None = None,
        proven_bases: Collection[int] = (),
    ) -> None:
        self._rules = rules
        self._proven = frozenset(proven_bases)
        self._base_refused: set[int] = set()
        self._resolve_trunk_for_pr = resolve_trunk_for_pr
        self._forced_shadow = forced_shadow
        self._strict_base = strict_base
        self._authors = dict(authors)
        self._fetch_pr = fetch_pr
        self._failed = failed
        self._cancel_event = cancel_event
        self._recorded = recorded
        self._memo: dict[int, bool] = {}
        self._heads: dict[int, str] = {}
        self._unrevocable: set[int] = set()
        self._abandoned: set[int] = set()
        if target is not None:
            self._authors[target.number] = target.author
            self._memo[target.number] = target.shadow

    @property
    def abandoned(self) -> frozenset[int]:
        return frozenset(self._abandoned)

    def eligible(self, number: int) -> bool:
        memoized = self._memo.get(number)
        if memoized is None:
            if number not in self._authors:
                return False
            memoized = self._decide(number)
            self._memo[number] = memoized
        return not memoized

    def shadow(self, number: int) -> bool:
        return self._forced_shadow or not self.eligible(number)

    def revocable(self, number: int) -> bool:
        """Whether a conclusive answer makes the PR ineligible, so its approval may be dismissed.

        An undetermined PR or an inconclusive listing (empty, or a count that disagrees, as a push
        mid-read leaves it) decides nothing about the author, and a dismissal is never restored
        without a push. ``forced_shadow`` never revokes an eligible PR.
        """
        return not self.eligible(number) and number not in self._unrevocable

    def refused_for_base(self, number: int) -> bool:
        """Whether a live read under ``strict_base`` found the PR on a base the strict rule refuses."""
        return number in self._base_refused

    def assessed_head(self, number: int) -> str | None:
        """The head the PR's files were judged at, or None when no files decided it."""
        return self._heads.get(number)

    def reverted_shadow(self, number: int) -> bool:
        """``shadow`` for a REVERTED row, which stays visible on every recorded PR.

        A shadow REVERTED row is invisible to Dr. CI and the land gate, which then keep reading any
        authoritative row beneath it, and a REVERTED row can only deny. A recorded PR therefore gets a
        non-shadow one whatever its author, base or files show now, so its files are never read for it.
        """
        if number in self._recorded:
            return False
        return self.shadow(number)

    def dispatchable[C: _Fingerprinted](self, pending: Sequence[C]) -> list[C]:
        """The candidates to dispatch: each one fingerprinted at the head its files were read at.

        A push between the two reads would otherwise dispatch a head whose coverage nobody checked, so
        such a candidate is deferred to the next pass, which reads it afresh. It is neither failed nor
        abandoned. Only heads are compared: a retarget between the two reads is not caught here.
        """
        kept: list[C] = []
        for candidate in pending:
            read_at = self._heads.get(candidate.pr_number)
            if read_at is not None and read_at != candidate.head_sha:
                logger.warning(
                    "PR #%d: fingerprinted at %s but its files were read at %s; deferred to the next pass",
                    candidate.pr_number,
                    candidate.head_sha,
                    read_at,
                )
                continue
            kept.append(candidate)
        return kept

    def _decide(self, number: int) -> bool:
        read: list[_FilesPR] = []
        resolve = None if self._resolve_trunk_for_pr is None else self._resolve_trunk_for_pr(number)

        def live() -> _FilesPR:
            if not read:
                if self._cancel_event.is_set():
                    raise _ReadSkipped
                pr = self._fetch_pr(number)
                self._heads[number] = pr.head.sha
                read.append(pr)
            return read[0]

        def files() -> tuple[str, ...] | None:
            pr = live()
            changed = changed_files(pr, resolve, strict=self._strict_base)
            # Past MAX_DIFF_FILES or on a refused base the PR is firmly ineligible; only an empty
            # listing or one that disagrees with GitHub's own count leaves its files unknown.
            if changed is None:
                accepted = accepts_base_for(pr, strict=self._strict_base, resolve_trunk=resolve)
                if not accepted and self._strict_base:
                    self._base_refused.add(number)
                if accepted and pr.changed_files <= MAX_DIFF_FILES:
                    self._unrevocable.add(number)
            return changed

        try:
            if self._strict_base and number not in self._proven:
                pr = live()
                if not accepts_base_for(pr, strict=True, resolve_trunk=resolve):
                    logger.info("PR #%d: its base %r is not accepted", number, pr.base.ref)
                    self._base_refused.add(number)
                    return True
            rule = eligible_rule(number, self._authors[number], self._rules, files)
        except IterationTimeout:
            raise
        except _ReadSkipped:
            logger.info("PR #%d: PR read skipped after a rate limit; not dispatched this pass", number)
            self._abandoned.add(number)
        except Exception as exc:
            if is_rate_limit_error(exc):
                self._cancel_event.set()
            logger.error(
                "failed to read the changed files of PR #%d; shadow and not dispatched this pass: %s",
                number,
                exc,
                exc_info=True,
            )
            self._failed.append(number)
        else:
            return rule is None
        self._unrevocable.add(number)
        return True
