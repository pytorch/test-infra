"""Tests of ci/backfill_test_cost.py.

The unit tests need no ClickHouse: arguments, which S3 keys are kept, the
ListObjectsV2 parsing and paging, which failures are retried, skipped or
raised, the snapshot check, the plans and checks, days too old for S3, scratch
drops that fail, and a dry run that sends only reads.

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
import http.client
import http.server
import io
import json
import os
import re
import sys
import threading
import unittest
import urllib.error
import urllib.parse
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Dict, List, Set, Tuple
from unittest import mock


SCHEMA = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(SCHEMA / "ci"), str(SCHEMA)]
import backfill_test_cost as backfill  # noqa: E402
import backfill_test_cost_s3 as reports  # noqa: E402
import backfill_test_cost_stage as stage  # noqa: E402
import migrate  # noqa: E402
import test_test_cost_migration as migration_test  # noqa: E402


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


def column_rows(trigger: str) -> List[dict]:
    """system.columns rows of a test_cost table, its trigger of type trigger."""
    return [
        {"name": c, "type": trigger if c == "trigger" else "x"} for c in stage.COLUMNS
    ]


def answering(answers: List[Tuple[str, List[dict]]], sent: List[str]):
    """An executor class answering each statement with the rows of the first
    (marker, rows) whose marker it contains; it records them in sent."""

    class Executor:
        def run(self, sql):
            sent.append(sql)
            for marker, rows in answers:
                if marker in sql:
                    return "".join(json.dumps(row) + "\n" for row in rows)
            raise AssertionError(f"unexpected statement {sql[:200]}")

    return Executor


class FakeDb:
    """Db's interface for reports.load: the catalogs' id DEFAULTs, and writes
    that fail as fail(sql, attempt) returns."""

    def __init__(self, fail):
        self.fail, self.writes = fail, []

    def rows(self, sql):
        return [
            {"table": t, "default_expression": "1"} for t in lam.TEST_RUN_REPORTS_IDS
        ]

    def write(self, sql):
        self.writes.append(sql)
        error = self.fail(sql, len(self.writes))
        if error:
            raise error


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
        for url in ["http://[::1]:9000/gha-artifacts", "http://127.0.0.1:8/b/c-d.e_f"]:
            args = backfill.parse_args(
                ["--days", "2026-11-01:2026-11-01", "--s3-base-url", url]
            )
            self.assertEqual(args.s3_base_url, url)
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
            ["--days", "2026-11-01:2026-11-01", "--dangerously"],
        ]
        bad += [
            ["--days", "2026-11-01:2026-11-01", "--s3-base-url", url]
            for url in [
                "https://x/'+y",
                "https://x/{a,b}",
                "https://x/a\n",
                "https://x[1]/b",
                "https://[::1]x/b",
                "https://x/é",
                "ftp://x/b",
            ]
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
                "a/b\n",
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
        refused = [
            b"<ListBucketResult",
            listing_xml([a]).replace(b"Key>", b"Kay>"),
            # 200 answers that are not a listing page: an S3 or proxy error
            # document, an HTML error page, another kind of listing.
            b"<Error><Code>SlowDown</Code><Message>slow down</Message></Error>",
            b"<html><body>502 Bad Gateway</body></html>",
            b"<ListAllMyBucketsResult><Buckets/></ListAllMyBucketsResult>",
            # A page that does not say whether more follow.
            listing_xml([a]).replace(b"<IsTruncated>false</IsTruncated>", b""),
            listing_xml([a]).replace(b"false", b"maybe"),
            # A LastModified without its time zone.
            listing_xml([a]).replace(b".000Z", b".000"),
        ]
        for page in refused:
            with self.subTest(page=page), self.assertRaises(ValueError):
                reports.parse_listing(page)
        with self.assertRaises(ValueError):
            reports.list_prefix("https://s3.example", "p/", lambda url: pages[""])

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
            ("FROM system.columns", column_rows(migration_test.TRIGGER_TYPE)),
            ("AS today", [{"today": str(day + timedelta(30))}]),
            ("AS at FROM ci.test_cost", [{"at": "2026-11-05 03:30:00.000"}]),
            ("AS at FROM fortesting.test_cost", [{"at": ""}]),
            ("AS floor FROM ci.runs", [{"floor": str(day + timedelta(1))}]),
            ("j.workflow_path AS path", jobs),
            ("GROUP BY workflow_path", totals),
        ]
        listed = []

        def fetch(url):
            listed.append(url)
            return listing_xml([("torchci-reports/o/r/7/70/a-1.report.jsonl", OLD)])

        out = io.StringIO()
        with mock.patch.object(
            backfill, "connect", answering(answers, sent)
        ), mock.patch.object(reports, "fetch", fetch), contextlib.redirect_stdout(out):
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
        rows = column_rows("Enum8('push:main' = 1, 'other' = 2)")
        err = io.StringIO()
        with mock.patch.object(
            backfill, "connect", answering([("", rows)], [])
        ), contextlib.redirect_stderr(err):
            code = backfill.main(["--days", "2026-11-01:2026-11-01", "--execute"])
        self.assertEqual(code, 1)
        self.assertIn("apply 000007 there first", err.getvalue())

    def test_refuses_days_s3_may_have_lost_reports_of(self):
        today = date(2026, 12, 8)
        oldest = today - timedelta(reports.MAX_AGE_DAYS)
        sent: List[str] = []
        answers = [
            ("FROM system.columns", column_rows(migration_test.TRIGGER_TYPE)),
            ("AS today", [{"today": str(today)}]),
        ]
        out = io.StringIO()
        with mock.patch.object(
            backfill, "connect", answering(answers, sent)
        ), mock.patch.object(
            backfill, "backfill"
        ) as called, contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            days = f"{oldest - timedelta(1)}:{oldest}"
            code = backfill.main(["--days", days, "--repo", "o/r"])
        self.assertEqual(code, 1, out.getvalue())
        self.assertIn(
            f"REFUSED {oldest - timedelta(1)}: older than today - 85", out.getvalue()
        )
        self.assertEqual([c.args[3].day for c in called.call_args_list], [oldest])
        # A refused day fails the run even when no repository is named and
        # ci.test_cost has none on those days.
        answers.append(("SELECT DISTINCT repo", []))
        with mock.patch.object(
            backfill, "connect", answering(answers, sent)
        ), contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = backfill.main(
                ["--days", f"{oldest - timedelta(1)}:{oldest - timedelta(1)}"]
            )
        self.assertEqual(code, 1, out.getvalue())

    def test_fetch_retries_transient_failures_only(self):
        def http_error(code):
            return urllib.error.HTTPError("u", code, "m", None, None)

        def get(outcomes):
            calls = []

            def urlopen(url, timeout):
                calls.append(url)
                outcome = outcomes[min(len(calls), len(outcomes)) - 1]
                if isinstance(outcome, Exception):
                    raise outcome
                return io.BytesIO(outcome)

            with mock.patch.object(
                reports.urllib.request, "urlopen", urlopen
            ), mock.patch.object(reports, "BACKOFF", 0), contextlib.redirect_stderr(
                io.StringIO()
            ):
                try:
                    return reports.fetch("u"), len(calls)
                except Exception as error:
                    return error, len(calls)

        transient = [http_error(503), http_error(429), http_error(408)]
        transient += [http.client.IncompleteRead(b"x"), TimeoutError("t")]
        self.assertEqual(get([*transient[:3], b"page"]), (b"page", 4))
        self.assertEqual(get([*transient[3:], b"page"]), (b"page", 3))
        error, calls = get([http_error(500)])
        self.assertEqual((error.code, calls), (500, reports.ATTEMPTS))
        error, calls = get([http_error(404)])
        self.assertEqual((error.code, calls), (404, 1))

    def test_load_skips_content_errors_and_raises_the_rest(self):
        def failed(code):
            return migrate.Failed(f"code {code}", code)

        def load(keys, fail):
            db = FakeDb(fail)
            with mock.patch.object(reports, "BACKOFF", 0), contextlib.redirect_stderr(
                io.StringIO()
            ):
                try:
                    return reports.load(db, "t", "http://h/b", keys), len(db.writes)
                except migrate.Failed as error:
                    return error.code, len(db.writes)

        def always(code):
            return lambda sql, n: failed(code)

        def with_k2(code):
            return lambda sql, n: failed(code) if "k2" in sql else None

        def twice(code):
            return lambda sql, n: failed(code) if n < 3 else None

        keys = ["k1", "k2", "k3"]
        for code in reports.CONTENT_ERRORS:
            # The batch fails, then each key on its own: only k2 is skipped.
            self.assertEqual(load(keys, with_k2(code)), (["k2"], 4))
            self.assertEqual(load(["k2"], always(code)), (["k2"], 1))
        # Transient failures are retried, then the load goes on or raises.
        for code in [None, *reports.TRANSIENT_ERRORS]:
            self.assertEqual(load(keys, twice(code)), ([], 3))
            self.assertEqual(load(keys, always(code)), (code, reports.ATTEMPTS))
        # Any other error is raised at once.
        self.assertEqual(load(keys, always(62)), (62, 1))
        # A failure after the content error, key by key, is raised too.
        self.assertEqual(
            load(keys, lambda sql, n: failed(376 if n == 1 else 60)), (60, 2)
        )

    def test_insert_sql(self):
        ids = dict.fromkeys(lam.TEST_RUN_REPORTS_IDS.values(), "1")
        sql = reports.insert_sql("t", "http://h/b/a'b\\c", ids)
        self.assertIn("s3('http://h/b/a\\'b\\\\c', 'LineAsString')", sql)
        self.assertTrue(sql.endswith(f"SETTINGS {reports.LOAD_SETTINGS}"), sql[-200:])

    def test_drop_scratch_goes_on_after_a_failed_drop(self):
        dropped = []

        class Writes:
            def write(self, sql):
                dropped.append(sql.split()[4])
                if "_computed_" in sql:
                    raise migrate.Failed("code 999", 999)

        ctx = stage.Day("o/r", date(2026, 11, 1))
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            backfill.drop_scratch(Writes(), ctx, ["stage"])
        self.assertEqual(dropped, [ctx.table("runs"), ctx.table("computed")])
        self.assertIn(
            f"could not drop {ctx.table('computed')}: code 999", err.getvalue()
        )
        self.assertIn("never with `migrate.py drop`", err.getvalue())


# --------------------------------------------------------------------------- end to end


class S3(http.server.BaseHTTPRequestHandler):
    """ListObjectsV2 (3 keys a page), GET and HEAD over objects; GET and HEAD
    of a key in failing answer 503 SlowDown."""

    objects: Dict[str, Tuple[bytes, datetime]] = {}
    failing: Set[str] = set()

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
        if key in self.failing:
            return self.reply(503, b"<Error><Code>SlowDown</Code></Error>")
        if key not in self.objects:
            return self.reply(404)
        body, modified = self.objects[key]
        stamp = modified.strftime("%a, %d %b %Y %H:%M:%S GMT")
        self.reply(200, body, [("Last-Modified", stamp), ("ETag", '"e"')])

    do_HEAD = do_GET


def server(database: str, settings: str = "") -> migrate.Http:
    executor = migration_test.server(database)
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

    def report(
        self, job, run, runs, modified=OLD, bad_id=False, language="python"
    ) -> str:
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
                    "language": language,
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


def store_computation(table: str, sql: str, at: str) -> None:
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


def from_view(sql: str) -> List[tuple]:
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
        for sql in migration_test.SOURCE_TABLES:
            server("default").run(sql)
        for migration in migration_test.ci_migrations("ci", "default", keep_views=()):
            for sql in migration.statements:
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
        # reports the replicator failed to ingest (a bad run id, a language
        # ci.tests lacks) stay skipped
        cls.bad = main.report(
            main.jobs[4][0],
            main.runs["ciflow"],
            [("test_ops.py", 1100, 1200)],
            bad_id=True,
        )
        cls.bad_language = main.report(
            main.jobs[4][0],
            main.runs["ciflow"],
            [("test_ops.py", 1100, 1200)],
            language="cobol",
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

        # a mixed workflow for a baseline without 000007
        narrow = Scenario("pytorch/narrow", EXPIRED, 8000)
        narrow.job("ciflow", 0, 600, [[("test_nn.py", 10, 300)]])
        narrow.job("dispatch", 0, 900, [[("test_nn.py", 10, 800)]])
        narrow.job("dispatch", 1000, 1900, [[("test_ops.py", 1010, 1800)]])
        # a small-side report S3 keeps refusing; without it, its job's row
        # would be a no-report row that hides under the large side's
        flaky = Scenario("pytorch/flaky", EXPIRED, 9000)
        flaky.job("ciflow", 0, 600, [[("test_nn.py", 10, 300)]])
        flaky.job("dispatch", 0, 900, [[("test_nn.py", 10, 800)]])
        flaky.job("dispatch", 1000, 1900, [])
        cls.flaky_key = flaky.keys[0]
        # pull request only workflows for publish's own checks
        more = [narrow, flaky]
        for repo, first_id in (("pytorch/race", 10000), ("pytorch/unsettled", 11000)):
            more.append(Scenario(repo, EXPIRED, first_id))
            more[-1].job("pr", 0, 600, [[("test_nn.py", 10, 300)]])

        retained = Scenario("pytorch/pytorch", RETAINED, 5000)
        retained.job("pr", 0, 100, [[("test_nn.py", 10, 60)]])
        retained.job("main", 0, 500, [[("test_nn.py", 10, 400)]])
        retained.job("dispatch", 0, 300, [[("test_ops.py", 10, 200)]])

        expired = [main, snap, excess, gate, gone, *more]
        cls.scenarios = expired + [retained]
        for scenario in cls.scenarios:
            scenario.insert()
        run(
            "INSERT INTO ci.owners (repo, file, owners) VALUES ('pytorch/pytorch', 'test_nn.py', ['nn'])"
        )
        old_keys = [k for s in expired for k in s.keys if k != missing]
        assert ingest("history", cls.base, old_keys) == [cls.bad, cls.bad_language]
        assert ingest("ci", cls.base, retained.keys) == []
        # ci.runs' first day ten days back: its floor is 9 days back
        floor_day = Scenario("pytorch/pytorch", TODAY - timedelta(10), 6000)
        floor_day.report(6001, 60010, [("test_nn.py", 0, 1)])
        assert ingest("ci", cls.base, floor_day.keys) == []

        # Baselines as 000005 computed them: pull request runs under 'other'.
        cls.truth = {}
        for scenario in expired:
            two_way = view_rows(scenario.repo, EXPIRED, "history", TWO_WAY)
            store_computation("ci.test_cost", two_way, BASE_AT)
        store_computation(
            "ci.test_cost",
            view_rows("pytorch/pytorch", RETAINED, "ci", TWO_WAY),
            BASE_AT,
        )
        # The truth: 000007's query over every report, with the owners the
        # baseline recorded; then owners change, which the backfill must not pick up.
        assert ingest("history", cls.base, [missing]) == []
        for scenario in expired:
            cls.truth[scenario.repo] = from_view(
                view_rows(scenario.repo, EXPIRED, "history")
            )
        for key in gone.keys:
            del S3.objects[key]
        run(
            "INSERT INTO ci.owners (repo, file, owners) VALUES ('pytorch/pytorch', 'test_nn.py', ['nn2'])"
        )

    def backfill(self, *argv: str, settings: str = "", wrap=None) -> Tuple[int, str]:
        """The script's exit code and output; settings are appended to its
        connection URL, and wrap(executor) replaces its executor."""

        def connect():
            executor = server("default", self.SETTINGS + settings)
            return wrap(executor) if wrap else executor

        out = io.StringIO()
        with mock.patch.object(
            backfill, "connect", connect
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
            f"{TRUNK}: 2 pull_request, 2 other jobs; 4 reports on the small side, pull_request",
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
        # subtracted workflows, the bad reports skipped, the baseline backed up.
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
            f"{TRUNK}: 2 pull_request, 2 other jobs; 4 reports on the small side, pull_request -> subtract",
            out,
        )
        self.assertIn("2 reports read, 2 skipped", out)
        for key, error in [
            (self.bad, "CANNOT_PARSE_UUID"),
            (self.bad_language, "UNKNOWN_ELEMENT_OF_ENUM"),
        ]:
            self.assertRegex(
                out,
                rf"not loaded, as the replicator could not: {re.escape(key)}: .*{error}",
            )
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

    def scratch(self) -> List[str]:
        """The scratch tables left in fortesting."""
        return [
            r["name"]
            for r in rows(
                "SELECT name FROM system.tables WHERE database = 'fortesting' "
                "AND name LIKE 'backfill_test_cost_%' ORDER BY name"
            )
        ]

    def test_a_transient_failure_aborts_the_day(self):
        """A small-side report S3 keeps refusing (503) is retried, then the
        day is left as it is: subtracting a small side without it would move
        its time to the other trigger."""
        days = f"{EXPIRED}:{EXPIRED}"
        S3.failing.add(self.flaky_key)
        self.addCleanup(S3.failing.discard, self.flaky_key)
        with mock.patch.object(reports, "BACKOFF", 0):
            code, out = self.backfill(
                *("--days", days, "--repo", "pytorch/flaky", "--execute"),
                # ClickHouse retries an S3 503 itself, s3_retry_attempts times
                settings="&s3_retry_attempts=1",
            )
        self.assertEqual(code, 1, out)
        retries = out.count(f"retrying loading {self.flaky_key}")
        self.assertEqual(retries, reports.ATTEMPTS - 1, out)
        self.assertIn("HTTP response code: 503", out)
        self.assertIn(f"ABORTED pytorch/flaky {EXPIRED}", out)
        self.assertEqual(
            latest_rows("fortesting.test_cost", "pytorch/flaky", EXPIRED), []
        )
        self.assertEqual(self.scratch(), [])
        # Once S3 serves it again, the day goes through.
        S3.failing.discard(self.flaky_key)
        code, out = self.backfill(
            "--days", days, "--repo", "pytorch/flaky", "--execute"
        )
        self.assertEqual(code, 0, out)
        self.assert_close(
            latest_rows("fortesting.test_cost", "pytorch/flaky", EXPIRED),
            self.truth["pytorch/flaky"],
        )

    def test_a_baseline_before_000007(self):
        """ci.test_cost without 'pull_request' yet (000007 applied to the
        sandbox first): the split day goes to the sandbox all the same."""
        (create,) = rows("SHOW CREATE TABLE ci.test_cost")
        two_way = (
            create["statement"]
            .replace(migration_test.TRIGGER_TYPE, "Enum8('push:main' = 1, 'other' = 2)")
            .replace(
                "CREATE TABLE ci.test_cost\n", "CREATE TABLE ci.test_cost_two_way\n"
            )
        )
        self.assertNotIn("pull_request", two_way)
        self.assertIn("ci.test_cost_two_way", two_way)
        run(two_way)
        self.addCleanup(run, "DROP TABLE IF EXISTS ci.test_cost_two_way SYNC")
        run(
            "INSERT INTO ci.test_cost_two_way SELECT * FROM ci.test_cost "
            "WHERE repo = 'pytorch/narrow'"
        )
        run("EXCHANGE TABLES ci.test_cost AND ci.test_cost_two_way")
        self.addCleanup(run, "EXCHANGE TABLES ci.test_cost AND ci.test_cost_two_way")
        code, out = self.backfill(
            "--days", f"{EXPIRED}:{EXPIRED}", "--repo", "pytorch/narrow", "--execute"
        )
        self.assertEqual(code, 0, out)
        self.assertIn("-> subtract", out)
        self.assert_close(
            latest_rows("fortesting.test_cost", "pytorch/narrow", EXPIRED),
            self.truth["pytorch/narrow"],
        )

    def test_rest_held_within_occupancy(self):
        """Each side rounds its own columns, so a subtracted rest may hold
        1 ms more than its occupancy: STAGE_EXPIRED caps it there and leaves
        out a rest of zeros, and GATE counts any row holding more."""
        ctx = stage.Day("pytorch/clamp", EXPIRED, base_at=BASE_AT)
        computed, staged = ctx.table("computed"), ctx.table("stage")
        for table in (computed, staged):
            run(
                f"CREATE TABLE {table} AS fortesting.test_cost "
                "ENGINE = MergeTree ORDER BY tuple()"
            )
            self.addCleanup(run, f"DROP TABLE IF EXISTS {table} SYNC")

        def insert(table, trigger, *files):
            run(
                f"INSERT INTO {table} ({stage.C}) VALUES "
                + ", ".join(
                    f"('{EXPIRED}', 'pytorch/clamp', '{TRUNK}', '{name}', '', 1, "
                    f"['linux.2xlarge'], '{trigger}', [], {executed}, 0, {held}, "
                    f"{occupancy}, {occupancy}, {stage.ts(BASE_AT)})"
                    for name, executed, held, occupancy in files
                )
            )

        insert("ci.test_cost", "other", ("a.py", 800, 1000, 1000), ("b.py", 0, 1, 1))
        insert(computed, "pull_request", ("a.py", 400, 500, 501), ("b.py", 0, 0, 1))
        small, none = stage.pairs([(TRUNK, stage.PR)]), stage.paths([])
        sql = server("default", self.SETTINGS).run
        sql(
            stage.STAGE_EXPIRED.format(
                stage=staged,
                day=f"'{EXPIRED}'",
                repo="'pytorch/clamp'",
                at=stage.ts(BASE_AT),
                small=small,
                relabel=none,
                relabel_pr=none,
                computed_pairs=small,
                large_pr=none,
                subtract=stage.paths([TRUNK]),
                where=ctx.where,
                base_at=stage.ts(BASE_AT),
                computed=computed,
            )
        )
        got = rows(
            "SELECT test_file, toString(trigger) AS t, toString(executed_test_milliseconds) AS e, "
            "toString(held_milliseconds) AS h, toString(occupancy_runner_milliseconds) AS o, "
            f"toString(test_ratio_runner_milliseconds) AS r FROM {staged} ORDER BY ALL"
        )
        self.assertEqual(
            [tuple(r.values()) for r in got],
            [
                ("a.py", "other", "400", "499", "499", "499"),
                ("a.py", "pull_request", "400", "500", "501", "501"),
                ("b.py", "pull_request", "0", "0", "1", "1"),
            ],
        )

        def over() -> str:
            out = sql(backfill.GATE.format(staged) + "\nFORMAT JSONEachRow")
            return str(json.loads(out)["rows_held_over_occupancy"])

        self.assertEqual(over(), "0")
        insert(staged, "other", ("c.py", 0, 2, 1))
        self.assertEqual(over(), "1")

    def test_publish_refuses_a_computation_after_the_gate(self):
        real = backfill.gate
        sneaked = "2099-01-01 00:00:00.000"

        def then_another(db, ctx, target, at, recomputed):
            checked = real(db, ctx, target, at, recomputed)
            run(
                f"INSERT INTO fortesting.test_cost SELECT * REPLACE (toDateTime64('{sneaked}', 3, 'UTC') "
                f"AS computed_at) FROM ci.test_cost WHERE repo = 'pytorch/race' LIMIT 1"
            )
            return checked

        with mock.patch.object(backfill, "gate", then_another):
            code, out = self.backfill(
                "--days", f"{EXPIRED}:{EXPIRED}", "--repo", "pytorch/race", "--execute"
            )
        self.assertEqual(code, 1, out)
        self.assertIn(f"got a computation at {sneaked} meanwhile", out)
        self.assertEqual(
            rows(
                "SELECT toString(computed_at) AS at, toString(count()) AS n FROM fortesting.test_cost "
                "WHERE repo = 'pytorch/race' GROUP BY at"
            ),
            [{"at": sneaked, "n": "1"}],
        )
        self.assertEqual(self.scratch(), [])

    def test_an_unsettled_insert_keeps_the_stage(self):
        """The publish INSERT commits, but its connection drops: the day is
        reported unsettled with the check to run, and its stage table, which
        a still running INSERT would read, is kept."""

        class Dropped:
            def __init__(self, executor):
                self.executor = executor

            def run(self, sql):
                out = self.executor.run(sql)
                if sql.startswith("INSERT INTO fortesting.test_cost (") and (
                    "backfill_test_cost_stage_" in sql
                ):
                    raise migrate.Failed("cannot reach the server: timed out")
                return out

        code, out = self.backfill(
            *("--days", f"{EXPIRED}:{EXPIRED}", "--repo", "pytorch/unsettled"),
            "--execute",
            wrap=Dropped,
        )
        self.assertEqual(code, 1, out)
        self.assertIn("may still be running, or have committed", out)
        self.assertIn("nothing to restore", out)
        kept = self.scratch()
        self.assertEqual(len(kept), 1, kept)
        self.assertIn("_stage_", kept[0])
        self.assertIn(f"fortesting.{kept[0]} is kept", out)
        run(f"DROP TABLE fortesting.{kept[0]} SYNC")
        check, want = re.search(
            r"(SELECT count\(\) FROM .*?) gives (\d+) once", out
        ).groups()
        self.assertEqual(
            rows(check.replace("count()", "toString(count()) AS n")), [{"n": want}]
        )
        self.assert_close(
            latest_rows("fortesting.test_cost", "pytorch/unsettled", EXPIRED),
            self.truth["pytorch/unsettled"],
        )


class BackfillEndToEndOldAnalyzer(BackfillEndToEnd):
    """The same with the analyzer production's older user profiles run."""

    SETTINGS = "&allow_experimental_analyzer=0"


if __name__ == "__main__":
    unittest.main()
