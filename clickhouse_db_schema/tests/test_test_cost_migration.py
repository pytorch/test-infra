"""Apply the ci migrations to a throwaway ClickHouse and refresh test_cost_mv.

The toy and realistic tests run the view's SELECT on literal tables; this
applies the files themselves, 000001 to the last, through migrate.py's own
reading, splitting and apply (migrate.migrations, migrate.cmd_apply), and
checks what only a real apply shows: 000008's Enum8 widening and MODIFY QUERY
run on the objects 000004 and 000005 created, 000008 can run again, rows
written before it read back unchanged, and a refresh of test_cost_mv appends
rows with every trigger; 000009 can run again, and a refresh counts a job
declared with job-kind: test.

The view reads ci.runs, ci.tests, ci.owners, default.workflow_job and
default.workflow_run by name. Each test builds two fresh databases instead of
touching ci or default: the migrations run in one (their bare names resolve
there), and every ci.<table> or default.<table> the statements read is renamed
to that database or to a second one, which holds minimal workflow_job and
workflow_run tables: the columns the view reads, with production's types.
health_mv (000002, altered by 000006) reads more default tables than these, so
it is left out with its ALTER, and so are the service-wide workload and
settings objects of 000003. 000001's CREATE OR REPLACE FUNCTION replaces a
server-wide function with its own definition.

Skipped unless CLICKHOUSE_E2E_HOST is set. Locally:

    docker run -d --rm --name ch-e2e -p 127.0.0.1:18123:8123 \\
        -e CLICKHOUSE_USER=e2e -e CLICKHOUSE_PASSWORD=e2e \\
        -e CLICKHOUSE_DEFAULT_ACCESS_MANAGEMENT=1 clickhouse/clickhouse-server:26.6
    cd clickhouse_db_schema/tests
    CLICKHOUSE_E2E_HOST=127.0.0.1 CLICKHOUSE_E2E_PORT=18123 \\
        python3 -m unittest test_test_cost_migration -v

CLICKHOUSE_E2E_USER and CLICKHOUSE_E2E_PASSWORD default to e2e. The test
creates and drops databases, so it refuses a server that is not local
(CLICKHOUSE_E2E_ALLOW_REMOTE=1 allows a remote sandbox) or that has a ci
database, which a real server has.
"""

import argparse
import contextlib
import io
import os
import re
import unittest
import uuid
from typing import Dict, List
from unittest import mock

from test_cost_harness import migrate, SCHEMA


HOST = os.environ.get("CLICKHOUSE_E2E_HOST", "")
FOLDER = SCHEMA / "ci"
VIEW = "test_cost_mv"
TRIGGER_TYPE = "Enum8('push:main' = 1, 'other' = 2, 'pull_request' = 3, 'ciflow' = 4)"
SERVICE_WIDE = re.compile(
    r"^(CREATE (OR REPLACE )?(RESOURCE|WORKLOAD|SETTINGS PROFILE)"
    r"|ALTER (SETTINGS PROFILE|WORKLOAD))\b",
    re.IGNORECASE,
)
SOURCE_TABLES = [
    """CREATE TABLE workflow_job
(
    id Int64,
    run_id Int64,
    repository_full_name String,
    labels Array(String),
    name String,
    status LowCardinality(String),
    conclusion LowCardinality(String),
    runner_name String,
    created_at DateTime64(9),
    started_at DateTime64(9),
    completed_at DateTime64(9),
    steps Array(Tuple(
        completed_at DateTime64(9), conclusion String, name String, number Int64,
        started_at DateTime64(9), status String)),
    _inserted_at DateTime DEFAULT now()
)
ENGINE = MergeTree
ORDER BY id""",
    """CREATE TABLE workflow_run
(
    id Int64,
    path String,
    event String,
    head_branch String
)
ENGINE = MergeTree
ORDER BY id""",
]
REPO = "pytorch/pytorch"
# (job id, workflow file, event, head branch, wall hours, trigger the view records)
JOBS = [
    (1, "pull", "pull_request", "my-feature", 1, "pull_request"),
    (2, "trunk", "push", "ciflow/trunk/123", 2, "ciflow"),
    (3, "trunk", "push", "main", 4, "push:main"),
    (4, "periodic", "schedule", "main", 8, "other"),
]


def e2e_environment() -> Dict[str, str]:
    """migrate.py's connection variables naming the CLICKHOUSE_E2E_* server."""
    port = os.environ.get("CLICKHOUSE_E2E_PORT", "8123")
    return {
        "CLICKHOUSE_ENDPOINT": f"http://{HOST}:{port}",
        "CLICKHOUSE_USERNAME": os.environ.get("CLICKHOUSE_E2E_USER", "e2e"),
        "CLICKHOUSE_PASSWORD": os.environ.get("CLICKHOUSE_E2E_PASSWORD", "e2e"),
    }


