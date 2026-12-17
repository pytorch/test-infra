from __future__ import annotations

import logging
import math
import secrets
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from greenlight import lambda_state, repo_scan
from greenlight.config import Config
from greenlight.constants import FINGERPRINT_QUIET
from greenlight.fingerprint_cache import FingerprintCache
from greenlight.merge_authz import MergeRulesSnapshot, compile_rule
from greenlight.scan_memory import ScanMemory
from greenlight.scan_store import EligibilityRecord, MemoryScanStore
from greenlight.snapshot_cache import SnapshotCache, deserialize_merge_rules, serialize_merge_rules

_REPO = "pytorch/pytorch"
_OTHER = "pytorch/vision"
_SNAPSHOT = MergeRulesSnapshot(frozenset({"alice"}), (compile_rule("core", ("*",), frozenset({"alice"})),))
_NEWER = MergeRulesSnapshot(frozenset({"bob"}), (compile_rule("all", ("*",), frozenset({"bob"})),))
_TTL = Config().merge_rules_ttl_seconds
_MARK = datetime(2026, 3, 4, 5, 6, 7)


def big_memory(count: int) -> ScanMemory:
    """A memory keeping ``count`` fingerprint results with random heads and hashes."""
    memory = ScanMemory()
    now = datetime(2026, 1, 1, tzinfo=UTC).replace(tzinfo=None)
    numbers = range(1, count + 1)
    heads = {number: secrets.token_hex(20) for number in numbers}
    tick = FingerprintCache(
        memory,
        reuse=False,
        authorized_logins=frozenset({"alice"}),
        updated_at=dict.fromkeys(numbers, now - FINGERPRINT_QUIET - timedelta(minutes=1)),
        head_sha=heads,
        now=now,
    )
    for number in numbers:
        tick.store(number, (heads[number], secrets.token_hex(32)))
    tick.commit()
    return memory


# --- serialize_memory ------------------------------------------------------------------------------


def test_a_memory_under_the_cap_is_encoded_whole(caplog):
    memory = big_memory(10)

    with caplog.at_level(logging.WARNING, logger="greenlight.lambda_state"):
        data = lambda_state.serialize_memory(_REPO, memory)

    assert data == memory.to_bytes()
    assert len(ScanMemory.from_bytes(data)._fingerprints) == 10
    assert caplog.records == []


def test_a_full_tick_mark_is_stored_without_marking_the_memory():
    memory = big_memory(3)

    data = lambda_state.serialize_memory(_REPO, memory, mark_full_tick_at=_MARK)

    saved = ScanMemory.from_bytes(data)
    assert saved._last_full_tick_started == _MARK
    assert len(saved._fingerprints) == 3
    assert memory._last_full_tick_started is None


def test_an_oversized_memory_is_encoded_without_its_fingerprints_and_left_untouched(caplog):
    memory = big_memory(6000)
    memory.last_settings_etag = "kept"
    assert len(memory.to_bytes()) > lambda_state.MAX_MEMORY_BYTES

    with caplog.at_level(logging.WARNING, logger="greenlight.lambda_state"):
        data = lambda_state.serialize_memory(_REPO, memory, mark_full_tick_at=_MARK)

    assert len(data) < lambda_state.MAX_MEMORY_BYTES
    saved = ScanMemory.from_bytes(data)
    assert saved._fingerprints == {}
    assert saved.last_settings_etag == "kept"
    assert saved._last_full_tick_started == _MARK
    assert len(memory._fingerprints) == 6000
    assert memory._last_full_tick_started is None
    assert _REPO in caplog.text
    assert "without its kept fingerprints" in caplog.text


# --- seed_eligibility ------------------------------------------------------------------------------


def _record(**fields: Any) -> EligibilityRecord:
    values: dict[str, Any] = {
        "eligibility": "merge_rules",
        "minimum_role": "write",
        "fetched_at": time.time() - 10,
        "data": serialize_merge_rules(_SNAPSHOT),
    }
    values.update(fields)
    return EligibilityRecord(**values)


def test_seeding_with_no_stored_snapshot_seeds_nothing():
    caches: repo_scan.EligibilityCaches = {}

    assert lambda_state.seed_eligibility(MemoryScanStore(), caches, _REPO, _TTL, time.time()) == -math.inf
    assert caches == {}


