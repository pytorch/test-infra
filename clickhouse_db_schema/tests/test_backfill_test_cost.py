"""Tests of ci/backfill_test_cost.py.

The unit tests need no ClickHouse: arguments, which S3 keys are kept, the
ListObjectsV2 parsing and paging, the snapshot check, the plans and checks,
and a dry run that sends only reads.

BackfillEndToEnd runs the script on a throwaway ClickHouse: the ci migrations
applied to a ci database, minimal default.workflow_job and workflow_run
tables, reports served by a local HTTP server that answers ListObjectsV2 and
GET as S3 does, and the replicator's own adapter storing them. Expired days'
reports are stored in a separate database without ci.runs' TTL (history),
where 000007's query computes the ground truth, and, with pull request runs
relabelled 'other', the 000005-style baseline the backfill starts from.
Skipped unless CLICKHOUSE_E2E_HOST is set. Locally, with a server whose
127.0.0.1 is this machine's (host network):

    cd clickhouse_db_schema/tests
    CLICKHOUSE_E2E_HOST=127.0.0.1 CLICKHOUSE_E2E_PORT=18124 \\
        CLICKHOUSE_E2E_USER=default CLICKHOUSE_E2E_PASSWORD=test \\
        python3 -m unittest test_backfill_test_cost -v

It creates and drops the databases ci, fortesting and history and two tables
in default, so it refuses a server that is not local
(CLICKHOUSE_E2E_ALLOW_REMOTE=1 allows a remote sandbox) or that already has
any of them.
"""

import contextlib
import http.server
import io
import json
import os
import re
import sys
import threading
import unittest
import urllib.parse
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Dict, List, Tuple
from unittest import mock


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ci"))
import backfill_test_cost as backfill  # noqa: E402
from test_test_cost_migration import SERVICE_WIDE, SOURCE_TABLES  # noqa: E402


stage, reports, migrate = backfill.stage, backfill.reports, backfill.migrate
lam = reports.lam
HOST = os.environ.get("CLICKHOUSE_E2E_HOST", "")
BUCKET = "gha-artifacts"
OLD = datetime(2026, 1, 1, tzinfo=timezone.utc)


def listing_xml(objects: List[Tuple[str, datetime]], token: str = "") -> bytes:
    """A ListObjectsV2 page, truncated when token is given."""
    contents = "".join(
        f"<Contents><Key>{k}</Key><LastModified>{m.strftime('%Y-%m-%dT%H:%M:%S.000Z')}"
        "</LastModified><Size>1</Size></Contents>"
        for k, m in objects
    )
    more = (
        f"<IsTruncated>true</IsTruncated><NextContinuationToken>{token}</NextContinuationToken>"
        if token
        else "<IsTruncated>false</IsTruncated>"
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
        f"<Name>{BUCKET}</Name>{contents}{more}</ListBucketResult>"
    ).encode()


