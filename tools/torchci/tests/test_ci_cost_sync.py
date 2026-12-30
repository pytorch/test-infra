"""ci_cost sync: the cost_config mirror, offline.

FakeTable stands in for fortesting.cost_config: it records every insert and
answers sync's two queries (the latest sync, the read back) as their SQL
would, hashing json in Python as SHA256(json) does in ClickHouse. The checkout
is a temporary git repository with ci_cost/'s two files committed.
"""

import contextlib
import datetime as dt
import functools
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from unittest import main, mock, TestCase

from torchci.ci_cost import config, mirror, settings, sources
from torchci.ci_cost.cli import main as cli
from torchci.ci_cost.config import OwnerEntry, OwnerGrowth


# The real checkout's files, read before any test points settings elsewhere.
MAP = settings.RUNNER_LABEL_BUCKETS.read_bytes()
MAP_SHA = hashlib.sha256(MAP).hexdigest()
SCHEMA = settings.REPO_ROOT / "clickhouse_db_schema"
NOW = dt.datetime(2026, 12, 29, 23, 59, 59, 123456, tzinfo=dt.timezone.utc)
FILES = ("owner-growth.json", "runner-label-buckets.json")


def entry(**kw: Any) -> OwnerEntry:
    values: Dict[str, Any] = dict(
        window=("2026-11-10", "2026-11-23"),
        days=14,
        excluded_days=[],
        main_pushes=765,
        runner_label_buckets=MAP_SHA,
        growth_pct=dict(settings.NEW_OWNER_GROWTH),
        baseline={
            "occupancy": {"elastic_cpu": 1.5, "elastic_gpu": 0.25, "fixed": 0.0},
            "test_ratio": {"elastic_cpu": 1.25, "elastic_gpu": 0.5, "fixed": 0.125},
        },
        note="",
    )
    values.update(kw)
    return OwnerEntry(**values)


OWNERS = config.render(
    OwnerGrowth("test_ratio", {"inductor": entry(), "optimizer": entry(note="seeded")})
)
EDITED = OWNERS.replace('"note": "seeded"', '"note": "edited"')


def sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.com",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "core.hooksPath=/dev/null",
            *args,
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


