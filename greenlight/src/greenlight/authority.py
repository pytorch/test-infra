"""Whose evaluation in one scan carries authority: the rule the verdict applies, judged before dispatch.

``eligible_rule`` asks ``cohort.assess_coverage`` about one PR and logs the answer. ``Authority``
answers eligibility and ``shadow_for_pr`` for one pass, lazily and at most once per PR: a listed PR
is eligible when the listing did not show a base trymerge refuses and one valid merge rule naming its
author covers every file it changes. ``eligible`` picks who is fingerprinted; ``revocable`` picks
conclusively ineligible PRs whose live approval may be dismissed; ``shadow`` is the stamp, which a
repo in shadow mode (``forced_shadow``) puts on every PR. A catch-all author and a PR nobody asks
about cost no GitHub call; any other author costs one files read. The scan therefore never dispatches
a review the verdict would record as shadow, though the verdict (``author_eligibility.has_eligible_author``)
still decides authority at the reviewed head. ``Authority`` also answers the stamp for a REVERTED
row, the one row that denies, keeping it visible on every recorded PR, and it defers a candidate
whose head moved after its files were read. The memo is unlocked and the files read borrows the
scan's main client, so it is asked from the main thread only. ``record_in`` redirects where the files
reads' failures and abandonments are written for one phase, so a caller keeps the optional work's apart
from the safety work's.
"""

from __future__ import annotations

import contextlib
import logging
from typing import TYPE_CHECKING, NamedTuple, Protocol

from greenlight import cohort
from greenlight.constants import MAX_DIFF_FILES
from greenlight.github_client import is_rate_limit_error
from greenlight.guards import IterationTimeout
from greenlight.latch import latch_rate_limit
from greenlight.merge_authz import accepts_base, changed_files

if TYPE_CHECKING:
    import threading
    from collections.abc import Callable, Collection, Iterator, Mapping, Sequence

    from greenlight.cohort import CoveringRule, EligibilityRule
    from greenlight.github_types import _FilesPR

logger = logging.getLogger(__name__)


class _ReadSkipped(Exception):
    """A files read not attempted because a rate limit already tripped the pass's cancel event."""


class _NeedsRead(Exception):
    """A decision ``Authority.decided_without_read`` cannot make without the PR's files."""


def _needs_read() -> tuple[str, ...] | None:
    raise _NeedsRead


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

    ``authors`` maps each listed PR to its author, except a PR listed on a base trymerge refuses
    (``pr_listing.candidate_numbers``); a number outside it is not eligible. ``target`` seeds the
    ``--pr`` gate's answer, which is never re-judged. A PR whose files read fails is ineligible and
    undetermined, and recorded in ``failed`` so the pass still fails; a rate limit also trips
    ``cancel_event`` (``latch_rate_limit``), after which reads are skipped and the PR is undetermined
    and ``abandoned`` instead. An empty listing, or one whose count disagrees with the PR's, is ineligible but
    inconclusive. Ineligibility keeps a PR out of fingerprint and dispatch; only ``revocable`` lets
    the caller dismiss its approval, and ``forced_shadow`` never makes an eligible PR revocable.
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
    ) -> None:
        self._rules = rules
        self._forced_shadow = forced_shadow
        self._authors = dict(authors)
        self._fetch_pr = fetch_pr
        self._cancel_event = cancel_event
        self._recorded = recorded
        self._memo: dict[int, bool] = {}
        self._heads: dict[int, str] = {}
        self._unrevocable: set[int] = set()
        self._abandoned: set[int] = set()
        self._write_failed = failed
        self._write_abandoned = self._abandoned
        if target is not None:
            self._authors[target.number] = target.author
            self._memo[target.number] = target.shadow

    @property
    def abandoned(self) -> frozenset[int]:
        """The PRs whose files read was skipped outside every ``record_in`` block."""
        return frozenset(self._abandoned)

    @contextlib.contextmanager
    def record_in(self, *, failed: list[int], abandoned: set[int]) -> Iterator[None]:
        """Write the files reads' failures to ``failed`` and their abandonments to ``abandoned`` inside the block.

        The previous targets come back when the block exits, however it exits.
        """
        previous = (self._write_failed, self._write_abandoned)
        self._write_failed, self._write_abandoned = failed, abandoned
        try:
            yield
        finally:
            self._write_failed, self._write_abandoned = previous

    def decided_without_read(self, number: int) -> bool:
        """Whether PR ``number``'s eligibility is known without a files read, deciding it now when none is needed.

        A PR already judged, one outside ``authors``, and one whose author's rules decide it without its
        files (a catch-all rule, or no rule naming the author) are known; asking about them costs no
        GitHub call. Any other PR stays undecided.
        """
        if number in self._memo or number not in self._authors:
            return True
        try:
            rule = eligible_rule(number, self._authors[number], self._rules, _needs_read)
        except _NeedsRead:
            return False
        self._memo[number] = rule is None
        return True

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
        def files() -> tuple[str, ...] | None:
            if self._cancel_event.is_set():
                raise _ReadSkipped
            pr = self._fetch_pr(number)
            self._heads[number] = pr.head.sha
            changed = changed_files(pr)
            # Past MAX_DIFF_FILES or on a refused base the PR is firmly ineligible; only an empty
            # listing or one that disagrees with GitHub's own count leaves its files unknown.
            if changed is None and pr.changed_files <= MAX_DIFF_FILES and accepts_base(pr):
                self._unrevocable.add(number)
            return changed

        try:
            rule = eligible_rule(number, self._authors[number], self._rules, files)
        except IterationTimeout:
            raise
        except _ReadSkipped:
            logger.info("PR #%d: files read skipped after a rate limit; not dispatched this pass", number)
            self._write_abandoned.add(number)
        except Exception as exc:
            if is_rate_limit_error(exc):
                latch_rate_limit(self._cancel_event, exc)
            logger.error(
                "failed to read the changed files of PR #%d; shadow and not dispatched this pass: %s",
                number,
                exc,
                exc_info=True,
            )
            self._write_failed.append(number)
        else:
            return rule is None
        self._unrevocable.add(number)
        return True
