"""ci_cost/owner-growth.json: each owner's frozen baselines and the growth
allowed over them.

The file is the source of truth: the CLI edits it, a PR reviews it, and
alerts and the Growth tab read it. render() is its only writer, and its output
is canonical (owners sorted, fixed key order, one-line growth and baseline
rows, 4 decimals, LF, no timestamps), so check insists that
render(parse(text)) == text.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import difflib
import json
import math
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from torchci.ci_cost import settings


# bucket -> growth allowed in whole percent; None = not alerted.
Growth = Dict[str, Optional[int]]
# attribution -> bucket -> push:main h/commit.
Values = Dict[str, Dict[str, float]]

ENTRY_KEYS = (
    "window",
    "days",
    "excluded_days",
    "main_pushes",
    "runner_label_buckets",
    "growth_pct",
    "baseline",
    "note",
)
SHA256 = re.compile(r"[0-9a-f]{64}")


class ConfigError(ValueError):
    """A file that can't be read, with every problem found."""

    def __init__(self, problems: Sequence[str]):
        super().__init__("; ".join(problems))
        self.problems = list(problems)


@dataclass
class OwnerEntry:
    """An owner's baselines over a window (both attributions) and the growth
    allowed. propose sets every field; set changes only growth_pct and note."""

    window: Tuple[str, str]
    days: int
    excluded_days: List[str]
    main_pushes: int
    # sha256 of the runner-label buckets file the baselines were computed under.
    runner_label_buckets: str
    growth_pct: Growth
    baseline: Values
    note: str = ""

    def computed(self) -> Tuple[Any, ...]:
        """What propose computes, as written: equal unless re-baselined."""
        return (
            tuple(self.window),
            self.days,
            tuple(self.excluded_days),
            self.main_pushes,
            self.runner_label_buckets,
            tuple(
                _h(self.baseline[a][b])
                for a in settings.ATTRIBUTIONS
                for b in settings.BUCKETS
            ),
        )


@dataclass
class OwnerGrowth:
    """The whole file: the attribution alerts compare, and each owner's entry."""

    alert_attribution: str
    owners: Dict[str, OwnerEntry] = field(default_factory=dict)
    version: int = settings.OWNER_GROWTH_VERSION
    repo: str = settings.REPO


def rebaselined(old: Optional[OwnerEntry], new: OwnerEntry) -> bool:
    """Whether new was proposed since old (a new owner counts)."""
    return old is None or old.computed() != new.computed()


def map_problems(
    config: OwnerGrowth, base: Optional[OwnerGrowth], map_sha256: str
) -> List[str]:
    """The map-sha cross-reference against a base revision: an entry
    re-baselined since base (or new there) must name the current runner-label
    map's sha256. An untouched entry, or one changed only by set, may keep an
    older one."""
    before = base.owners if base else {}
    return [
        f"owners.{name}: re-baselined, so runner_label_buckets must be the current"
        f" map's sha256 {map_sha256}, not {e.runner_label_buckets}; propose it again"
        for name, e in sorted(config.owners.items())
        if e.runner_label_buckets != map_sha256 and rebaselined(before.get(name), e)
    ]


# ----------------------------------------------------------------- growth


def is_growth_pct(pct: Any) -> bool:
    """A whole percent from 0 to MAX_GROWTH_PCT, as the Growth tab's growth parameter."""
    return (
        isinstance(pct, int)
        and not isinstance(pct, bool)
        and 0 <= pct <= settings.MAX_GROWTH_PCT
    )


def parse_growth_pct(text: str) -> Optional[int]:
    """A growth percent from the command line: a whole percent, or none (not alerted)."""
    if text.strip().lower() == "none":
        return None
    try:
        pct = float(text)
    except ValueError:
        pct = math.nan
    if not (math.isfinite(pct) and pct.is_integer() and is_growth_pct(int(pct))):
        raise ValueError(
            f"growth must be a whole percent from 0 to {settings.MAX_GROWTH_PCT}, or none; not {text!r}"
        )
    return int(pct)


# ----------------------------------------------------------------- render


def _s(text: str) -> str:
    return json.dumps(text)


def _h(v: float) -> str:
    out = f"{v:.4f}"
    return "0.0000" if out == "-0.0000" else out


def _row(pairs: Sequence[Tuple[str, str]]) -> str:
    return "{" + ", ".join(f"{_s(k)}: {v}" for k, v in pairs) + "}"


def _entry(name: str, e: OwnerEntry) -> str:
    width = max(len(_s(a)) for a in settings.ATTRIBUTIONS) + 1
    baseline = ",\n".join(
        f"        {(_s(a) + ':').ljust(width)} "
        + _row([(b, _h(e.baseline[a][b])) for b in settings.BUCKETS])
        for a in settings.ATTRIBUTIONS
    )
    growth = _row(
        [
            (b, "null" if e.growth_pct[b] is None else str(e.growth_pct[b]))
            for b in settings.BUCKETS
        ]
    )
    return "\n".join(
        [
            f"    {_s(name)}: {{",
            f'      "window": {json.dumps(list(e.window))},',
            f'      "days": {e.days},',
            f'      "excluded_days": {json.dumps(list(e.excluded_days))},',
            f'      "main_pushes": {e.main_pushes},',
            f'      "runner_label_buckets": {_s(e.runner_label_buckets)},',
            f'      "growth_pct": {growth},',
            '      "baseline": {',
            baseline,
            "      },",
            f'      "note": {_s(e.note)}',
            "    }",
        ]
    )


