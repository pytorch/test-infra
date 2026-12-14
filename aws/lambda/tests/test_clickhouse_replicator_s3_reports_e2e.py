"""End-to-end check of the test run reports ingest against a real ClickHouse.

test_clickhouse_replicator_s3.py pins the SQL test_run_reports_adapter sends;
this runs it. A throwaway database is built from every migration in
clickhouse_db_schema/ci (see schema_statements), reports are served from a
local HTTP server for the adapter's s3() to read, and the rows each table ends
with are checked. Three tests: a synthetic scenario that pins the dedupe rules
(the catalogs take only unseen ids, a repeated report adds nothing, dry mode
writes nothing); RULE_CASES, one small report per parsing rule of the SQL; and
real reports from test_run_reports/, trimmed to one run line per behavior and
served byte for byte, checked against expected_runs.jsonl there. Each runs under
the server's defaults and under production's settings (ADAPTER_SETTINGS).
After an intended change to what the adapter stores, rewrite expected_runs.jsonl
with CLICKHOUSE_E2E_UPDATE_EXPECTED=1 and review its diff.

Skipped unless CLICKHOUSE_E2E_HOST is set, as
.github/workflows/clickhouse-replicator-s3-e2e.yml does. Locally:

    docker run -d --rm --name ch-e2e -p 127.0.0.1:18123:8123 \\
        -e CLICKHOUSE_USER=e2e -e CLICKHOUSE_PASSWORD=e2e \\
        -e CLICKHOUSE_DEFAULT_ACCESS_MANAGEMENT=1 clickhouse/clickhouse-server:26.6
    CLICKHOUSE_E2E_HOST=127.0.0.1 CLICKHOUSE_E2E_PORT=18123 \\
        CLICKHOUSE_E2E_FIXTURE_HOST=host.docker.internal \\
        pytest -v aws/lambda/tests/test_clickhouse_replicator_s3_reports_e2e.py

CLICKHOUSE_E2E_FIXTURE_HOST is the address the server uses to reach this
process's HTTP server (default 127.0.0.1, for a server on the same network).

The test creates and drops databases and replaces a server-wide function, so it
refuses any server but a throwaway one: see refuse_a_real_server.
"""

import functools
import http.server
import importlib.util
import json
import os
import pathlib
import re
import sys
import threading
import time
import uuid
from unittest import mock

import pytest


HOST = os.getenv("CLICKHOUSE_E2E_HOST")
pytestmark = pytest.mark.skipif(not HOST, reason="CLICKHOUSE_E2E_HOST is not set")

REPO = pathlib.Path(__file__).resolve().parents[3]
SCHEMA = REPO / "clickhouse_db_schema" / "ci"
# Real reports, stored under their S3 keys, and the runs rows they produce.
FIXTURES = pathlib.Path(__file__).resolve().parent / "test_run_reports"
EXPECTED_RUNS = FIXTURES / "expected_runs.jsonl"
BUCKET = "gha-artifacts"
PROD_PREFIX = f"https://{BUCKET}.s3.amazonaws.com/"
JOB = 144417286537
TABLES = ["tests", "environments", "env_vars", "runs"]


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


lambda_function = _load(
    "clickhouse_replicator_s3_lambda_e2e",
    REPO / "aws" / "lambda" / "clickhouse-replicator-s3" / "lambda_function.py",
)
migrate = _load(
    "clickhouse_db_schema_migrate_e2e", REPO / "clickhouse_db_schema" / "migrate.py"
)


# Not for a throwaway database: the service-wide workload and settings objects.
SERVICE_WIDE = re.compile(
    r"^(CREATE (OR REPLACE )?(RESOURCE|WORKLOAD|SETTINGS PROFILE)"
    r"|ALTER (SETTINGS PROFILE|WORKLOAD))\b",
    re.IGNORECASE,
)