class UnitTests(unittest.TestCase):
    def test_arguments(self):
        args = backfill.parse_args(["--days", "2026-11-01:2026-11-03", "--repo", "a/b"])
        self.assertEqual(
            args.days, [date(2026, 11, 1), date(2026, 11, 2), date(2026, 11, 3)]
        )
        self.assertFalse(args.execute or args.write_ci)
        args = backfill.parse_args(
            [
                "--days",
                "2026-11-01:2026-11-01",
                "--execute",
                backfill.DANGEROUSLY_AND_IRREVERSIBLY_WRITE_CI,
            ]
        )
        self.assertTrue(args.execute and args.write_ci)
        bad = [
            ["--days", "2026-11-01"],
            ["--days", "2026-11-31:2026-12-01"],
            ["--days", "2026-11-03:2026-11-01"],
            ["--days", "x:y"],
            [
                "--days",
                "2026-11-01:2026-11-01",
                backfill.DANGEROUSLY_AND_IRREVERSIBLY_WRITE_CI,
            ],
            ["--days", "2026-11-01:2026-11-01", "--s3-base-url", "https://x/'+y"],
            ["--days", "2026-11-01:2026-11-01", "--s3-base-url", "https://x/{a,b}"],
            ["--days", "2026-11-01:2026-11-01", "--dangerously"],
        ]
        bad += [
            ["--days", "2026-11-01:2026-11-01", "--repo", repo]
            for repo in [
                "pytorch",
                "a/b/c",
                "../x",
                "a/..",
                "./b",
                "a b/c",
                "a/b'",
                "pyé/x",
                "",
            ]
        ]
        for argv in bad:
            with self.subTest(argv=argv), contextlib.redirect_stderr(
                io.StringIO()
            ), self.assertRaises(SystemExit):
                backfill.parse_args(argv)

    def test_kept_reports(self):
        good = "torchci-reports/pytorch/pytorch/7/70/test_nn-1234.report.jsonl"
        listing = [
            (good, OLD),
            (
                "torchci-reports/pytorch/pytorch/7/71/test_nn-1.report.jsonl",
                OLD,
            ),  # other job
            (
                "torchci-reports/pytorch/pytorch/8/70/test_nn-1.report.jsonl",
                OLD,
            ),  # other run
            (
                "torchci-reports/pytorch/vision/7/70/test_nn-1.report.jsonl",
                OLD,
            ),  # other repo
            ("torchci-reports/pytorch/pytorch/7/70/a'b.report.jsonl", OLD),
            ("torchci-reports/pytorch/pytorch/7/70/{a,b}.report.jsonl", OLD),
            ("torchci-reports/pytorch/pytorch/7/70/a,b.report.jsonl", OLD),
            ("torchci-reports/pytorch/pytorch/7/70/../x.report.jsonl", OLD),
            ("torchci-reports/pytorch/pytorch/7/70/x/y.report.jsonl", OLD),
            ("torchci-reports/pytorch/pytorch/7/70/tést.report.jsonl", OLD),
            ("torchci-reports/pytorch/pytorch/7/70/a b.report.jsonl", OLD),
            ("torchci-reports/pytorch/pytorch/7/70/test_nn.report.json", OLD),
            ("torchci-reports/pytorch/pytorch/7/70/test_nn.report.jsonl\n", OLD),
        ]
        self.assertEqual(
            reports.kept_reports(listing, "pytorch/pytorch", 7, {70}), [(good, OLD)]
        )

    def test_listing_pages(self):
        a = (
            "torchci-reports/o/r/1/2/a.report.jsonl",
            datetime(2026, 11, 2, 3, 4, 5, tzinfo=timezone.utc),
        )
        b = ("torchci-reports/o/r/1/2/b.report.jsonl", OLD)
        pages = {"": listing_xml([a], token="t/1+="), "t/1+=": listing_xml([b])}
        asked = []

        def get(url):
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
            asked.append(query)
            return pages[query.get("continuation-token", [""])[0]]

        self.assertEqual(
            reports.list_prefix("https://s3.example", "torchci-reports/o/r/1/", get),
            [a, b],
        )
        self.assertEqual([q["prefix"] for q in asked], [["torchci-reports/o/r/1/"]] * 2)
        self.assertEqual(
            [q.get("continuation-token") for q in asked], [None, ["t/1+="]]
        )
        self.assertEqual(reports.parse_listing(listing_xml([])), ([], None))
        with self.assertRaises(ValueError):
            reports.parse_listing(listing_xml([a]).replace(b"false", b"true"))

    def test_snapshot_check(self):
        at = "2026-11-05 03:30:00.000"
        just_before = datetime(2026, 11, 5, 3, 24, 59, tzinfo=timezone.utc)
        within = datetime(2026, 11, 5, 3, 25, 0, tzinfo=timezone.utc)
        self.assertFalse(reports.late([("k", just_before), ("j", OLD)], at))
        self.assertTrue(reports.late([("k", just_before), ("j", within)], at))
        self.assertFalse(reports.late([], at))

    def test_batch_url(self):
        keys = [
            "torchci-reports/o/r/1/2/a.report.jsonl",
            "torchci-reports/o/r/1/3/b.report.jsonl",
        ]
        self.assertEqual(
            reports.batch_url("http://h/b", keys[:1]), f"http://h/b/{keys[0]}"
        )
        self.assertEqual(
            reports.batch_url("http://h/b", keys), "http://h/b/{" + ",".join(keys) + "}"
        )

    def test_plans(self):
        flow = stage.Workflow("w")
        self.assertEqual(flow.plan, stage.OTHER)
        flow.jobs[stage.PR] = {1: 10, 2: 10}
        self.assertEqual(flow.plan, stage.PR)
        flow.jobs[stage.OTHER] = {3: 11}
        self.assertEqual(
            (flow.plan, flow.small, flow.large), ("mixed", stage.OTHER, stage.PR)
        )
        flow.jobs[stage.OTHER] = {3: 11, 4: 12}
        self.assertEqual((flow.small, flow.large), (stage.PR, stage.OTHER))

    def test_total_checks(self):
        ms = dict.fromkeys(stage.MS, 1000)
        old = {"a": dict(rows=2, **ms), "b": dict(rows=1, **ms)}
        with contextlib.redirect_stdout(io.StringIO()):
            # 1 ms per row: 3 rows between both sides of a.
            near = {
                "a": dict(ms, rows=1, held_milliseconds=1003),
                "b": dict(rows=1, **ms),
            }
            self.assertEqual(backfill.problems_of(near, old, ["a", "b"]), [])
            far = {
                "a": dict(ms, rows=1, held_milliseconds=1004),
                "b": dict(rows=1, **ms),
            }
            self.assertEqual(len(backfill.problems_of(far, old, ["a", "b"])), 1)
            # A recomputed workflow may gain report time (reports the baseline
            # lacked), and stray by MAX_DRIFT percent plus 1 ms per row: on
            # the wall time either way, on report time downwards only.
            moved = dict(ms, rows=1, held_milliseconds=5000)
            moved["occupancy_runner_milliseconds"] = 1013
            self.assertEqual(
                backfill.problems_of({"a": moved, "b": old["b"]}, old, ["b"]), []
            )
            moved["occupancy_runner_milliseconds"] = 1014
            self.assertEqual(
                len(backfill.problems_of({"a": moved, "b": old["b"]}, old, ["b"])), 1
            )
            lost = dict(ms, rows=1, held_milliseconds=987)
            self.assertEqual(
                backfill.problems_of({"a": lost, "b": old["b"]}, old, ["b"]), []
            )
            lost["held_milliseconds"] = 986
            self.assertEqual(
                len(backfill.problems_of({"a": lost, "b": old["b"]}, old, ["b"])), 1
            )
            # A workflow missing from either side.
            self.assertEqual(
                len(backfill.problems_of({"a": old["a"]}, old, ["a", "b"])), 5
            )
            self.assertEqual(len(backfill.problems_of(old, {"a": old["a"]}, [])), 2)

    def test_jobs_cte(self):
        sql = stage.jobs_cte(
            stage.Day("o/r", date(2026, 11, 1)).view(retention_floor="1970-01-01")
        )
        self.assertTrue(sql.startswith("WITH") and sql.endswith(")"))
        self.assertIn("    jobs AS (", sql)
        self.assertNotIn("module_runs", sql)
        self.assertIn("toDate('2026-11-02')", sql)
        self.assertIn("repository_full_name = 'o/r'", sql)

    def test_dry_run_only_reads(self):
        day = datetime.now(timezone.utc).date() - timedelta(30)
        sent = []
        columns = [
            {
                "name": c,
                "type": "Enum8('push:main' = 1, 'other' = 2, 'pull_request' = 3)"
                if c == "trigger"
                else "x",
            }
            for c in stage.COLUMNS
        ]
        totals = [
            dict(workflow_path=p, rows=1, **dict.fromkeys(stage.MS, 1))
            for p in ("m.yml", "p.yml")
        ]
        jobs = [
            {"path": "m.yml", "trigger": stage.PR, "job": "70", "run": "7"},
            {"path": "m.yml", "trigger": stage.OTHER, "job": "80", "run": "8"},
            {"path": "m.yml", "trigger": stage.OTHER, "job": "81", "run": "8"},
            {"path": "p.yml", "trigger": stage.PR, "job": "90", "run": "9"},
        ]
        answers = [
            ("FROM system.columns", columns),
            ("AS at FROM ci.test_cost", [{"at": "2026-11-05 03:30:00.000"}]),
            ("AS at FROM fortesting.test_cost", [{"at": ""}]),
            ("AS floor FROM ci.runs", [{"floor": str(day + timedelta(1))}]),
            ("j.workflow_path AS path", jobs),
            ("GROUP BY workflow_path", totals),
        ]

        class Executor:
            def run(self, sql):
                sent.append(sql)
                for marker, rows in answers:
                    if marker in sql:
                        return "".join(json.dumps(row) + "\n" for row in rows)
                raise AssertionError(f"unexpected statement {sql[:200]}")

        listed = []

        def fetch(url):
            listed.append(url)
            return listing_xml([("torchci-reports/o/r/7/70/a-1.report.jsonl", OLD)])

        out = io.StringIO()
        with mock.patch.object(backfill, "connect", Executor), mock.patch.object(
            reports, "fetch", fetch
        ), contextlib.redirect_stdout(out):
            code = backfill.main(["--days", f"{day}:{day}", "--repo", "o/r"])
        self.assertEqual(code, 0, out.getvalue())
        for sql in sent:
            self.assertRegex(sql.lstrip(), r"^(SELECT|WITH)\b")
            self.assertNotRegex(
                sql, r"\b(INSERT|CREATE|DROP|ALTER|TRUNCATE|DELETE|RENAME)\b"
            )
        self.assertEqual(len(listed), 1)
        self.assertIn("prefix=torchci-reports%2Fo%2Fr%2F7%2F", listed[0])
        text = out.getvalue()
        self.assertIn("dry run", text)
        self.assertIn(
            "m.yml: 1 pull_request, 2 other jobs; 1 reports on the small side", text
        )
        self.assertIn("-> subtract", text)
        self.assertIn("p.yml: 1 pull_request, 0 other jobs -> pull_request", text)

    def test_refuses_a_target_without_pull_request(self):
        rows = [
            {
                "name": c,
                "type": "Enum8('push:main' = 1, 'other' = 2)"
                if c == "trigger"
                else "x",
            }
            for c in stage.COLUMNS
        ]

        class Executor:
            def run(self, sql):
                return "".join(json.dumps(row) + "\n" for row in rows)

        err = io.StringIO()
        with mock.patch.object(
            backfill, "connect", Executor
        ), contextlib.redirect_stderr(err):
            code = backfill.main(["--days", "2026-11-01:2026-11-01", "--execute"])
        self.assertEqual(code, 1)
        self.assertIn("apply 000007 there first", err.getvalue())


