"""What the scan carries for one repo from one tick to the next.

A fresh process starts cold. Within a process the memory lives in place; the Lambda may also persist
it between processes (``ScanMemory.to_bytes`` / ``ScanMemory.from_bytes``, format
``MEMORY_FORMAT_VERSION``; the version-1 form is still read, without its fingerprint results), and a
blob it cannot read, any other version's included, starts cold. The stored form keeps each
fingerprint result's full key (``fingerprint_cache.FingerprintKey``), the change feed's accepted
bases, and the last readable config's whole entry, ``change_source`` and ``full_tick_minutes``
included. It is read and written from the main thread only. A ``gate`` repo's approval-backing memory
(``backing_memory``) is an optional ``backing`` part of the stored form, left out while it is cold, with its
own version: missing or of another version it starts cold alone, and one that does not decode starts cold
alone too, logged and noted for the next backing report.
"""

from __future__ import annotations

import base64
import functools
import gzip
import json
import logging
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Self, cast, get_args

from greenlight import repo_config
from greenlight.backing_memory import BackingMemory, BackingVersionError, backing_form, backing_from_form
from greenlight.constants import (
    FULL_TICK_INTERVAL,
    FULL_TICK_TOLERANCE,
    MAX_FULL_TICK_MINUTES,
    MIN_FULL_TICK_MINUTES,
)
from greenlight.drain_pass import (
    DrainPass,
    as_int,
    as_str,
    drain_pass_form,
    drain_pass_from_form,
    from_us,
    of_type,
    or_none,
    to_us,
)
from greenlight.fingerprint_cache import FingerprintEntry, FingerprintKey
from greenlight.guards import IterationTimeout
from greenlight.review_gate import ReviewSkip

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

    # A PR's head SHA, base ref and head ref as the change feed listed it.
    type BaseKey = tuple[str, str, str]

logger = logging.getLogger(__name__)


