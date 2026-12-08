"""Immutable runtime configuration for the greenlight service."""

from __future__ import annotations

import math
import os
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

_DEFAULT_INTERVAL_SECONDS = 60.0
_DEFAULT_LOG_LEVEL = "INFO"
_DEFAULT_MAX_RUNTIME_SECONDS = 600.0
_DEFAULT_BACKOFF_BASE_SECONDS = 1.0
_DEFAULT_BACKOFF_MAX_SECONDS = 60.0
_DEFAULT_MERGE_RULES_TTL_SECONDS = 600.0
_DEFAULT_REVIEW_WINDOW_HOURS = 24.0
_DEFAULT_DRCI_POKE_DELAY_SECONDS = 10.0
# The scan Lambda's reserved concurrency less two: the planner and one overlapping planner.
_DEFAULT_MAX_WORKERS = 3

# darwin setitimer and Event.wait overflow for values near their 2**63-nanosecond
# ceiling; 30 days sits safely below that yet exceeds any realistic interval or runtime.
_MAX_SECONDS = 2_592_000.0

# The review window is a recency comparison, never fed to setitimer/Event.wait, so it has
# no overflow ceiling; this cap only rejects a fat-fingered value while allowing any
# realistic horizon.
_MAX_REVIEW_WINDOW_HOURS = 8760.0

_POSITIVE_FIELDS = ("interval_seconds", "backoff_base_seconds", "backoff_max_seconds", "merge_rules_ttl_seconds")
_NON_NEGATIVE_FIELDS = ("max_runtime_seconds", "drci_poke_delay_seconds")


def _clean(raw: str | None) -> str | None:
    if raw is None or raw.strip() == "":
        return None
    return raw


def _normalize_log_level(raw: str) -> str:
    stripped = raw.strip()
    return stripped.upper() if stripped else _DEFAULT_LOG_LEVEL


def _read_float(env: Mapping[str, str], key: str, default: float) -> float:
    raw = _clean(env.get(key))
    if raw is None:
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ValueError(f"{key} must be a number, got {raw!r}") from exc


def read_count(env: Mapping[str, str], key: str, default: int) -> int:
    """``key``'s non-negative integer in ``env``; ``default`` when unset or blank, else ``ValueError``."""
    raw = _clean(env.get(key))
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{key} must be an integer, got {raw!r}") from exc
    if value < 0:
        raise ValueError(f"{key} must not be negative, got {value}")
    return value


def _validate_bound(name: str, value: float, *, allow_zero: bool, max_value: float = _MAX_SECONDS) -> None:
    if not math.isfinite(value):
        raise ValueError(f"{name} must be finite, got {value}")
    if value > max_value:
        raise ValueError(f"{name} must not exceed {max_value:.0f}, got {value}")
    if allow_zero:
        if value < 0:
            raise ValueError(f"{name} must not be negative, got {value}")
    elif value <= 0:
        raise ValueError(f"{name} must be positive, got {value}")


