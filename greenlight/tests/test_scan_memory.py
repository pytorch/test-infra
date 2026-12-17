from __future__ import annotations

import base64
import gzip
import json
import logging
import random
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from greenlight import repo_config, scan_memory
from greenlight.backing_memory import BackingKey, BackingMemory
from greenlight.constants import DEFAULT_FULL_TICK_MINUTES, FINGERPRINT_QUIET
from greenlight.drain_pass import DrainPass
from greenlight.fingerprint_cache import FingerprintCache, FingerprintEntry, FingerprintKey
from greenlight.guards import IterationTimeout
from greenlight.review_gate import CHANGES_REQUESTED, ReviewSkip
from greenlight.scan_memory import ScanMemory

_EPOCH_NAIVE = datetime(1970, 1, 1)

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


def test_a_custom_interval_is_due_at_the_interval_less_the_tolerance():
    memory = _marked()
    interval = timedelta(minutes=240)

    assert not memory.full_tick_due(_STARTED + timedelta(minutes=239), interval=interval)
    assert not memory.full_tick_due(_STARTED + interval - timedelta(seconds=31), interval=interval)
    assert memory.full_tick_due(_STARTED + interval - timedelta(seconds=30), interval=interval)
    assert memory.full_tick_due(_STARTED - timedelta(seconds=1), interval=interval)
    assert ScanMemory().full_tick_due(_STARTED, interval=interval)
    # The default interval still applies to the same memory.
    assert memory.full_tick_due(_STARTED + timedelta(minutes=15))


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


def _counted(memory: ScanMemory, counts: dict[int, int] | None, *, reuse: bool = True) -> FingerprintCache:
    return FingerprintCache(
        memory,
        reuse=reuse,
        authorized_logins=_LOGINS,
        updated_at={1: _UPDATED},
        head_sha={1: "headsha1"},
        now=_STARTED,
        event_counts=counts,
    )


def test_the_event_count_is_part_of_the_key_and_a_pr_absent_from_it_counts_zero():
    memory = ScanMemory()
    seed = _counted(memory, {1: 3}, reuse=False)
    seed.store(1, _RESULT)
    seed.commit()

    assert _counted(memory, {1: 3}).lookup(1) == _RESULT
    assert _counted(memory, {1: 4}).lookup(1) is None
    assert _counted(memory, None).lookup(1) is None
    assert _counted(memory, {2: 3}).lookup(1) is None
    assert _tick(_cached()).lookup(1) == _RESULT
    assert _counted(_cached(), {1: 0}).lookup(1) == _RESULT
    assert _counted(_cached(), {1: 1}).lookup(1) is None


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


def test_a_commit_keeps_only_the_results_its_tick_reused_or_stored():
    memory = ScanMemory()

    def tick(*, reuse: bool) -> FingerprintCache:
        return FingerprintCache(
            memory,
            reuse=reuse,
            authorized_logins=_LOGINS,
            updated_at=dict.fromkeys((1, 2, 3), _UPDATED),
            head_sha={1: "h1", 2: "h2", 3: "h3"},
            now=_STARTED,
        )

    seed = tick(reuse=False)
    for number in (1, 2, 3):
        seed.store(number, (f"h{number}", "a" * 64))
    seed.commit()
    current = tick(reuse=True)

    # PR1 is reused, PR2 is fingerprinted afresh, and PR3 is not evaluated this tick.
    assert current.lookup(1) == ("h1", "a" * 64)
    current.keep(1)
    current.store(2, ("h2", "b" * 64))
    current.commit()

    after = tick(reuse=True)
    assert after.lookup(1) == ("h1", "a" * 64)
    assert after.lookup(2) == ("h2", "b" * 64)
    assert after.lookup(3) is None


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


def _three(memory: ScanMemory, *, reuse: bool) -> FingerprintCache:
    """A tick that listed PR1, PR2 and PR3 as quiet, with heads h1, h2 and h3."""
    return FingerprintCache(
        memory,
        reuse=reuse,
        authorized_logins=_LOGINS,
        updated_at=dict.fromkeys((1, 2, 3), _UPDATED),
        head_sha={1: "h1", 2: "h2", 3: "h3"},
        now=_STARTED,
    )


def _seeded_three() -> ScanMemory:
    memory = ScanMemory()
    seed = _three(memory, reuse=False)
    for number in (1, 2, 3):
        seed.store(number, (f"h{number}", "a" * 64))
    seed.commit()
    return memory