# --------------------------------------------------------------------------- end to end


class S3(http.server.BaseHTTPRequestHandler):
    """ListObjectsV2 (3 keys a page), GET and HEAD over OBJECTS."""

    objects: Dict[str, Tuple[bytes, datetime]] = {}

    def log_message(self, *args):
        pass

    def reply(self, status: int, body: bytes = b"", headers=()):
        self.send_response(status)
        for name, value in [("Content-Length", str(len(body))), *headers]:
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        query = urllib.parse.parse_qs(url.query)
        key = urllib.parse.unquote(url.path)[len(f"/{BUCKET}/") :]
        if "list-type" in query:
            prefix, after = query["prefix"][0], query.get("continuation-token", [""])[0]
            keys = sorted(k for k in self.objects if k.startswith(prefix) and k > after)
            page = [(k, self.objects[k][1]) for k in keys[:3]]
            body = listing_xml(
                [(k.replace("&", "&amp;").replace("<", "&lt;"), m) for k, m in page],
                token=page[-1][0] if len(keys) > 3 else "",
            )
            return self.reply(200, body)
        if key not in self.objects:
            return self.reply(404)
        body, modified = self.objects[key]
        stamp = modified.strftime("%a, %d %b %Y %H:%M:%S GMT")
        self.reply(200, body, [("Last-Modified", stamp), ("ETag", '"e"')])

    do_HEAD = do_GET


