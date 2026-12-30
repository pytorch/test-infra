"""The cost_config mirror: sync copies the ci_cost/ files, byte for byte, into
<database>.cost_config (clickhouse_db_schema/ci/000010-cost-config.sql), where
the alert rules read them.

A sync is one synchronous INSERT of every file, one row each under one
synced_at: one block, so one part, written whole or not at all. The rules read
only the latest synced_at, so a revert is a new sync of the older bytes. A sync
whose files all match the latest sync's sha256 is skipped, and every insert is
read back.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from torchci.ci_cost import buckets, config, settings, sources


TABLE = "cost_config"
# The files' names in the table's file column.
OWNER_GROWTH = "owner-growth.json"
RUNNER_LABEL_BUCKETS = "runner-label-buckets.json"
COLUMNS = ("synced_at", "git_sha", "pull_request", "file", "sha256", "json")
# The databases sync writes. ci comes with the workflow that syncs main's
# commits; until then nothing here writes it.
DATABASES = ("fortesting",)
# Synchronous, never buffered with other inserts: the rows are one block.
INSERT_SETTINGS = {"async_insert": 0}
# The most bytes a sync's files may have together. clickhouse_connect sizes
# native blocks by an estimate of the rows' average size: once that reaches
# 2 MiB (2**21, driver/insert.py _calc_block_size; about 4 MiB of files for
# two rows) it sends one row per block, and the insert is no longer one
# block. 1 MiB keeps any number of files to one block with room to spare
# (sources.ClickHouse.insert also pins the block size); the files are about
# 80 KB.
MAX_SYNC_BYTES = 1 << 20
# The PR a squash merge names at the end of its subject.
PR = re.compile(r"\(#(\d+)\)$")
UINT32_MAX = 2**32 - 1


@dataclass
class File:
    """One config file as synced: its name under ci_cost/, where its bytes
    were read, its size in entries, and why the bytes aren't git_sha's ('' when
    they are; shown, not stored: fortesting may sync a copy, ci never will)."""

    name: str
    path: Path
    raw: bytes
    entries: str
    uncommitted: str = ""

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.raw).hexdigest()


@dataclass
class Sync:
    database: str
    git_sha: str
    pull_request: Optional[int]
    files: List[File]

    def sha256s(self) -> Dict[str, str]:
        return {f.name: f.sha256 for f in self.files}

    def too_big(self) -> Optional[str]:
        """Why the files can't be synced in one block; None when they can."""
        size = sum(len(f.raw) for f in self.files)
        if size <= MAX_SYNC_BYTES:
            return None
        sizes = ", ".join(f"{f.name} {len(f.raw):,}" for f in self.files)
        return (
            f"the files have {size:,} bytes ({sizes}), more than the {MAX_SYNC_BYTES:,}"
            " a sync takes: the ClickHouse driver splits a larger insert into"
            " several blocks, so it would no longer be written whole or not at all"
        )

    def rows(self, synced_at: dt.datetime) -> List[List[Any]]:
        """A row per file in COLUMNS order; json is the bytes as UTF-8 text."""
        return [
            [
                synced_at,
                self.git_sha,
                self.pull_request,
                f.name,
                f.sha256,
                f.raw.decode("utf-8"),
            ]
            for f in self.files
        ]


def stamp(t: dt.datetime) -> str:
    """A UTC time as ClickHouse writes a DateTime64(3): 2026-12-29 23:59:59.123."""
    t = t.astimezone(dt.timezone.utc)
    return t.strftime("%Y-%m-%d %H:%M:%S") + f".{t.microsecond // 1000:03d}"


def millis(t: dt.datetime) -> int:
    return int(t.timestamp()) * 1000 + t.microsecond // 1000


# -------------------------------------------------------------------- git


def pr_number(subject: str) -> Optional[int]:
    """The PR a commit subject ends with, "... (#NNNN)"; None without one."""
    found = PR.search(subject.strip())
    n = int(found[1]) if found else 0
    return n if 0 < n <= UINT32_MAX else None


def head() -> Tuple[str, Optional[int]]:
    """The checkout's HEAD commit, all 40 hex digits, and the PR its subject
    names."""
    sha = buckets.git_sha(settings.REPO_ROOT)
    if sha is None:
        raise ValueError(
            f"{settings.REPO_ROOT} isn't a git checkout: sync records the commit"
            " the files were read at"
        )
    subject = subprocess.run(
        ["git", "-C", str(settings.REPO_ROOT), "log", "-1", "--format=%s", sha],
        capture_output=True,
        text=True,
    ).stdout
    return sha, pr_number(subject)