def test_a_flush_on_a_fast_tick_keeps_the_previous_results_of_prs_not_reached_yet():
    memory = _seeded_three()
    fast = _three(memory, reuse=True)

    assert fast.lookup(1) == ("h1", "a" * 64)
    fast.keep(1)
    fast.store(2, ("h2", "b" * 64))
    fast.flush()

    assert dict(memory.fingerprints()) == {
        1: FingerprintEntry(FingerprintKey(_UPDATED, "h1", fast._digest, 0), ("h1", "a" * 64)),
        2: FingerprintEntry(FingerprintKey(_UPDATED, "h2", fast._digest, 0), ("h2", "b" * 64)),
        3: FingerprintEntry(FingerprintKey(_UPDATED, "h3", fast._digest, 0), ("h3", "a" * 64)),
    }


def test_a_flush_drops_the_previous_result_of_a_pr_looked_up_but_not_kept():
    memory = _seeded_three()
    fast = _three(memory, reuse=True)

    assert fast.lookup(2) == ("h2", "a" * 64)
    fast.flush()

    assert sorted(memory.fingerprints()) == [1, 3]


def test_a_flush_drops_the_previous_result_of_a_pr_stored_but_not_kept():
    memory = _seeded_three()
    young = _STARTED - FINGERPRINT_QUIET + timedelta(seconds=1)
    fast = FingerprintCache(
        memory,
        reuse=True,
        authorized_logins=_LOGINS,
        updated_at={1: _UPDATED, 2: young, 3: _UPDATED},
        head_sha={1: "h1", 2: "h2", 3: "h3"},
        now=_STARTED,
    )

    fast.store(2, ("h2", "b" * 64))
    fast.flush()

    assert fast.unflushed == 0
    assert sorted(memory.fingerprints()) == [1, 3]


def test_commit_without_preserve_keeps_todays_pruning_after_a_flush():
    memory = _seeded_three()
    fast = _three(memory, reuse=True)
    fast.store(2, ("h2", "b" * 64))
    fast.flush()

    fast.commit()

    assert sorted(memory.fingerprints()) == [2]


def test_commit_with_preserve_unvisited_keeps_the_prs_the_tick_never_reached(caplog):
    memory = _seeded_three()
    fast = _three(memory, reuse=True)
    fast.store(2, ("h2", "b" * 64))

    with caplog.at_level(logging.INFO, logger="greenlight"):
        fast.commit(preserve_unvisited=True)

    assert sorted(memory.fingerprints()) == [1, 2, 3]
    assert memory.fingerprints()[2].result == ("h2", "b" * 64)
    assert "fingerprints: 0 reused from the cache, 1 fetched fresh" in caplog.text


def test_a_full_tick_flush_holds_only_its_fresh_results():
    memory = _seeded_three()
    full = _three(memory, reuse=False)
    full.store(1, ("h1", "c" * 64))
    full.flush()

    assert dict(memory.fingerprints()) == {
        1: FingerprintEntry(FingerprintKey(_UPDATED, "h1", full._digest, 0), ("h1", "c" * 64)),
    }


def test_unflushed_counts_only_the_results_store_kept_since_the_last_flush(caplog):
    memory = _seeded_three()
    fast = _three(memory, reuse=True)
    assert fast.unflushed == 0

    fast.lookup(1)
    fast.keep(1)
    fast.store(2, ("h2", "b" * 64))
    fast.store(3, ("other", "b" * 64))
    assert fast.unflushed == 1

    with caplog.at_level(logging.DEBUG, logger="greenlight"):
        fast.flush()
    assert fast.unflushed == 0
    assert caplog.text == ""

    fast.store(3, ("h3", "c" * 64))
    assert fast.unflushed == 1


def test_the_cache_reads_a_copy_of_the_memory_so_a_flush_cannot_change_what_it_reuses():
    memory = _seeded_three()
    fast = _three(memory, reuse=True)
    fast.lookup(1)
    fast.flush()

    assert 1 not in memory.fingerprints()
    assert fast.lookup(1) == ("h1", "a" * 64)
    fast.keep(1)
    fast.commit()
    assert sorted(memory.fingerprints()) == [1]


_BASE_KEY = ("headsha1", "stack-below", "stack-top")


def test_an_accepted_base_is_reused_only_under_the_exact_key_it_was_kept_under():
    memory = ScanMemory()
    memory.remember_base(1, _BASE_KEY)

    assert memory.base_accepted(1, _BASE_KEY)
    assert not memory.base_accepted(1, ("headsha2", "stack-below", "stack-top"))
    assert not memory.base_accepted(1, ("headsha1", "main", "stack-top"))
    assert not memory.base_accepted(1, ("headsha1", "stack-below", "other"))
    assert not memory.base_accepted(3, _BASE_KEY)