def server(database: str) -> migrate.Http:
    """migrate.py's client for `database` on the CLICKHOUSE_E2E_* server."""
    with mock.patch.dict(os.environ, e2e_environment()):
        return migrate.Http(database)


def rows(executor: migrate.Http, sql: str) -> List[dict]:
    return migrate.rows_of(executor, sql + "\nFORMAT JSONEachRow")


def renamed(sql: str, database: str, sources: str) -> str:
    """sql reading ci.<table> from database and default.<table> from sources."""
    sql = re.sub(r"\bci\.(\w+)", rf"{database}.\1", sql)
    return re.sub(r"\bdefault\.(\w+)", rf"{sources}.\1", sql)


def ci_migrations(database: str, sources: str) -> List[migrate.Migration]:
    """The ci folder's migrations as migrate.py reads them, less the
    refreshable views other than test_cost_mv (health_mv) with their ALTERs,
    and less the service-wide statements, their reads renamed (see the module
    doc)."""
    skipped = set()
    out = []
    for migration in migrate.migrations(FOLDER):
        kept = []
        for sql in migration.statements:
            flat = " ".join(sql.split())
            view = re.match(
                r"CREATE MATERIALIZED VIEW (?:IF NOT EXISTS )?(\w+) REFRESH ",
                flat,
                re.IGNORECASE,
            )
            altered = re.match(r"ALTER TABLE (\w+) ", flat, re.IGNORECASE)
            if view and view.group(1) != VIEW:
                skipped.add(view.group(1))
            elif (altered and altered.group(1) in skipped) or SERVICE_WIDE.match(flat):
                pass
            else:
                kept.append(renamed(sql, database, sources))
        out.append(
            migrate.Migration(
                migration.version, migration.name, kept, migration.checksum
            )
        )
    return out


def apply(executor: migrate.Http, files: List[migrate.Migration]) -> str:
    """migrate.py's `apply --execute` of files; its printed output."""
    printed = io.StringIO()
    with contextlib.redirect_stdout(printed):
        migrate.cmd_apply(executor, files, argparse.Namespace(execute=True))
    return printed.getvalue()


def insert_jobs(sources: migrate.Http, jobs: List[tuple], day: str) -> None:
    """jobs, rows like JOBS, as completed test jobs started on day (a Date
    expression), each with its run."""
    sources.run(
        "INSERT INTO workflow_job (id, run_id, repository_full_name, labels, name, "
        "status, conclusion, runner_name, created_at, started_at, completed_at) VALUES "
        + ", ".join(
            f"({job}, {job}, '{REPO}', ['linux.2xlarge'], "
            f"'linux-jammy / test (default, 1, 1, linux.2xlarge)', 'completed', "
            f"'success', 'runner-{job}', toDateTime64({day}, 9) + {job}, "
            f"toDateTime64({day}, 9) + {job}, "
            f"toDateTime64({day}, 9) + {job} + {hours * 3600})"
            for job, _, _, _, hours, _ in jobs
        )
    )
    sources.run(
        "INSERT INTO workflow_run (id, path, event, head_branch) VALUES "
        + ", ".join(
            f"({job}, '.github/workflows/{workflow}.yml', '{event}', '{branch}')"
            for job, workflow, event, branch, _, _ in jobs
        )
    )


def insert_runs(db: migrate.Http, jobs: List[tuple], day: str) -> None:
    """One run of test_nn.py per job of jobs, over the first half of its wall
    time, plus one run 5 days back, so ci.runs' first full day is 4 days back."""
    db.run(
        "INSERT INTO tests (id, repo, file, suite, case_name, declared_case_name, "
        f"language) VALUES (1, '{REPO}', 'test_nn.py', 'TestNN', 'test_conv', "
        "'test_conv', 'python')"
    )
    db.run(
        f"INSERT INTO owners (repo, file, owners) VALUES ('{REPO}', 'test_nn.py', ['nn'])"
    )
    runs = [
        f"(generateUUIDv4(), 1, 1, 0, {job}, generateUUIDv4(), 0, 'passed', "
        f"toDateTime64({day}, 3) + {job}, toDateTime64({day}, 3) + {job} + {hours * 1800})"
        for job, _, _, _, hours, _ in jobs
    ]
    runs.append(
        "(generateUUIDv4(), 1, 1, 0, 999, generateUUIDv4(), 0, 'passed', "
        "toDateTime64(today() - 5, 3), toDateTime64(today() - 5, 3) + 1)"
    )
    db.run(
        "INSERT INTO runs (id, tests_id, environments_id, env_vars_id, "
        "github_workflow_job_id, report_uuid, rerun_number, outcome, started_at, "
        "ended_at) VALUES " + ", ".join(runs)
    )