def uncommitted(path: Path, default: Path, raw: bytes, sha: str, flag: str) -> str:
    """Why raw, read from path, isn't the blob at default in sha; ''
    when it is."""
    if path.resolve() != default.resolve():
        return f"{flag} {path}"
    blob = config.at_rev(default, sha, default)
    if blob is None:
        return f"not in {sha[:8]}"
    return "" if blob == raw else f"differs from {sha[:8]}"


# ------------------------------------------------------------- ClickHouse


def _sql(template: str, database: str) -> str:
    if database not in DATABASES:
        raise ValueError(f"sync doesn't write {database}")
    return template.replace("DATABASE.", f"{database}.")


# Not "AS synced_at": WHERE would compare that String alias.
LATEST_SQL = """-- ci_cost:latest_sync
SELECT
    toString(synced_at) AS synced_text,
    toUnixTimestamp64Milli(synced_at) AS synced_ms,
    git_sha,
    file,
    sha256,
    lower(hex(SHA256(json))) AS json_sha256
FROM DATABASE.cost_config
WHERE synced_at = (SELECT max(synced_at) FROM DATABASE.cost_config)
ORDER BY file
"""
# Before an insert, so the skip and the clock check see every finished sync.
# Only then: a read-only user can't send SETTINGS, and a dry run may be one.
CONSISTENT = "SETTINGS select_sequential_consistency = 1\n"

# Waits until this replica has every insert that finished before it.
READ_BACK_SQL = """-- ci_cost:read_back
SELECT file, sha256, lower(hex(SHA256(json))) AS json_sha256
FROM DATABASE.cost_config
WHERE synced_at = fromUnixTimestamp64Milli({synced_ms:Int64}, 'UTC')
ORDER BY file
SETTINGS select_sequential_consistency = 1
"""


@dataclass
class Latest:
    """The latest sync's rows (the single max synced_at): file, sha256,
    json_sha256 (json's, computed in ClickHouse) and git_sha."""

    synced_at: str
    synced_ms: int
    rows: List[Dict[str, Any]]

    @property
    def label(self) -> str:
        shas = sorted({r["git_sha"][:8] for r in self.rows})
        return f"{self.synced_at} ({', '.join(shas)})"

    def changes(self, sync: Sync) -> List[str]:
        """How sync's files differ from these rows; empty when this is a
        complete, intact sync of the same bytes, which sync skips."""
        want = sync.sha256s()
        by_file: Dict[str, List[Dict[str, Any]]] = {}
        for r in self.rows:
            by_file.setdefault(r["file"], []).append(r)
        found = []
        for name, sha in want.items():
            rows = by_file.get(name, [])
            if not rows:
                found.append(f"{name} missing")
            elif len(rows) > 1:
                found.append(f"{name} in {len(rows)} rows")
            elif rows[0]["json_sha256"] != rows[0]["sha256"]:
                found.append(f"{name} doesn't hash to its sha256")
            elif rows[0]["sha256"] != sha:
                found.append(f"{name} changed")
        found += [f"{name} isn't a config file" for name in by_file if name not in want]
        if not found and len({r["git_sha"] for r in self.rows}) > 1:
            found.append("rows from more than one commit")
        return found


def latest(
    client: sources.Client, database: str, consistent: bool = False
) -> Optional[Latest]:
    sql = _sql(LATEST_SQL, database) + (CONSISTENT if consistent else "")
    rows = client.query(sql, {})
    if not rows:
        return None
    return Latest(rows[0]["synced_text"], int(rows[0]["synced_ms"]), rows)


def insert(client: sources.Writer, sync: Sync, synced_at: dt.datetime) -> None:
    """Every file's row in one INSERT, one block."""
    problem = sync.too_big()
    if problem:
        raise ValueError(problem)
    client.insert(
        sync.database, TABLE, COLUMNS, sync.rows(synced_at), dict(INSERT_SETTINGS)
    )


