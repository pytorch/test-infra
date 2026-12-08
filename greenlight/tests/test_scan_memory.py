from __future__ import annotations

import json
import logging
import zlib
from datetime import datetime, timedelta

import pytest

from greenlight import scan_memory
from greenlight.constants import FINGERPRINT_QUIET
from greenlight.review_gate import CHANGES_REQUESTED, ReviewSkip
from greenlight.scan_memory import MEMORY_VERSION, FingerprintCache, ScanMemory, decode_memory, encode_memory

_STARTED = datetime(2026, 10, 13, 12, 0, 0)


def _marked() -> ScanMemory:
    memory = ScanMemory()
    memory.mark_full_tick(_STARTED)
    return memory


def test_a_cold_memory_is_due_a_full_tick():
    assert ScanMemory().full_tick_due(_STARTED)


def test_a_full_tick_is_not_due_fourteen_minutes_after_the_last_one_started():
    memory = _marked()

    assert not memory.full_tick_due(_STARTED)
    assert not memory.full_tick_due(_STARTED + timedelta(minutes=14))
    assert not memory.full_tick_due(_STARTED + timedelta(minutes=14, seconds=30) - timedelta(microseconds=1))


def test_a_tick_starting_just_under_fifteen_minutes_after_the_last_full_one_is_full():
    memory = _marked()

    # A tick scheduled 15 minutes on can start a fraction early; the tolerance still makes it full.
    assert memory.full_tick_due(_STARTED + timedelta(minutes=14, seconds=59.9))
    assert memory.full_tick_due(_STARTED + timedelta(minutes=14, seconds=30))
    assert memory.full_tick_due(_STARTED + timedelta(hours=3))


def test_a_clock_stepped_back_past_the_last_full_tick_makes_one_due():
    assert _marked().full_tick_due(_STARTED - timedelta(seconds=1))


def test_the_interval_counts_from_the_latest_full_tick_marked():
    memory = _marked()
    memory.mark_full_tick(_STARTED + timedelta(minutes=15))

    assert not memory.full_tick_due(_STARTED + timedelta(minutes=29))


_UPDATED = _STARTED - timedelta(minutes=5)
_LOGINS = frozenset({"alice", "bob"})
_RESULT = ("headsha1", "a" * 64)


def _tick(
    memory: ScanMemory,
    *,
    reuse: bool = True,
    updated_at: datetime | None = _UPDATED,
    head_sha: str | None = "headsha1",
    logins: frozenset[str] = _LOGINS,
) -> FingerprintCache:
    """A tick that listed PR1 with ``updated_at`` and ``head_sha``, with the clock read at ``_STARTED``."""
    return FingerprintCache(
        memory, reuse=reuse, authorized_logins=logins, updated_at={1: updated_at}, head_sha={1: head_sha}, now=_STARTED
    )


def _cached(
    result: tuple[str, str] | ReviewSkip = _RESULT,
    *,
    updated_at: datetime | None = _UPDATED,
    head_sha: str | None = "headsha1",
) -> ScanMemory:
    """A memory whose last tick fingerprinted PR1 as listed with ``updated_at`` and ``head_sha``."""
    memory = ScanMemory()
    tick = _tick(memory, reuse=False, updated_at=updated_at, head_sha=head_sha)
    tick.store(1, result)
    tick.commit()
    return memory


def test_a_pr_listed_as_it_was_when_its_fingerprint_was_stored_reuses_it():
    assert _tick(_cached()).lookup(1) == _RESULT


def test_a_human_decided_skip_is_reused_like_a_fingerprint():
    skip = ReviewSkip(CHANGES_REQUESTED, "changes requested by bob")

    assert _tick(_cached(skip)).lookup(1) == skip


@pytest.mark.parametrize(
    "change",
    [
        pytest.param({"updated_at": _UPDATED + timedelta(seconds=1)}, id="updated-at"),
        pytest.param({"head_sha": "headsha2"}, id="head"),
        pytest.param({"head_sha": None}, id="no-head"),
        pytest.param({"logins": _LOGINS | {"carol"}}, id="approvers"),
    ],
)
def test_a_change_to_any_part_of_the_key_misses(change):
    assert _tick(_cached(), **change).lookup(1) is None


def test_a_fingerprint_read_at_a_head_pushed_after_the_listing_is_not_kept():
    memory = _cached(("headsha2", "a" * 64))

    # The listing showed headsha1 and the fetch read the pushed headsha2: the key would describe a head
    # the result was not read at, so nothing is kept under either head.
    assert _tick(memory).lookup(1) is None
    assert _tick(memory, head_sha="headsha2").lookup(1) is None


def test_a_fingerprint_from_a_read_that_lagged_the_listing_is_not_kept():
    memory = _cached(("headsha1", "a" * 64), head_sha="headsha2")

    # The listing showed headsha2 but the fetch still read headsha1. Kept, the result would match the
    # next listing of headsha2 and settle that head on headsha1's hash.
    assert _tick(memory, head_sha="headsha2").lookup(1) is None


