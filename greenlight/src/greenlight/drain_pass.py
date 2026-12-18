"""One pass of the ``off`` drain, its part of the stored scan memory, and the stored form's shared primitives.

``scan_memory`` and ``backing_memory`` both store times as whole microseconds since the epoch (``to_us`` and
``from_us``) and check every stored value's type on the way in (``of_type``, ``as_int``, ``as_str``,
``or_none``): a value of another type raises ``TypeError``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from greenlight.constants import FINGERPRINT_QUIET

if TYPE_CHECKING:
    from collections.abc import Callable

_EPOCH = datetime(1970, 1, 1)
_MICROSECOND = timedelta(microseconds=1)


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


def to_us(value: datetime) -> int:
    """A naive datetime as whole microseconds since the epoch: exact, and refuses an aware one."""
    return (value - _EPOCH) // _MICROSECOND


def from_us(value: object) -> datetime:
    return _EPOCH + as_int(value) * _MICROSECOND


def of_type[T](value: object, kind: type[T]) -> T:
    if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
        raise TypeError(f"expected {kind.__name__}, got {type(value).__name__}")
    return value


def as_int(value: object) -> int:
    return of_type(value, int)


def as_str(value: object) -> str:
    return of_type(value, str)


def or_none[V, T](value: V | None, parse: Callable[[V], T]) -> T | None:
    return None if value is None else parse(value)


def drain_pass_form(drain: DrainPass) -> dict[str, Any]:
    return {
        "number": drain.number,
        "blocker": drain.blocker,
        "recorded": sorted(drain.recorded),
        "visited": sorted(drain.visited),
        "clean": [[number, to_us(at)] for number, at in drain.clean.items()],
        "checked": drain.checked,
        "dismissed": drain.dismissed,
        "failures": drain.failures,
    }


def _pair(value: object) -> tuple[int, int]:
    first, second = of_type(value, list)
    return as_int(first), as_int(second)


def drain_pass_from_form(value: object) -> DrainPass:
    form = of_type(value, dict)
    return DrainPass(
        as_int(form["number"]),
        or_none(form["blocker"], as_str),
        frozenset(as_int(n) for n in of_type(form["recorded"], list)),
        {_pair(key) for key in of_type(form["visited"], list)},
        {number: from_us(at) for number, at in map(_pair, of_type(form["clean"], list))},
        as_int(form["checked"]),
        as_int(form["dismissed"]),
        as_int(form["failures"]),
    )