def test_forget_keep_and_clear_bases_drop_accepted_bases():
    memory = ScanMemory()
    for number in (1, 2, 4):
        memory.remember_base(number, _BASE_KEY)

    memory.forget_base(4)
    memory.forget_base(5)
    assert not memory.base_accepted(4, _BASE_KEY)
    memory.keep_bases({2, 3})
    assert not memory.base_accepted(1, _BASE_KEY)
    assert memory.base_accepted(2, _BASE_KEY)
    memory.clear_bases()
    assert not memory.base_accepted(2, _BASE_KEY)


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
    assert (first.number, first.blocker, first.visited) == (1, None, set())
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


def test_a_drain_pass_remembers_a_clean_pr_only_once_its_updated_at_is_quiet():
    current = ScanMemory().start_drain_pass(None)
    quiet = _STARTED - FINGERPRINT_QUIET
    young = _STARTED - FINGERPRINT_QUIET + timedelta(seconds=1)

    current.remember_clean(1, quiet, _STARTED)
    current.remember_clean(2, young, _STARTED)
    current.remember_clean(3, None, _STARTED)

    assert current.is_clean(1, quiet)
    assert not current.is_clean(1, quiet + timedelta(seconds=1))
    assert not current.is_clean(2, young)
    assert not current.is_clean(3, None)


_MICRO = datetime(2026, 10, 13, 11, 54, 3, 987654)
_DIGEST_A = "d" * 64
_DIGEST_B = "e" * 64


def _entry(
    updated_at: datetime, head_sha: str, digest: str, result: tuple[str, str] | ReviewSkip, events: int = 0
) -> FingerprintEntry:
    return FingerprintEntry(FingerprintKey(updated_at, head_sha, digest, events), result)


def _full() -> ScanMemory:
    """A memory with every field set: hash and skip results, two digests, a drain mid-pass, settings."""
    memory = ScanMemory()
    memory.mark_full_tick(_MICRO)
    memory._fingerprints = {
        7: _entry(_MICRO, "headsha7", _DIGEST_A, ("headsha7", "a" * 64), events=12),
        8: _entry(_MICRO - timedelta(days=400), "headsha8", _DIGEST_B, ("otherhead", "b" * 64)),
        9: _entry(datetime(1969, 12, 31, 23, 59, 59, 1), "h9", _DIGEST_A, ReviewSkip(CHANGES_REQUESTED, "by Zoë ✓")),
    }
    memory.remember_base(11, ("headsha11", "stack-below", "stack-top"))
    memory.remember_base(12, ("headsha12", "master", "feature-ü"))
    memory.off_since(_MICRO + timedelta(microseconds=1))
    current = memory.start_drain_pass("runs unfinished: ünïcode", recorded=frozenset({3, 1, 2}))
    current.visited.update({(0, 3), (1, 10), (1, 2)})
    current.clean.update({10: _MICRO, 11: datetime(2026, 1, 1)})
    current.checked, current.dismissed, current.failures = 5, 2, 1
    memory.complete_drain(1)
    memory.last_settings = repo_config.Settings(
        "pytorch/vision",
        "unreadable",
        repo_config.RepoEntry(
            "pytorch/vision", "greenlight", "gate", "write_permission", "shadow", "maintain", "clickhouse", 90
        ),
        served=False,
        problem="config unreadable — 503",
    )
    memory.last_settings_etag = 'W/"etag-ü"'
    memory.last_settings_raw = b"mode: off\n\xff\x00\xfe"
    return memory


def _round_trip(memory: ScanMemory) -> ScanMemory:
    return ScanMemory.from_bytes(memory.to_bytes())


def test_the_stored_form_is_version_two_with_the_event_count_after_the_digest():
    form = _good_form()

    assert form["version"] == 2
    assert form["fingerprints"][0][:5] == [7, form["fingerprints"][0][1], "headsha7", 0, 12]
    assert form["last_settings"]["entry"]["change_source"] == "clickhouse"
    assert form["last_settings"]["entry"]["full_tick_minutes"] == 90
    assert form["bases"] == [[11, "headsha11", "stack-below", "stack-top"], [12, "headsha12", "master", "feature-ü"]]


def test_a_cold_memory_round_trips_cold():
    decoded = _round_trip(ScanMemory())

    assert vars(decoded) == vars(ScanMemory())
    assert not decoded.has_drain()