def schema_statements():
    """Every statement of every ci migration, in order, but refreshable views
    (they read default.* tables this server lacks), ALTERs of those views, and
    SERVICE_WIDE ones. A new migration of the ingest tables is applied as is;
    one this cannot run fails the test, so the list above is extended on purpose."""
    views = set()
    for migration in migrate.migrations(SCHEMA):
        for sql in migration.statements:
            flat = " ".join(sql.split())
            view = re.match(
                r"CREATE MATERIALIZED VIEW (?:IF NOT EXISTS )?(\w+) REFRESH ",
                flat,
                re.IGNORECASE,
            )
            if view:
                views.add(view.group(1))
                continue
            altered = re.match(r"ALTER TABLE (\w+) ", flat, re.IGNORECASE)
            if (altered and altered.group(1) in views) or SERVICE_WIDE.match(flat):
                continue
            yield sql


def client(database=None, settings=None):
    import clickhouse_connect

    return clickhouse_connect.get_client(
        host=HOST,
        port=int(os.getenv("CLICKHOUSE_E2E_PORT", "8123")),
        username=os.getenv("CLICKHOUSE_E2E_USER", "e2e"),
        password=os.getenv("CLICKHOUSE_E2E_PASSWORD", "e2e"),
        database=database or "default",
        settings=settings or {},
    )


# The adapter's statements run under each: the server's defaults, and the
# settings production's replicator user has (query_log, 2026-12): the old
# analyzer, so a plan that only the new one gets right still fails here.
ADAPTER_SETTINGS = {
    "server-defaults": {},
    "production": {
        "compatibility": "24.2",
        "allow_experimental_analyzer": 0,
        "max_threads": 30,
        "max_insert_threads": 4,
    },
}


@pytest.fixture(params=list(ADAPTER_SETTINGS))
def adapter_settings(request):
    return ADAPTER_SETTINGS[request.param]


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