def test_a_pr_listed_without_a_head_is_never_stored():
    skip = ReviewSkip(CHANGES_REQUESTED, "changes requested by bob")

    # A human-decided skip carries no head for the store to compare, so only the missing listed head
    # keeps it out of the cache.
    assert _tick(_cached(skip, head_sha=None), head_sha=None).lookup(1) is None


def test_a_pr_listed_without_an_updated_at_is_never_stored():
    assert _tick(_cached(updated_at=None), updated_at=None).lookup(1) is None


def test_a_fingerprint_is_stored_only_once_its_pr_has_gone_quiet():
    quiet = _STARTED - FINGERPRINT_QUIET
    young = quiet + timedelta(microseconds=1)

    assert _tick(_cached(updated_at=quiet), updated_at=quiet).lookup(1) == _RESULT
    assert _tick(_cached(updated_at=young), updated_at=young).lookup(1) is None


def test_a_full_tick_never_reads_the_cache_but_refreshes_it():
    memory = _cached()
    full = _tick(memory, reuse=False)
    refreshed = ("headsha1", "b" * 64)

    assert full.lookup(1) is None
    full.store(1, refreshed)
    full.commit()

    assert _tick(memory).lookup(1) == refreshed


def _three(memory: ScanMemory, *, reuse: bool = True) -> FingerprintCache:
    """A tick that listed PRs 1 to 3, each at head ``h<n>``."""
    return FingerprintCache(
        memory,
        reuse=reuse,
        authorized_logins=_LOGINS,
        updated_at=dict.fromkeys((1, 2, 3), _UPDATED),
        head_sha={1: "h1", 2: "h2", 3: "h3"},
        now=_STARTED,
    )


def _three_cached() -> ScanMemory:
    memory = ScanMemory()
    seed = _three(memory, reuse=False)
    for number in (1, 2, 3):
        seed.store(number, (f"h{number}", "a" * 64))
    seed.commit()
    return memory


def test_a_commit_keeps_only_the_results_its_tick_reused_or_stored():
    memory = _three_cached()
    current = _three(memory)

    # PR1 is reused, PR2 is fingerprinted afresh, and PR3 is not evaluated this tick.
    assert current.lookup(1) == ("h1", "a" * 64)
    current.keep(1)
    current.store(2, ("h2", "b" * 64))
    current.commit()

    after = _three(memory)
    assert after.lookup(1) == ("h1", "a" * 64)
    assert after.lookup(2) == ("h2", "b" * 64)
    assert after.lookup(3) is None


def test_a_partial_commit_also_keeps_the_earlier_results_of_the_prs_its_tick_never_looked_up():
    memory = _three_cached()
    current = _three(memory)

    # PR1 is reused, PR2 is looked up but its fresh fingerprint never comes, and PR3 is never looked up.
    current.lookup(1)
    current.keep(1)
    current.lookup(2)
    current.commit(partial=True)

    after = _three(memory)
    assert after.lookup(1) == ("h1", "a" * 64)
    assert after.lookup(2) is None
    assert after.lookup(3) == ("h3", "a" * 64)


def test_a_tick_that_never_commits_leaves_the_cache_as_it_was():
    memory = _cached()
    tick = _tick(memory)
    tick.store(1, ("headsha1", "b" * 64))

    assert _tick(memory).lookup(1) == _RESULT


def test_a_commit_logs_how_many_results_were_reused_and_fetched_fresh(caplog):
    tick = _tick(_cached())
    tick.keep(1)
    # A fresh result counts as fetched even when it is not kept: PR2 is not in this tick's listing.
    tick.store(2, ("headsha2", "a" * 64))

    with caplog.at_level(logging.INFO, logger="greenlight"):
        tick.commit()

    assert "fingerprints: 1 reused from the cache, 1 fetched fresh" in caplog.text


def test_off_since_is_the_first_time_the_repo_was_seen_off_until_the_drain_is_cleared():
    memory = ScanMemory()

    assert memory.off_since(_STARTED) == _STARTED
    assert memory.off_since(_STARTED + timedelta(hours=1)) == _STARTED
    memory.clear_drain()
    assert memory.off_since(_STARTED + timedelta(hours=2)) == _STARTED + timedelta(hours=2)


def test_clear_fingerprints_drops_every_kept_result():
    memory = _cached()

    memory.clear_fingerprints()

    assert _tick(memory).lookup(1) is None


def test_drain_passes_are_numbered_and_end_or_clear_forgets_the_current_one():
    memory = ScanMemory()
    assert memory.drain_pass() is None

    first = memory.start_drain_pass(None)
    assert memory.drain_pass() is first
    assert (first.number, first.blocker, first.checked, first.attempted) == (1, None, set(), {})
    memory.end_drain_pass()
    assert memory.drain_pass() is None

    second = memory.start_drain_pass("runs unfinished")
    assert (second.number, second.blocker) == (2, "runs unfinished")
    memory.clear_drain()
    assert memory.drain_pass() is None


