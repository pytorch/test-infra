"""Reuse of the fingerprint results a repo's ``ScanMemory`` keeps, for one listing tick.

A result is keyed by what it was computed under: the PR as listed before its fetch (``updated_at``,
head, and its count of review and comment events when the listing came from the change feed, else
0) and the approver set the fingerprint filtered comments by.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from greenlight.constants import FINGERPRINT_QUIET

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import datetime

    from greenlight.scan_memory import ScanMemory
    from greenlight.scan_runner import FingerprintResult

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class FingerprintKey:
    """What a fingerprint result was computed under: the PR as listed before its fetch, and the approvers."""

    updated_at: datetime
    head_sha: str
    approvers_digest: str
    event_count: int


@dataclass(frozen=True, slots=True)
class FingerprintEntry:
    key: FingerprintKey
    result: FingerprintResult


class FingerprintCache:
    """One listing tick's view of the fingerprint results its ``ScanMemory`` keeps.

    A full tick passes ``reuse=False`` and reads no kept result. ``authorized_logins`` is the set the
    tick's fingerprints filter comments by; ``updated_at``, ``head_sha`` and ``event_counts`` are the
    listing's (a PR absent from ``event_counts`` counts 0), and ``now`` is the clock read after the
    listing. A result is reused only while the PR's listed ``updated_at``, head and event count and the
    approver set are those it was stored under, so a review dismissal or a comment edit or delete that
    the change feed counts but that leaves ``updated_at`` alone still misses. ``commit`` leaves the
    memory holding only the results this tick reused or ``store`` kept.
    """

    def __init__(
        self,
        memory: ScanMemory,
        *,
        reuse: bool,
        authorized_logins: frozenset[str],
        updated_at: Mapping[int, datetime | None],
        head_sha: Mapping[int, str | None],
        now: datetime,
        event_counts: Mapping[int, int] | None = None,
    ) -> None:
        self._memory = memory
        self._previous = memory.fingerprints() if reuse else {}
        self._digest = hashlib.sha256("\n".join(sorted(authorized_logins)).encode()).hexdigest()
        self._updated_at = updated_at
        self._head_sha = head_sha
        self._event_counts = event_counts or {}
        self._now = now
        self._kept: dict[int, FingerprintEntry] = {}
        self._reused = 0
        self._fetched = 0

    def lookup(self, number: int) -> FingerprintResult | None:
        entry = self._previous.get(number)
        if entry is None or entry.key != self._key(number):
            return None
        return entry.result

    def keep(self, number: int) -> None:
        """Carry a looked-up result into this tick: it settled its PR without a fingerprint."""
        self._kept[number] = self._previous[number]
        self._reused += 1

    def store(self, number: int, result: FingerprintResult) -> None:
        """Count a fresh result, and keep it once the PR's listed ``updated_at`` is ``FINGERPRINT_QUIET`` old.

        A fingerprint read at a head other than the listed one is never kept: after a push the next
        listing misses it anyway, and after a read that lagged the listing it would settle the listed
        head on an older head's hash.
        """
        self._fetched += 1
        key = self._key(number)
        if key is None or self._now - key.updated_at < FINGERPRINT_QUIET:
            return
        if isinstance(result, tuple) and result[0] != key.head_sha:
            return
        self._kept[number] = FingerprintEntry(key, result)

    def commit(self) -> None:
        self._memory.replace_fingerprints(self._kept)
        logger.info("fingerprints: %d reused from the cache, %d fetched fresh", self._reused, self._fetched)

    def _key(self, number: int) -> FingerprintKey | None:
        updated_at = self._updated_at.get(number)
        head_sha = self._head_sha.get(number)
        if updated_at is None or head_sha is None:
            return None
        return FingerprintKey(updated_at, head_sha, self._digest, self._event_counts.get(number, 0))