def read_back(client: sources.Client, sync: Sync, synced_at: dt.datetime) -> List[str]:
    """What's wrong with the rows at synced_at: exactly one per file, json
    hashing (in ClickHouse) to its sha256, the sha256 sent. Empty when right."""
    rows = client.query(
        _sql(READ_BACK_SQL, sync.database), {"synced_ms": millis(synced_at)}
    )
    want = sync.sha256s()
    files = sorted(r["file"] for r in rows)
    found = []
    if files != sorted(want):
        found.append(
            f"files {', '.join(files) or 'none'}, not {', '.join(sorted(want))}"
        )
    for r in rows:
        if r["json_sha256"] != r["sha256"]:
            found.append(
                f"{r['file']}: json hashes to {r['json_sha256']}, not its sha256 {r['sha256']}"
            )
        elif r["file"] in want and r["sha256"] != want[r["file"]]:
            found.append(
                f"{r['file']}: sha256 {r['sha256']}, not the {want[r['file']]} sent"
            )
    return found


# ----------------------------------------------------------- alerts' read

# Every row at the single latest synced_at, as the alert rules read it (no
# SETTINGS: alerts plan may use a read-only user).
SYNCED_SQL = """-- ci_cost:synced
SELECT
    toString(synced_at) AS synced_text,
    git_sha,
    pull_request,
    file,
    sha256,
    lower(hex(SHA256(json))) AS json_sha256,
    json
FROM DATABASE.cost_config
WHERE synced_at = (SELECT max(synced_at) FROM DATABASE.cost_config)
ORDER BY file
"""


@dataclass
class Synced:
    """The latest sync in a database, as the alert rules read it."""

    database: str
    rows: List[Dict[str, Any]]

    @property
    def synced_at(self) -> str:
        return self.rows[0]["synced_text"] if self.rows else ""

    @property
    def git_sha(self) -> str:
        return self.rows[0]["git_sha"] if self.rows else ""

    @property
    def pull_request(self) -> Optional[int]:
        pr = self.rows[0].get("pull_request") if self.rows else None
        return None if pr is None else int(pr)

    def _row(self, name: str) -> Dict[str, Any]:
        return next(r for r in self.rows if r["file"] == name)

    def sha256s(self) -> Dict[str, str]:
        return {r["file"]: r["sha256"] for r in self.rows}

    def problems(self) -> List[str]:
        """Why the rules read this sync as no data (rules.RULE_SQL's guards,
        and the files' schemas); empty when it is whole and valid."""
        if not self.rows:
            return ["there is no sync"]
        found = []
        for name in (OWNER_GROWTH, RUNNER_LABEL_BUCKETS):
            n = sum(r["file"] == name for r in self.rows)
            if n != 1:
                found.append(f"{name} in {n} rows, not 1")
        if found:
            return found
        if len({r["git_sha"] for r in self.rows}) > 1:
            found.append("rows from more than one commit")
        for name in (OWNER_GROWTH, RUNNER_LABEL_BUCKETS):
            r = self._row(name)
            if r["json_sha256"] != r["sha256"]:
                found.append(f"{name} doesn't hash to its sha256")
        if found:
            return found
        try:
            if not config.parse(self._row(OWNER_GROWTH)["json"]).owners:
                found.append(f"{OWNER_GROWTH} has no owners")
        except config.ConfigError as e:
            found += [f"{OWNER_GROWTH}: {p}" for p in e.problems]
        try:
            data = json.loads(self._row(RUNNER_LABEL_BUCKETS)["json"])
        except ValueError as e:
            found.append(f"{RUNNER_LABEL_BUCKETS}: not JSON ({e})")
        else:
            found += [
                f"{RUNNER_LABEL_BUCKETS}: {p}" for p in buckets.schema_problems(data)
            ]
        return found

    def owner_growth(self) -> config.OwnerGrowth:
        """The synced owner file (call only when problems() is empty)."""
        return config.parse(self._row(OWNER_GROWTH)["json"])


def synced(client: sources.Client, database: str) -> Synced:
    sql = SYNCED_SQL.replace("DATABASE.", f"{database}.")
    return Synced(database, client.query(sql, {}))


def alerted(cfg: config.OwnerGrowth) -> List[str]:
    """The owners with an elastic growth: the ones the rules alert on."""
    return sorted(
        o
        for o, e in cfg.owners.items()
        if any(e.growth_pct[b] is not None for b in settings.ELASTIC)
    )