def render(config: OwnerGrowth) -> str:
    """The file's one canonical text."""
    lines = [
        "{",
        f'  "version": {config.version},',
        f'  "repo": {_s(config.repo)},',
        f'  "alerts": {_row([("attribution", _s(config.alert_attribution))])},',
    ]
    if config.owners:
        lines.append('  "owners": {')
        lines.append(
            ",\n".join(
                _entry(name, config.owners[name]) for name in sorted(config.owners)
            )
        )
        lines.append("  }")
    else:
        lines.append('  "owners": {}')
    lines.append("}")
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ parse


def _unique(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f"duplicate key {k!r}")
        out[k] = v
    return out


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _day(v: Any) -> Optional[dt.date]:
    if not isinstance(v, str) or len(v) != 10:
        return None
    try:
        return dt.date.fromisoformat(v)
    except ValueError:
        return None


class _Problems:
    def __init__(self) -> None:
        self.found: List[str] = []

    def add(self, where: str, text: str) -> None:
        self.found.append(f"{where}: {text}" if where else text)

    def keys(self, obj: Any, want: Sequence[str], where: str) -> bool:
        """Whether obj is an object with exactly these keys."""
        if not isinstance(obj, dict):
            self.add(where, "must be an object")
            return False
        missing = [k for k in want if k not in obj]
        unknown = sorted(set(obj) - set(want))
        if missing:
            self.add(where, f"missing {', '.join(missing)}")
        if unknown:
            self.add(where, f"unknown {', '.join(unknown)}")
        return not missing and not unknown


def _owner(name: str, e: Any, p: _Problems) -> Optional[OwnerEntry]:
    where = f"owners.{name}"
    if not p.keys(e, ENTRY_KEYS, where):
        return None
    before = len(p.found)
    w = e["window"]
    ends = [_day(d) for d in w] if isinstance(w, list) and len(w) == 2 else []
    first, last = (ends[0], ends[1]) if len(ends) == 2 else (None, None)
    span = (first, last) if first and last and first <= last else None
    if span is None:
        p.add(where, f"window must be [first, last] UTC days, first <= last; not {w!r}")
    if not _is_int(e["days"]) or e["days"] < 1:
        p.add(where, f"days must be a whole number >= 1, not {e['days']!r}")
    ex = e["excluded_days"]
    ex_days = [_day(d) for d in ex] if isinstance(ex, list) else []
    known = [d for d in ex_days if d is not None]
    if (
        not isinstance(ex, list)
        or len(known) != len(ex)
        or known != sorted(set(known))
        or (span and any(not span[0] <= d <= span[1] for d in known))
    ):
        p.add(where, f"excluded_days must be days of the window, ascending; not {ex!r}")
    elif span and _is_int(e["days"]):
        length = (span[1] - span[0]).days + 1
        if e["days"] + len(ex) != length:
            p.add(
                where,
                f"days ({e['days']}) and excluded_days ({len(ex)}) must add up to the window's {length} days",
            )
    if not _is_int(e["main_pushes"]) or e["main_pushes"] < 1:
        p.add(
            where, f"main_pushes must be a whole number >= 1, not {e['main_pushes']!r}"
        )
    sha = e["runner_label_buckets"]
    if not isinstance(sha, str) or not SHA256.fullmatch(sha):
        p.add(
            where,
            f"runner_label_buckets must be a map file's sha256 (64 lowercase hex), not {sha!r}",
        )
    growth = e["growth_pct"]
    if p.keys(growth, settings.BUCKETS, f"{where}.growth_pct"):
        for b in settings.BUCKETS:
            if growth[b] is not None and not is_growth_pct(growth[b]):
                p.add(
                    f"{where}.growth_pct.{b}",
                    f"must be null or a whole percent from 0 to {settings.MAX_GROWTH_PCT}, not {growth[b]!r}",
                )
    baseline = e["baseline"]
    if p.keys(baseline, list(settings.ATTRIBUTIONS), f"{where}.baseline"):
        for a in settings.ATTRIBUTIONS:
            if p.keys(baseline[a], settings.BUCKETS, f"{where}.baseline.{a}"):
                for b in settings.BUCKETS:
                    v = baseline[a][b]
                    if not (
                        isinstance(v, (int, float))
                        and not isinstance(v, bool)
                        and math.isfinite(v)
                        and v >= 0
                    ):
                        p.add(
                            f"{where}.baseline.{a}.{b}",
                            f"must be h/commit >= 0, not {v!r}",
                        )
    if not isinstance(e["note"], str):
        p.add(where, f"note must be a string, not {e['note']!r}")
    if len(p.found) > before:
        return None
    return OwnerEntry(
        window=(w[0], w[1]),
        days=e["days"],
        excluded_days=list(ex),
        main_pushes=e["main_pushes"],
        runner_label_buckets=sha,
        growth_pct={b: growth[b] for b in settings.BUCKETS},
        baseline={
            a: {b: float(baseline[a][b]) for b in settings.BUCKETS}
            for a in settings.ATTRIBUTIONS
        },
        note=e["note"],
    )