def test_a_memory_with_every_field_set_round_trips_exactly():
    original = _full()

    decoded = _round_trip(original)

    assert vars(decoded) == vars(original)
    assert decoded.drain_pass() is not original.drain_pass()
    assert all(isinstance(e.result, tuple | ReviewSkip) for e in decoded._fingerprints.values())
    times = [decoded._last_full_tick_started, decoded._off_since, *decoded.drain_pass().clean.values()]  # type: ignore[union-attr]
    times += [e.key.updated_at for e in decoded._fingerprints.values()]
    assert all(t is not None and t.tzinfo is None for t in times)
    assert decoded._fingerprints[7].key.updated_at.microsecond == 987654


def test_a_decoded_memory_keeps_deciding_as_the_original():
    original = _cached()
    original.mark_full_tick(_STARTED)

    decoded = _round_trip(original)

    assert not decoded.full_tick_due(_STARTED + timedelta(minutes=14))
    assert _tick(decoded).lookup(1) == _RESULT
    assert decoded.drain_completed_by() is None


@pytest.mark.parametrize(
    "settings",
    [
        None,
        repo_config.Settings("acme/widgets", "absent", None, served=False),
        repo_config.Settings("pytorch/pytorch", "valid", repo_config.BUILTIN_PYTORCH, served=True),
        repo_config.Settings(
            "pytorch/pytorch",
            "unreadable",
            replace(repo_config.BUILTIN_PYTORCH, change_source="clickhouse", full_tick_minutes=1440),
            served=True,
            problem="config unreadable — 503",
        ),
        repo_config.Settings("acme/widgets", "invalid", None, served=False, problem="invalid config, refused: x"),
    ],
)
def test_settings_round_trip_with_or_without_an_entry(settings):
    memory = ScanMemory()
    memory.last_settings = settings

    assert _round_trip(memory).last_settings == settings


def test_a_drain_pass_with_no_blocker_and_nothing_visited_round_trips():
    memory = ScanMemory()
    memory.start_drain_pass(None)
    memory.start_drain_pass(None)

    decoded = _round_trip(memory)

    assert vars(decoded) == vars(memory)
    assert decoded.drain_pass() == DrainPass(2, None)


def test_random_memories_round_trip_exactly():
    rng = random.Random(878)  # noqa: S311 -- seeded test data, not secrets
    for _ in range(50):
        memory = ScanMemory()
        if rng.random() < 0.5:
            memory.mark_full_tick(_EPOCH_NAIVE + timedelta(microseconds=rng.randrange(-(10**15), 10**17)))
        for number in rng.sample(range(1, 200000), rng.randrange(0, 40)):
            head = f"{rng.getrandbits(160):040x}"
            result: tuple[str, str] | ReviewSkip = (
                ReviewSkip(rng.choice(["human_approved", CHANGES_REQUESTED]), f"by user{rng.randrange(9)} ✓")
                if rng.random() < 0.3
                else (head if rng.random() < 0.8 else "x", f"{rng.getrandbits(256):064x}")
            )
            when = _EPOCH_NAIVE + timedelta(microseconds=rng.randrange(10**17))
            digest = rng.choice([_DIGEST_A, _DIGEST_B, "f"])
            memory._fingerprints[number] = _entry(when, head, digest, result, events=rng.randrange(0, 10**6))
        if rng.random() < 0.5:
            current = memory.start_drain_pass(
                rng.choice([None, "blocked"]), recorded=frozenset(rng.sample(range(99), 5))
            )
            current.visited.update((rng.randrange(2), rng.randrange(99)) for _ in range(rng.randrange(9)))
            current.clean.update((rng.randrange(99), _MICRO + timedelta(seconds=rng.random())) for _ in range(3))
        memory.last_settings_raw = rng.randbytes(rng.randrange(0, 50)) if rng.random() < 0.5 else None
        for number in rng.sample(range(1, 200000), rng.randrange(0, 5)):
            memory.remember_base(number, (f"{rng.getrandbits(160):040x}", "b", f"h{number}"))

        assert vars(_round_trip(memory)) == vars(memory)


def test_each_distinct_approvers_digest_is_stored_once():
    memory = ScanMemory()
    memory._fingerprints = {
        n: _entry(_MICRO, f"h{n}", _DIGEST_A if n % 2 else _DIGEST_B, (f"h{n}", "a" * 64)) for n in range(100)
    }

    form = json.loads(gzip.decompress(memory.to_bytes()))

    assert form["digests"] == [_DIGEST_B, _DIGEST_A]
    assert all(row[6] is None for row in form["fingerprints"])
    assert memory.to_bytes() == memory.to_bytes()


