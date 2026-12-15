"""Cross-tick scan state shared by the planner and its per-repo workers: one DynamoDB table.

Every item is keyed on ``pk`` alone: the shared GitHub rate-limit latch, the native-stack lookup's
sticky fallback (``stack_lookup``), one lease per repo, the configured-repo discovery cache, and each
repo's serialized scan memory and eligibility snapshot.
``DynamoScanStore`` talks to the table; ``MemoryScanStore`` keeps the same rules in process.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, Protocol

from greenlight.constants import validate_repo

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

logger = logging.getLogger(__name__)

AWS_REGION = "us-east-1"

MEMORY_MAX_AGE_SECONDS = 3600.0
LEASE_TTL_SECONDS = 7 * 86400
ELIGIBILITY_TTL_SECONDS = 7 * 86400
# A memory saved by a host whose clock runs ahead still loads within this margin.
MEMORY_CLOCK_SKEW_SECONDS = 60.0

_LATCH_PK = "latch#rate_limit"
_STACK_FALLBACK_PK = "latch#stack_fallback"
# Kept an hour past ``until`` so a load near expiry still finds it; readers compare ``until`` to now.
_STACK_FALLBACK_TTL_MARGIN_SECONDS = 3600
_DISCOVERY_PK = "discovery#repos"
_LEASE_PREFIX = "lease#"
_MEMORY_PREFIX = "memory#"
_ELIGIBILITY_PREFIX = "eligibility#"

_BATCH_GET_LIMIT = 100
_BATCH_GET_ATTEMPTS = 5
_BATCH_GET_BACKOFF_SECONDS = 0.1

_Item = dict[str, dict[str, Any]]


class Lease(NamedTuple):
    expires_at: float
    last_started: float


class DiscoveryRecord(NamedTuple):
    repos: tuple[str, ...]
    fetched_at: float
    probes: bytes


class EligibilityRecord(NamedTuple):
    eligibility: str
    minimum_role: str
    fetched_at: float
    data: bytes


StackFallbackMethod = Literal["graphql", "head_list"]


class StackFallbackRecord(NamedTuple):
    """The native-stack lookup method every scan uses until ``until`` (epoch seconds)."""

    method: StackFallbackMethod
    until: float


class ScanStore(Protocol):
    def tripped_until(self) -> float: ...
    def trip(self, until: float) -> None: ...
    def load_stack_fallback(self) -> StackFallbackRecord | None: ...
    def save_stack_fallback(self, record: StackFallbackRecord) -> None: ...
    def leases(self, repos: Sequence[str]) -> dict[str, Lease]: ...
    def acquire_lease(self, repo: str, owner: str, *, now: float, duration: float) -> bool: ...
    def release_lease(self, repo: str, owner: str) -> None: ...
    def load_discovery(self) -> DiscoveryRecord | None: ...
    def save_discovery(self, record: DiscoveryRecord) -> None: ...
    def load_memory(self, repo: str, *, now: float) -> bytes | None: ...
    def save_memory(self, repo: str, data: bytes, *, now: float) -> None: ...
    def load_eligibility(self, repo: str) -> EligibilityRecord | None: ...
    def save_eligibility(self, repo: str, record: EligibilityRecord) -> None: ...


def _repo_key(prefix: str, repo: str) -> str:
    return prefix + validate_repo(repo)


def _lease_ttl(now: float) -> int:
    return int(now) + LEASE_TTL_SECONDS


def _memory_ttl(now: float) -> int:
    return int(now + MEMORY_MAX_AGE_SECONDS)


def _eligibility_ttl(record: EligibilityRecord) -> int:
    return int(record.fetched_at) + ELIGIBILITY_TTL_SECONDS


def _memory_usable(repo: str, saved_at: float, now: float) -> bool:
    age = now - saved_at
    if saved_at > now + MEMORY_CLOCK_SKEW_SECONDS:
        logger.warning("Ignoring stored scan memory for %s: saved %.0fs in the future", repo, -age)
        return False
    if age > MEMORY_MAX_AGE_SECONDS:
        logger.warning("Ignoring stored scan memory for %s: %.0fs old", repo, age)
        return False
    return True


def _warn_lost_lease(repo: str, owner: str) -> None:
    logger.warning("Lease on %s is no longer held by %s; another worker took it over after it expired", repo, owner)


def _unique(repos: Sequence[str]) -> list[str]:
    return list(dict.fromkeys(validate_repo(repo) for repo in repos))


def _n(value: float) -> dict[str, str]:
    return {"N": str(value)}


def _s(value: str) -> dict[str, str]:
    return {"S": value}


def _pk(pk: str) -> _Item:
    return {"pk": _s(pk)}


class DynamoScanStore:
    """``ScanStore`` over the low-level DynamoDB client; every read is strongly consistent."""

    def __init__(self, table_name: str, *, client: Any | None = None) -> None:
        self._table = table_name
        if client is None:
            import boto3  # lazy: keeps this module importable without the AWS SDK
            from botocore.config import Config

            config = Config(connect_timeout=5, read_timeout=10, retries={"max_attempts": 3, "mode": "standard"})
            client = boto3.client("dynamodb", region_name=AWS_REGION, config=config)
        self._client = client

    def _get(self, pk: str) -> _Item | None:
        response = self._client.get_item(TableName=self._table, Key=_pk(pk), ConsistentRead=True)
        item: _Item | None = response.get("Item")
        return item

    def _put_if(self, item: _Item, condition: str, values: _Item, names: dict[str, str] | None = None) -> bool:
        request: dict[str, Any] = {
            "TableName": self._table,
            "Item": item,
            "ConditionExpression": condition,
            "ExpressionAttributeValues": values,
        }
        if names:
            request["ExpressionAttributeNames"] = names
        try:
            self._client.put_item(**request)
        except self._client.exceptions.ConditionalCheckFailedException:
            return False
        return True

    def tripped_until(self) -> float:
        item = self._get(_LATCH_PK)
        return 0.0 if item is None else float(item["until"]["N"])

    def trip(self, until: float) -> None:
        self._put_if(
            {**_pk(_LATCH_PK), "until": _n(until)},
            "attribute_not_exists(pk) OR #until < :until",
            {":until": _n(until)},
            {"#until": "until"},
        )

    def load_stack_fallback(self) -> StackFallbackRecord | None:
        item = self._get(_STACK_FALLBACK_PK)
        if item is None:
            return None
        method: str = item["method"]["S"]
        match method:
            case "graphql" | "head_list":
                return StackFallbackRecord(method, float(item["until"]["N"]))
            case _:
                logger.warning("Ignoring the stored native-stack fallback: unknown method %r", method)
                return None

    def save_stack_fallback(self, record: StackFallbackRecord) -> None:
        item = {
            **_pk(_STACK_FALLBACK_PK),
            "method": _s(record.method),
            "until": _n(record.until),
            "ttl": _n(int(record.until) + _STACK_FALLBACK_TTL_MARGIN_SECONDS),
        }
        self._put_if(
            item, "attribute_not_exists(pk) OR #until < :until", {":until": _n(record.until)}, {"#until": "until"}
        )

    def leases(self, repos: Sequence[str]) -> dict[str, Lease]:
        unique = _unique(repos)
        found: dict[str, Lease] = {}
        for start in range(0, len(unique), _BATCH_GET_LIMIT):
            keys = [_pk(_LEASE_PREFIX + repo) for repo in unique[start : start + _BATCH_GET_LIMIT]]
            for item in self._batch_get(keys):
                found[item["pk"]["S"].removeprefix(_LEASE_PREFIX)] = Lease(
                    float(item["expires_at"]["N"]), float(item["last_started"]["N"])
                )
        return found

    def _batch_get(self, keys: list[_Item]) -> list[_Item]:
        items: list[_Item] = []
        pending: dict[str, Any] = {self._table: {"Keys": keys, "ConsistentRead": True}}
        for attempt in range(_BATCH_GET_ATTEMPTS):
            if attempt:
                time.sleep(_BATCH_GET_BACKOFF_SECONDS * 2 ** (attempt - 1))
            response = self._client.batch_get_item(RequestItems=pending)
            items.extend(response.get("Responses", {}).get(self._table, []))
            pending = response.get("UnprocessedKeys") or {}
            if not pending:
                return items
        left = len(pending[self._table]["Keys"])
        raise RuntimeError(f"DynamoDB left {left} lease keys unprocessed after {_BATCH_GET_ATTEMPTS} attempts")

    def acquire_lease(self, repo: str, owner: str, *, now: float, duration: float) -> bool:
        item = {
            **_pk(_repo_key(_LEASE_PREFIX, repo)),
            "lease_owner": _s(owner),
            "expires_at": _n(now + duration),
            "last_started": _n(now),
            "ttl": _n(_lease_ttl(now)),
        }
        return self._put_if(
            item,
            "attribute_not_exists(pk) OR expires_at <= :now OR lease_owner = :owner",
            {":now": _n(now), ":owner": _s(owner)},
        )

    def release_lease(self, repo: str, owner: str) -> None:
        key = _pk(_repo_key(_LEASE_PREFIX, repo))
        try:
            self._client.update_item(
                TableName=self._table,
                Key=key,
                UpdateExpression="SET expires_at = :zero",
                ConditionExpression="lease_owner = :owner",
                ExpressionAttributeValues={":zero": _n(0), ":owner": _s(owner)},
            )
        except self._client.exceptions.ConditionalCheckFailedException:
            _warn_lost_lease(repo, owner)

    def load_discovery(self) -> DiscoveryRecord | None:
        item = self._get(_DISCOVERY_PK)
        if item is None:
            return None
        return DiscoveryRecord(
            repos=tuple(entry["S"] for entry in item["repos"]["L"]),
            fetched_at=float(item["fetched_at"]["N"]),
            probes=item["probes"]["B"],
        )

    def save_discovery(self, record: DiscoveryRecord) -> None:
        item = {
            **_pk(_DISCOVERY_PK),
            "repos": {"L": [_s(repo) for repo in record.repos]},
            "fetched_at": _n(record.fetched_at),
            "probes": {"B": record.probes},
        }
        self._client.put_item(TableName=self._table, Item=item)

    def load_memory(self, repo: str, *, now: float) -> bytes | None:
        item = self._get(_repo_key(_MEMORY_PREFIX, repo))
        if item is None or not _memory_usable(repo, float(item["saved_at"]["N"]), now):
            return None
        data: bytes = item["data"]["B"]
        return data

    def save_memory(self, repo: str, data: bytes, *, now: float) -> None:
        item = {
            **_pk(_repo_key(_MEMORY_PREFIX, repo)),
            "data": {"B": data},
            "saved_at": _n(now),
            "ttl": _n(_memory_ttl(now)),
        }
        self._client.put_item(TableName=self._table, Item=item)

    def load_eligibility(self, repo: str) -> EligibilityRecord | None:
        item = self._get(_repo_key(_ELIGIBILITY_PREFIX, repo))
        if item is None:
            return None
        return EligibilityRecord(
            eligibility=item["eligibility"]["S"],
            minimum_role=item["minimum_role"]["S"],
            fetched_at=float(item["fetched_at"]["N"]),
            data=item["data"]["B"],
        )

    def save_eligibility(self, repo: str, record: EligibilityRecord) -> None:
        item = {
            **_pk(_repo_key(_ELIGIBILITY_PREFIX, repo)),
            "eligibility": _s(record.eligibility),
            "minimum_role": _s(record.minimum_role),
            "fetched_at": _n(record.fetched_at),
            "data": {"B": record.data},
            "ttl": _n(_eligibility_ttl(record)),
        }
        self._client.put_item(TableName=self._table, Item=item)


@dataclass(slots=True)
class _HeldLease:
    owner: str
    expires_at: float
    last_started: float
    ttl: int


class MemoryScanStore:
    """In-process ``ScanStore`` with the table's rules; ``clock`` drives expiry of items past their ``ttl``."""

    def __init__(self, *, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._until = 0.0
        self._stack_fallback: StackFallbackRecord | None = None
        self._leases: dict[str, _HeldLease] = {}
        self._discovery: DiscoveryRecord | None = None
        self._memory: dict[str, tuple[bytes, float, int]] = {}
        self._eligibility: dict[str, tuple[EligibilityRecord, int]] = {}

    def _live(self, ttl: int) -> bool:
        return ttl >= self._clock()

    def tripped_until(self) -> float:
        return self._until

    def trip(self, until: float) -> None:
        self._until = max(self._until, until)

    def load_stack_fallback(self) -> StackFallbackRecord | None:
        return self._stack_fallback

    def save_stack_fallback(self, record: StackFallbackRecord) -> None:
        if self._stack_fallback is None or self._stack_fallback.until < record.until:
            self._stack_fallback = record

    def leases(self, repos: Sequence[str]) -> dict[str, Lease]:
        found: dict[str, Lease] = {}
        for repo in _unique(repos):
            held = self._leases.get(repo)
            if held is not None and self._live(held.ttl):
                found[repo] = Lease(held.expires_at, held.last_started)
        return found

    def acquire_lease(self, repo: str, owner: str, *, now: float, duration: float) -> bool:
        held = self._leases.get(validate_repo(repo))
        if held is not None and self._live(held.ttl) and held.expires_at > now and held.owner != owner:
            return False
        self._leases[repo] = _HeldLease(owner, now + duration, now, _lease_ttl(now))
        return True

    def release_lease(self, repo: str, owner: str) -> None:
        held = self._leases.get(validate_repo(repo))
        if held is None or not self._live(held.ttl) or held.owner != owner:
            _warn_lost_lease(repo, owner)
            return
        held.expires_at = 0.0

    def load_discovery(self) -> DiscoveryRecord | None:
        return self._discovery

    def save_discovery(self, record: DiscoveryRecord) -> None:
        self._discovery = record

    def load_memory(self, repo: str, *, now: float) -> bytes | None:
        stored = self._memory.get(validate_repo(repo))
        if stored is None or not self._live(stored[2]):
            return None
        data, saved_at, _ttl = stored
        return data if _memory_usable(repo, saved_at, now) else None

    def save_memory(self, repo: str, data: bytes, *, now: float) -> None:
        self._memory[validate_repo(repo)] = (data, now, _memory_ttl(now))

    def load_eligibility(self, repo: str) -> EligibilityRecord | None:
        stored = self._eligibility.get(validate_repo(repo))
        return stored[0] if stored is not None and self._live(stored[1]) else None

    def save_eligibility(self, repo: str, record: EligibilityRecord) -> None:
        self._eligibility[validate_repo(repo)] = (record, _eligibility_ttl(record))
