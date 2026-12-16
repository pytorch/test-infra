"""What a ``greenlight-scan`` worker keeps in the state table between invocations, encoded and decoded.

A worker saves its ``ScanMemory`` (``serialize_memory``) and its newest eligibility snapshot
(``save_eligibility``) at mid-tick checkpoints and once more when its scan ends, and seeds the next
invocation's eligibility cache from the stored snapshot (``seed_eligibility``).
"""

from __future__ import annotations

import logging
import math
from typing import TYPE_CHECKING

from greenlight import repo_scan
from greenlight.repo_config import ELIGIBILITIES, MINIMUM_ROLES
from greenlight.scan_store import EligibilityRecord
from greenlight.snapshot_cache import deserialize_merge_rules, serialize_merge_rules

if TYPE_CHECKING:
    from datetime import datetime

    from greenlight.scan_memory import ScanMemory
    from greenlight.scan_store import ScanStore

logger = logging.getLogger(__name__)

# A DynamoDB item holds at most 400 KB; a memory encoding above this is saved without its fingerprints.
MAX_MEMORY_BYTES = 350_000


def serialize_memory(repo: str, memory: ScanMemory, *, mark_full_tick_at: datetime | None = None) -> bytes:
    """``memory``'s encoding for ``repo``'s state item, without its kept fingerprints when too large.

    ``mark_full_tick_at`` is stored as the last full tick's start instead of the memory's; ``memory`` itself
    is never changed, so the running tick keeps its fingerprint results either way.
    """
    data = memory.to_bytes(mark_full_tick_at=mark_full_tick_at)
    if len(data) > MAX_MEMORY_BYTES:
        logger.warning("Scan memory of %s is %d bytes; saving it without its kept fingerprints", repo, len(data))
        data = memory.to_bytes(include_fingerprints=False, mark_full_tick_at=mark_full_tick_at)
    return data


def seed_eligibility(
    store: ScanStore, caches: repo_scan.EligibilityCaches, repo: str, ttl_seconds: float, now: float
) -> float:
    """Seed ``caches`` from ``repo``'s stored eligibility snapshot when usable; return its fetch time, else -inf."""
    record = store.load_eligibility(repo)
    if record is None:
        return -math.inf
    if record.eligibility not in ELIGIBILITIES or record.minimum_role not in MINIMUM_ROLES:
        logger.warning("Ignoring the stored eligibility snapshot of %s: unknown source %r", repo, record[:2])
        return -math.inf
    if not 0 <= now - record.fetched_at < repo_scan._ELIGIBILITY_MAX_STALE_TTLS * ttl_seconds:
        logger.info("Ignoring the stored eligibility snapshot of %s: fetched %.0fs ago", repo, now - record.fetched_at)
        return -math.inf
    try:
        snapshot = deserialize_merge_rules(record.data)
    except ValueError:
        logger.warning("Ignoring the stored eligibility snapshot of %s: unreadable", repo, exc_info=True)
        return -math.inf
    repo_scan.seed_eligibility(
        caches,
        repo=repo,
        eligibility=record.eligibility,
        minimum_role=record.minimum_role,
        snapshot=snapshot,
        fetched_at=record.fetched_at,
        ttl_seconds=ttl_seconds,
    )
    return record.fetched_at


def save_eligibility(store: ScanStore, repo: str, caches: repo_scan.EligibilityCaches, seeded_at: float) -> float:
    """Save ``repo``'s newest eligibility snapshot fetched after ``seeded_at``, if the scan fetched one.

    Returns the saved snapshot's fetch time, else ``seeded_at``: what the next save compares against.
    """
    newest: EligibilityRecord | None = None
    for (cached_repo, eligibility, minimum_role), cache in caches.items():
        state = cache.state()
        if cached_repo != repo or state is None or state[1] <= seeded_at:
            continue
        if newest is None or state[1] > newest.fetched_at:
            newest = EligibilityRecord(eligibility, minimum_role, state[1], serialize_merge_rules(state[0]))
    if newest is None:
        return seeded_at
    store.save_eligibility(repo, newest)
    return newest.fetched_at