@pytest.fixture
def reports(tmp_path):
    """Serve tmp_path over HTTP; yield put(key, report), which stores a report
    where the adapter's s3() will find it once its URL is rewritten. A report
    is the object's bytes, or its lines: dicts written as the producer writes
    them, strings as they are."""
    handler = functools.partial(_QuietHandler, directory=str(tmp_path))
    server = http.server.ThreadingHTTPServer(("0.0.0.0", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    host = os.getenv("CLICKHOUSE_E2E_FIXTURE_HOST", "127.0.0.1")
    base = f"http://{host}:{server.server_address[1]}/{BUCKET}/"

    def put(key, report):
        if not isinstance(report, bytes):
            report = "".join(
                (
                    line
                    if isinstance(line, str)
                    else json.dumps(line, separators=(",", ":"), ensure_ascii=False)
                )
                + "\n"
                for line in report
            ).encode()
        path = tmp_path / BUCKET / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(report)

    yield base, put
    server.shutdown()


def refuse_a_real_server():
    """Fail unless the server is a local throwaway one: a loopback host (or
    CLICKHOUSE_E2E_ALLOW_REMOTE=1 for a remote sandbox), and no ci database,
    which a real server, or a tunnel to one, has."""
    allowed = os.getenv("CLICKHOUSE_E2E_ALLOW_REMOTE") == "1"
    if HOST not in ("127.0.0.1", "localhost", "::1") and not allowed:
        pytest.fail(
            f"CLICKHOUSE_E2E_HOST={HOST} is not local; this test creates and "
            "drops databases. Set CLICKHOUSE_E2E_ALLOW_REMOTE=1 for a sandbox."
        )
    if client().query("EXISTS DATABASE ci").result_rows[0][0]:
        pytest.fail("the server has a ci database: refusing to run on a real server")


@pytest.fixture
def database():
    """A fresh database with the ci tables, merges stopped so every insert
    stays visible as its own part."""
    refuse_a_real_server()
    name = f"ci_e2e_{uuid.uuid4().hex[:12]}"
    client().command(f"CREATE DATABASE {name}")
    db = client(name)
    for sql in schema_statements():
        db.command(sql)
    # Cloud's SharedMergeTree deduplicates inserts as a replicated table does;
    # a local MergeTree only does so with this window set.
    db.command(
        "ALTER TABLE runs MODIFY SETTING non_replicated_deduplication_window = 1000"
    )
    # The real reports keep their recorded times, older than runs' 14-day TTL.
    db.command("ALTER TABLE runs REMOVE TTL")
    for table in TABLES:
        db.command(f"SYSTEM STOP MERGES {table}")
    yield name
    client().command(f"DROP DATABASE IF EXISTS {name} SYNC")


def ingest(database, base, key, settings, mode="on", failing=None):
    """Run test_run_reports_adapter against `database` under `settings`, its
    s3() pointed at the local server; check that only the `failing` statement,
    if any, logged a failure."""
    real = client(settings=settings)
    failures = []

    class Rewriting:
        def query(self, sql):
            return real.query(sql.replace(PROD_PREFIX, base))

    with mock.patch.object(
        lambda_function, "get_clickhouse_client", lambda: Rewriting()
    ), mock.patch.object(
        lambda_function, "TEST_RUN_REPORTS_DATABASE", database
    ), mock.patch.object(
        lambda_function,
        "log_failure_to_clickhouse",
        lambda table, bucket, key, error: failures.append((table, str(error))),
    ), mock.patch.dict("os.environ", {"TEST_RUN_REPORTS_MODE": mode}):
        lambda_function.test_run_reports_adapter(f"{database}.runs", BUCKET, key)
    expected = [f"{database}.{failing}"] if failing else []
    assert [table for table, _ in failures] == expected, failures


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
# Off ('0') and unset ('') flags are dropped from env_vars.
FLAGS = {
    "PYTORCH_TEST_WITH_DYNAMO": "1",
    "PYTORCH_TEST_WITH_INDUCTOR": "0",
    "TEST_CONFIG": "default",
    "PYTORCH_TEST_CUDA_MEM_LEAK_CHECK": "",
}
SET_FLAGS = {"PYTORCH_TEST_WITH_DYNAMO": "1", "TEST_CONFIG": "default"}

KNOWN = ("test_torch.py", "TestTorch", "test_add")
CONV = ("test_nn.py", "TestNN", "test_conv")
LINEAR = ("test_nn.py", "TestNN", "test_linear")
MUL = ("test_ops.py", "TestOps", "test_mul")


def report(runs, job=JOB, report_uuid=None, start=None):
    """A schema 1.0 report: its report line, then one run line per
    (test, outcome, rerun_number), started 10 ms apart from `start` (now)."""
    now = int(time.time() * 1000) if start is None else start
    lines = [
        {
            "type": "report",
            "schema_version": "1.0",
            "repo": "pytorch/pytorch",
            "github_workflow_job_id": job,
            "report_uuid": report_uuid or str(uuid.uuid4()),
            "environment": ENVIRONMENT,
            "flags": FLAGS,
        }
    ]
    for i, ((file, suite, case_name), outcome, rerun_number) in enumerate(runs):
        lines.append(
            {
                "type": "run",
                "id": str(uuid.uuid4()),
                "file": file,
                "suite": suite,
                "case_name": case_name,
                "declared_case_name": case_name,
                "rerun_number": rerun_number,
                "outcome": outcome,
                "outcome_summary": "",
                "started_at": now + 10 * i,
                "ended_at": now + 10 * i + 5,
                "language": "python",
            }
        )
    return lines


def report_key(name):
    return f"torchci-reports/pytorch/pytorch/1/{JOB}/{name}-{uuid.uuid4()}.report.jsonl"


def snapshot(db):
    """Every stored row of each table (FINAL-free, so a duplicate insert shows),
    first_seen_at aside."""
    return {
        "tests": db.query(
            "SELECT file, suite, case_name, id FROM tests ORDER BY ALL"
        ).result_rows,
        "environments": db.query(
            "SELECT id FROM environments ORDER BY ALL"
        ).result_rows,
        "env_vars": db.query(
            "SELECT id, env_vars FROM env_vars ORDER BY ALL"
        ).result_rows,
        "runs": db.query(
            "SELECT tests_id, environments_id, env_vars_id, rerun_number, outcome "
            "FROM runs ORDER BY ALL"
        ).result_rows,
    }


def test_reports_ingest_end_to_end(database, reports, adapter_settings, capsys):
    base, put = reports
    db = client(database)

    # KNOWN is in the catalog twice, in two parts: reading the parts without
    # FINAL sees its id twice, as production can between merges.
    for _ in range(2):
        db.command(
            "INSERT INTO tests (repo, file, suite, case_name, declared_case_name, language) "
            "VALUES ('pytorch/pytorch', 'test_torch.py', 'TestTorch', 'test_add', 'test_add', 'python')"
        )
    parts = db.query(
        "SELECT count() FROM system.parts "
        "WHERE database = currentDatabase() AND table = 'tests' AND active"
    ).result_rows[0][0]
    assert parts == 2

    first = report_key("test_a")
    put(
        first,
        report(
            [
                (KNOWN, "passed", 0),
                (CONV, "failed", 0),
                (CONV, "passed", 1),
                (LINEAR, "skipped", 0),
            ]
        ),
    )
    ingest(database, base, first, adapter_settings)
    after_first = snapshot(db)

    # The catalog gained CONV and LINEAR once each; KNOWN gained nothing.
    tests = [row[:3] for row in after_first["tests"]]
    assert sorted(tests) == sorted([KNOWN, KNOWN, CONV, LINEAR])
    assert len(after_first["environments"]) == 1
    assert [row[1] for row in after_first["env_vars"]] == [SET_FLAGS]

    # runs: one row per run line, carrying the catalogs' ids.
    test_ids = {row[:3]: row[3] for row in after_first["tests"]}
    environment_id = after_first["environments"][0][0]
    env_vars_id = after_first["env_vars"][0][0]
    assert sorted(after_first["runs"]) == sorted(
        [
            (test_ids[KNOWN], environment_id, env_vars_id, 0, "passed"),
            (test_ids[CONV], environment_id, env_vars_id, 0, "failed"),
            (test_ids[CONV], environment_id, env_vars_id, 1, "passed"),
            (test_ids[LINEAR], environment_id, env_vars_id, 0, "skipped"),
        ]
    )

    # The same report again adds nothing anywhere: the catalogs skip known ids
    # and runs' deduplication token drops the repeat.
    ingest(database, base, first, adapter_settings)
    assert snapshot(db) == after_first

    # Dry mode counts what a second report would insert and writes nothing.
    second = report_key("test_b")
    put(second, report([(LINEAR, "passed", 0), (MUL, "passed", 0)]))
    capsys.readouterr()
    ingest(database, base, second, adapter_settings, mode="dry")
    assert snapshot(db) == after_first
    counts = {
        line.split(":")[1].strip(): int(line.split(":")[2].split()[0])
        for line in capsys.readouterr().out.splitlines()
        if line.startswith("test run reports dry run:")
    }
    assert counts == {"tests": 1, "environments": 0, "env_vars": 0, "runs": 2}

    # Ingested for real, only MUL is new to the catalogs.
    ingest(database, base, second, adapter_settings)
    after_second = snapshot(db)
    assert sorted(row[:3] for row in after_second["tests"]) == sorted(
        [KNOWN, KNOWN, CONV, LINEAR, MUL]
    )
    assert after_second["environments"] == after_first["environments"]
    assert after_second["env_vars"] == after_first["env_vars"]
    assert len(after_second["runs"]) == len(after_first["runs"]) + 2


# runs rows of the real reports, one JSON array per line.
REAL_RUNS = (
    "SELECT t.repo, t.file, t.suite, t.case_name, t.declared_case_name, "
    "toString(t.language), r.github_workflow_job_id, toString(r.report_uuid), "
    "r.rerun_number, toString(r.outcome), lengthUTF8(r.outcome_summary), "
    "toString(r.started_at), toString(r.ended_at) "
    "FROM runs AS r INNER JOIN (SELECT * FROM tests FINAL) AS t ON r.tests_id = t.id "
    "ORDER BY ALL"
)


def test_real_reports_end_to_end(database, reports, adapter_settings):
    base, put = reports
    db = client(database)
    keys = [
        p.relative_to(FIXTURES).as_posix()
        for p in sorted(FIXTURES.rglob("*.report.jsonl"))
    ]
    for key in keys:
        put(key, (FIXTURES / key).read_bytes())
        ingest(database, base, key, adapter_settings)

    runs = [json.dumps(list(map(str, row))) for row in db.query(REAL_RUNS).result_rows]
    if os.getenv("CLICKHOUSE_E2E_UPDATE_EXPECTED") == "1":
        EXPECTED_RUNS.write_text("".join(line + "\n" for line in runs))
    assert runs == EXPECTED_RUNS.read_text().splitlines()
    # Each test and each environment and env var set once; every run's ids in
    # the catalogs.
    counts = {t: db.query(f"SELECT count() FROM {t}").result_rows[0][0] for t in TABLES}
    assert counts == {"tests": 12, "environments": 4, "env_vars": 3, "runs": 14}
    assert db.query(
        "SELECT countIf(tests_id NOT IN (SELECT id FROM tests) "
        "OR environments_id NOT IN (SELECT id FROM environments) "
        "OR env_vars_id NOT IN (SELECT id FROM env_vars)) FROM runs"
    ).result_rows == [(0,)]

    # Ingesting them all again adds nothing anywhere.
    before = snapshot(db)
    for key in keys:
        ingest(database, base, key, adapter_settings)
    assert snapshot(db) == before


BASE_UUID = "11111111-2222-4333-8444-555555555555"
START = 1796316024664  # 2026-12-03 16:40:24.664 UTC
DROP = object()


def edit(index, **fields):
    """A change to line `index`: set each field, or remove it when DROP."""

    def apply(lines):
        line = {**lines[index], **fields}
        line = {k: v for k, v in line.items() if v is not DROP}
        return lines[:index] + [line] + lines[index + 1 :]

    return apply


def named(case, values):
    """(test name, value) pairs; test n of a case is named <case>_<n>."""
    return [(f"{case}_{n}", value) for n, value in enumerate(values, 1)]


PY2, OK2 = ["python"] * 2, ["passed"] * 2
# (case, change to its two-run report, languages of the tests stored, outcomes
# of the runs stored, the statement that logs a failure)
RULE_CASES = [
    ("version_gate", edit(0, schema_version="2.0"), [], [], None),
    ("empty_repo", edit(0, repo=""), [], [], None),
    ("no_job", edit(0, github_workflow_job_id=0), [], [], None),
    # A line cut off by a killed test process is skipped.
    ("torn_line", lambda l: [*l[:2], json.dumps(l[2])[:40]], PY2[:1], OK2[:1], None),
    ("other_line_type", lambda l: [l[0], {"type": "summary"}, *l[1:]], PY2, OK2, None),
    ("unknown_outcome", edit(1, outcome="flaky"), PY2, ["unknown", "passed"], None),
    ("no_language", edit(1, language=DROP), ["unknown", "python"], OK2, None),
    ("bad_report_uuid", edit(0, report_uuid="x"), PY2, OK2, None),
    # The two failures the statements can raise: a language outside the enum
    # fails the first statement, a bad run id only the last, after the catalogs.
    ("bad_language", edit(2, language="rust"), [], [], "tests"),
    ("bad_run_id", edit(2, id="abc"), PY2, [], "runs"),
]


def test_report_rules(database, reports, adapter_settings):
    base, put = reports
    db = client(database)
    for i, (case, change, languages, outcomes, failing) in enumerate(RULE_CASES):
        key = report_key(case)
        runs = [
            (("test_rules.py", "TestRules", f"{case}_{n}"), "passed", 0) for n in (1, 2)
        ]
        put(key, change(report(runs, JOB + 1 + i, BASE_UUID, START)))
        ingest(database, base, key, adapter_settings, failing=failing)
        assert db.query(
            "SELECT case_name, toString(language) FROM tests "
            f"WHERE startsWith(case_name, '{case}_') ORDER BY ALL"
        ).result_rows == named(case, languages), case
        assert db.query(
            "SELECT t.case_name, toString(r.outcome) "
            "FROM runs AS r INNER JOIN tests AS t ON r.tests_id = t.id "
            f"WHERE startsWith(t.case_name, '{case}_') ORDER BY ALL"
        ).result_rows == named(case, outcomes), case
    # The bad report_uuid's two runs carry the zero UUID; times are milliseconds
    # since the epoch, stored as UTC.
    assert db.query(
        "SELECT toString(report_uuid), count() FROM runs GROUP BY ALL ORDER BY ALL"
    ).result_rows == [("00000000-0000-0000-0000-000000000000", 2), (BASE_UUID, 7)]
    assert db.query(
        "SELECT DISTINCT toString(started_at), toString(ended_at) FROM runs ORDER BY ALL"
    ).result_rows == [
        ("2026-12-03 16:40:24.664", "2026-12-03 16:40:24.669"),
        ("2026-12-03 16:40:24.674", "2026-12-03 16:40:24.679"),
    ]