def server(database: str, settings: str = "") -> migrate.Http:
    env = {
        "CLICKHOUSE_ENDPOINT": f"http://{HOST}:{os.environ.get('CLICKHOUSE_E2E_PORT', '8123')}",
        "CLICKHOUSE_USERNAME": os.environ.get("CLICKHOUSE_E2E_USER", "e2e"),
        "CLICKHOUSE_PASSWORD": os.environ.get("CLICKHOUSE_E2E_PASSWORD", "e2e"),
    }
    with mock.patch.dict(os.environ, env):
        executor = migrate.Http(database)
    executor.url += settings
    return executor


def rows(sql: str) -> List[dict]:
    return migrate.rows_of(server("default"), sql + "\nFORMAT JSONEachRow")


def run(sql: str) -> None:
    server("default").run(sql)


TODAY = datetime.now(timezone.utc).date()
EXPIRED, RETAINED = TODAY - timedelta(20), TODAY - timedelta(5)
BASE_AT = (datetime.now(timezone.utc) - timedelta(hours=1)).strftime(
    "%Y-%m-%d %H:%M:%S.000"
)
ENVIRONMENT = {
    "os": "linux",
    "os_version": "22.04",
    "cpu_architecture": "x86_64",
    "cpu_capability": "avx512",
    "python_version": "3.10",
    "cc_compiler": "gcc",
    "cc_compiler_version": "11.4",
    "accelerator": "cuda",
    "accelerator_version": "13.2",
    "device_name": "NVIDIA L4",
    "device_count": 1,
}
# (workflow file, event, head branch) by run kind
RUN_KINDS = {
    "pr": ("pull", "pull_request", "feature"),
    "ciflow": ("trunk", "push", "ciflow/trunk/123"),
    "main": ("trunk", "push", "main"),
    "dispatch": ("trunk", "workflow_dispatch", "main"),
    "nightly": ("periodic", "schedule", "main"),
}
TRUNK = ".github/workflows/trunk.yml"
TWO_WAY = """SELECT id, path, if(event IN ('pull_request', 'pull_request_review')
    OR (event = 'push' AND startsWith(head_branch, 'ciflow/')), 'workflow_dispatch', event) AS event,
    head_branch FROM default.workflow_run"""


class Scenario:
    """Jobs, runs and reports of one repository and day; times in seconds
    after the day starts."""

    def __init__(self, repo: str, day: date, first_id: int):
        self.repo, self.day, self.next_id = repo, day, first_id
        self.jobs, self.runs, self.keys = [], {}, []

    def job(
        self,
        kind: str,
        start: float,
        end: float,
        reports=((),),
        name="test (default, 1, 1)",
    ):
        """A job of a run of kind; each report a list of (file, start, end)."""
        self.next_id += 1
        job = self.next_id
        run = self.runs.setdefault(kind, job * 10)
        self.jobs.append((job, run, kind, start, end, f"linux / {name}"))
        for runs in reports:
            if runs:
                self.report(job, run, runs)
        return job

    def stamp(self, seconds: float) -> int:
        midnight = datetime(
            self.day.year, self.day.month, self.day.day, tzinfo=timezone.utc
        )
        return int((midnight + timedelta(seconds=seconds)).timestamp() * 1000)

    def report(self, job, run, runs, modified=OLD, bad_id=False) -> str:
        lines = [
            {
                "type": "report",
                "schema_version": "1.0",
                "repo": self.repo,
                "github_workflow_job_id": job,
                "report_uuid": str(uuid.uuid4()),
                "environment": ENVIRONMENT,
                "flags": {"TEST_CONFIG": "default"},
            }
        ]
        for i, (file, start, end) in enumerate(runs):
            lines.append(
                {
                    "type": "run",
                    "id": "abc" if bad_id else str(uuid.uuid4()),
                    "file": file,
                    "suite": "S",
                    "case_name": f"case{i}",
                    "declared_case_name": f"case{i}",
                    "rerun_number": 0,
                    "outcome": "skipped" if file.endswith("skip.py") else "passed",
                    "outcome_summary": "",
                    "started_at": self.stamp(start),
                    "ended_at": self.stamp(end),
                    "language": "python",
                }
            )
        key = f"torchci-reports/{self.repo}/{run}/{job}/{runs[0][0]}-{uuid.uuid4()}.report.jsonl"
        S3.objects[key] = (
            "".join(json.dumps(line) + "\n" for line in lines).encode(),
            modified,
        )
        self.keys.append(key)
        return key

    def insert(self) -> None:
        def at(seconds):
            return f"toDateTime64('{self.day}', 9) + {seconds}"

        run(
            "INSERT INTO default.workflow_job (id, run_id, repository_full_name, labels, name, status, "
            "conclusion, runner_name, created_at, started_at, completed_at) VALUES "
            + ", ".join(
                f"({job}, {r}, '{self.repo}', ['linux.2xlarge'], '{name}', 'completed', 'success', "
                f"'runner', {at(start)}, {at(start)}, {at(end)})"
                for job, r, _, start, end, name in self.jobs
            )
        )
        run(
            "INSERT INTO default.workflow_run (id, path, event, head_branch) VALUES "
            + ", ".join(
                f"({r}, '.github/workflows/{RUN_KINDS[kind][0]}.yml', '{RUN_KINDS[kind][1]}', "
                f"'{RUN_KINDS[kind][2]}')"
                for kind, r in self.runs.items()
            )
        )