def test_three_thousand_realistic_entries_fit_well_inside_one_dynamodb_item():
    rng = random.Random(3000)  # noqa: S311 -- seeded test data, not secrets
    memory = ScanMemory()
    for index in range(3000):
        head = f"{rng.getrandbits(160):040x}"
        when = datetime(2026, 12, 9) - timedelta(seconds=rng.randrange(86400 * 30))
        memory._fingerprints[140000 + index * 7] = _entry(when, head, _DIGEST_A, (head, f"{rng.getrandbits(256):064x}"))

    encoded = memory.to_bytes()

    assert len(encoded) < 240_000
    assert vars(ScanMemory.from_bytes(encoded)) == vars(memory)


def test_to_bytes_without_fingerprints_stores_none_and_leaves_the_memory_alone():
    memory = _full()
    before = vars(memory).copy()
    kept = dict(memory._fingerprints)

    form = json.loads(gzip.decompress(memory.to_bytes(include_fingerprints=False)))

    assert form["version"] == 2
    assert form["fingerprints"] == []
    assert form["digests"] == []
    assert memory._fingerprints == kept
    assert vars(memory) == before
    decoded = ScanMemory.from_bytes(memory.to_bytes(include_fingerprints=False))
    assert decoded._fingerprints == {}
    assert {k: v for k, v in vars(decoded).items() if k != "_fingerprints"} == {
        k: v for k, v in vars(memory).items() if k != "_fingerprints"
    }


def test_to_bytes_with_a_full_tick_mark_stores_it_without_marking_the_memory():
    memory = _full()
    mark = _MICRO + timedelta(minutes=20, microseconds=3)

    decoded = ScanMemory.from_bytes(memory.to_bytes(mark_full_tick_at=mark))

    assert decoded._last_full_tick_started == mark
    assert memory._last_full_tick_started == _MICRO
    assert decoded._fingerprints == memory._fingerprints


def test_to_bytes_marks_a_cold_memory_without_warming_it():
    memory = ScanMemory()

    decoded = ScanMemory.from_bytes(memory.to_bytes(mark_full_tick_at=_STARTED))

    assert decoded._last_full_tick_started == _STARTED
    assert memory._last_full_tick_started is None
    assert memory.full_tick_due(_STARTED)
    assert not decoded.full_tick_due(_STARTED + timedelta(minutes=1))


def test_to_bytes_defaults_are_byte_identical_to_the_plain_form():
    memory = _full()

    assert memory.to_bytes(include_fingerprints=True, mark_full_tick_at=None) == memory.to_bytes()


def test_to_bytes_refuses_an_aware_datetime():
    memory = ScanMemory()
    memory.mark_full_tick(datetime(2026, 1, 1, tzinfo=UTC))

    with pytest.raises(TypeError):
        memory.to_bytes()


def _blob(form: object) -> bytes:
    return gzip.compress(json.dumps(form).encode())


def _good_form() -> dict[str, Any]:
    form: dict[str, Any] = json.loads(gzip.decompress(_full().to_bytes()))
    return form


def _with(path: tuple[object, ...], value: object) -> bytes:
    form = _good_form()
    target: Any = form
    for step in path[:-1]:
        target = target[step]
    target[path[-1]] = value
    return _blob(form)