def parse(text: str) -> OwnerGrowth:
    """The file from its text, refusing anything the schema doesn't allow
    (ConfigError lists every problem). Accepts any JSON layout: check compares
    the bytes with render()."""
    try:
        data = json.loads(text, object_pairs_hook=_unique)
    except ValueError as err:
        raise ConfigError([f"not JSON: {err}"]) from None
    p = _Problems()
    if not p.keys(data, ("version", "repo", "alerts", "owners"), ""):
        raise ConfigError(p.found)
    if not _is_int(data["version"]) or data["version"] != settings.OWNER_GROWTH_VERSION:
        raise ConfigError(
            [
                f"version {data['version']!r} is not {settings.OWNER_GROWTH_VERSION}, the version this CLI knows"
            ]
        )
    if data["repo"] != settings.REPO:
        p.add("repo", f"must be {settings.REPO}, not {data['repo']!r}")
    alerts = data["alerts"]
    if p.keys(alerts, ("attribution",), "alerts"):
        if alerts["attribution"] not in settings.ATTRIBUTIONS:
            p.add(
                "alerts.attribution",
                f"must be one of {', '.join(settings.ATTRIBUTIONS)}, not {alerts['attribution']!r}",
            )
    owners: Dict[str, OwnerEntry] = {}
    if not isinstance(data["owners"], dict):
        p.add("owners", "must be an object")
    else:
        for name, e in data["owners"].items():
            if not name or name != name.strip():
                p.add("owners", f"{name!r} is not an owner name")
                continue
            entry = _owner(name, e, p)
            if entry is not None:
                owners[name] = entry
    if p.found:
        raise ConfigError(p.found)
    return OwnerGrowth(alerts["attribution"], owners)


def problems(raw: bytes) -> List[str]:
    """Why the bytes aren't a valid, canonical file; empty when they are."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as e:
        return [f"not UTF-8 ({e})"]
    try:
        want = render(parse(text))
    except ConfigError as e:
        return e.problems
    if want == text:
        return []
    diff = list(unified_diff(text, want, "file", "canonical"))
    shown = "".join(diff[:40]) + ("...\n" if len(diff) > 40 else "")
    return [
        "not in the CLI's canonical form (owners sorted, fixed key order, 4 decimals,"
        " LF, one trailing newline). Edit it with the CLI, or apply:\n" + shown
    ]


def unified_diff(old: str, new: str, old_name: str, new_name: str) -> List[str]:
    return list(
        difflib.unified_diff(
            old.splitlines(keepends=True),
            new.splitlines(keepends=True),
            old_name,
            new_name,
        )
    )


# --------------------------------------------------------------- the file


def read(path: Path) -> Tuple[str, OwnerGrowth]:
    """The file's text, untranslated (so a rewrite drops CRLF), and its parse."""
    text = path.read_bytes().decode("utf-8")
    try:
        return text, parse(text)
    except ConfigError as e:
        raise ConfigError([f"{path}: {p}" for p in e.problems]) from None


def rev_path(path: Path, default: Optional[Path] = None) -> str:
    """The file's path in the checkout, which revisions are read from: its own
    when inside the checkout, else default's (ci_cost/owner-growth.json unless
    given), so a copy kept elsewhere compares against the real file."""
    root = settings.REPO_ROOT.resolve()
    try:
        return path.resolve().relative_to(root).as_posix()
    except ValueError:
        real = default or settings.OWNER_GROWTH
        return real.resolve().relative_to(root).as_posix()


def at_rev(path: Path, rev: str, default: Optional[Path] = None) -> Optional[bytes]:
    """The bytes at rev_path(path, default) in a revision of the checkout;
    None when the revision lacks the file."""

    def git(*args: str) -> "subprocess.CompletedProcess[bytes]":
        return subprocess.run(
            ["git", "-C", str(settings.REPO_ROOT), *args], capture_output=True
        )

    found = git("rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}")
    if found.returncode:
        raise ConfigError([f"{rev!r} is not a commit in {settings.REPO_ROOT}"])
    shown = git("show", f"{found.stdout.decode().strip()}:{rev_path(path, default)}")
    return shown.stdout if shown.returncode == 0 else None


def write(path: Path, text: str) -> None:
    """Replace the file in one step (a temporary file renamed over it),
    keeping its mode."""
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o644
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise
