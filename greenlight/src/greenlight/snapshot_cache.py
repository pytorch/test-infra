"""A lazy, TTL-bounded snapshot of something read from GitHub, with a per-failure stale policy.

Each repo's eligibility source (its merge_rules.yaml or write_permission collaborator list) is read
through one of these. A snapshot is fetched on first use and again once ``ttl_seconds`` have passed,
measured on the wall clock: a monotonic clock may not advance while Lambda freezes the execution
environment between invocations. Each fetch builds its own client from the builder passed to
``snapshot`` (tokens change between ticks) and closes it as soon as the fetch returns.

A failed refresh is judged by its class:

- a rate limit is re-raised, never served stale: the scan must stop on a throttled token;
- ``IterationTimeout`` is re-raised: it is the scan's control signal, not a refresh failure;
- a transient failure (a GitHub 5xx, a connection, timeout or retry error that is not a rate limit,
  any other ``OSError``) serves the last good snapshot while it is younger than
  ``max_stale_seconds``;
- anything else (a parse or shape error, a 404, a 403 that is not a rate limit) means the source is
  broken or missing, and propagates at once.

With nothing to serve, the failure propagates. Not thread-safe: it is read from the main thread, and
the immutable snapshot is what fans out.

``seed`` and ``state`` let a caller carry a snapshot and its fetch time between processes;
``serialize_merge_rules`` and ``deserialize_merge_rules`` encode a merge-rules snapshot for that.
"""

from __future__ import annotations

import gzip
import json
import logging
import time
from typing import TYPE_CHECKING

from greenlight import github_client, merge_authz
from greenlight.guards import IterationTimeout

if TYPE_CHECKING:
    from collections.abc import Callable

logger = logging.getLogger(__name__)


def is_transient(exc: BaseException) -> bool:
    """A failure a retry may clear: a GitHub 5xx, a connection, timeout or retry error, any other ``OSError``.

    Rate limits are judged before this is asked. requests' exceptions are all ``OSError``s.
    """
    from github import GithubException
    from urllib3.exceptions import HTTPError as Urllib3Error

    if isinstance(exc, GithubException):
        status = getattr(exc, "status", None)
        return isinstance(status, int) and 500 <= status < 600
    return isinstance(exc, OSError | Urllib3Error)


class SnapshotCache[C, T]:
    """One cached ``fetch(client)`` result; ``snapshot(build_client)`` returns it, refreshing when due."""

    def __init__(
        self,
        fetch: Callable[[C], T],
        *,
        ttl_seconds: float,
        max_stale_seconds: float,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._fetch = fetch
        self._ttl_seconds = ttl_seconds
        self._max_stale_seconds = max_stale_seconds
        self._clock = clock
        self._cached: tuple[T, float] | None = None

    def snapshot(self, build_client: Callable[[], C]) -> T:
        cached = self._cached
        if cached is not None and 0 <= self._clock() - cached[1] < self._ttl_seconds:
            return cached[0]
        client = build_client()
        try:
            result = self._fetch(client)
        except IterationTimeout:
            raise
        except Exception as exc:
            if cached is None or github_client.is_rate_limit_error(exc):
                raise
            return self._serve_stale(exc, cached)
        finally:
            github_client.close_client(client)
        self._cached = (result, self._clock())
        return result

    def seed(self, value: T, fetched_at: float) -> None:
        """Hold ``value`` as if fetched at ``fetched_at`` (wall-clock seconds); TTL and stale rules apply as usual."""
        self._cached = (value, fetched_at)

    def state(self) -> tuple[T, float] | None:
        """The cached snapshot and when it was fetched, or None before the first fetch or seed."""
        return self._cached

    def _serve_stale(self, exc: Exception, cached: tuple[T, float]) -> T:
        age = self._clock() - cached[1]
        if not is_transient(exc) or not 0 <= age < self._max_stale_seconds:
            raise exc
        logger.warning(
            "refresh of %s failed (transient); serving the snapshot fetched %.0fs ago",
            getattr(self._fetch, "__name__", "snapshot"),
            age,
            exc_info=True,
        )
        return cached[0]


MERGE_RULES_FORMAT_VERSION = 1


def serialize_merge_rules(snapshot: merge_authz.MergeRulesSnapshot) -> bytes:
    """``snapshot`` as versioned gzip-compressed JSON: each rule's name, patterns, approvers and validity."""
    form = {
        "version": MERGE_RULES_FORMAT_VERSION,
        "authorized": sorted(snapshot.authorized),
        "rules": [[rule.name, list(rule.patterns), sorted(rule.approvers), rule.valid] for rule in snapshot.rules],
    }
    return gzip.compress(json.dumps(form, separators=(",", ":")).encode(), mtime=0)


def _strings(value: object, what: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"{what} must be an array of strings")
    return value


def _rule(value: object) -> merge_authz.MergeRule:
    """A stored rule, its matcher recompiled; an invalid one is rebuilt invalid, never recompiled.

    ``compile_rule`` would turn a rule stored invalid for a non-list ``patterns`` (kept as ``()``) into
    a valid rule that covers every file.
    """
    if not isinstance(value, list) or len(value) != 4:
        raise ValueError("a merge rule must be an array of 4")
    name, patterns, approvers, valid = value
    if not isinstance(name, str) or not isinstance(valid, bool):
        raise ValueError("a merge rule's name must be a string and its validity a boolean")
    rule_patterns = tuple(_strings(patterns, "patterns"))
    rule_approvers = frozenset(_strings(approvers, "approvers"))
    if not valid:
        return merge_authz.MergeRule(name, rule_patterns, rule_approvers, covers_all=False)
    rule = merge_authz.compile_rule(name, rule_patterns, rule_approvers)
    if not rule.valid:
        raise ValueError(f"merge rule {name!r} was stored valid but no longer compiles")
    return rule


def deserialize_merge_rules(data: bytes) -> merge_authz.MergeRulesSnapshot:
    """The snapshot ``serialize_merge_rules`` encoded. Raises ``ValueError`` on corrupt data or another version."""
    try:
        form = json.loads(gzip.decompress(data))
    except IterationTimeout:
        raise
    except Exception as exc:
        raise ValueError(f"not a gzip-compressed JSON merge rules snapshot: {exc}") from exc
    version = form.get("version") if isinstance(form, dict) else None
    if type(version) is not int or version != MERGE_RULES_FORMAT_VERSION:
        raise ValueError(f"unknown merge rules snapshot version {version!r}")
    authorized = frozenset(_strings(form.get("authorized"), "authorized"))
    if not authorized:
        raise ValueError("a merge rules snapshot must name at least one authorized login")
    rules = form.get("rules")
    if not isinstance(rules, list):
        raise ValueError("rules must be an array")
    return merge_authz.MergeRulesSnapshot(authorized, tuple(_rule(rule) for rule in rules))