def _without(key: str) -> bytes:
    form = _good_form()
    del form[key]
    return _blob(form)


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(b"", id="empty"),
        pytest.param(b"not gzip", id="not-gzip"),
        pytest.param(_full().to_bytes()[:-9], id="truncated-gzip"),
        pytest.param(gzip.compress(b"{not json"), id="not-json"),
        pytest.param(gzip.compress(b"\xff\xfe"), id="not-utf8"),
        pytest.param(_blob([1, 2]), id="not-an-object"),
        pytest.param(_with(("version",), 3), id="unknown-version"),
        pytest.param(_with(("version",), True), id="bool-version"),
        pytest.param(_with(("version",), 1.0), id="float-version"),
        pytest.param(_without("version"), id="no-version"),
        pytest.param(_without("fingerprints"), id="missing-key"),
        pytest.param(_with(("last_full_tick_started",), "2026-10-13T12:00:00"), id="string-time"),
        pytest.param(_with(("last_full_tick_started",), 10**30), id="time-overflow"),
        pytest.param(_with(("drain_passes",), True), id="bool-int"),
        pytest.param(_with(("digests",), "abc"), id="digests-not-array"),
        pytest.param(_with(("digests", 0), 5), id="digest-not-string"),
        pytest.param(_with(("fingerprints", 0), [1, 2, 3]), id="short-row"),
        pytest.param(_with(("fingerprints", 0, 3), 9), id="digest-index-out-of-range"),
        pytest.param(_with(("fingerprints", 0, 4), "x"), id="event-count-not-int"),
        pytest.param(_with(("fingerprints", 0, 4), True), id="event-count-bool"),
        pytest.param(_with(("fingerprints", 0, 5), "x"), id="unknown-result-kind"),
        pytest.param(_with(("fingerprints", 0, 7), None), id="null-eval-hash"),
        pytest.param(_without("bases"), id="no-bases"),
        pytest.param(_with(("bases",), {"11": 1}), id="bases-not-array"),
        pytest.param(_with(("bases", 0), [11, "h", "b"]), id="short-base-row"),
        pytest.param(_with(("bases", 0), [11, "h", "b", "t", True]), id="long-base-row"),
        pytest.param(_with(("bases", 0, 2), None), id="base-ref-null"),
        pytest.param(_with(("bases", 0, 0), "11"), id="base-number-not-int"),
        pytest.param(_with(("drain_pass", "visited", 0), [1]), id="visited-not-a-pair"),
        pytest.param(_with(("drain_pass", "clean"), {"10": 1}), id="clean-not-array"),
        pytest.param(_with(("drain_pass", "recorded", 0), "1"), id="recorded-not-int"),
        pytest.param(_with(("last_settings", "kind"), "weird"), id="unknown-settings-kind"),
        pytest.param(_with(("last_settings", "entry", "mode"), "turbo"), id="unknown-mode"),
        pytest.param(_with(("last_settings", "entry", "change_source"), "kafka"), id="unknown-change-source"),
        pytest.param(_with(("last_settings", "entry", "full_tick_minutes"), 59), id="full-tick-minutes-too-low"),
        pytest.param(_with(("last_settings", "entry", "full_tick_minutes"), 1441), id="full-tick-minutes-too-high"),
        pytest.param(_with(("last_settings", "entry", "full_tick_minutes"), "240"), id="full-tick-minutes-string"),
        pytest.param(_with(("last_settings", "entry", "full_tick_minutes"), True), id="full-tick-minutes-bool"),
        pytest.param(_with(("last_settings", "served"), 1), id="served-not-bool"),
        pytest.param(_with(("last_settings_raw",), "!!not base64!!"), id="bad-base64"),
        pytest.param(_with(("last_settings_etag",), 3), id="etag-not-string"),
    ],
)
def test_a_blob_it_cannot_read_starts_cold_with_a_warning(data, caplog):
    with caplog.at_level(logging.WARNING, logger="greenlight.scan_memory"):
        decoded = ScanMemory.from_bytes(data)

    assert vars(decoded) == vars(ScanMemory())
    (record,) = [r for r in caplog.records if r.name == "greenlight.scan_memory"]
    assert record.levelno == logging.WARNING
    assert "starting cold" in record.getMessage()
    assert record.exc_info is not None


def test_the_good_form_used_for_corruption_cases_decodes():
    assert vars(ScanMemory.from_bytes(_blob(_good_form()))) == vars(_full())


_V1_US = (_MICRO - _EPOCH_NAIVE) // timedelta(microseconds=1)


def _v1_form() -> dict[str, Any]:
    """A memory as version 1 stored it: fingerprint rows without an event count, no bases, and a settings
    entry without ``change_source`` or ``full_tick_minutes``."""
    return {
        "version": 1,
        "last_full_tick_started": _V1_US,
        "digests": [_DIGEST_A],
        "fingerprints": [
            [7, _V1_US, "headsha7", 0, "h", None, "a" * 64],
            [9, _V1_US, "h9", 0, "s", CHANGES_REQUESTED, "by Zoë ✓"],
        ],
        "off_since": _V1_US + 1,
        "drain_passes": 2,
        "drain_pass": {
            "number": 2,
            "blocker": "runs unfinished",
            "recorded": [1, 2, 3],
            "visited": [[0, 3], [1, 10]],
            "clean": [[10, _V1_US]],
            "checked": 5,
            "dismissed": 2,
            "failures": 1,
        },
        "drain_completed_by": 1,
        "last_settings": {
            "repo": "pytorch/pytorch",
            "kind": "valid",
            "entry": {
                "repo": "pytorch/pytorch",
                "status_comment": "drci",
                "safety": "pytorchbot",
                "eligibility": "merge_rules",
                "mode": "off",
                "minimum_role": "write",
            },
            "served": True,
            "problem": None,
        },
        "last_settings_etag": 'W/"etag-v1"',
        "last_settings_raw": base64.b64encode(b"mode: off\n").decode("ascii"),
    }


