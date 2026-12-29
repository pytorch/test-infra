"""Baselines from usage, as the cost page's Growth tab computes them: pure
functions, no database.

An owner's hours are each of its files' hours split evenly among the file's
owners. A job's runner labels go to a capacity bucket through the runner-label
buckets (a label they lack is fixed). A baseline is a bucket's push:main hours
over the window's whole days divided by those days' main pushes (growth.ts
pools the same way); days still filling are left out of both.
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from dataclasses import dataclass
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from torchci.ci_cost import settings
from torchci.ci_cost.buckets import CapacityMap, runner_label


@dataclass(frozen=True)
class Day:
    day: dt.date
    whole: bool
    pushes: int


@dataclass(frozen=True)
class Usage:
    """A file's runner time on some days, one environment, runner labels and
    trigger: milliseconds under each attribution."""

    file: str
    environment: str
    labels: str
    trigger: str
    ms: Mapping[str, int]


@dataclass(frozen=True)
class Window:
    """The whole days of first..last, and their main pushes."""

    first: dt.date
    last: dt.date
    days: Tuple[dt.date, ...]
    excluded: Tuple[dt.date, ...]
    pushes: int


def window(first: dt.date, last: dt.date, calendar: Sequence[Day]) -> Window:
    kept = [d for d in calendar if first <= d.day <= last and d.whole]
    excluded = [d.day for d in calendar if first <= d.day <= last and not d.whole]
    return Window(
        first,
        last,
        tuple(d.day for d in kept),
        tuple(excluded),
        sum(d.pushes for d in kept),
    )


# An owner's usage: (row, its share of the row: 1 / the file's owner count).
Shares = List[Tuple[Usage, float]]


def by_owner(
    usage: Iterable[Usage],
    file_owners: Mapping[str, Sequence[str]],
    owners: Optional[Iterable[str]] = None,
) -> Dict[str, Shares]:
    """Each owner's share of the usage (only these owners, if given)."""
    wanted = None if owners is None else set(owners)
    out: Dict[str, Shares] = defaultdict(list)
    for row in usage:
        names = file_owners.get(row.file, ())
        for owner in names:
            if wanted is None or owner in wanted:
                out[owner].append((row, 1.0 / len(names)))
    return out


def label_key(labels: str) -> str:
    """Runner labels as shown: without self-hosted."""
    return runner_label(labels) or ",".join(
        x for x in labels.split(",") if x != "self-hosted"
    )


def bucket_hours(
    shares: Shares,
    cmap: CapacityMap,
    attribution: str,
    trigger: str = settings.MAIN,
) -> Dict[str, float]:
    """Hours per capacity bucket under an attribution, one trigger."""
    hours = dict.fromkeys(settings.BUCKETS, 0.0)
    for row, share in shares:
        if row.trigger == trigger:
            bucket, _ = cmap.lookup(row.labels)
            hours[bucket] += row.ms[attribution] * share / 3_600_000
    return hours


def per_push(hours: Mapping[str, float], pushes: int) -> Dict[str, float]:
    return {b: (h / pushes if pushes else 0.0) for b, h in hours.items()}


def baselines(
    shares: Shares, cmap: CapacityMap, pushes: int
) -> Dict[str, Dict[str, float]]:
    """attribution -> bucket -> push:main h/commit."""
    return {
        a: per_push(bucket_hours(shares, cmap, a), pushes)
        for a in settings.ATTRIBUTIONS
    }


def elastic_per_push(
    shares: Shares, cmap: CapacityMap, pushes: int, attribution: str
) -> float:
    """Elastic CPU + GPU h/commit under one attribution."""
    per = per_push(bucket_hours(shares, cmap, attribution), pushes)
    return sum(per[b] for b in settings.ELASTIC)


def by_environment(shares: Shares, attribution: str) -> Dict[str, Dict[str, float]]:
    """push:main hours by environment id (a string: ids above 2**53 lose
    digits as JSON numbers) and runner label, under one attribution."""
    hours: Dict[str, Dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for row, share in shares:
        if row.trigger == settings.MAIN:
            h = row.ms[attribution] * share / 3_600_000
            hours[row.environment][label_key(row.labels)] += h
    return {env: dict(labels) for env, labels in hours.items()}


def unmapped(shares: Shares, cmap: CapacityMap, attribution: str) -> Dict[str, float]:
    """push:main hours of the labels the map lacks (counted as fixed)."""
    hours: Dict[str, float] = defaultdict(float)
    for row, share in shares:
        if row.trigger == settings.MAIN and cmap.lookup(row.labels)[1] == "unmapped":
            hours[label_key(row.labels)] += row.ms[attribution] * share / 3_600_000
    return dict(hours)