@dataclass(frozen=True, slots=True)
class Config:
    interval_seconds: float = _DEFAULT_INTERVAL_SECONDS
    log_level: str = _DEFAULT_LOG_LEVEL
    lock_path: str | None = None
    max_runtime_seconds: float = _DEFAULT_MAX_RUNTIME_SECONDS
    backoff_base_seconds: float = _DEFAULT_BACKOFF_BASE_SECONDS
    backoff_max_seconds: float = _DEFAULT_BACKOFF_MAX_SECONDS
    merge_rules_ttl_seconds: float = _DEFAULT_MERGE_RULES_TTL_SECONDS
    review_window_hours: float = _DEFAULT_REVIEW_WINDOW_HOURS
    drci_poke_delay_seconds: float = _DEFAULT_DRCI_POKE_DELAY_SECONDS
    state_table: str | None = None
    max_workers: int = _DEFAULT_MAX_WORKERS
    github_token: str | None = field(default=None, repr=False)
    dispatch_token: str | None = field(default=None, repr=False)
    drci_token: str | None = field(default=None, repr=False)
    drci_internal_token: str | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        # Canonicalize string options here so env, CLI, and direct construction share one rule.
        object.__setattr__(self, "log_level", _normalize_log_level(self.log_level))
        object.__setattr__(self, "lock_path", _clean(self.lock_path))
        object.__setattr__(self, "state_table", _clean(self.state_table))
        object.__setattr__(self, "github_token", _clean(self.github_token))
        object.__setattr__(self, "dispatch_token", _clean(self.dispatch_token))
        object.__setattr__(self, "drci_token", _clean(self.drci_token))
        object.__setattr__(self, "drci_internal_token", _clean(self.drci_internal_token))
        for name in _POSITIVE_FIELDS:
            value: float = getattr(self, name)
            _validate_bound(name, value, allow_zero=False)
        for name in _NON_NEGATIVE_FIELDS:
            value = getattr(self, name)
            _validate_bound(name, value, allow_zero=True)
        if self.max_workers < 0:
            raise ValueError(f"max_workers must not be negative, got {self.max_workers}")
        _validate_bound(
            "review_window_hours", self.review_window_hours, allow_zero=False, max_value=_MAX_REVIEW_WINDOW_HOURS
        )

    @property
    def dispatch_or_scan_token(self) -> str:
        """The token for ``DISPATCH_REPO`` (the dispatch, the review runs): ``dispatch_token``, else
        ``github_token``. Raises ``ValueError`` when neither is set."""
        token = self.dispatch_token or self.github_token
        if token is None:
            raise ValueError("PYTORCH_GREENLIGHT_GITHUB_TOKEN is required to query GitHub")
        return token

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Config:
        source = os.environ if env is None else env
        return cls(
            interval_seconds=_read_float(source, "PYTORCH_GREENLIGHT_INTERVAL_SECONDS", _DEFAULT_INTERVAL_SECONDS),
            log_level=source.get("PYTORCH_GREENLIGHT_LOG_LEVEL", _DEFAULT_LOG_LEVEL),
            lock_path=source.get("PYTORCH_GREENLIGHT_LOCK_PATH"),
            max_runtime_seconds=_read_float(
                source, "PYTORCH_GREENLIGHT_MAX_RUNTIME_SECONDS", _DEFAULT_MAX_RUNTIME_SECONDS
            ),
            backoff_base_seconds=_read_float(
                source, "PYTORCH_GREENLIGHT_BACKOFF_BASE_SECONDS", _DEFAULT_BACKOFF_BASE_SECONDS
            ),
            backoff_max_seconds=_read_float(
                source, "PYTORCH_GREENLIGHT_BACKOFF_MAX_SECONDS", _DEFAULT_BACKOFF_MAX_SECONDS
            ),
            merge_rules_ttl_seconds=_read_float(
                source, "PYTORCH_GREENLIGHT_MERGE_RULES_TTL_SECONDS", _DEFAULT_MERGE_RULES_TTL_SECONDS
            ),
            review_window_hours=_read_float(
                source, "PYTORCH_GREENLIGHT_REVIEW_WINDOW_HOURS", _DEFAULT_REVIEW_WINDOW_HOURS
            ),
            drci_poke_delay_seconds=_read_float(
                source, "PYTORCH_GREENLIGHT_DRCI_POKE_DELAY_SECONDS", _DEFAULT_DRCI_POKE_DELAY_SECONDS
            ),
            state_table=source.get("PYTORCH_GREENLIGHT_STATE_TABLE"),
            max_workers=read_count(source, "PYTORCH_GREENLIGHT_MAX_WORKERS", _DEFAULT_MAX_WORKERS),
            github_token=source.get("PYTORCH_GREENLIGHT_GITHUB_TOKEN"),
            dispatch_token=source.get("PYTORCH_GREENLIGHT_DISPATCH_TOKEN"),
            drci_token=source.get("PYTORCH_GREENLIGHT_DRCI_TOKEN"),
            drci_internal_token=source.get("PYTORCH_GREENLIGHT_DRCI_INTERNAL_TOKEN"),
        )