def test_seeding_a_usable_snapshot_returns_its_fetch_time():
    store = MemoryScanStore()
    record = _record()
    store.save_eligibility(_REPO, record)
    caches: repo_scan.EligibilityCaches = {}

    assert lambda_state.seed_eligibility(store, caches, _REPO, _TTL, time.time()) == record.fetched_at

    assert caches[(_REPO, "merge_rules", "write")].state() == (_SNAPSHOT, record.fetched_at)


@pytest.mark.parametrize(
    ("fields", "level", "reason"),
    [
        pytest.param({"eligibility": "everyone"}, logging.WARNING, "unknown source", id="unknown-eligibility"),
        pytest.param({"minimum_role": "admin"}, logging.WARNING, "unknown source", id="unknown-role"),
        pytest.param({"fetched_at": time.time() - 3 * _TTL - 5}, logging.INFO, "fetched", id="too-old"),
        pytest.param({"fetched_at": time.time() + 3600}, logging.INFO, "fetched", id="future"),
        pytest.param({"data": b"corrupt"}, logging.WARNING, "unreadable", id="corrupt"),
    ],
)
def test_seeding_ignores_an_unusable_snapshot(caplog, fields, level, reason):
    store = MemoryScanStore()
    store.save_eligibility(_REPO, _record(**fields))
    caches: repo_scan.EligibilityCaches = {}

    with caplog.at_level(logging.INFO, logger="greenlight.lambda_state"):
        assert lambda_state.seed_eligibility(store, caches, _REPO, _TTL, time.time()) == -math.inf

    assert caches == {}
    [record] = caplog.records
    assert record.levelno == level
    assert reason in record.getMessage()
    assert _REPO in record.getMessage()
    assert (record.exc_info is not None) == (reason == "unreadable")


# --- save_eligibility ------------------------------------------------------------------------------


def _fetch(caches: repo_scan.EligibilityCaches, key: Any, snapshot: MergeRulesSnapshot, at: float) -> None:
    cache: SnapshotCache[Any, MergeRulesSnapshot] = SnapshotCache(
        lambda c: snapshot, ttl_seconds=1, max_stale_seconds=1
    )
    cache.seed(snapshot, at)
    caches[key] = cache


def test_saving_with_nothing_fetched_after_the_seed_saves_nothing_and_keeps_the_seed_time():
    store = MemoryScanStore()
    caches: repo_scan.EligibilityCaches = {}
    seeded_at = time.time() - 100
    _fetch(caches, (_REPO, "merge_rules", "write"), _SNAPSHOT, seeded_at)
    _fetch(caches, (_OTHER, "merge_rules", "write"), _SNAPSHOT, seeded_at + 50)
    caches[(_REPO, "write_permission", "write")] = SnapshotCache(
        lambda c: _SNAPSHOT, ttl_seconds=1, max_stale_seconds=1
    )

    assert lambda_state.save_eligibility(store, _REPO, caches, seeded_at) == seeded_at

    assert store.load_eligibility(_REPO) is None
    assert store.load_eligibility(_OTHER) is None


def test_saving_stores_the_newest_snapshot_of_the_repo_and_returns_its_fetch_time():
    store = MemoryScanStore()
    caches: repo_scan.EligibilityCaches = {}
    seeded_at = time.time() - 100
    _fetch(caches, (_REPO, "write_permission", "write"), _SNAPSHOT, seeded_at + 50)
    _fetch(caches, (_REPO, "write_permission", "maintain"), _NEWER, seeded_at + 90)
    _fetch(caches, (_REPO, "merge_rules", "write"), _SNAPSHOT, seeded_at + 70)
    _fetch(caches, (_OTHER, "merge_rules", "write"), _SNAPSHOT, seeded_at + 95)

    assert lambda_state.save_eligibility(store, _REPO, caches, seeded_at) == seeded_at + 90

    saved = store.load_eligibility(_REPO)
    assert saved is not None
    assert (saved.eligibility, saved.minimum_role, saved.fetched_at) == ("write_permission", "maintain", seeded_at + 90)
    assert deserialize_merge_rules(saved.data) == _NEWER
    assert store.load_eligibility(_OTHER) is None
    assert lambda_state.save_eligibility(store, _REPO, caches, seeded_at + 90) == seeded_at + 90