def ingest(database: str, base: str, keys: List[str]) -> List[str]:
    """Store keys with the replicator's adapter into database's catalogs and
    runs; returns the keys it logged a failure for."""
    failures = []

    class Client:
        def query(self, sql):
            sql = sql.replace(f"https://{BUCKET}.s3.amazonaws.com", base)
            if sql.lstrip().lower().startswith("insert"):
                server("default").run(sql)
                return SimpleNamespace(result_rows=[])
            out = server("default").run(sql + "\nFORMAT JSONCompactEachRow")
            return SimpleNamespace(
                result_rows=[tuple(json.loads(line)) for line in out.splitlines()]
            )

    with mock.patch.object(lam, "get_clickhouse_client", Client), mock.patch.object(
        lam, "TEST_RUN_REPORTS_DATABASE", database
    ), mock.patch.object(
        lam,
        "log_failure_to_clickhouse",
        lambda table, bucket, key, error: failures.append(key),
    ):
        for key in keys:
            lam.test_run_reports_adapter(f"{database}.runs", BUCKET, key)
    return failures


def view_rows(repo: str, day: date, database: str, workflow_run: str = "") -> str:
    """000007's query for repo and day over database's runs and tests."""
    params = {
        "retention_floor": "1970-01-01",
        "runs": f"SELECT * FROM {database}.runs FINAL",
        "tests": f"SELECT id, file, suite, language FROM {database}.tests FINAL",
    }
    if workflow_run:
        params["workflow_run"] = workflow_run
    return stage.Day(repo, day).view(**params)


def store_computation(table: str, repo: str, day: date, sql: str, at: str) -> None:
    run(
        f"INSERT INTO {table} ({stage.C}) SELECT {', '.join(stage.COLUMNS[:-1])}, "
        f"toDateTime64('{at}', 3, 'UTC') FROM ({sql}) SETTINGS {stage.VIEW_SETTINGS}"
    )


def latest_rows(table: str, repo: str, day: date, at: str = "") -> List[tuple]:
    """(key..., trigger, owners, ms...) of a computation (default: latest)."""
    at_sql = (
        f"toDateTime64('{at}', 3, 'UTC')"
        if at
        else (
            f"(SELECT max(computed_at) FROM {table} WHERE repo = '{repo}' AND day = '{day}')"
        )
    )
    found = rows(
        f"SELECT {stage.K}, toString(trigger) AS trigger, owners, {', '.join(stage.MS)} FROM {table} "
        f"WHERE repo = '{repo}' AND day = '{day}' AND computed_at = {at_sql} ORDER BY ALL"
    )
    return [
        tuple(json.dumps(v) if isinstance(v, list) else str(v) for v in r.values())
        for r in found
    ]


def from_view(sql: str, owners_from: str = "") -> List[tuple]:
    """latest_rows' shape for rows of a view query."""
    found = rows(
        f"SELECT {stage.K}, toString(trigger) AS trigger, owners, {', '.join(stage.MS)} FROM ({sql}) "
        f"ORDER BY ALL SETTINGS {stage.VIEW_SETTINGS}"
    )
    return [
        tuple(json.dumps(v) if isinstance(v, list) else str(v) for v in r.values())
        for r in found
    ]


