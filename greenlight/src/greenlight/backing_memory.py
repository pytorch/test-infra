"""A ``gate`` repo's approval-backing check from one run to the next (``approval_backing``), and its stored form.

``backing_form`` and ``backing_from_form`` are the optional ``backing`` part of the stored scan memory
(``scan_memory``): its own version (``BACKING_VERSION``), plain lists, and times as whole microseconds since the
epoch, as the rest of that form stores them (``drain_pass.to_us``). ``backing_from_form`` raises
``BackingVersionError`` on a form of another version, and ``ValueError``, ``KeyError`` or ``TypeError`` on one that
does not decode.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from greenlight.drain_pass import as_int, as_str, from_us, of_type, or_none, to_us

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable
    from datetime import datetime

BACKING_VERSION = 2


class BackingVersionError(Exception):
    """A stored approval-backing memory of another version than ``BACKING_VERSION``."""


@dataclass(frozen=True, slots=True)
class BackingKey:
    """What an approval-backing read of a PR judged: its listed ``updated_at`` (naive UTC), head, base and native
    stack trunk (None: the listing names none), its latest non-shadow row's ``(status, run_id, version)`` (None: no
    row), and the gate rules' ``enforced`` (None: unknown)."""

    updated_at: datetime | None
    head_sha: str
    base_ref: str
    stack_trunk: str | None
    gate_row: tuple[str, int, datetime] | None
    rules_state: bool | None


@dataclass(slots=True)
class Attempts:
    """Read attempts on PRs, successful or not: ``last`` maps each PR to its last attempt's sequence number, and
    ``count`` is the last number given."""

    last: dict[int, int] = field(default_factory=dict)
    count: int = 0

    def record(self, number: int) -> None:
        self.count += 1
        self.last[number] = self.count

    def order(self, number: int) -> tuple[bool, int]:
        """Never attempted before attempted, then the oldest attempt first."""
        return number in self.last, self.last.get(number, 0)

    def keep(self, numbers: Collection[int]) -> None:
        """Forget every PR not in ``numbers``; ``count`` stays."""
        self.last = {number: seq for number, seq in self.last.items() if number in numbers}


@dataclass(slots=True)
class BackingSweep:
    """One sweep of a ``gate`` repo's approval-backing check over every open PR.

    ``recorded`` holds the PRs that had a ledger row when the sweep started. ``checked`` holds the PRs it read
    successfully; a PR is pending while it is open and not there, so a later update to a checked PR does not make
    it pending again, while one opened or reopened during the sweep is.
    """

    number: int
    recorded: frozenset[int] = frozenset()
    checked: set[int] = field(default_factory=set)
    attempts: Attempts = field(default_factory=Attempts)

    def pending(self, open_prs: Iterable[int]) -> list[int]:
        """The open PRs not checked yet, in reading order: never attempted first, those in ``recorded`` before the
        rest, each by number; then the ones attempted already, the oldest attempt first, so a PR whose read keeps
        failing goes behind every PR still awaiting its first read."""
        return sorted(
            (number for number in open_prs if number not in self.checked),
            key=lambda number: (*self.attempts.order(number), number not in self.recorded, number),
        )


@dataclass(slots=True)
class BackingMemory:
    """A ``gate`` repo's approval-backing check, kept in its stored scan memory.

    ``keys`` holds each open PR's key as of its last settled read; ``approval_bases`` maps each open PR to its live
    GreenLight approvals' ids, each to the PR's base when the check first saw that approval live, never overwritten
    while it stays live; ``checked_at`` is when the check last ran, or None. ``waiting`` holds the PRs read again next
    run: their approval may yet be backed by a LAND row not ingested, it is held on an older commit until the head's
    gate check passes or the head's review resolves it, the ledger, the rules or the gate's check run could not be read
    to judge it, or the run's deadline left them unread.
    ``attempts`` records every read attempt of a run, which ``reading_order`` orders the changed and waiting PRs by.
    ``sweep`` is the sweep under way, or None, and ``sweep_started_at`` opens its window; ``sweeps`` is the last sweep
    number given. ``decode_error`` says why the stored form did not decode, so this memory started cold, until the next
    backing report carries it.
    """

    keys: dict[int, BackingKey] = field(default_factory=dict)
    approval_bases: dict[int, dict[int, str]] = field(default_factory=dict)
    checked_at: datetime | None = None
    waiting: frozenset[int] = frozenset()
    attempts: Attempts = field(default_factory=Attempts)
    sweep: BackingSweep | None = None
    sweep_started_at: datetime | None = None
    sweeps: int = 0
    decode_error: str | None = None

    def start_sweep(self, started_at: datetime, *, recorded: frozenset[int]) -> BackingSweep:
        self.sweeps += 1
        self.sweep = BackingSweep(self.sweeps, recorded=recorded)
        self.sweep_started_at = started_at
        return self.sweep

    def end_sweep(self) -> None:
        self.sweep = None
        self.sweep_started_at = None

    def reading_order(self, numbers: Iterable[int]) -> list[int]:
        """``numbers`` never attempted first, in their order; then the attempted ones, the oldest attempt first, so
        a PR whose read keeps failing goes behind every PR not tried yet."""
        return sorted(numbers, key=self.attempts.order)