@unittest.skipUnless(HOST, "CLICKHOUSE_E2E_HOST is not set")
class E2ECase(unittest.TestCase):
    """Fresh databases on the CLICKHOUSE_E2E_* server, dropped after each
    test: database for the migrations (db), sources for workflow_job and
    workflow_run."""

    def setUp(self):
        allowed = os.environ.get("CLICKHOUSE_E2E_ALLOW_REMOTE") == "1"
        if HOST not in ("127.0.0.1", "localhost", "::1") and not allowed:
            self.fail(
                f"CLICKHOUSE_E2E_HOST={HOST} is not local; this test creates and "
                "drops databases. Set CLICKHOUSE_E2E_ALLOW_REMOTE=1 for a sandbox."
            )
        if server("default").run("EXISTS DATABASE ci").strip() != "0":
            self.fail("the server has a ci database: refusing to run on a real server")
        self.suffix = uuid.uuid4().hex[:12]
        self.database = self.create("test_cost_e2e")
        self.sources = self.create("test_cost_e2e_src")
        self.db = server(self.database)
        for sql in SOURCE_TABLES:
            server(self.sources).run(sql)

    def create(self, prefix: str) -> str:
        """A fresh database, dropped after the test; its name."""
        name = f"{prefix}_{self.suffix}"
        admin = server("default")
        admin.run(f"CREATE DATABASE {name}")
        self.addCleanup(admin.run, f"DROP DATABASE IF EXISTS {name} SYNC")
        return name