@unittest.skipUnless(HOST, "CLICKHOUSE_E2E_HOST is not set")
class BackfillEndToEnd(unittest.TestCase):
    SETTINGS = ""  # appended to the script's connection URL

    @classmethod
    def setUpClass(cls):
        allowed = os.environ.get("CLICKHOUSE_E2E_ALLOW_REMOTE") == "1"
        if HOST not in ("127.0.0.1", "localhost", "::1") and not allowed:
            raise AssertionError(
                f"CLICKHOUSE_E2E_HOST={HOST} is not local; this test drops databases"
            )
        taken = rows(
            "SELECT name FROM system.databases WHERE name IN ('ci', 'fortesting', 'history') UNION ALL "
            "SELECT name FROM system.tables WHERE database = 'default' "
            "AND name IN ('workflow_job', 'workflow_run')"
        )
        if taken:
            raise AssertionError(f"refusing a server that has {taken}")
        cls.addClassCleanup(cls.drop)
        for name in ("ci", "fortesting", "history"):
            run(f"CREATE DATABASE {name}")
        for sql in SOURCE_TABLES:
            server("default").run(sql)
        views = set()
        for migration in migrate.migrations(stage.harness.SCHEMA / "ci"):
            for sql in migration.statements:
                flat = " ".join(sql.split())
                view = re.match(
                    r"CREATE MATERIALIZED VIEW (?:IF NOT EXISTS )?(\w+) REFRESH ", flat
                )
                altered = re.match(r"ALTER TABLE (\w+) ", flat)
                if view:
                    views.add(view.group(1))
                elif not (
                    (altered and altered.group(1) in views) or SERVICE_WIDE.match(flat)
                ):
                    server("ci").run(sql)
        for table in ("tests", "environments", "env_vars", "runs"):
            run(f"CREATE TABLE history.{table} AS ci.{table}")
        run("ALTER TABLE history.runs REMOVE TTL")
        run("CREATE TABLE fortesting.test_cost AS ci.test_cost")
        run("SYSTEM STOP MERGES fortesting.test_cost")
        cls.http = http.server.ThreadingHTTPServer(("127.0.0.1", 0), S3)
        threading.Thread(target=cls.http.serve_forever, daemon=True).start()
        fixture_host = os.environ.get("CLICKHOUSE_E2E_FIXTURE_HOST", "127.0.0.1")
        cls.base = f"http://{fixture_host}:{cls.http.server_address[1]}/{BUCKET}"
        cls.build()

    @classmethod
    def drop(cls):
        if getattr(cls, "http", None):
            cls.http.shutdown()
        for name in ("ci", "fortesting", "history"):
            run(f"DROP DATABASE IF EXISTS {name} SYNC")
        for table in ("workflow_job", "workflow_run"):
            run(f"DROP TABLE IF EXISTS default.{table} SYNC")

    @classmethod
    def build(cls):
        """Four repositories on the expired day and one on the retained day."""
        S3.objects.clear()
        main = Scenario("pytorch/pytorch", EXPIRED, 1000)
        # pull.yml: only pull request jobs; periodic.yml: only others
        main.job("pr", 0, 100, [[("test_nn.py", 10, 60), ("test_ops.py", 20, 90)]])
        main.job(
            "pr", 50, 400, [[("test_nn.py", 60, 300)], [("test_ops.py", 100, 380)]]
        )
        main.job("nightly", 0, 1000, [[("test_nn.py", 100, 900)]])
        # trunk.yml: push:main, and one ciflow (pull request) job against two
        # dispatch (other) jobs: the pull request side is the small one
        main.job("main", 0, 500, [[("test_nn.py", 10, 400)]])
        main.job(
            "ciflow",
            1000,
            1600,
            [
                [("test_nn.py", 1010, 1300), ("test_skip.py", 1100, 1200)],
                [("test_ops.py", 1050, 1500)],
            ],
        )
        main.job(
            "dispatch",
            2000,
            2900,
            [[("test_nn.py", 2010, 2500)], [("test_ops.py", 2100, 2800)]],
        )
        main.job(
            "dispatch",
            3000,
            3300,
            [[("test_nn.py", 3010, 3200), ("test_skip.py", 3200, 3250)]],
        )
        # a ciflow test job without reports: its row is all wall time
        main.job("ciflow", 4000, 4100, [])
        # a report the replicator failed to ingest (bad run id) stays skipped
        cls.bad = main.report(
            main.jobs[4][0],
            main.runs["ciflow"],
            [("test_ops.py", 1100, 1200)],
            bad_id=True,
        )
        # listed under the small side's run but refused: another day's job, a hostile name
        run_prefix = f"torchci-reports/pytorch/pytorch/{main.runs['ciflow']}"
        S3.objects[f"{run_prefix}/999999/test_nn-x.report.jsonl"] = (b"not json\n", OLD)
        S3.objects[f"{run_prefix}/{main.jobs[4][0]}/a'b.report.jsonl"] = (
            b"not json\n",
            OLD,
        )

        # a small-side report newer than the baseline: recomputed from S3
        snap = Scenario("pytorch/snap", EXPIRED, 2000)
        snap.job("ciflow", 0, 600, [[("test_nn.py", 10, 300)]])
        snap.job("dispatch", 0, 900, [[("test_nn.py", 10, 800)]])
        snap.job("dispatch", 1000, 1900, [[("test_ops.py", 1010, 1800)]])
        late_key = snap.keys[0]
        S3.objects[late_key] = (
            S3.objects[late_key][0],
            datetime.fromisoformat(BASE_AT).replace(tzinfo=timezone.utc),
        )

        # a small-side report missing from the baseline: the small side
        # exceeds it, so both sides are recomputed from S3
        excess = Scenario("pytorch/excess", EXPIRED, 3000)
        excess.job(
            "ciflow", 0, 600, [[("test_nn.py", 10, 300)], [("test_late.py", 100, 500)]]
        )
        excess.job("dispatch", 0, 900, [[("test_nn.py", 10, 800)]])
        excess.job("dispatch", 1000, 1900, [[("test_ops.py", 1010, 1800)]])
        missing = excess.keys[1]

        gate = Scenario("pytorch/gate", EXPIRED, 4000)
        gate.job("pr", 0, 600, [[("test_nn.py", 10, 300)]])

        # reports the baseline has, gone from S3 since
        gone = Scenario("pytorch/gone", EXPIRED, 7000)
        gone.job("ciflow", 0, 600, [[("test_nn.py", 10, 300)]])
        gone.job("dispatch", 0, 900, [[("test_nn.py", 10, 800)]])
        gone.job("dispatch", 1000, 1900, [[("test_ops.py", 1010, 1800)]])

        retained = Scenario("pytorch/pytorch", RETAINED, 5000)
        retained.job("pr", 0, 100, [[("test_nn.py", 10, 60)]])
        retained.job("main", 0, 500, [[("test_nn.py", 10, 400)]])
        retained.job("dispatch", 0, 300, [[("test_ops.py", 10, 200)]])

        cls.scenarios = [main, snap, excess, gate, gone, retained]
        for scenario in cls.scenarios:
            scenario.insert()
        run(
            "INSERT INTO ci.owners (repo, file, owners) VALUES ('pytorch/pytorch', 'test_nn.py', ['nn'])"
        )
        old_keys = [k for s in cls.scenarios[:5] for k in s.keys if k != missing]
        assert ingest("history", cls.base, old_keys) == [cls.bad]
        assert ingest("ci", cls.base, retained.keys) == []
        # ci.runs' first day ten days back: its floor is 9 days back
        floor_day = Scenario("pytorch/pytorch", TODAY - timedelta(10), 6000)
        floor_day.report(6001, 60010, [("test_nn.py", 0, 1)])
        assert ingest("ci", cls.base, floor_day.keys) == []

        # Baselines as 000005 computed them: pull request runs under 'other'.
        cls.truth = {}
        for scenario in cls.scenarios[:5]:
            two_way = view_rows(scenario.repo, EXPIRED, "history", TWO_WAY)
            store_computation("ci.test_cost", scenario.repo, EXPIRED, two_way, BASE_AT)
        store_computation(
            "ci.test_cost",
            "pytorch/pytorch",
            RETAINED,
            view_rows("pytorch/pytorch", RETAINED, "ci", TWO_WAY),
            BASE_AT,
        )
        # The truth: 000007's query over every report, with the owners the
        # baseline recorded; then owners change, which the backfill must not pick up.
        assert ingest("history", cls.base, [missing]) == []
        for scenario in cls.scenarios[:5]:
            cls.truth[scenario.repo] = from_view(
                view_rows(scenario.repo, EXPIRED, "history")
            )
        for key in gone.keys:
            del S3.objects[key]
        run(
            "INSERT INTO ci.owners (repo, file, owners) VALUES ('pytorch/pytorch', 'test_nn.py', ['nn2'])"
        )

    def backfill(self, *argv: str) -> Tuple[int, str]:
        out = io.StringIO()
        with mock.patch.object(
            backfill, "connect", lambda: server("default", self.SETTINGS)
        ), contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = backfill.main([*argv, "--s3-base-url", self.base])
        return code, out.getvalue()

    def assert_close(
        self, got: List[tuple], want: List[tuple], exact: bool = False
    ) -> None:
        """Same keys, triggers and owners; times within 1 ms (exact: equal)."""
        self.assertEqual([g[:7] for g in got], [w[:7] for w in want])
        for g, w in zip(got, want):
            for a, b in zip(g[7:], w[7:]):
                self.assertLessEqual(abs(int(a) - int(b)), 0 if exact else 1, (g, w))

    def test_backfill(self):
        expired = f"{EXPIRED}:{EXPIRED}"
        # Dry run: plans printed, nothing written anywhere.
        tables = rows(
            "SELECT database, name, total_rows FROM system.tables "
            "WHERE database IN ('ci', 'fortesting') ORDER BY ALL"
        )
        code, out = self.backfill("--days", expired, "--repo", "pytorch/pytorch")
        self.assertEqual(code, 0, out)
        self.assertIn(
            f"{TRUNK}: 2 pull_request, 2 other jobs; 3 reports on the small side, pull_request",
            out,
        )
        self.assertIn(
            ".github/workflows/pull.yml: 2 pull_request, 0 other jobs -> pull_request",
            out,
        )
        self.assertIn(
            ".github/workflows/periodic.yml: 0 pull_request, 1 other jobs -> other", out
        )
        self.assertEqual(
            rows(
                "SELECT database, name, total_rows FROM system.tables "
                "WHERE database IN ('ci', 'fortesting') ORDER BY ALL"
            ),
            tables,
        )

        # The expired day, over a sandbox holding the baseline: relabelled and
        # subtracted workflows, one bad report skipped, the baseline backed up.
        baseline = latest_rows("ci.test_cost", "pytorch/pytorch", EXPIRED)
        run(
            f"INSERT INTO fortesting.test_cost SELECT * FROM ci.test_cost WHERE repo = 'pytorch/pytorch' "
            f"AND day = '{EXPIRED}'"
        )
        code, out = self.backfill(
            "--days", expired, "--repo", "pytorch/pytorch", "--execute"
        )
        self.assertEqual(code, 0, out)
        self.assertIn(
            f"{TRUNK}: 2 pull_request, 2 other jobs; 3 reports on the small side, pull_request -> subtract",
            out,
        )
        self.assertIn("2 reports read, 1 skipped", out)
        self.assertIn("in 1 part(s)", out)
        first = latest_rows("fortesting.test_cost", "pytorch/pytorch", EXPIRED)
        self.assert_close(first, self.truth["pytorch/pytorch"])
        trunk = {(r[1], r[5]) for r in first if r[0] == TRUNK}
        self.assertLessEqual(
            {
                ("", "pull_request"),
                ("test_skip.py", "pull_request"),
                ("test_ops.py", "other"),
                ("test_skip.py", "other"),
                ("test_nn.py", "push:main"),
            },
            trunk,
        )
        self.assertTrue(all(r[6] in ('["nn"]', "[]") for r in first))
        self.assertEqual(
            rows(
                "SELECT name FROM system.tables WHERE database = 'fortesting' ORDER BY name"
            ),
            [{"name": "test_cost"}, {"name": "test_cost_backfill_backup"}],
        )
        first_at = rows(
            "SELECT toString(max(computed_at)) AS at FROM fortesting.test_cost"
        )[0]["at"]
        backup = rows(
            "SELECT toString(count()) AS n, any(source_table) AS source, toString(any(computed_at)) AS computed "
            f"FROM {backfill.BACKUP} WHERE backed_up_at = '{first_at}'"
        )
        self.assertEqual(
            backup,
            [
                {
                    "n": str(len(baseline)),
                    "source": "fortesting.test_cost",
                    "computed": BASE_AT,
                }
            ],
        )
        restore = backfill.restore_sql(
            "fortesting.test_cost", "pytorch/pytorch", EXPIRED, first_at
        )
        self.assertIn(restore.replace("\n", " "), out)
        # The printed restore makes the baseline the latest computation again.
        run(restore)
        self.assertEqual(
            latest_rows("fortesting.test_cost", "pytorch/pytorch", EXPIRED), baseline
        )

        # Again, from a baseline that holds the split already: the same rows.
        run(
            f"INSERT INTO ci.test_cost SELECT * FROM fortesting.test_cost WHERE computed_at = '{first_at}'"
        )
        code, out = self.backfill(
            "--days", expired, "--repo", "pytorch/pytorch", "--execute"
        )
        self.assertEqual(code, 0, out)
        self.assertEqual(
            latest_rows("fortesting.test_cost", "pytorch/pytorch", EXPIRED), first
        )
        # --skip-completed skips it now.
        code, out = self.backfill(
            "--days",
            expired,
            "--repo",
            "pytorch/pytorch",
            "--execute",
            "--skip-completed",
        )
        self.assertEqual((code, "already backfilled" in out), (0, True), out)

        # Every publish wrote one part: merges are stopped on the target.
        parts = rows(
            "SELECT computed_at, toString(uniqExact(_part)) AS parts FROM fortesting.test_cost "
            "GROUP BY computed_at"
        )
        self.assertEqual({p["parts"] for p in parts}, {"1"})

    def test_snapshot_fallback(self):
        code, out = self.backfill(
            "--days", f"{EXPIRED}:{EXPIRED}", "--repo", "pytorch/snap", "--execute"
        )
        self.assertEqual(code, 0, out)
        self.assertIn("one may postdate the baseline: both sides, 3 -> fallback", out)
        self.assert_close(
            latest_rows("fortesting.test_cost", "pytorch/snap", EXPIRED),
            self.truth["pytorch/snap"],
            exact=True,
        )

    def test_excess_fallback(self):
        days = f"{EXPIRED}:{EXPIRED}"
        code, out = self.backfill(
            "--days", days, "--repo", "pytorch/excess", "--execute", "--no-fallback"
        )
        self.assertEqual(code, 1, out)
        self.assertIn("exceeds the baseline", out)
        self.assertEqual(
            latest_rows("fortesting.test_cost", "pytorch/excess", EXPIRED), []
        )
        code, out = self.backfill(
            "--days", days, "--repo", "pytorch/excess", "--execute"
        )
        self.assertEqual(code, 0, out)
        self.assertIn("its small side exceeds the baseline: both sides from S3", out)
        self.assert_close(
            latest_rows("fortesting.test_cost", "pytorch/excess", EXPIRED),
            self.truth["pytorch/excess"],
            exact=True,
        )

    def test_gate_refuses_a_concurrent_computation(self):
        real = stage.stage_expired
        sneaked = "2099-01-01 00:00:00.000"

        def meanwhile(db, ctx, args, at):
            recomputed = real(db, ctx, args, at)
            run(
                f"INSERT INTO fortesting.test_cost SELECT * REPLACE (toDateTime64('{sneaked}', 3, 'UTC') "
                f"AS computed_at) FROM ci.test_cost WHERE repo = 'pytorch/gate' LIMIT 1"
            )
            return recomputed

        with mock.patch.object(stage, "stage_expired", meanwhile):
            code, out = self.backfill(
                "--days", f"{EXPIRED}:{EXPIRED}", "--repo", "pytorch/gate", "--execute"
            )
        self.assertEqual(code, 1, out)
        self.assertIn("got a computation at 2099-01-01 00:00:00.000 meanwhile", out)
        self.assertEqual(
            rows(
                "SELECT toString(computed_at) AS at, toString(count()) AS n FROM fortesting.test_cost "
                "WHERE repo = 'pytorch/gate' GROUP BY at"
            ),
            [{"at": sneaked, "n": "1"}],
        )
        self.assertEqual(
            rows(
                "SELECT toString(count()) AS n FROM system.tables WHERE database = 'fortesting' "
                "AND name LIKE 'backfill_test_cost_%'"
            ),
            [{"n": "0"}],
        )

    def test_reports_gone_from_s3(self):
        days = f"{EXPIRED}:{EXPIRED}"
        code, out = self.backfill("--days", days, "--repo", "pytorch/gone", "--execute")
        self.assertEqual(code, 1, out)
        self.assertIn("0 reports on the small side", out)
        self.assertIn("its small side exceeds the baseline: both sides from S3", out)
        self.assertRegex(
            out, r"trunk.yml executed_test_milliseconds -\d+ \(allowed \d+\)"
        )
        self.assertEqual(
            latest_rows("fortesting.test_cost", "pytorch/gone", EXPIRED), []
        )

    def test_retained_day(self):
        code, out = self.backfill("--days", f"{RETAINED}:{RETAINED}", "--execute")
        self.assertEqual(code, 0, out)
        self.assertIn(f"== pytorch/pytorch {RETAINED}: retained", out)
        want = from_view(stage.Day("pytorch/pytorch", RETAINED).view())
        self.assert_close(
            latest_rows("fortesting.test_cost", "pytorch/pytorch", RETAINED),
            want,
            exact=True,
        )
        self.assertEqual({r[5] for r in want}, {"push:main", "other", "pull_request"})


class BackfillEndToEndOldAnalyzer(BackfillEndToEnd):
    """The same with the analyzer production's older user profiles run."""

    SETTINGS = "&allow_experimental_analyzer=0"


if __name__ == "__main__":
    unittest.main()
