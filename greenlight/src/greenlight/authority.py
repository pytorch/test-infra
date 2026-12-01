"""Whose evaluation in one scan carries authority: the rule the verdict applies, judged before dispatch.

``eligible_rule`` asks ``cohort.assess_coverage`` about one PR and logs the answer. ``Authority``
answers ``shadow_for_pr`` for one pass, lazily and at most once per PR: a listed PR is shadow unless
the listing did not show a base trymerge refuses and one valid merge rule naming its author covers
every file it changes. A catch-all author and a PR nobody asks about cost no GitHub call; any other
author costs one files read. The scan therefore never dispatches a review the verdict would record as
shadow, though the verdict (``verdict.has_eligible_author``) still decides authority at the reviewed
head. ``Authority`` also answers the stamp for a REVERTED row, the one row that denies, keeping it
visible on every recorded PR, and it defers a candidate whose head moved after its files were read.
The memo is unlocked and the files read borrows the scan's main client, so it is asked from the main
thread only.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, NamedTuple, Protocol

from greenlight import cohort
from greenlight.github_client import is_rate_limit_error
from greenlight.guards import IterationTimeout
from greenlight.merge_authz import changed_files

if TYPE_CHECKING:
    import threading
    from collections.abc import Callable, Collection, Mapping, Sequence

    from greenlight.cohort import CoveringRule, EligibilityRule
    from greenlight.github_types import _FilesPR
    from greenlight.scan_memory import CoverageCache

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
    """The scan's ``shadow_for_pr``: a PR is shadow unless its author is eligible for it.

    ``authors`` maps each listed PR to its author, except a PR listed on a base trymerge refuses
    (``pr_listing.candidate_numbers``); a number outside it is shadow. ``target`` seeds the ``--pr``
    gate's answer, which is never re-judged. ``cache`` reuses a conclusive answer read at the PR's
    listed head on an earlier tick, so only a PR pushed since costs a files read. A PR whose files read
    fails is shadow and undetermined, and recorded in ``failed`` so the pass still fails; a rate limit
    also trips ``cancel_event``, after which reads are skipped and the PR is undetermined and
    ``abandoned`` instead. A listing ``changed_files`` cannot check is shadow but inconclusive. Shadow
    keeps a PR out of fingerprint and dispatch; only ``revocable`` lets the caller dismiss its approval.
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
        cache: CoverageCache | None = None,
    ) -> None:
        self._rules = rules
        self._authors = dict(authors)
        self._fetch_pr = fetch_pr
        self._failed = failed
        self._cancel_event = cancel_event
        self._recorded = recorded
        self._cache = cache
        self._memo: dict[int, bool] = {}
        self._heads: dict[int, str] = {}
        self._undetermined: set[int] = set()
        self._inconclusive: set[int] = set()
        self._abandoned: set[int] = set()
        if target is not None:
            self._authors[target.number] = target.author
            self._memo[target.number] = target.shadow

    @property
    def undetermined(self) -> frozenset[int]:
        return frozenset(self._undetermined)

    @property
    def abandoned(self) -> frozenset[int]:
        return frozenset(self._abandoned)

    def shadow(self, number: int) -> bool:
        memoized = self._memo.get(number)
        if memoized is not None:
            return memoized
        if number not in self._authors:
            return True
        answer = self._decide(number)
        self._memo[number] = answer
        return answer

    def revocable(self, number: int) -> bool:
        """Whether a conclusive answer makes the PR ineligible, so its approval may be dismissed.

        An undetermined PR or an inconclusive listing (empty, past ``MAX_DIFF_FILES``, or a count that
        disagrees, as a push mid-read leaves it) decides nothing about the author, and a dismissal is
        never restored without a push.
        """
        return self.shadow(number) and number not in self._undetermined and number not in self._inconclusive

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
        cached = None if self._cache is None else self._cache.lookup(number)
        if cached is not None:
            self._heads[number] = cached.head_sha
            logger.info(
                "PR #%d by %s: coverage at %s reused from the cache", number, self._authors[number], cached.head_sha
            )
            return cached.shadow
        listed: list[tuple[str, tuple[str, ...] | None]] = []

        def files() -> tuple[str, ...] | None:
            if self._cancel_event.is_set():
                raise _ReadSkipped
            pr = self._fetch_pr(number)
            self._heads[number] = pr.head.sha
            changed = changed_files(pr)
            listed.append((pr.head.sha, changed))
            return changed

        try:
            rule = eligible_rule(number, self._authors[number], self._rules, files)
        except IterationTimeout:
            raise
        except _ReadSkipped:
            logger.info("PR #%d: files read skipped after a rate limit; not dispatched this pass", number)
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
            if listed:
                head_sha, changed = listed[0]
                if changed is None:
                    self._inconclusive.add(number)
                elif self._cache is not None:
                    self._cache.store(number, head_sha, shadow=rule is None)
            return rule is None
        self._undetermined.add(number)
        return True
