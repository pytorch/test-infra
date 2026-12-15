"""A GitHub rate-limit guard shared by every client built against one installation token.

Every repo's worker spends the same installation quota, so a rate limit one client sees must stop
the others until it resets. ``QuotaGuard`` wraps each client's ``Requester.requestJson``: it refuses
to send while the shared ``RateLimitLatch`` holds and trips the latch on a rate-limited response.
GraphQL draws on a primary quota of its own, so its exhaustion (``x-ratelimit-resource: graphql``
with ``x-ratelimit-remaining: 0`` and no ``Retry-After``) trips nothing: the REST quota every scan
needs is still there, and the GraphQL caller (``stack_lookup``) falls back to REST.
"""

from __future__ import annotations

import json
import logging
import math
import threading
import time
from typing import TYPE_CHECKING, Any, Protocol

from greenlight import github_client

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from github import Github
    from github.Requester import Requester

logger = logging.getLogger(__name__)

_RATELIMIT_RESET_HEADER = "x-ratelimit-reset"
_RATELIMIT_RESOURCE_HEADER = "x-ratelimit-resource"
_GRAPHQL_RESOURCE = "graphql"
_DEFAULT_LATCH_SECONDS: float = 120.0
_MAX_LATCH_SECONDS: float = 3600.0
_MIN_LATCH_SECONDS: float = 1.0


class RateLimitLatch(Protocol):
    def tripped_until(self) -> float:
        """Epoch seconds the latch holds until; a value at or before now means it is not tripped."""

    def trip(self, until: float) -> None:
        """Hold the latch until ``until``; never shortens a later hold already set."""


class RateLimitActiveError(Exception):
    """Raised instead of sending a GitHub request while the shared rate-limit latch holds."""

    def __init__(self, until: float) -> None:
        super().__init__(f"GitHub rate limit latched until {until:.0f}")
        self.until = until


