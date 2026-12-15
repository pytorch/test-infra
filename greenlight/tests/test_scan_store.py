from __future__ import annotations

import logging
import sys
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

import boto3
import pytest
from botocore.stub import Stubber  # type: ignore[import-untyped]

from greenlight.scan_store import (
    LEASE_TTL_SECONDS,
    MEMORY_MAX_AGE_SECONDS,
    DiscoveryRecord,
    DynamoScanStore,
    EligibilityRecord,
    Lease,
    MemoryScanStore,
    ScanStore,
    StackFallbackRecord,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

_TABLE = "greenlight-state"
_NOW = 1_765_300_000.0
_REPO = "pytorch/pytorch"


def _key(pk: str) -> dict[str, Any]:
    return {"pk": {"S": pk}}


def _get_params(pk: str) -> dict[str, Any]:
    return {"TableName": _TABLE, "Key": _key(pk), "ConsistentRead": True}


def _batch_params(keys: list[str]) -> dict[str, Any]:
    return {"RequestItems": {_TABLE: {"Keys": [_key(k) for k in keys], "ConsistentRead": True}}}


def _lease_item(repo: str, expires_at: float, last_started: float) -> dict[str, Any]:
    return {
        "pk": {"S": f"lease#{repo}"},
        "lease_owner": {"S": "w"},
        "expires_at": {"N": str(expires_at)},
        "last_started": {"N": str(last_started)},
    }


@pytest.fixture
def stubbed() -> Iterator[tuple[DynamoScanStore, Stubber]]:
    client = boto3.client("dynamodb", region_name="us-east-1", aws_access_key_id="k", aws_secret_access_key="s")
    with Stubber(client) as stubber:
        yield DynamoScanStore(_TABLE, client=client), stubber
        stubber.assert_no_pending_responses()


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    recorded: list[float] = []
    monkeypatch.setattr("greenlight.scan_store.time.sleep", recorded.append)
    return recorded


def _conditional_failure(stubber: Stubber, operation: str) -> None:
    stubber.add_client_error(operation, service_error_code="ConditionalCheckFailedException", http_status_code=400)


def test_default_client_is_bounded_and_in_us_east_1(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_boto3 = MagicMock()
    monkeypatch.setitem(sys.modules, "boto3", fake_boto3)

    DynamoScanStore(_TABLE)

    args, kwargs = fake_boto3.client.call_args
    assert args == ("dynamodb",)
    assert kwargs["region_name"] == "us-east-1"
    config = kwargs["config"]
    assert (config.connect_timeout, config.read_timeout) == (5, 10)
    assert config.retries == {"max_attempts": 3, "mode": "standard"}


def test_latch_reads_zero_when_absent_and_the_stored_until_otherwise(stubbed):
    store, stubber = stubbed
    stubber.add_response("get_item", {}, _get_params("latch#rate_limit"))
    stubber.add_response(
        "get_item",
        {"Item": {**_key("latch#rate_limit"), "until": {"N": "1765300900.5"}}},
        _get_params("latch#rate_limit"),
    )

    assert store.tripped_until() == 0.0
    assert store.tripped_until() == 1765300900.5


def test_trip_only_extends_the_stored_latch(stubbed):
    store, stubber = stubbed
    expected = {
        "TableName": _TABLE,
        "Item": {**_key("latch#rate_limit"), "until": {"N": "1765300900.0"}},
        "ConditionExpression": "attribute_not_exists(pk) OR #until < :until",
        "ExpressionAttributeValues": {":until": {"N": "1765300900.0"}},
        "ExpressionAttributeNames": {"#until": "until"},
    }
    stubber.add_response("put_item", {}, expected)
    _conditional_failure(stubber, "put_item")

    store.trip(1765300900.0)
    store.trip(1765300900.0)


@pytest.mark.parametrize(
    ("operation", "call"),
    [
        ("put_item", lambda store: store.trip(1.0)),
        ("put_item", lambda store: store.acquire_lease(_REPO, "w", now=_NOW, duration=60.0)),
        ("update_item", lambda store: store.release_lease(_REPO, "w")),
    ],
    ids=["trip", "acquire_lease", "release_lease"],
)
def test_errors_other_than_a_failed_condition_propagate(stubbed, operation, call):
    store, stubber = stubbed
    stubber.add_client_error(operation, service_error_code="ProvisionedThroughputExceededException")

    with pytest.raises(store._client.exceptions.ProvisionedThroughputExceededException):
        call(store)


def test_acquire_lease_writes_a_conditional_put(stubbed):
    store, stubber = stubbed
    expected = {
        "TableName": _TABLE,
        "Item": {
            **_key("lease#pytorch/pytorch"),
            "lease_owner": {"S": "req-1"},
            "expires_at": {"N": str(_NOW + 240.0)},
            "last_started": {"N": str(_NOW)},
            "ttl": {"N": str(int(_NOW) + LEASE_TTL_SECONDS)},
        },
        "ConditionExpression": "attribute_not_exists(pk) OR expires_at <= :now OR lease_owner = :owner",
        "ExpressionAttributeValues": {":now": {"N": str(_NOW)}, ":owner": {"S": "req-1"}},
    }
    stubber.add_response("put_item", {}, expected)
    _conditional_failure(stubber, "put_item")

    assert store.acquire_lease(_REPO, "req-1", now=_NOW, duration=240.0)
    assert not store.acquire_lease(_REPO, "req-1", now=_NOW, duration=240.0)


def test_release_lease_zeroes_expiry_only_for_its_owner(stubbed, caplog):
    store, stubber = stubbed
    expected = {
        "TableName": _TABLE,
        "Key": _key("lease#pytorch/pytorch"),
        "UpdateExpression": "SET expires_at = :zero",
        "ConditionExpression": "lease_owner = :owner",
        "ExpressionAttributeValues": {":zero": {"N": "0"}, ":owner": {"S": "req-1"}},
    }
    stubber.add_response("update_item", {}, expected)
    _conditional_failure(stubber, "update_item")

    with caplog.at_level(logging.WARNING, logger="greenlight.scan_store"):
        store.release_lease(_REPO, "req-1")
        assert not caplog.records
        store.release_lease(_REPO, "req-1")

    assert "pytorch/pytorch" in caplog.text
    assert "req-1" in caplog.text


def test_leases_of_no_repos_reads_nothing(stubbed):
    store, _stubber = stubbed

    assert store.leases([]) == {}


def test_leases_dedupe_and_leave_missing_repos_out(stubbed):
    store, stubber = stubbed
    stubber.add_response(
        "batch_get_item",
        {"Responses": {_TABLE: [_lease_item("a/one", 0.0, 50.0)]}},
        _batch_params(["lease#a/one", "lease#a/two"]),
    )

    assert store.leases(["a/one", "a/two", "a/one"]) == {"a/one": Lease(0.0, 50.0)}


def test_leases_chunk_at_one_hundred_keys(stubbed):
    store, stubber = stubbed
    repos = [f"o/r{i}" for i in range(150)]
    stubber.add_response(
        "batch_get_item",
        {"Responses": {_TABLE: [_lease_item("o/r0", 1.0, 2.0)]}},
        _batch_params([f"lease#{r}" for r in repos[:100]]),
    )
    stubber.add_response(
        "batch_get_item",
        {"Responses": {_TABLE: [_lease_item("o/r149", 3.0, 4.0)]}},
        _batch_params([f"lease#{r}" for r in repos[100:]]),
    )

    assert store.leases(repos) == {"o/r0": Lease(1.0, 2.0), "o/r149": Lease(3.0, 4.0)}


def test_leases_retry_unprocessed_keys_with_backoff(stubbed, sleeps):
    store, stubber = stubbed
    unprocessed = {_TABLE: {"Keys": [_key("lease#a/two")], "ConsistentRead": True}}
    stubber.add_response(
        "batch_get_item",
        {"Responses": {_TABLE: [_lease_item("a/one", 1.0, 2.0)]}, "UnprocessedKeys": unprocessed},
        _batch_params(["lease#a/one", "lease#a/two"]),
    )
    stubber.add_response("batch_get_item", {"UnprocessedKeys": unprocessed}, {"RequestItems": unprocessed})
    stubber.add_response(
        "batch_get_item",
        {"Responses": {_TABLE: [_lease_item("a/two", 3.0, 4.0)]}, "UnprocessedKeys": {}},
        {"RequestItems": unprocessed},
    )

    assert store.leases(["a/one", "a/two"]) == {"a/one": Lease(1.0, 2.0), "a/two": Lease(3.0, 4.0)}
    assert sleeps == [0.1, 0.2]


def test_leases_raise_when_keys_stay_unprocessed(stubbed, sleeps):
    store, stubber = stubbed
    unprocessed = {_TABLE: {"Keys": [_key("lease#a/one")], "ConsistentRead": True}}
    stubber.add_response("batch_get_item", {"UnprocessedKeys": unprocessed}, _batch_params(["lease#a/one"]))
    for _ in range(4):
        stubber.add_response("batch_get_item", {"UnprocessedKeys": unprocessed}, {"RequestItems": unprocessed})

    with pytest.raises(RuntimeError, match="1 lease keys unprocessed after 5 attempts"):
        store.leases(["a/one"])
    assert sleeps == [0.1, 0.2, 0.4, 0.8]


def test_save_memory_stamps_saved_at_and_an_hour_of_ttl(stubbed):
    store, stubber = stubbed
    item = {
        **_key("memory#pytorch/pytorch"),
        "data": {"B": b"\x00blob"},
        "saved_at": {"N": str(_NOW)},
        "ttl": {"N": str(int(_NOW + MEMORY_MAX_AGE_SECONDS))},
    }
    stubber.add_response("put_item", {}, {"TableName": _TABLE, "Item": item})
    stubber.add_response("get_item", {"Item": item}, _get_params("memory#pytorch/pytorch"))
    stubber.add_response("get_item", {}, _get_params("memory#pytorch/pytorch"))

    store.save_memory(_REPO, b"\x00blob", now=_NOW)
    assert store.load_memory(_REPO, now=_NOW + 10) == b"\x00blob"
    assert store.load_memory(_REPO, now=_NOW + 10) is None


def test_the_stack_fallback_round_trips_with_an_hour_of_ttl_past_until(stubbed):
    store, stubber = stubbed
    item = {
        **_key("latch#stack_fallback"),
        "method": {"S": "head_list"},
        "until": {"N": str(_NOW + 10800.5)},
        "ttl": {"N": str(int(_NOW + 10800.5) + 3600)},
    }
    put = {
        "TableName": _TABLE,
        "Item": item,
        "ConditionExpression": "attribute_not_exists(pk) OR #until < :until",
        "ExpressionAttributeValues": {":until": {"N": str(_NOW + 10800.5)}},
        "ExpressionAttributeNames": {"#until": "until"},
    }
    stubber.add_response("get_item", {}, _get_params("latch#stack_fallback"))
    stubber.add_response("put_item", {}, put)
    stubber.add_response("get_item", {"Item": item}, _get_params("latch#stack_fallback"))
    _conditional_failure(stubber, "put_item")

    assert store.load_stack_fallback() is None
    store.save_stack_fallback(StackFallbackRecord("head_list", _NOW + 10800.5))
    assert store.load_stack_fallback() == StackFallbackRecord("head_list", _NOW + 10800.5)
    # A record holding until no later than the stored one loses the conditional write, silently.
    store.save_stack_fallback(StackFallbackRecord("graphql", _NOW + 10800.5))


def test_a_stored_stack_fallback_of_an_unknown_method_is_ignored(stubbed, caplog):
    store, stubber = stubbed
    item = {**_key("latch#stack_fallback"), "method": {"S": "native"}, "until": {"N": str(_NOW)}}
    stubber.add_response("get_item", {"Item": item}, _get_params("latch#stack_fallback"))

    with caplog.at_level(logging.WARNING, logger="greenlight.scan_store"):
        assert store.load_stack_fallback() is None
    assert "unknown method 'native'" in caplog.text


def test_eligibility_is_written_with_a_week_of_ttl_from_fetched_at(stubbed):
    store, stubber = stubbed
    record = EligibilityRecord("write_permission", "maintain", _NOW - 30.5, b"snap")
    item = {
        **_key("eligibility#pytorch/pytorch"),
        "eligibility": {"S": "write_permission"},
        "minimum_role": {"S": "maintain"},
        "fetched_at": {"N": str(_NOW - 30.5)},
        "data": {"B": b"snap"},
        "ttl": {"N": str(int(_NOW - 30.5) + 7 * 86400)},
    }
    stubber.add_response("put_item", {}, {"TableName": _TABLE, "Item": item})
    stubber.add_response("get_item", {"Item": item}, _get_params("eligibility#pytorch/pytorch"))
    stubber.add_response("get_item", {}, _get_params("eligibility#pytorch/pytorch"))

    store.save_eligibility(_REPO, record)
    assert store.load_eligibility(_REPO) == record
    assert store.load_eligibility(_REPO) is None


def test_discovery_round_trips_through_its_item(stubbed):
    store, stubber = stubbed
    record = DiscoveryRecord(("pytorch/pytorch", "pytorch/vision"), _NOW, b"\x80probes")
    item = {
        **_key("discovery#repos"),
        "repos": {"L": [{"S": "pytorch/pytorch"}, {"S": "pytorch/vision"}]},
        "fetched_at": {"N": str(_NOW)},
        "probes": {"B": b"\x80probes"},
    }
    stubber.add_response("put_item", {}, {"TableName": _TABLE, "Item": item})
    stubber.add_response("get_item", {"Item": item}, _get_params("discovery#repos"))
    stubber.add_response("get_item", {}, _get_params("discovery#repos"))

    store.save_discovery(record)
    assert store.load_discovery() == record
    assert store.load_discovery() is None


def _dynamo_memory_at(stubbed: tuple[DynamoScanStore, Stubber], saved_at: float, now: float) -> bytes | None:
    store, stubber = stubbed
    item = {**_key("memory#pytorch/pytorch"), "data": {"B": b"m"}, "saved_at": {"N": str(saved_at)}}
    stubber.add_response("get_item", {"Item": item}, _get_params("memory#pytorch/pytorch"))
    loaded: bytes | None = store.load_memory(_REPO, now=now)
    return loaded


def _memory_memory_at(_stubbed: object, saved_at: float, now: float) -> bytes | None:
    store = MemoryScanStore(clock=lambda: 0.0)
    store.save_memory(_REPO, b"m", now=saved_at)
    return store.load_memory(_REPO, now=now)


@pytest.mark.parametrize("load", [_dynamo_memory_at, _memory_memory_at], ids=["dynamo", "memory"])
@pytest.mark.parametrize(
    ("offset", "usable", "warning"),
    [
        (0.0, True, None),
        (-MEMORY_MAX_AGE_SECONDS, True, None),
        (-MEMORY_MAX_AGE_SECONDS - 1, False, "3601s old"),
        (60.0, True, None),
        (61.0, False, "61s in the future"),
    ],
)
def test_stored_memory_staleness_is_the_same_in_both_stores(stubbed, caplog, load, offset, usable, warning):
    with caplog.at_level(logging.WARNING, logger="greenlight.scan_store"):
        loaded = load(stubbed, _NOW + offset, _NOW)

    assert loaded == (b"m" if usable else None)
    if warning is None:
        assert not caplog.records
    else:
        assert "pytorch/pytorch" in caplog.text
        assert warning in caplog.text


@pytest.mark.parametrize(
    "store", [MemoryScanStore(), DynamoScanStore(_TABLE, client=MagicMock())], ids=["memory", "dynamo"]
)
@pytest.mark.parametrize(
    "call",
    [
        lambda s: s.leases(["bad"]),
        lambda s: s.acquire_lease("a/../b", "w", now=_NOW, duration=1.0),
        lambda s: s.release_lease("../x", "w"),
        lambda s: s.load_memory("nope", now=_NOW),
        lambda s: s.save_memory("x/y/z", b"", now=_NOW),
        lambda s: s.load_eligibility(""),
        lambda s: s.save_eligibility("a b/c", EligibilityRecord("e", "r", _NOW, b"")),
    ],
)
def test_invalid_repo_names_never_reach_a_key(store, call):
    with pytest.raises(ValueError, match="invalid repository"):
        call(store)


def test_both_stores_satisfy_the_protocol() -> None:
    stores: list[ScanStore] = [MemoryScanStore(), DynamoScanStore(_TABLE, client=MagicMock())]

    assert len(stores) == 2


def test_memory_latch_only_extends():
    store = MemoryScanStore()
    assert store.tripped_until() == 0.0

    store.trip(200.0)
    store.trip(100.0)

    assert store.tripped_until() == 200.0


def test_memory_lease_is_single_flight_until_it_expires():
    store = MemoryScanStore(clock=lambda: _NOW)

    assert store.acquire_lease(_REPO, "a", now=_NOW, duration=60.0)
    assert not store.acquire_lease(_REPO, "b", now=_NOW + 59.0, duration=60.0)
    assert store.acquire_lease(_REPO, "a", now=_NOW + 1.0, duration=60.0)
    assert store.acquire_lease(_REPO, "b", now=_NOW + 61.0, duration=60.0)
    assert store.leases([_REPO, "a/free"]) == {_REPO: Lease(_NOW + 121.0, _NOW + 61.0)}


def test_memory_release_frees_the_lease_and_keeps_last_started():
    store = MemoryScanStore(clock=lambda: _NOW)
    store.acquire_lease(_REPO, "a", now=_NOW, duration=60.0)

    store.release_lease(_REPO, "a")

    assert store.leases([_REPO]) == {_REPO: Lease(0.0, _NOW)}
    assert store.acquire_lease(_REPO, "b", now=_NOW + 1.0, duration=60.0)


def test_memory_release_by_another_owner_or_of_no_lease_warns_and_changes_nothing(caplog):
    store = MemoryScanStore(clock=lambda: _NOW)
    store.acquire_lease(_REPO, "b", now=_NOW, duration=60.0)

    with caplog.at_level(logging.WARNING, logger="greenlight.scan_store"):
        store.release_lease(_REPO, "a")
        store.release_lease("a/never", "a")

    assert len(caplog.records) == 2
    assert store.leases([_REPO]) == {_REPO: Lease(_NOW + 60.0, _NOW)}


def test_memory_items_past_their_ttl_read_as_absent():
    clock = [_NOW]
    store = MemoryScanStore(clock=lambda: clock[0])
    store.acquire_lease(_REPO, "a", now=_NOW, duration=60.0)
    store.save_memory(_REPO, b"m", now=_NOW)
    store.save_eligibility(_REPO, EligibilityRecord("e", "r", _NOW, b"d"))

    clock[0] = _NOW + MEMORY_MAX_AGE_SECONDS + 1
    assert store.load_memory(_REPO, now=_NOW) is None
    assert store.leases([_REPO]) == {_REPO: Lease(_NOW + 60.0, _NOW)}

    clock[0] = _NOW + LEASE_TTL_SECONDS + 1
    assert store.leases([_REPO]) == {}
    assert store.load_eligibility(_REPO) is None
    assert store.acquire_lease(_REPO, "b", now=_NOW, duration=60.0)


def test_memory_round_trips_its_records():
    store = MemoryScanStore(clock=lambda: _NOW)
    discovery = DiscoveryRecord(("a/b",), _NOW, b"p")
    eligibility = EligibilityRecord("merge_rules", "write", _NOW, b"d")
    assert store.load_discovery() is None
    assert store.load_eligibility(_REPO) is None
    assert store.load_memory(_REPO, now=_NOW) is None
    assert store.load_stack_fallback() is None
    store.save_stack_fallback(StackFallbackRecord("graphql", _NOW + 5))
    assert store.load_stack_fallback() == StackFallbackRecord("graphql", _NOW + 5)
    store.save_stack_fallback(StackFallbackRecord("head_list", _NOW + 4))
    assert store.load_stack_fallback() == StackFallbackRecord("graphql", _NOW + 5)
    store.save_stack_fallback(StackFallbackRecord("head_list", _NOW + 6))
    assert store.load_stack_fallback() == StackFallbackRecord("head_list", _NOW + 6)

    store.save_discovery(discovery)
    store.save_eligibility(_REPO, eligibility)
    store.save_memory(_REPO, b"m", now=_NOW)

    assert store.load_discovery() == discovery
    assert store.load_eligibility(_REPO) == eligibility
    assert store.load_memory(_REPO, now=_NOW) == b"m"