def test_a_version_one_blob_keeps_its_settings_and_drain_but_drops_its_fingerprints():
    decoded = ScanMemory.from_bytes(_blob(_v1_form()))

    expected = ScanMemory()
    expected.mark_full_tick(_MICRO)
    expected.off_since(_MICRO + timedelta(microseconds=1))
    expected._drain_passes = 2
    expected._drain_pass = DrainPass(
        2, "runs unfinished", frozenset({1, 2, 3}), {(0, 3), (1, 10)}, {10: _MICRO}, 5, 2, 1
    )
    expected.complete_drain(1)
    expected.last_settings = repo_config.Settings(
        "pytorch/pytorch", "valid", replace(repo_config.BUILTIN_PYTORCH, mode="off"), served=True
    )
    expected.last_settings_etag = 'W/"etag-v1"'
    expected.last_settings_raw = b"mode: off\n"
    assert vars(decoded) == vars(expected)
    assert decoded.last_settings.entry.change_source == "github"  # type: ignore[union-attr]
    assert decoded.last_settings.entry.full_tick_minutes == DEFAULT_FULL_TICK_MINUTES  # type: ignore[union-attr]
    assert json.loads(gzip.decompress(decoded.to_bytes()))["version"] == 2
    assert vars(_round_trip(decoded)) == vars(expected)


def _v1_with(path: tuple[object, ...], value: object) -> bytes:
    form = _v1_form()
    target: Any = form
    for step in path[:-1]:
        target = target[step]
    target[path[-1]] = value
    return _blob(form)


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(_v1_with(("off_since",), "2026-10-13T12:00:00"), id="string-off-since"),
        pytest.param(_v1_with(("drain_pass", "visited", 0), [1]), id="visited-not-a-pair"),
        pytest.param(_v1_with(("last_settings", "entry", "mode"), "turbo"), id="unknown-mode"),
        pytest.param(_v1_with(("last_settings", "entry", "minimum_role"), None), id="minimum-role-null"),
        pytest.param(_v1_with(("last_settings_raw",), "!!not base64!!"), id="bad-base64"),
        pytest.param(_v1_with(("last_settings_etag",), 3), id="etag-not-string"),
    ],
)
def test_a_version_one_blob_with_a_malformed_field_starts_cold(data, caplog):
    with caplog.at_level(logging.WARNING, logger="greenlight.scan_memory"):
        decoded = ScanMemory.from_bytes(data)

    assert vars(decoded) == vars(ScanMemory())
    assert "starting cold" in caplog.text


def test_an_iteration_timeout_while_reading_propagates(monkeypatch):
    def timeout(_data: bytes) -> bytes:
        raise IterationTimeout("iteration exceeded")

    monkeypatch.setattr(gzip, "decompress", timeout)

    with pytest.raises(IterationTimeout):
        ScanMemory.from_bytes(b"anything")


def test_has_drain_holds_while_any_drain_state_is_held():
    assert not ScanMemory().has_drain()

    seen_off = ScanMemory()
    seen_off.off_since(_STARTED)
    passing = ScanMemory()
    passing.start_drain_pass(None)
    completed = ScanMemory()
    completed.complete_drain(1)

    assert seen_off.has_drain()
    assert passing.has_drain()
    assert completed.has_drain()
    seen_off.clear_drain()
    assert not seen_off.has_drain()


_FORM_KEYS = {
    "version",
    "last_full_tick_started",
    "digests",
    "fingerprints",
    "bases",
    "off_since",
    "drain_passes",
    "drain_pass",
    "drain_completed_by",
    "last_settings",
    "last_settings_etag",
    "last_settings_raw",
}


def _backed() -> ScanMemory:
    memory = _full()
    memory.backing = BackingMemory(
        keys={7: BackingKey(_MICRO, "headsha7", "main", None, ("LAND", 4, _MICRO), True)},
        approval_bases={7: {41: "main"}},
        checked_at=_MICRO,
        waiting=frozenset({9}),
    )
    memory.backing.attempts.record(7)
    memory.backing.start_sweep(_MICRO, recorded=frozenset({7})).checked.add(7)
    return memory


