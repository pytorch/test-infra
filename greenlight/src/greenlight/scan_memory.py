"""What the scan carries for one repo from one tick to the next.

A fresh process starts cold. Within a process the memory lives in place; the Lambda may also persist
it between processes (``ScanMemory.to_bytes`` / ``ScanMemory.from_bytes``), and a blob it cannot read
starts cold. It is read and written from the main thread only.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Self, cast, get_args

from greenlight import repo_config
from greenlight.constants import FINGERPRINT_QUIET, FULL_TICK_INTERVAL, FULL_TICK_TOLERANCE
from greenlight.guards import IterationTimeout
from greenlight.review_gate import ReviewSkip

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from greenlight.scan_runner import FingerprintResult

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class _Key:
    """What a fingerprint result was computed under: the PR as listed before its fetch, and the approvers."""

    updated_at: datetime
    head_sha: str
    approvers_digest: str


@dataclass(frozen=True, slots=True)
class _Entry:
    key: _Key
    result: FingerprintResult


@dataclass(slots=True)
class DrainPass:
    """One pass of the ``off`` drain over a repo's open PRs (``drain``).

    ``recorded`` holds the PRs that had a ledger row when the pass started (the queue's first part);
    ``visited`` holds every queue key the pass has already checked or skipped as clean; ``clean`` maps
    each PR found with no live approval to the listed ``updated_at`` it was found at, kept only once
    that ``updated_at`` was ``FINGERPRINT_QUIET`` old. ``blocker`` says why the pass cannot complete
    the drain even if it finds nothing (review runs older than the off switch were unfinished when it
    started), or is None.
    """

    number: int
    blocker: str | None
    recorded: frozenset[int] = frozenset()
    visited: set[tuple[int, int]] = field(default_factory=set)
    clean: dict[int, datetime] = field(default_factory=dict)
    checked: int = 0
    dismissed: int = 0
    failures: int = 0

    def is_clean(self, number: int, updated_at: datetime | None) -> bool:
        return updated_at is not None and self.clean.get(number) == updated_at

    def remember_clean(self, number: int, updated_at: datetime | None, now: datetime) -> None:
        if updated_at is not None and now - updated_at >= FINGERPRINT_QUIET:
            self.clean[number] = updated_at


class ScanMemory:
    """When the last full listing tick that completed started, the fingerprint results to reuse, and the drain.

    ``last_settings`` is the repo's config as last read when that read was not unreadable, which an
    unreadable read serves instead (``repo_config.read_settings``), or None; ``last_settings_etag`` and
    ``last_settings_raw`` are the ETag and raw bytes of the config file as last read, or None.

    Times are the scan's naive-UTC wall clock: a monotonic clock may not advance while Lambda freezes
    the execution environment between invocations. A full tick is due when none has completed, or once
    ``FULL_TICK_INTERVAL`` less ``FULL_TICK_TOLERANCE`` has passed since the last one started; a clock
    that steps back past the start of the last full tick counts as due.
    """

    def __init__(self) -> None:
        self._last_full_tick_started: datetime | None = None
        self._fingerprints: dict[int, _Entry] = {}
        self._off_since: datetime | None = None
        self._drain_passes = 0
        self._drain_pass: DrainPass | None = None
        self._drain_completed_by: int | None = None
        self.last_settings: repo_config.Settings | None = None
        self.last_settings_etag: str | None = None
        self.last_settings_raw: bytes | None = None

    def full_tick_due(self, now: datetime) -> bool:
        if self._last_full_tick_started is None:
            return True
        elapsed = now - self._last_full_tick_started
        return elapsed < timedelta(0) or elapsed >= FULL_TICK_INTERVAL - FULL_TICK_TOLERANCE

    def mark_full_tick(self, started_at: datetime) -> None:
        self._last_full_tick_started = started_at

    def clear_fingerprints(self) -> None:
        """Drop every kept fingerprint result: a safety-only full tick does not refresh them."""
        self._fingerprints.clear()

    def off_since(self, now: datetime) -> datetime:
        """When this process first saw the repo off, recording ``now`` the first time."""
        if self._off_since is None:
            self._off_since = now
        return self._off_since

    def clear_drain(self) -> None:
        """Forget the drain: the repo is not off, so a later switch to off starts over."""
        self._off_since = None
        self._drain_pass = None
        self._drain_completed_by = None

    def drain_pass(self) -> DrainPass | None:
        return self._drain_pass

    def start_drain_pass(self, blocker: str | None, *, recorded: frozenset[int] = frozenset()) -> DrainPass:
        self._drain_passes += 1
        self._drain_pass = DrainPass(self._drain_passes, blocker, recorded)
        return self._drain_pass

    def end_drain_pass(self) -> None:
        self._drain_pass = None

    def drain_completed_by(self) -> int | None:
        """The pass that completed the drain while the repo stayed off, or None."""
        return self._drain_completed_by

    def complete_drain(self, pass_number: int) -> None:
        self._drain_completed_by = pass_number

    def has_drain(self) -> bool:
        """Whether any drain state is held: the off switch seen, a pass under way, or a completed drain."""
        return self._off_since is not None or self._drain_pass is not None or self._drain_completed_by is not None

    def to_bytes(self) -> bytes:
        """Every field, as versioned gzip-compressed JSON; each distinct approvers digest is stored once."""
        digests: dict[str, int] = {}
        rows = [_row(number, entry, digests) for number, entry in self._fingerprints.items()]
        form = {
            "version": MEMORY_FORMAT_VERSION,
            "last_full_tick_started": _opt(self._last_full_tick_started, _us),
            "digests": list(digests),
            "fingerprints": rows,
            "off_since": _opt(self._off_since, _us),
            "drain_passes": self._drain_passes,
            "drain_pass": None if self._drain_pass is None else _pass_form(self._drain_pass),
            "drain_completed_by": self._drain_completed_by,
            "last_settings": None if self.last_settings is None else _settings_form(self.last_settings),
            "last_settings_etag": self.last_settings_etag,
            "last_settings_raw": (
                None if self.last_settings_raw is None else base64.b64encode(self.last_settings_raw).decode("ascii")
            ),
        }
        return gzip.compress(json.dumps(form, separators=(",", ":")).encode(), mtime=0)

    @classmethod
    def from_bytes(cls, data: bytes) -> Self:
        """The memory ``to_bytes`` encoded; a cold memory, with a warning, for any blob it cannot read."""
        try:
            form = _of(json.loads(gzip.decompress(data)), dict)
            if (version := form.get("version")) != MEMORY_FORMAT_VERSION or type(version) is not int:
                raise ValueError(f"unknown scan memory version {version!r}")
            memory = cls()
            memory._last_full_tick_started = _opt(form["last_full_tick_started"], _time)
            digests = [_str(d) for d in _of(form["digests"], list)]
            memory._fingerprints = dict(_fingerprint(row, digests) for row in _of(form["fingerprints"], list))
            memory._off_since = _opt(form["off_since"], _time)
            memory._drain_passes = _int(form["drain_passes"])
            memory._drain_pass = _opt(form["drain_pass"], _drain_pass)
            memory._drain_completed_by = _opt(form["drain_completed_by"], _int)
            memory.last_settings = _opt(form["last_settings"], _settings)
            memory.last_settings_etag = _opt(form["last_settings_etag"], _str)
            memory.last_settings_raw = _opt(form["last_settings_raw"], _raw)
        except IterationTimeout:
            raise
        except Exception:
            logger.warning("cannot read the stored scan memory; starting cold", exc_info=True)
            return cls()
        return memory


MEMORY_FORMAT_VERSION = 1
_EPOCH = datetime(1970, 1, 1)
_MICROSECOND = timedelta(microseconds=1)
_SETTINGS_KINDS: tuple[str, ...] = get_args(repo_config.SettingsKind)
_ENTRY_FIELDS: dict[str, tuple[str, ...]] = {
    "status_comment": repo_config.STATUS_COMMENTS,
    "safety": repo_config.SAFETIES,
    "eligibility": repo_config.ELIGIBILITIES,
    "mode": repo_config.MODES,
    "minimum_role": repo_config.MINIMUM_ROLES,
}


def _us(value: datetime) -> int:
    """A naive datetime as whole microseconds since the epoch: exact, and refuses an aware one."""
    return (value - _EPOCH) // _MICROSECOND


def _row(number: int, entry: _Entry, digests: dict[str, int]) -> list[object]:
    """The key, then a skip as ``s, reason, detail`` or a hash as ``h, head, eval_hash`` (head null when the key's)."""
    key, result = entry.key, entry.result
    digest = digests.setdefault(key.approvers_digest, len(digests))
    row: list[object] = [number, _us(key.updated_at), key.head_sha, digest]
    if isinstance(result, ReviewSkip):
        return [*row, "s", result.reason, result.detail]
    return [*row, "h", None if result[0] == key.head_sha else result[0], result[1]]


def _pass_form(drain: DrainPass) -> dict[str, Any]:
    return {
        "number": drain.number,
        "blocker": drain.blocker,
        "recorded": sorted(drain.recorded),
        "visited": sorted(drain.visited),
        "clean": [[number, _us(at)] for number, at in drain.clean.items()],
        "checked": drain.checked,
        "dismissed": drain.dismissed,
        "failures": drain.failures,
    }


def _settings_form(settings: repo_config.Settings) -> dict[str, Any]:
    entry = settings.entry
    return {
        "repo": settings.repo,
        "kind": settings.kind,
        "entry": None if entry is None else {"repo": entry.repo} | {f: getattr(entry, f) for f in _ENTRY_FIELDS},
        "served": settings.served,
        "problem": settings.problem,
    }


def _of[T](value: object, kind: type[T]) -> T:
    if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
        raise TypeError(f"expected {kind.__name__}, got {type(value).__name__}")
    return value


def _int(value: object) -> int:
    return _of(value, int)


def _str(value: object) -> str:
    return _of(value, str)


def _opt[V, T](value: V | None, parse: Callable[[V], T]) -> T | None:
    return None if value is None else parse(value)


def _time(value: object) -> datetime:
    return _EPOCH + _int(value) * _MICROSECOND


def _choice(value: object, allowed: tuple[str, ...]) -> str:
    if (text := _str(value)) not in allowed:
        raise ValueError(f"{text!r} is not one of {list(allowed)}")
    return text


def _raw(value: object) -> bytes:
    return base64.b64decode(_str(value), validate=True)


def _fingerprint(row: object, digests: list[str]) -> tuple[int, _Entry]:
    number, updated_at, head_sha, digest, kind, first, second = _of(row, list)
    key = _Key(_time(updated_at), _str(head_sha), digests[_int(digest)])
    if kind == "h":
        return _int(number), _Entry(key, (key.head_sha if first is None else _str(first), _str(second)))
    if kind == "s":
        return _int(number), _Entry(key, ReviewSkip(_str(first), _str(second)))
    raise ValueError(f"unknown fingerprint result kind {kind!r}")


def _pair(value: object) -> tuple[int, int]:
    first, second = _of(value, list)
    return _int(first), _int(second)


def _drain_pass(value: object) -> DrainPass:
    form = _of(value, dict)
    return DrainPass(
        _int(form["number"]),
        _opt(form["blocker"], _str),
        frozenset(_int(n) for n in _of(form["recorded"], list)),
        {_pair(key) for key in _of(form["visited"], list)},
        {number: _time(at) for number, at in map(_pair, _of(form["clean"], list))},
        _int(form["checked"]),
        _int(form["dismissed"]),
        _int(form["failures"]),
    )


def _entry(value: object) -> repo_config.RepoEntry:
    form = _of(value, dict)
    fields = {name: _choice(form[name], allowed) for name, allowed in _ENTRY_FIELDS.items()}
    return repo_config.RepoEntry(_str(form["repo"]), **cast("dict[str, Any]", fields))


def _settings(value: object) -> repo_config.Settings:
    form = _of(value, dict)
    return repo_config.Settings(
        _str(form["repo"]),
        cast("repo_config.SettingsKind", _choice(form["kind"], _SETTINGS_KINDS)),
        _opt(form["entry"], _entry),
        _of(form["served"], bool),
        _opt(form["problem"], _str),
    )


class FingerprintCache:
    """One listing tick's view of the fingerprint results its ``ScanMemory`` keeps.

    A full tick passes ``reuse=False`` and reads no kept result. ``authorized_logins`` is the set the
    tick's fingerprints filter comments by; ``updated_at`` and ``head_sha`` are the listing's, and
    ``now`` is the clock read after the listing. A result is reused only while the PR's listed
    ``updated_at`` and head and the approver set are those it was stored under. ``commit`` leaves the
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
    ) -> None:
        self._memory = memory
        self._previous = memory._fingerprints if reuse else {}
        self._digest = hashlib.sha256("\n".join(sorted(authorized_logins)).encode()).hexdigest()
        self._updated_at = updated_at
        self._head_sha = head_sha
        self._now = now
        self._kept: dict[int, _Entry] = {}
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
        self._kept[number] = _Entry(key, result)

    def commit(self) -> None:
        self._memory._fingerprints = self._kept
        logger.info("fingerprints: %d reused from the cache, %d fetched fresh", self._reused, self._fetched)

    def _key(self, number: int) -> _Key | None:
        updated_at = self._updated_at.get(number)
        head_sha = self._head_sha.get(number)
        if updated_at is None or head_sha is None:
            return None
        return _Key(updated_at, head_sha, self._digest)