def _non_negative(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        parsed = float(value)
    except ValueError:
        return None
    return parsed if math.isfinite(parsed) and parsed >= 0 else None


def parse_rate_limit_until(headers: Mapping[str, str] | None, now: float) -> float:
    """Epoch seconds a rate limit holds until: ``Retry-After``, else, once the primary quota is spent,
    ``x-ratelimit-reset``, else a default.

    A secondary limit also carries ``x-ratelimit-reset``, but that is the primary window's reset, up to
    an hour away, not when the secondary limit lifts. The result is clamped to between
    ``_MIN_LATCH_SECONDS`` and ``_MAX_LATCH_SECONDS`` from ``now``.
    """
    lowered = {key.lower(): value for key, value in (headers or {}).items()}
    retry_after = _non_negative(lowered.get(github_client.RETRY_AFTER_HEADER))
    spent = lowered.get(github_client.RATELIMIT_REMAINING_HEADER) == "0"
    reset = _non_negative(lowered.get(_RATELIMIT_RESET_HEADER)) if spent else None
    if retry_after is not None:
        until = now + retry_after
    elif reset is not None:
        until = reset
    else:
        until = now + _DEFAULT_LATCH_SECONDS
    return min(max(until, now + _MIN_LATCH_SECONDS), now + _MAX_LATCH_SECONDS)


def _graphql_quota_spent(headers: Mapping[str, str] | None) -> bool:
    """Whether a rate limit is GraphQL's primary quota running out, which leaves the REST quota untouched.

    A secondary limit (``Retry-After``, or quota left) is not keyed on one quota, so it is never this.
    """
    lowered = {key.lower(): value for key, value in (headers or {}).items()}
    return (
        lowered.get(_RATELIMIT_RESOURCE_HEADER, "").lower() == _GRAPHQL_RESOURCE
        and lowered.get(github_client.RATELIMIT_REMAINING_HEADER) == "0"
        and github_client.RETRY_AFTER_HEADER not in lowered
    )


def _is_rate_limited_response(status: int, headers: Mapping[str, str]) -> bool:
    if status == 429 or headers.get(github_client.RATELIMIT_REMAINING_HEADER) == "0":
        return True
    return status == 403 and github_client.RETRY_AFTER_HEADER in headers


def _error_output(body: str) -> dict[str, Any]:
    try:
        parsed = json.loads(body) if body else None
    except ValueError:
        return {} if body.startswith(("{", "[")) else {"data": body}
    return parsed if isinstance(parsed, dict) else {}


def _is_rate_limit_403(requester: Requester, status: int, headers: dict[str, Any], body: str) -> bool:
    """Whether PyGithub's ``requestJsonAndCheck`` would raise a rate-limit error for this 403.

    PyGithub maps a 403 to ``RateLimitExceededException`` from its body's message alone, so a
    secondary rate limit with quota left and no ``Retry-After`` shows nothing in its headers.
    """
    if status != 403:
        return False
    return github_client.is_rate_limit_error(requester.createException(status, headers, _error_output(body)))


class QuotaGuard:
    """Gates every request of the clients it is attached to on one shared ``RateLimitLatch``.

    The latch is re-read at most every ``recheck_seconds``; a trip seen locally holds at once.
    Safe to share between threads, each using its own attached client.
    """

    def __init__(
        self,
        latch: RateLimitLatch,
        *,
        clock: Callable[[], float] = time.time,
        recheck_seconds: float = 10.0,
    ) -> None:
        self._latch = latch
        self._clock = clock
        self._recheck_seconds = recheck_seconds
        self._lock = threading.Lock()
        self._until = -math.inf
        self._read_at = -math.inf

    def check(self) -> None:
        now = self._clock()
        with self._lock:
            until = self._until
            read_due = not 0 <= now - self._read_at < self._recheck_seconds
            if until <= now and read_due:
                self._read_at = now
        if until > now:
            raise RateLimitActiveError(until)
        if not read_due:
            return
        try:
            remote = self._latch.tripped_until()
        except Exception:
            with self._lock:
                self._read_at = -math.inf
            logger.error("failed to read the shared GitHub rate-limit latch; sending nothing", exc_info=True)
            raise
        if remote > now:
            with self._lock:
                self._until = max(self._until, remote)
            raise RateLimitActiveError(remote)

    def _trip(self, headers: Mapping[str, str] | None) -> None:
        if _graphql_quota_spent(headers):
            logger.warning("GitHub GraphQL rate limit seen; the REST requests every repo shares stay unlatched")
            return
        until = parse_rate_limit_until(headers, self._clock())
        with self._lock:
            self._until = max(self._until, until)
        logger.warning("GitHub rate limit seen; latching every repo's requests until %.0f", until)
        try:
            self._latch.trip(until)
        except Exception:
            logger.error("failed to trip the shared GitHub rate-limit latch until %.0f", until, exc_info=True)

    def attach(self, client: Github) -> Github:
        """Guard every ``requestJson`` call of ``client``'s requester, which its REST calls and pages share.

        PyGithub's ``withAuth`` and a ``withLazy`` that changes laziness build a fresh, unguarded
        requester, so an attached client must keep ``lazy`` as built and its token auth.
        """
        requester = client.requester
        send = requester.requestJson

        def guarded(*args: Any, **kwargs: Any) -> tuple[int, dict[str, Any], str]:
            self.check()
            try:
                status, headers, body = send(*args, **kwargs)
            except RateLimitActiveError:
                raise
            except Exception as exc:
                if github_client.is_rate_limit_error(exc):
                    self._trip(getattr(exc, "headers", None))
                raise
            if _is_rate_limited_response(status, headers) or _is_rate_limit_403(requester, status, headers, body):
                self._trip(headers)
            return status, headers, body

        requester.requestJson = guarded  # type: ignore[method-assign]
        return client

    def build_client(self, token: str, /, *, seconds_between_requests: float = 0.25) -> Github:
        return self.attach(github_client.build_client(token, seconds_between_requests=seconds_between_requests))