class TestCostMigration(E2ECase):
    def trigger_type(self) -> str:
        (row,) = rows(
            self.db,
            "SELECT type FROM system.columns WHERE database = currentDatabase() "
            "AND table = 'test_cost' AND name = 'trigger'",
        )
        return row["type"]

    def stored(self) -> List[dict]:
        return rows(
            self.db,
            "SELECT toString(day) AS d, workflow_path, toString(trigger) AS t, "
            "CAST(trigger AS Int8) AS n, occupancy_runner_milliseconds AS occupancy "
            "FROM test_cost WHERE day < today() - 3 ORDER BY ALL",
        )

    def test_000008_widens_the_trigger_and_the_view_writes_it(self):
        files = [
            m for m in ci_migrations(self.database, self.sources) if m.version <= 8
        ]
        self.assertEqual(files[-1].name, "000008-test-cost-pr-trigger.sql")
        before = [m for m in files if m.version < 8]
        apply(self.db, before)
        self.assertEqual(self.trigger_type(), "Enum8('push:main' = 1, 'other' = 2)")

        # Rows 000004's table holds before 000008, out of the view's window.
        self.db.run(
            "INSERT INTO test_cost (day, repo, workflow_path, test_file, test_module, "
            "environments_id, runner_labels, trigger, owners, executed_test_milliseconds, "
            "skipped_test_milliseconds, held_milliseconds, occupancy_runner_milliseconds, "
            "test_ratio_runner_milliseconds, computed_at) VALUES "
            f"(today() - 30, '{REPO}', '.github/workflows/trunk.yml', 'a.py', '', 1, "
            "['linux.2xlarge'], 'push:main', [], 1, 0, 1, 1000, 1000, now64(3, 'UTC')), "
            f"(today() - 30, '{REPO}', '.github/workflows/pull.yml', 'a.py', '', 1, "
            "['linux.2xlarge'], 'other', [], 1, 0, 1, 2000, 2000, now64(3, 'UTC'))"
        )
        old = self.stored()
        self.assertEqual(
            [(r["t"], r["n"]) for r in old], [("other", 2), ("push:main", 1)]
        )

        printed = apply(self.db, files)
        self.assertIn("== 000008-test-cost-pr-trigger.sql", printed)
        self.assertNotIn("== 000006", printed)
        self.assertEqual(self.trigger_type(), TRIGGER_TYPE)
        self.assertEqual(self.stored(), old)

        # migrate.py re-executes a file from its first statement after a failed
        # run, so every statement of 000008 must be repeatable.
        for sql in files[-1].statements:
            migrate.run_statement(self.db, files[-1], sql)
        self.assertEqual(self.trigger_type(), TRIGGER_TYPE)
        self.assertEqual(self.stored(), old)
        self.assertEqual(apply(self.db, files).strip(), "nothing to apply")

        (view,) = rows(
            self.db,
            "SELECT as_select FROM system.tables WHERE database = currentDatabase() "
            f"AND name = '{VIEW}'",
        )
        view = view["as_select"]
        self.assertIn("pull_request", view)
        self.assertIn("ciflow", view)
        self.assertIn(self.sources, view)

        insert_jobs(server(self.sources), JOBS, "today()")
        insert_runs(self.db, JOBS, "today()")
        self.db.run(f"SYSTEM REFRESH VIEW {VIEW}")
        self.db.run(f"SYSTEM WAIT VIEW {VIEW}")
        got = rows(
            self.db,
            "SELECT toString(trigger) AS t, workflow_path, test_file, owners, "
            "sum(occupancy_runner_milliseconds) AS occupancy, "
            "sum(test_ratio_runner_milliseconds) AS test_ratio, "
            "sum(held_milliseconds) AS held "
            "FROM test_cost WHERE day = today() "
            "AND computed_at = (SELECT max(computed_at) FROM test_cost WHERE day = today()) "
            "GROUP BY ALL ORDER BY ALL",
        )
        expected = {}
        for _, workflow, _, _, hours, trigger in JOBS:
            key = (trigger, f".github/workflows/{workflow}.yml")
            expected[key] = expected.get(key, 0) + hours * 3_600_000
        self.assertEqual(
            {(r["t"], r["workflow_path"]): int(r["occupancy"]) for r in got}, expected
        )
        for r in got:
            self.assertEqual(int(r["test_ratio"]), int(r["occupancy"]))
            self.assertEqual(int(r["held"]), int(r["occupancy"]) // 2)
            self.assertEqual((r["test_file"], r["owners"]), ("test_nn.py", ["nn"]))
        self.assertEqual(
            {r["t"] for r in got}, {"push:main", "other", "pull_request", "ciflow"}
        )
        self.assertEqual(self.stored(), old)

    def test_000009_counts_declared_test_jobs(self):
        files = ci_migrations(self.database, self.sources)
        (job_kind,) = [m for m in files if m.version == 9]
        self.assertEqual(job_kind.name, "000009-test-cost-job-kind.sql")
        apply(self.db, files)
        # migrate.py re-executes a failed file from its first statement.
        for sql in job_kind.statements:
            migrate.run_statement(self.db, job_kind, sql)

        # Jobs without reports, an hour each: named like a test job, declared
        # one with job-kind: test, declared a build.
        jobs = [
            (1, "pull", "linux-jammy / test (default, 1, 1, linux.2xlarge)", []),
            (
                2,
                "test_linux_job_v3",
                "test-cpu / linux-py3.11-cpu",
                ["torchci-job v1 kind=test"],
            ),
            (3, "build", "build / linux-wheel", ["torchci-job v1 kind=build"]),
        ]
        start = "toDateTime64(today(), 9)"
        server(self.sources).run(
            "INSERT INTO workflow_job (id, run_id, repository_full_name, labels, name, "
            "status, conclusion, runner_name, created_at, started_at, completed_at, steps) VALUES "
            + ", ".join(
                f"({job}, {job}, '{REPO}', ['linux.2xlarge'], '{name}', 'completed', "
                f"'success', 'runner-{job}', {start}, {start}, {start} + 3600, ["
                + ", ".join(
                    f"({start}, 'success', '{step}', {i}, {start}, 'completed')"
                    for i, step in enumerate(["Set up job", *steps, "Run script"], 1)
                )
                + "])"
                for job, _, name, steps in jobs
            )
        )
        server(self.sources).run(
            "INSERT INTO workflow_run (id, path, event, head_branch) VALUES "
            + ", ".join(
                f"({job}, '.github/workflows/{workflow}.yml', 'pull_request', 'my-feature')"
                for job, workflow, _, _ in jobs
            )
        )
        self.db.run(f"SYSTEM REFRESH VIEW {VIEW}")
        self.db.run(f"SYSTEM WAIT VIEW {VIEW}")
        got = rows(
            self.db,
            "SELECT workflow_path, test_file, sum(occupancy_runner_milliseconds) AS occupancy "
            "FROM test_cost WHERE day = today() GROUP BY ALL ORDER BY ALL",
        )
        self.assertEqual(
            [(r["workflow_path"], r["test_file"], int(r["occupancy"])) for r in got],
            [
                (".github/workflows/pull.yml", "", 3_600_000),
                (".github/workflows/test_linux_job_v3.yml", "", 3_600_000),
            ],
        )


if __name__ == "__main__":
    unittest.main()