def test_a_completed_drain_is_remembered_until_clear_drain():
    memory = ScanMemory()
    assert memory.drain_completed_by() is None

    memory.complete_drain(3)
    assert memory.drain_completed_by() == 3
    memory.clear_drain()
    assert memory.drain_completed_by() is None


def test_a_drain_pass_orders_unattempted_prs_recorded_first_then_attempted_ones_oldest_attempt_first():
    current = ScanMemory().start_drain_pass(None, recorded=frozenset({6, 9}))
    current.attempt(2)
    current.attempt(9)
    current.attempt(4)
    current.attempt(2)
    current.checked.add(4)

    assert current.pending([1, 2, 3, 4, 5, 6, 7, 8, 9]) == [6, 1, 3, 5, 7, 8, 9, 2]
    assert current.attempted == {2: 4, 9: 2, 4: 3}
    assert current.attempts == 4


def test_a_checked_pr_is_never_pending_again_in_its_pass():
    current = ScanMemory().start_drain_pass(None)
    current.attempt(1)
    current.checked.add(1)

    assert current.pending([1]) == []
    assert current.pending([1, 2]) == [2]


def _full_memory() -> ScanMemory:
    memory = _cached()
    skip = FingerprintCache(
        memory,
        reuse=True,
        authorized_logins=_LOGINS,
        updated_at={1: _UPDATED, 2: _UPDATED},
        head_sha={1: "headsha1", 2: "headsha2"},
        now=_STARTED,
    )
    skip.keep(1)
    skip.store(2, ReviewSkip(CHANGES_REQUESTED, "changes requested by bob"))
    skip.commit()
    memory.mark_full_tick(_STARTED)
    memory.off_since(_STARTED - timedelta(hours=1))
    current = memory.start_drain_pass("2 run(s) unfinished", recorded=frozenset({7, 3}))
    current.attempt(3)
    current.attempt(9)
    current.checked.add(3)
    current.dismissed, current.failures = 1, 1
    memory.complete_drain(4)
    return memory


def test_the_memory_codec_round_trips_every_part_of_the_memory():
    memory = _full_memory()

    restored = decode_memory(encode_memory(memory, "pytorch/vision"), "pytorch/vision")

    assert restored._last_full_tick_started == memory._last_full_tick_started
    assert restored._fingerprints == memory._fingerprints
    assert set(restored._fingerprints) == {1, 2}
    assert restored._off_since == memory._off_since
    assert restored._drain_passes == memory._drain_passes == 1
    assert restored._drain_pass == memory._drain_pass
    assert restored.drain_completed_by() == 4
    assert _tick(restored).lookup(1) == _RESULT


def test_a_cold_memory_round_trips_cold():
    restored = decode_memory(encode_memory(ScanMemory(), "pytorch/vision"), "pytorch/vision")

    assert restored.full_tick_due(_STARTED)
    assert restored._fingerprints == {}
    assert restored.drain_pass() is None


def test_the_stored_form_is_versioned_compressed_json_with_the_approvers_digest_once():
    form = json.loads(zlib.decompress(encode_memory(_full_memory(), "pytorch/vision")))

    assert form["version"] == MEMORY_VERSION == 2
    assert len(form["digests"]) == 1
    assert [row[3] for row in form["fingerprints"]] == [0, 0]


def test_no_memory_starts_cold():
    assert decode_memory(None, "pytorch/vision")._fingerprints == {}


@pytest.mark.parametrize("version", [1, 99])
def test_another_version_starts_cold(caplog, version):
    blob = zlib.compress(json.dumps({"version": version, "last_settings": None}).encode())

    with caplog.at_level(logging.WARNING, logger="greenlight"):
        restored = decode_memory(blob, "pytorch/vision")

    assert restored.full_tick_due(_STARTED)
    assert f"stored scan memory has version {version}, not 2; starting cold" in caplog.text


@pytest.mark.parametrize(
    "blob",
    [b"not zlib", zlib.compress(b"not json"), zlib.compress(json.dumps({"version": MEMORY_VERSION}).encode())],
    ids=["not-zlib", "not-json", "missing-parts"],
)
def test_a_blob_that_does_not_decode_starts_cold_and_logs_the_error(caplog, blob):
    with caplog.at_level(logging.ERROR, logger="greenlight"):
        restored = decode_memory(blob, "pytorch/vision")

    assert restored._fingerprints == {}
    [record] = [record for record in caplog.records if "cannot decode its stored scan memory" in record.getMessage()]
    assert record.exc_info


def test_a_memory_over_the_size_cap_is_saved_without_its_fingerprints(monkeypatch, caplog):
    memory = _full_memory()
    monkeypatch.setattr(scan_memory, "MEMORY_MAX_BYTES", len(encode_memory(memory, "x")) - 1)

    with caplog.at_level(logging.ERROR, logger="greenlight"):
        restored = decode_memory(encode_memory(memory, "pytorch/vision"), "pytorch/vision")

    assert restored._fingerprints == {}
    assert restored.drain_completed_by() == 4
    assert restored._last_full_tick_started == _STARTED
    assert "saved without its 2 fingerprint result(s)" in caplog.text