class ScanMemory:
    """When the last full listing tick that completed started, the results to reuse, the drain, and a ``gate``
    repo's approval-backing check (``backing``), which ``clear_drain`` never touches.

    The results are the fingerprint results (``fingerprint_cache``) and the change feed's accepted bases
    (``pr_listing.resolve_unknown_bases``), each kept under the PR as it was listed; a refused base is
    never kept.

    ``last_settings`` is the repo's config as last read when that read was not unreadable, which an
    unreadable read serves instead (``repo_config.read_settings``), or None; ``last_settings_etag`` and
    ``last_settings_raw`` are the ETag and raw bytes of the config file as last read, or None.

    Times are the scan's naive-UTC wall clock: a monotonic clock may not advance while Lambda freezes
    the execution environment between invocations. A full tick is due when none has completed, or once
    its interval (``FULL_TICK_INTERVAL`` unless the caller passes another) less ``FULL_TICK_TOLERANCE``
    has passed since the last one started; a clock that steps back past the start of the last full tick
    counts as due.
    """

    def __init__(self) -> None:
        self._last_full_tick_started: datetime | None = None
        self._fingerprints: dict[int, FingerprintEntry] = {}
        self._bases: dict[int, BaseKey] = {}
        self._off_since: datetime | None = None
        self._drain_passes = 0
        self._drain_pass: DrainPass | None = None
        self._drain_completed_by: int | None = None
        self.last_settings: repo_config.Settings | None = None
        self.last_settings_etag: str | None = None
        self.last_settings_raw: bytes | None = None
        self.backing = BackingMemory()

    def full_tick_due(self, now: datetime, *, interval: timedelta = FULL_TICK_INTERVAL) -> bool:
        if self._last_full_tick_started is None:
            return True
        elapsed = now - self._last_full_tick_started
        return elapsed < timedelta(0) or elapsed >= interval - FULL_TICK_TOLERANCE

    def mark_full_tick(self, started_at: datetime) -> None:
        self._last_full_tick_started = started_at

    def clear_fingerprints(self) -> None:
        """Drop every kept fingerprint result: a safety-only full tick does not refresh them."""
        self._fingerprints.clear()

    def fingerprints(self) -> Mapping[int, FingerprintEntry]:
        """The kept fingerprint results, by PR number (``fingerprint_cache.FingerprintCache`` reads them)."""
        return self._fingerprints

    def replace_fingerprints(self, kept: dict[int, FingerprintEntry]) -> None:
        self._fingerprints = kept

    def base_accepted(self, number: int, key: BaseKey) -> bool:
        """Whether an accepted base is kept for the PR as listed with ``key``."""
        return self._bases.get(number) == key

    def remember_base(self, number: int, key: BaseKey) -> None:
        """Keep the PR's base as accepted while it is listed with ``key``."""
        self._bases[number] = key

    def forget_base(self, number: int) -> None:
        self._bases.pop(number, None)

    def keep_bases(self, numbers: Collection[int]) -> None:
        """Forget the accepted bases of every PR outside ``numbers``."""
        self._bases = {number: kept for number, kept in self._bases.items() if number in numbers}

    def clear_bases(self) -> None:
        """Forget every accepted base: a full listing re-reads them, so a stack's trunk is re-read with it."""
        self._bases.clear()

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

    def clear_backing(self) -> None:
        """Forget the approval-backing check: the repo does not back approvals, so a later switch on starts cold."""
        self.backing = BackingMemory()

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

    def to_bytes(
        self,
        *,
        include_fingerprints: bool = True,
        include_bases: bool = True,
        mark_full_tick_at: datetime | None = None,
    ) -> bytes:
        """Every field, as versioned gzip-compressed JSON; each distinct approvers digest is stored once, and a
        cold approval-backing memory is left out.

        ``include_fingerprints=False`` stores no fingerprint result, ``include_bases=False`` no accepted base, and
        ``mark_full_tick_at`` stores that full-tick start instead of the memory's; none changes the memory itself.
        """
        digests: dict[str, int] = {}
        fingerprints = self._fingerprints.items() if include_fingerprints else ()
        rows = [_row(number, entry, digests) for number, entry in fingerprints]
        started = self._last_full_tick_started if mark_full_tick_at is None else mark_full_tick_at
        form: dict[str, Any] = {
            "version": MEMORY_FORMAT_VERSION,
            "last_full_tick_started": or_none(started, to_us),
            "digests": list(digests),
            "fingerprints": rows,
            "bases": [[number, *key] for number, key in self._bases.items()] if include_bases else [],
            "off_since": or_none(self._off_since, to_us),
            "drain_passes": self._drain_passes,
            "drain_pass": None if self._drain_pass is None else drain_pass_form(self._drain_pass),
            "drain_completed_by": self._drain_completed_by,
            "last_settings": None if self.last_settings is None else _settings_form(self.last_settings),
            "last_settings_etag": self.last_settings_etag,
            "last_settings_raw": (
                None if self.last_settings_raw is None else base64.b64encode(self.last_settings_raw).decode("ascii")
            ),
        }
        if self.backing != BackingMemory():
            form["backing"] = backing_form(self.backing)
        return gzip.compress(json.dumps(form, separators=(",", ":")).encode(), mtime=0)

    def bounded_bytes(self, limit: int, *, name: str, mark_full_tick_at: datetime | None = None) -> bytes:
        """``to_bytes`` within ``limit`` bytes where the caches allow: past it without the kept fingerprint results,
        then without the accepted bases too, each logged against ``name``; what is left is returned whatever its
        size. The memory itself is never changed, so a running tick keeps its caches either way."""
        data = self.to_bytes(mark_full_tick_at=mark_full_tick_at)
        for what, bases in (("its kept fingerprints", True), ("its kept fingerprints and accepted bases", False)):
            if len(data) <= limit:
                break
            logger.warning("Scan memory of %s is %d bytes; saving it without %s", name, len(data), what)
            data = self.to_bytes(include_fingerprints=False, include_bases=bases, mark_full_tick_at=mark_full_tick_at)
        return data

    @classmethod
    def from_bytes(cls, data: bytes) -> Self:
        """The memory ``to_bytes`` encoded; a cold memory, with a warning, for any blob it cannot read.

        A version-1 blob keeps its full-tick start, settings, ETag and raw bytes, and drain state; its
        fingerprint rows carry no event count, so they are dropped, and it held no bases.
        """
        try:
            form = of_type(json.loads(gzip.decompress(data)), dict)
            if type(version := form.get("version")) is not int or version not in _READABLE_VERSIONS:
                raise ValueError(f"unknown scan memory version {version!r}")
            memory = cls()
            memory._last_full_tick_started = or_none(form["last_full_tick_started"], from_us)
            if version == MEMORY_FORMAT_VERSION:
                digests = [as_str(d) for d in of_type(form["digests"], list)]
                memory._fingerprints = dict(_fingerprint(row, digests) for row in of_type(form["fingerprints"], list))
                memory._bases = dict(_base(row) for row in of_type(form["bases"], list))
            memory._off_since = or_none(form["off_since"], from_us)
            memory._drain_passes = as_int(form["drain_passes"])
            memory._drain_pass = or_none(form["drain_pass"], drain_pass_from_form)
            memory._drain_completed_by = or_none(form["drain_completed_by"], as_int)
            memory.last_settings = or_none(form["last_settings"], functools.partial(_settings, version=version))
            memory.last_settings_etag = or_none(form["last_settings_etag"], as_str)
            memory.last_settings_raw = or_none(form["last_settings_raw"], _raw)
            memory.backing = _backing(form.get("backing"))
        except IterationTimeout:
            raise
        except Exception:
            logger.warning("cannot read the stored scan memory; starting cold", exc_info=True)
            return cls()
        return memory