def _attempts_form(attempts: Attempts) -> dict[str, Any]:
    return {"last": sorted(attempts.last.items()), "count": attempts.count}


def _attempts(value: object) -> Attempts:
    form = of_type(value, dict)
    last: dict[int, int] = {}
    for pair in of_type(form["last"], list):
        number, seq = of_type(pair, list)
        last[as_int(number)] = as_int(seq)
    return Attempts(last, as_int(form["count"]))


def _sweep_form(sweep: BackingSweep) -> dict[str, Any]:
    return {
        "number": sweep.number,
        "recorded": sorted(sweep.recorded),
        "checked": sorted(sweep.checked),
        "attempts": _attempts_form(sweep.attempts),
    }


def _sweep(value: object) -> BackingSweep:
    form = of_type(value, dict)
    return BackingSweep(
        as_int(form["number"]),
        frozenset(as_int(number) for number in of_type(form["recorded"], list)),
        {as_int(number) for number in of_type(form["checked"], list)},
        _attempts(form["attempts"]),
    )


def _key_form(number: int, key: BackingKey) -> list[Any]:
    row = None if key.gate_row is None else [key.gate_row[0], key.gate_row[1], to_us(key.gate_row[2])]
    return [number, or_none(key.updated_at, to_us), key.head_sha, key.base_ref, key.stack_trunk, row, key.rules_state]


def _gate_row(value: object) -> tuple[str, int, datetime]:
    status, run_id, version = of_type(value, list)
    return as_str(status), as_int(run_id), from_us(version)


def _key(value: object) -> tuple[int, BackingKey]:
    number, updated_at, head_sha, base_ref, stack_trunk, row, rules_state = of_type(value, list)
    key = BackingKey(
        updated_at=or_none(updated_at, from_us),
        head_sha=as_str(head_sha),
        base_ref=as_str(base_ref),
        stack_trunk=or_none(stack_trunk, as_str),
        gate_row=or_none(row, _gate_row),
        rules_state=or_none(rules_state, lambda answer: of_type(answer, bool)),
    )
    return as_int(number), key


def _approval_bases(value: object) -> dict[int, dict[int, str]]:
    approval_bases: dict[int, dict[int, str]] = {}
    for row in of_type(value, list):
        number, review_id, base = of_type(row, list)
        approval_bases.setdefault(as_int(number), {})[as_int(review_id)] = as_str(base)
    return approval_bases


def backing_form(backing: BackingMemory) -> dict[str, Any]:
    return {
        "version": BACKING_VERSION,
        "keys": [_key_form(number, key) for number, key in sorted(backing.keys.items())],
        "approval_bases": [
            [number, review_id, base]
            for number, ids in sorted(backing.approval_bases.items())
            for review_id, base in sorted(ids.items())
        ],
        "checked_at": or_none(backing.checked_at, to_us),
        "waiting": sorted(backing.waiting),
        "attempts": _attempts_form(backing.attempts),
        "sweep": or_none(backing.sweep, _sweep_form),
        "sweep_started_at": or_none(backing.sweep_started_at, to_us),
        "sweeps": backing.sweeps,
        "decode_error": backing.decode_error,
    }


def backing_from_form(value: object) -> BackingMemory:
    """The memory ``backing_form`` stored as ``value``; ``BackingVersionError`` when its version is not
    ``BACKING_VERSION``."""
    form = of_type(value, dict)
    if (version := form.get("version")) != BACKING_VERSION or type(version) is not int:
        raise BackingVersionError(f"stored approval-backing memory has version {version!r}, not {BACKING_VERSION}")
    sweep = or_none(form["sweep"], _sweep)
    started_at = or_none(form["sweep_started_at"], from_us)
    if (sweep is None) != (started_at is None):
        raise ValueError("a stored sweep and its start must be stored together")
    return BackingMemory(
        keys=dict(_key(row) for row in of_type(form["keys"], list)),
        approval_bases=_approval_bases(form["approval_bases"]),
        checked_at=or_none(form["checked_at"], from_us),
        waiting=frozenset(as_int(number) for number in of_type(form["waiting"], list)),
        attempts=_attempts(form["attempts"]),
        sweep=sweep,
        sweep_started_at=started_at,
        sweeps=as_int(form["sweeps"]),
        decode_error=or_none(form["decode_error"], as_str),
    )