def test_a_cold_backing_memory_is_left_out_so_the_blob_keeps_its_bytes_without_backing():
    memory = _full()
    expected = json.loads(gzip.decompress(memory.to_bytes()))
    golden = gzip.compress(json.dumps(expected, separators=(",", ":")).encode(), mtime=0)

    assert set(expected) == _FORM_KEYS
    assert memory.to_bytes() == golden
    warm = _backed()
    assert warm.to_bytes() != golden
    warm.clear_backing()
    assert warm.to_bytes() == golden


def test_a_backing_memory_round_trips_with_the_rest():
    original = _backed()

    form = json.loads(gzip.decompress(original.to_bytes()))
    decoded = _round_trip(original)

    assert set(form) == _FORM_KEYS | {"backing"}
    assert form["version"] == scan_memory.MEMORY_FORMAT_VERSION
    assert vars(decoded) == vars(original)
    assert decoded.backing.keys[7].gate_row == ("LAND", 4, _MICRO)


def test_a_backing_memory_that_does_not_decode_starts_cold_alone_and_is_noted(caplog):
    form = json.loads(gzip.decompress(_backed().to_bytes()))
    del form["backing"]["sweep"]

    with caplog.at_level(logging.WARNING, logger="greenlight.scan_memory"):
        decoded = ScanMemory.from_bytes(_blob(form))

    assert decoded.backing == BackingMemory(
        decode_error="its stored approval-backing memory did not decode (KeyError('sweep')); it started cold"
    )
    decoded.backing = BackingMemory()
    assert vars(decoded) == vars(_full())
    (record,) = [r for r in caplog.records if r.name == "greenlight.scan_memory"]
    assert (record.levelno, record.exc_info is not None) == (logging.ERROR, True)


def test_a_backing_memory_of_another_version_starts_cold_alone_with_a_warning(caplog):
    form = json.loads(gzip.decompress(_backed().to_bytes()))
    form["backing"]["version"] = 1

    with caplog.at_level(logging.WARNING, logger="greenlight.scan_memory"):
        decoded = ScanMemory.from_bytes(_blob(form))

    assert vars(decoded) == vars(_full())
    (record,) = [r for r in caplog.records if r.name == "greenlight.scan_memory"]
    assert record.levelno == logging.WARNING
    assert "stored approval-backing memory has version 1, not 2; starting it cold" in record.getMessage()


def test_a_noted_cold_backing_memory_is_stored_so_the_next_run_reports_it():
    memory = ScanMemory()
    memory.backing = BackingMemory(decode_error="it started cold")

    assert _round_trip(memory).backing == BackingMemory(decode_error="it started cold")


def test_clear_drain_keeps_the_backing_memory_and_clear_backing_forgets_it():
    memory = _backed()
    backing = memory.backing

    memory.clear_drain()
    assert memory.backing is backing
    memory.clear_backing()
    assert memory.backing == BackingMemory()


def test_an_iteration_timeout_while_reading_the_backing_memory_propagates(monkeypatch):
    def timeout(_form: object) -> BackingMemory:
        raise IterationTimeout("iteration exceeded")

    monkeypatch.setattr(scan_memory, "backing_from_form", timeout)

    with pytest.raises(IterationTimeout):
        ScanMemory.from_bytes(_backed().to_bytes())


def test_bounded_bytes_drops_the_fingerprints_then_the_accepted_bases_and_keeps_the_backing(caplog):
    memory = _backed()
    for number in range(2000):
        memory.remember_base(number, (f"{number:040x}", "main", f"head-{number}"))
    whole = memory.to_bytes()
    without_fingerprints = len(memory.to_bytes(include_fingerprints=False))

    with caplog.at_level("WARNING", logger="greenlight"):
        data = memory.bounded_bytes(without_fingerprints - 1, name="o/r")

    restored = ScanMemory.from_bytes(data)
    assert len(data) < len(whole)
    assert restored.fingerprints() == {}
    assert not restored.base_accepted(1, (f"{1:040x}", "main", "head-1"))
    assert restored.backing == memory.backing
    assert "Scan memory of o/r" in caplog.text
    assert "without its kept fingerprints and accepted bases" in caplog.text
    # The running tick keeps its caches: only the encoding drops them.
    assert memory.to_bytes() == whole
    assert memory.base_accepted(1, (f"{1:040x}", "main", "head-1"))


def test_bounded_bytes_under_the_limit_drops_nothing(caplog):
    memory = _backed()

    with caplog.at_level("WARNING", logger="greenlight"):
        data = memory.bounded_bytes(10**9, name="o/r")

    assert data == memory.to_bytes()
    assert caplog.text == ""