MEMORY_FORMAT_VERSION = 2
_V1 = 1
_READABLE_VERSIONS = (_V1, MEMORY_FORMAT_VERSION)
_SETTINGS_KINDS: tuple[str, ...] = get_args(repo_config.SettingsKind)
_ENTRY_FIELDS: dict[str, tuple[str, ...]] = {
    "status_comment": repo_config.STATUS_COMMENTS,
    "safety": repo_config.SAFETIES,
    "eligibility": repo_config.ELIGIBILITIES,
    "mode": repo_config.MODES,
    "minimum_role": repo_config.MINIMUM_ROLES,
    "change_source": repo_config.CHANGE_SOURCES,
}
_FULL_TICK = "full_tick_minutes"
_V1_ENTRY_FIELDS = tuple(name for name in _ENTRY_FIELDS if name != "change_source")


def _backing(form: object) -> BackingMemory:
    """The stored approval-backing memory; a cold one for none or another version, or, noted in it, for a form
    that does not decode."""
    if form is None:
        return BackingMemory()
    try:
        return backing_from_form(form)
    except IterationTimeout:
        raise
    except BackingVersionError as exc:
        logger.warning("%s; starting it cold", exc)
        return BackingMemory()
    except Exception as exc:
        logger.error("cannot decode the stored approval-backing memory; starting it cold", exc_info=True)
        return BackingMemory(
            decode_error=f"its stored approval-backing memory did not decode ({exc!r}); it started cold"
        )


def _row(number: int, entry: FingerprintEntry, digests: dict[str, int]) -> list[object]:
    """``number, updated_at_us, head, digest_index, event_count``, then the result.

    A skip follows as ``s, reason, detail`` and a hash as ``h, head, eval_hash`` (head null when the key's).
    """
    key, result = entry.key, entry.result
    digest = digests.setdefault(key.approvers_digest, len(digests))
    row: list[object] = [number, to_us(key.updated_at), key.head_sha, digest, key.event_count]
    if isinstance(result, ReviewSkip):
        return [*row, "s", result.reason, result.detail]
    return [*row, "h", None if result[0] == key.head_sha else result[0], result[1]]


def _settings_form(settings: repo_config.Settings) -> dict[str, Any]:
    entry = settings.entry
    return {
        "repo": settings.repo,
        "kind": settings.kind,
        "entry": None if entry is None else {f: getattr(entry, f) for f in ("repo", *_ENTRY_FIELDS, _FULL_TICK)},
        "served": settings.served,
        "problem": settings.problem,
    }


def _choice(value: object, allowed: tuple[str, ...]) -> str:
    if (text := as_str(value)) not in allowed:
        raise ValueError(f"{text!r} is not one of {list(allowed)}")
    return text


def _raw(value: object) -> bytes:
    return base64.b64decode(as_str(value), validate=True)


def _fingerprint(row: object, digests: list[str]) -> tuple[int, FingerprintEntry]:
    number, updated_at, head_sha, digest, event_count, kind, first, second = of_type(row, list)
    key = FingerprintKey(from_us(updated_at), as_str(head_sha), digests[as_int(digest)], as_int(event_count))
    if kind == "h":
        return as_int(number), FingerprintEntry(key, (key.head_sha if first is None else as_str(first), as_str(second)))
    if kind == "s":
        return as_int(number), FingerprintEntry(key, ReviewSkip(as_str(first), as_str(second)))
    raise ValueError(f"unknown fingerprint result kind {kind!r}")


def _base(row: object) -> tuple[int, BaseKey]:
    number, head_sha, base_ref, head_ref = of_type(row, list)
    return as_int(number), (as_str(head_sha), as_str(base_ref), as_str(head_ref))


def _entry(value: object, version: int) -> repo_config.RepoEntry:
    """An entry; a version-1 one has no ``change_source`` or ``full_tick_minutes`` and takes their defaults."""
    form = of_type(value, dict)
    names = _V1_ENTRY_FIELDS if version == _V1 else tuple(_ENTRY_FIELDS)
    fields: dict[str, Any] = {name: _choice(form[name], _ENTRY_FIELDS[name]) for name in names}
    if version != _V1:
        if not MIN_FULL_TICK_MINUTES <= (minutes := as_int(form[_FULL_TICK])) <= MAX_FULL_TICK_MINUTES:
            raise ValueError(f"{_FULL_TICK} {minutes} is outside {MIN_FULL_TICK_MINUTES}..{MAX_FULL_TICK_MINUTES}")
        fields[_FULL_TICK] = minutes
    return repo_config.RepoEntry(as_str(form["repo"]), **fields)


def _settings(value: object, *, version: int) -> repo_config.Settings:
    form = of_type(value, dict)
    return repo_config.Settings(
        as_str(form["repo"]),
        cast("repo_config.SettingsKind", _choice(form["kind"], _SETTINGS_KINDS)),
        or_none(form["entry"], functools.partial(_entry, version=version)),
        of_type(form["served"], bool),
        or_none(form["problem"], as_str),
    )