class FakeTable:
    """fortesting.cost_config in memory. tamper, if set, changes the rows an
    insert stores (a lost row, say) before the read back sees them."""

    def __init__(self) -> None:
        self.rows: List[Dict[str, Any]] = []
        self.inserts: List[Dict[str, Any]] = []
        self.queries: List[Tuple[str, Dict[str, Any]]] = []
        self.tamper: Optional[Callable[[List[Dict[str, Any]]], None]] = None

    def query(self, sql: str, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        name = sql.split("\n", 1)[0].split(":", 1)[1]
        self.queries.append((name, params))
        assert "fortesting.cost_config" in sql, sql
        return getattr(self, "_" + name)(params)

    def insert(
        self,
        database: str,
        table: str,
        columns: Sequence[str],
        rows: Sequence[Sequence[Any]],
        settings: Dict[str, Any],
    ) -> None:
        self.inserts.append(
            dict(
                database=database,
                table=table,
                columns=tuple(columns),
                rows=[list(r) for r in rows],
                settings=settings,
            )
        )
        stored = [dict(zip(columns, r)) for r in rows]
        if self.tamper:
            self.tamper(stored)
        self.rows += stored

    def add(self, at: dt.datetime, git_sha: str, files: Dict[str, bytes]) -> None:
        """A sync made earlier."""
        for name, raw in files.items():
            self.rows.append(
                dict(
                    synced_at=at,
                    git_sha=git_sha,
                    file=name,
                    sha256=sha(raw),
                    json=raw.decode(),
                )
            )

    @staticmethod
    def _json_sha256(r: Dict[str, Any]) -> str:
        return sha(r["json"].encode("utf-8"))

    def _latest_sync(self, p: Dict[str, Any]) -> List[Dict[str, Any]]:
        if not self.rows:
            return []
        top = max(r["synced_at"] for r in self.rows)
        return [
            {
                "synced_text": mirror.stamp(r["synced_at"]),
                # JSONEachRow quotes 64-bit integers.
                "synced_ms": str(mirror.millis(r["synced_at"])),
                "git_sha": r["git_sha"],
                "file": r["file"],
                "sha256": r["sha256"],
                "json_sha256": self._json_sha256(r),
            }
            for r in sorted(self.rows, key=lambda r: r["file"])
            if r["synced_at"] == top
        ]

    def _read_back(self, p: Dict[str, Any]) -> List[Dict[str, Any]]:
        return [
            {
                "file": r["file"],
                "sha256": r["sha256"],
                "json_sha256": self._json_sha256(r),
            }
            for r in sorted(self.rows, key=lambda r: r["file"])
            if mirror.millis(r["synced_at"]) == p["synced_ms"]
        ]


class SyncRun(TestCase):
    """sync in a temporary checkout: ci_cost/ holds a seeded owner file and
    the real map, committed as a squash merge "(#9910)"."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name).resolve()
        self.repo = self.dir / "repo"
        (self.repo / "ci_cost").mkdir(parents=True)
        self.owners = self.repo / "ci_cost" / "owner-growth.json"
        self.map = self.repo / "ci_cost" / "runner-label-buckets.json"
        self.owners.write_text(OWNERS)
        self.map.write_bytes(MAP)
        git(self.repo, "init", "-q")
        self.head = self.commit("[torchci] Seed ci_cost owners (#9910)")
        for name, value in (
            ("REPO_ROOT", self.repo),
            ("OWNER_GROWTH", self.owners),
            ("RUNNER_LABEL_BUCKETS", self.map),
        ):
            patcher = mock.patch.object(settings, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.fake = FakeTable()

    def commit(self, subject: str, add: bool = True) -> str:
        if add:
            git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "--no-verify", "--allow-empty", "-m", subject)
        return git(self.repo, "rev-parse", "HEAD")

    def run_cli(self, *args: str, now: dt.datetime = NOW) -> Tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stderr(err):
            try:
                code = cli(["sync", *args], client=self.fake, now=now, out=out)
            except SystemExit as e:  # argparse rejected the arguments
                code = int(e.code or 0)
        return code, out.getvalue(), err.getvalue()

    def ok(self, *args: str, **kw: Any) -> str:
        code, out, err = self.run_cli("--database", "fortesting", *args, **kw)
        self.assertEqual(code, 0, err)
        return out

    def fails(self, *args: str, want: str, code: int = 1, inserted: int = 0) -> str:
        got, _, err = self.run_cli(*args)
        self.assertEqual(got, code, err)
        self.assertIn(want, err)
        self.assertEqual(len(self.fake.inserts), inserted)
        return err

    def refused(self, *args: str, want: str) -> None:
        """Refused before any ClickHouse call."""
        self.fails("--database", "fortesting", *args, want=want)
        self.assertEqual(self.fake.queries, [])

    def row(self, insert: int, file: str) -> Dict[str, Any]:
        i = self.fake.inserts[insert]
        return next(
            dict(zip(i["columns"], r))
            for r in i["rows"]
            if r[i["columns"].index("file")] == file
        )

    def query_names(self) -> List[str]:
        return [name for name, _ in self.fake.queries]


class TestDryRun(SyncRun):
    def test_prints_what_it_would_insert_and_writes_nothing(self):
        out = self.ok()
        self.assertEqual(self.fake.inserts, [])
        self.assertEqual(self.query_names(), ["latest_sync"])
        self.assertIn("fortesting.cost_config, one sync of 2 files:", out)
        self.assertIn(
            "synced_at     the time of the insert, to the millisecond (UTC)", out
        )
        self.assertIn(f"git_sha       {self.head}\n", out)
        self.assertIn("pull_request  9910\n", out)
        self.assertIn("uncommitted   no\n", out)
        owners = OWNERS.encode()
        self.assertRegex(
            out, rf"owner-growth\.json +{sha(owners)} +{len(owners)} +2 owners\n"
        )
        labels = len(json.loads(MAP)["labels"])
        self.assertRegex(
            out,
            rf"runner-label-buckets\.json +{MAP_SHA} +{len(MAP)} +{labels} labels\n",
        )
        self.assertIn("No sync in fortesting.cost_config yet.", out)
        self.assertIn("Dry run: would insert 2 rows; pass --execute to insert.", out)

    def test_says_whether_it_would_skip(self):
        self.fake.add(
            NOW - dt.timedelta(hours=1),
            self.head,
            {"owner-growth.json": OWNERS.encode(), "runner-label-buckets.json": MAP},
        )
        out = self.ok()
        self.assertIn(
            "fortesting.cost_config: unchanged since 2026-12-29 22:59:59.123"
            f" ({self.head[:8]}); nothing to insert.",
            out,
        )
        self.assertNotIn("Dry run", out)
        self.owners.write_text(EDITED)
        out = self.ok()
        self.assertIn(f"({self.head[:8]}): owner-growth.json changed.", out)
        self.assertIn("Dry run: would insert 2 rows", out)
        self.assertEqual(self.fake.inserts, [])


class TestExecute(SyncRun):
    def test_one_insert_of_both_rows_with_the_exact_bytes(self):
        out = self.ok("--execute")
        self.assertEqual(len(self.fake.inserts), 1)
        insert = self.fake.inserts[0]
        self.assertEqual(
            (
                insert["database"],
                insert["table"],
                insert["columns"],
                insert["settings"],
            ),
            ("fortesting", "cost_config", mirror.COLUMNS, {"async_insert": 0}),
        )
        self.assertEqual(len(insert["rows"]), 2)
        at = NOW.replace(microsecond=123000)
        for file, raw in (
            ("owner-growth.json", OWNERS.encode()),
            ("runner-label-buckets.json", MAP),
        ):
            with self.subTest(file=file):
                row = self.row(0, file)
                self.assertEqual(row["synced_at"], at)
                self.assertEqual(row["synced_at"].tzinfo, dt.timezone.utc)
                self.assertEqual(row["git_sha"], self.head)
                self.assertEqual(row["pull_request"], 9910)
                self.assertEqual(row["json"].encode("utf-8"), raw)
                self.assertEqual(row["sha256"], sha(raw))
        self.assertEqual(self.query_names(), ["latest_sync", "read_back"])
        self.assertEqual(self.fake.queries[1][1], {"synced_ms": mirror.millis(at)})
        self.assertIn(
            "Inserted 2 rows into fortesting.cost_config at 2026-12-29 23:59:59.123,"
            " and read them back",
            out,
        )

    def test_a_bad_read_back_exits_1_and_the_rows_stay(self):
        def lose_one(rows):
            del rows[1]

        def change_json(rows):
            rows[0]["json"] += " "

        def other_bytes(rows):
            rows[0]["json"] = "{}"
            rows[0]["sha256"] = sha(b"{}")

        for tamper, want in (
            (
                lose_one,
                "files owner-growth.json, not owner-growth.json, runner-label-buckets.json",
            ),
            (change_json, "owner-growth.json: json hashes to"),
            (other_bytes, f"owner-growth.json: sha256 {sha(b'{}')}, not the"),
        ):
            with self.subTest(want=want):
                self.fake = FakeTable()
                self.fake.tamper = tamper
                code, _, err = self.run_cli("--database", "fortesting", "--execute")
                self.assertEqual(code, 1, err)
                self.assertIn(
                    "inserted into fortesting.cost_config at 2026-12-29 23:59:59.123, but the read back found:",
                    err,
                )
                self.assertIn(want, err)
                self.assertIn("Run sync again, which skips a good one.", err)
                self.assertEqual(len(self.fake.inserts), 1)
                self.assertTrue(self.fake.rows, "the rows stay")

    def test_a_failed_read_back_says_the_rows_were_inserted(self):
        query = self.fake.query

        def failing(sql, params):
            if sql.startswith("-- ci_cost:read_back"):
                raise ValueError(
                    "ClickHouse at ch.example rejected the request (error code 164)"
                )
            return query(sql, params)

        self.fake.query = failing  # type: ignore[method-assign]
        err = self.fails(
            "--database",
            "fortesting",
            "--execute",
            want="inserted into fortesting.cost_config at 2026-12-29 23:59:59.123, but the"
            " read back failed: ClickHouse at ch.example rejected the request (error code 164).",
            inserted=1,
        )
        self.assertIn("Run sync again, which skips a good one.", err)

    def test_a_failed_insert_may_have_landed(self):
        def failing(*args: Any, **kw: Any) -> None:
            raise ValueError(
                "couldn't connect to ClickHouse at ch.example (ReadTimeout)"
            )

        self.fake.insert = failing  # type: ignore[method-assign]
        err = self.fails(
            "--database",
            "fortesting",
            "--execute",
            want="the insert into fortesting.cost_config at 2026-12-29 23:59:59.123"
            " failed: couldn't connect to ClickHouse at ch.example (ReadTimeout). It"
            " may still have landed; run sync again, which skips it if so.",
        )
        self.assertNotIn("read back", err)

    def test_only_an_insert_reads_the_latest_sync_consistently(self) -> None:
        sql: List[str] = []
        query = self.fake.query

        def recording(text: str, params: Dict[str, Any]) -> List[Dict[str, Any]]:
            sql.append(text)
            return query(text, params)

        self.fake.query = recording  # type: ignore[method-assign]
        self.ok()
        self.ok("--execute")
        latest = [q for q in sql if q.startswith("-- ci_cost:latest_sync")]
        self.assertEqual(len(latest), 2)
        # A dry run may use a read-only user, which can't send SETTINGS.
        self.assertNotIn("SETTINGS", latest[0])
        self.assertIn("SETTINGS select_sequential_consistency = 1", latest[1])

    def test_a_bad_latest_sync_is_replaced(self):
        # The latest sync lost a row: syncing the same bytes again inserts.
        self.fake.tamper = lambda rows: rows.pop()
        self.run_cli("--database", "fortesting", "--execute")
        self.fake.tamper = None
        out = self.ok("--execute", now=NOW + dt.timedelta(seconds=1))
        self.assertIn("runner-label-buckets.json missing.", out)
        self.assertEqual(len(self.fake.inserts), 2)

    def test_skips_when_unchanged_and_syncs_a_revert(self):
        self.ok("--execute")
        first = self.row(0, "owner-growth.json")["sha256"]
        out = self.ok("--execute", now=NOW + dt.timedelta(minutes=1))
        self.assertIn(
            f"unchanged since 2026-12-29 23:59:59.123 ({self.head[:8]}); nothing to insert.",
            out,
        )
        self.assertEqual(len(self.fake.inserts), 1)

        # A new commit with the same bytes is unchanged too.
        self.commit("[torchci] Unrelated (#9911)")
        self.ok("--execute", now=NOW + dt.timedelta(minutes=2))
        self.assertEqual(len(self.fake.inserts), 1)

        self.owners.write_text(OWNERS.replace('"elastic_cpu": 25', '"elastic_cpu": 40'))
        changed = self.commit("[torchci] Raise growth (#9912)")
        self.ok("--execute", now=NOW + dt.timedelta(minutes=3))
        self.assertEqual(len(self.fake.inserts), 2)
        self.assertNotEqual(self.row(1, "owner-growth.json")["sha256"], first)
        self.assertEqual(self.row(1, "owner-growth.json")["git_sha"], changed)

        # The revert is a new sync of the older bytes.
        self.owners.write_text(OWNERS)
        self.commit('Revert "[torchci] Raise growth (#9912)" (#9913)')
        out = self.ok("--execute", now=NOW + dt.timedelta(minutes=4))
        self.assertIn("owner-growth.json changed.", out)
        self.assertEqual(len(self.fake.inserts), 3)
        self.assertEqual(self.row(2, "owner-growth.json")["sha256"], first)
        self.assertEqual(self.row(2, "owner-growth.json")["pull_request"], 9913)

    def test_skip_reads_only_the_latest_sync(self):
        # An older sync of these bytes doesn't count: the latest has others.
        files = {"owner-growth.json": OWNERS.encode(), "runner-label-buckets.json": MAP}
        self.fake.add(NOW - dt.timedelta(hours=2), self.head, files)
        self.fake.add(
            NOW - dt.timedelta(hours=1),
            self.head,
            {**files, "owner-growth.json": b"{}"},
        )
        self.ok("--execute")
        self.assertEqual(len(self.fake.inserts), 1)

    def test_refuses_a_clock_behind_the_latest_sync(self):
        self.fake.add(
            NOW + dt.timedelta(seconds=5), self.head, {"owner-growth.json": b"{}"}
        )
        err = self.fails(
            "--database", "fortesting", "--execute", want="isn't before now"
        )
        self.assertIn("clock behind", err)

    def test_a_missing_table_is_named(self):
        def missing(sql, params):
            raise ValueError(
                "ClickHouse at ch.example rejected the request (error code 60)"
            )

        self.fake.query = missing  # type: ignore[method-assign]
        self.fails(
            "--database",
            "fortesting",
            want="Is there a fortesting.cost_config? clickhouse_db_schema/ci/000010-cost-config.sql creates it.",
        )


class TestUncommitted(SyncRun):
    """Shown, not stored: the rows are the same either way."""

    def uncommitted(self, *args: str) -> str:
        out = self.ok("--execute", *args)
        self.assertEqual(len(self.fake.inserts[-1]["rows"][0]), len(mirror.COLUMNS))
        self.fake = FakeTable()
        return next(x for x in out.splitlines() if x.startswith("  uncommitted"))

    def test_a_clean_checkout(self):
        self.assertEqual(self.uncommitted(), "  uncommitted   no")

    def test_an_edited_file(self):
        self.owners.write_text(EDITED)
        self.assertEqual(
            self.uncommitted(),
            f"  uncommitted   owner-growth.json: differs from {self.head[:8]}",
        )

    def test_an_override(self):
        copy = self.dir / "seeded.json"
        copy.write_text(OWNERS)
        self.assertEqual(
            self.uncommitted("--file", str(copy)),
            f"  uncommitted   owner-growth.json: --file {copy}",
        )
        map_copy = self.dir / "map.json"
        map_copy.write_bytes(MAP)
        self.assertEqual(
            self.uncommitted("--buckets-file", str(map_copy)),
            f"  uncommitted   runner-label-buckets.json: --buckets-file {map_copy}",
        )
        # Naming the checkout's own file isn't an override.
        self.assertEqual(
            self.uncommitted("--file", str(self.owners)), "  uncommitted   no"
        )

    def test_a_file_not_in_head(self):
        git(self.repo, "rm", "-q", "--cached", "ci_cost/owner-growth.json")
        head = self.commit("[torchci] Untrack the owners", add=False)
        self.assertEqual(
            self.uncommitted(),
            f"  uncommitted   owner-growth.json: not in {head[:8]}",
        )


class TestPr(SyncRun):
    def test_parses_the_squash_subject(self):
        for subject, want in (
            ("[torchci] Seed ci_cost owners (#9910)", 9910),
            ("Seed (#9910)  ", 9910),
            ('Revert "Seed (#9910)" (#9913)', 9913),
            ("Seed (#9910) and more", None),
            ("Seed #9910", None),
            ("(#9910) Seed", None),
            ("Seed (#0)", None),
            (f"Seed (#{2**32})", None),
            ("", None),
        ):
            with self.subTest(subject=subject):
                self.assertEqual(mirror.pr_number(subject), want)

    def test_null_without_one(self):
        self.commit("A local commit")
        out = self.ok("--execute")
        self.assertIn("pull_request  NULL\n", out)
        self.assertIsNone(self.row(0, "owner-growth.json")["pull_request"])


class TestRefusals(SyncRun):
    def test_only_fortesting(self):
        for db in ("ci", "default"):
            with self.subTest(db=db):
                self.fails(
                    "--database",
                    db,
                    "--execute",
                    want=f"sync writes only --database fortesting, not {db}",
                )
        self.assertEqual(self.fake.queries, [])
        self.fails("--execute", want="--database", code=2)

    def test_an_owner_file_that_fails_check(self):
        self.owners.write_text(OWNERS.rstrip("\n"))
        self.refused("--execute", want="owner-growth.json fails check")

    def test_a_map_that_fails_check(self):
        self.map.write_bytes(MAP.replace(b'"bucket": "fixed"', b'"bucket": "spot"', 1))
        self.refused("--execute", want="runner-label-buckets.json fails check")

    def test_an_empty_map(self):
        text = MAP.decode()
        start = text.index('"labels": {')
        self.map.write_text(text[:start] + '"labels": {}\n}\n')
        self.refused("--execute", want="labels must be a non-empty object")

    def test_no_owners(self):
        self.owners.write_text(config.render(OwnerGrowth("test_ratio")))
        err = self.fails("--database", "fortesting", "--execute", want="has no owners")
        self.assertIn("pass --file with a seeded copy", err)
        self.assertEqual(self.fake.queries, [])

    def test_a_missing_file(self):
        self.refused(
            "--file", str(self.dir / "nope.json"), want="nope.json doesn't exist"
        )

    def test_files_too_big_for_one_block(self):
        # Schema-valid, and canonical: a long note makes the owner file 5 MB.
        big = config.render(
            OwnerGrowth("test_ratio", {"inductor": entry(note="x" * 5_000_000)})
        )
        self.assertEqual(config.problems(big.encode()), [])
        self.owners.write_text(big)
        size = len(big) + len(MAP)
        for args in ((), ("--execute",)):
            with self.subTest(args=args):
                self.refused(
                    *args,
                    want=f"sync refuses this: the files have {size:,} bytes"
                    f" (owner-growth.json {len(big):,}, runner-label-buckets.json"
                    f" {len(MAP):,}), more than the 1,048,576 a sync takes: the"
                    " ClickHouse driver splits a larger insert into several blocks",
                )
        # Just under the limit is fine.
        note = "x" * (mirror.MAX_SYNC_BYTES - len(MAP) - len(OWNERS))
        fits = config.render(OwnerGrowth("test_ratio", {"inductor": entry(note=note)}))
        self.assertLessEqual(len(fits) + len(MAP), mirror.MAX_SYNC_BYTES)
        self.owners.write_text(fits)
        self.ok("--execute")
        self.assertEqual(len(self.fake.inserts), 1)

    def test_insert_refuses_files_too_big_for_one_block(self):
        sync = mirror.Sync(
            "fortesting",
            "a" * 40,
            None,
            [
                mirror.File(name, Path(name), raw, "")
                for name, raw in (
                    ("owner-growth.json", b"x" * mirror.MAX_SYNC_BYTES),
                    ("runner-label-buckets.json", MAP),
                )
            ],
        )
        with self.assertRaisesRegex(ValueError, "more than the 1,048,576 a sync takes"):
            mirror.insert(self.fake, sync, NOW)
        self.assertEqual(self.fake.inserts, [])


# cost_config's column types, as the driver reads them from DESCRIBE TABLE.
TYPES = (
    "DateTime64(3, 'UTC')",
    "String",
    "Nullable(UInt32)",
    "LowCardinality(String)",
    "String",
    "String",
)


def insert_context(
    table: str,
    column_names: Sequence[str],
    database: str,
    settings: Optional[Dict[str, Any]] = None,
    context_class: Any = None,
) -> Any:
    """clickhouse_connect's create_insert_context, without the DESCRIBE."""
    from clickhouse_connect.datatypes.registry import get_from_name
    from clickhouse_connect.driver.insert import InsertContext

    return (context_class or InsertContext)(
        f"{database}.{table}",
        column_names,
        [get_from_name(t) for t in TYPES],
        settings=settings,
    )


def sync_rows(owner_bytes: int) -> List[List[Any]]:
    return [
        [NOW, "a" * 40, None, "owner-growth.json", "0" * 64, "x" * owner_bytes],
        [NOW, "a" * 40, None, "runner-label-buckets.json", "0" * 64, MAP.decode()],
    ]


class TestClient(TestCase):
    """sources.ClickHouse's insert, and sync's errors through the real client."""

    ENV = {
        "CLICKHOUSE_ENDPOINT": "https://ch.example:9440",
        "CLICKHOUSE_USERNAME": "writer",
        "CLICKHOUSE_PASSWORD": "not-a-real-secret",
    }

    def client(self, context_class: Any = None) -> mock.Mock:
        client = mock.Mock()
        client.create_insert_context.side_effect = functools.partial(
            insert_context, context_class=context_class
        )
        return client

    def insert(self, client: mock.Mock, rows: List[List[Any]]) -> None:
        factory = mock.Mock(return_value=client)
        with mock.patch.dict(os.environ, self.ENV), mock.patch(
            "clickhouse_connect.get_client", factory
        ):
            sources.ClickHouse().insert(
                "fortesting", "cost_config", mirror.COLUMNS, rows, {"async_insert": 0}
            )
        self.assertEqual(factory.call_args.kwargs["port"], 9440)

    def test_the_driver_splits_large_rows(self):
        """What the pin guards against: the driver sizes blocks by its estimate
        of the rows' average size, one row per block from 2 MiB."""
        for owner_bytes, blocks in ((2_000_000, 1), (5_000_000, 2)):
            with self.subTest(owner_bytes=owner_bytes):
                ctx = insert_context("cost_config", mirror.COLUMNS, "fortesting")
                ctx.data = sync_rows(owner_bytes)
                self.assertEqual(len(list(ctx.next_block())), blocks)

    def test_insert_is_one_block(self):
        # Even rows the driver would split (the sync's size limit refuses them first).
        for owner_bytes in (100, 5_000_000):
            with self.subTest(owner_bytes=owner_bytes):
                rows = sync_rows(owner_bytes)
                client = self.client()
                self.insert(client, rows)
                client.create_insert_context.assert_called_once_with(
                    "cost_config",
                    list(mirror.COLUMNS),
                    "fortesting",
                    settings={"async_insert": 0},
                )
                (call,) = client.insert.call_args_list
                ctx = call.kwargs["context"]
                self.assertEqual(call.args, ())
                self.assertEqual(ctx.data, rows)
                blocks = list(ctx.next_block())
                self.assertEqual([b.row_count for b in blocks], [2])

    def test_insert_refuses_a_driver_that_would_split(self):
        from clickhouse_connect.driver.insert import InsertContext

        class Splits(InsertContext):  # a driver that ignores the pinned size
            def _calc_block_size(self) -> int:
                return 1

        client = self.client(Splits)
        with self.assertRaisesRegex(
            ValueError, "split 2 rows into blocks of 1: refusing an insert"
        ):
            self.insert(client, sync_rows(100))
        client.insert.assert_not_called()

    def test_a_failed_insert_is_one_line(self):
        from clickhouse_connect.driver.exceptions import DatabaseError

        client = mock.Mock()
        client.create_insert_context.side_effect = insert_context
        client.raw_query.return_value = b""  # no sync yet
        client.insert.side_effect = DatabaseError(
            "HTTPDriver for https://ch.example:9440 received ClickHouse error code"
            " 497\n Code: 497. DB::Exception: writer: password s3cret"
        )
        err = io.StringIO()
        # The committed owner file has no owners: sync a seeded copy.
        with tempfile.TemporaryDirectory() as tmp:
            seeded = Path(tmp) / "owner-growth.json"
            seeded.write_text(OWNERS)
            with mock.patch.dict(os.environ, self.ENV), mock.patch(
                "clickhouse_connect.get_client", mock.Mock(return_value=client)
            ), contextlib.redirect_stderr(err):
                code = cli(
                    ["sync", "--database", "fortesting", "--execute"]
                    + ["--file", str(seeded)],
                    out=io.StringIO(),
                )
        self.assertEqual(code, 1)
        self.assertRegex(
            err.getvalue(),
            r"^error: the insert into fortesting\.cost_config at [0-9: .-]+ failed:"
            r" ClickHouse at ch\.example:9440 rejected the request \(error code 497\)\."
            r" It may still have landed; run sync again, which skips it if so\.\n$",
        )
        self.assertNotIn("s3cret", err.getvalue())


class TestMigration(TestCase):
    """clickhouse_db_schema/ci/000010-cost-config.sql, as migrate.py reads it."""

    def test_creates_cost_config_with_the_columns_sync_inserts(self):
        sys.path.insert(0, str(SCHEMA))
        self.addCleanup(sys.path.remove, str(SCHEMA))
        import migrate

        found = [m for m in migrate.migrations(SCHEMA / "ci") if m.version == 10]
        self.assertEqual([m.name for m in found], ["000010-cost-config.sql"])
        (m,) = found
        self.assertEqual(migrate.created_objects(m), [("TABLE", "cost_config")])
        self.assertEqual(len(m.statements), 1)
        flat = " ".join(m.statements[0].split())
        body = flat[flat.index("(") + 1 : flat.rindex(") ENGINE")]
        columns = [c.strip().split(" ", 1) for c in _top_level(body)]
        self.assertEqual(
            columns,
            [
                ["synced_at", "DateTime64(3, 'UTC')"],
                ["git_sha", "String"],
                ["pull_request", "Nullable(UInt32)"],
                ["file", "LowCardinality(String)"],
                ["sha256", "String"],
                ["json", "String CODEC(ZSTD(3))"],
            ],
        )
        self.assertEqual(tuple(c[0] for c in columns), mirror.COLUMNS)
        self.assertTrue(
            flat.endswith(") ENGINE = MergeTree ORDER BY (synced_at, file)")
        )


def _top_level(text: str) -> List[str]:
    """text split on the commas outside parentheses."""
    parts, depth, start = [], 0, 0
    for i, ch in enumerate(text):
        depth += {"(": 1, ")": -1}.get(ch, 0)
        if ch == "," and depth == 0:
            parts.append(text[start:i])
            start = i + 1
    return parts + [text[start:]]


if __name__ == "__main__":
    main()
