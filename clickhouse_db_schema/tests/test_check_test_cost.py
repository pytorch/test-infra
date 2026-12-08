"""check_test_cost.py's per-day trigger rule and its days past ci.runs
retention.

The rule helpers run without ClickHouse. CheckerOnTestTables runs the whole
checker against the CLICKHOUSE_E2E_* server (see test_test_cost_migration.py),
on the ci migrations applied to fresh databases and test_cost_mv refreshed over
a few jobs; its queries' ci.*, default.* and fortesting.* names are renamed to
those databases. Skipped unless CLICKHOUSE_E2E_HOST is set.
"""

import argparse
import contextlib
import io
import os
import re
import unittest
from typing import Dict, List
from unittest import mock

import check_test_cost
from test_test_cost_migration import (
    apply,
    ci_migrations,
    E2ECase,
    insert_jobs,
    insert_runs,
    REPO,
    rows as rows_of,
    server,
)


def source_row(d: str, group: str, wall: float) -> dict:
    return {
        "d": d,
        "workflow_path": ".github/workflows/pull.yml",
        "trigger_group": group,
        "test_job_wall": wall,
    }


class TriggerRule(unittest.TestCase):
    def test_classified_days_have_pull_request_rows(self):
        rows = [
            {"d": "2026-11-01", "trigger_group": "other"},
            {"d": "2026-11-01", "trigger_group": "push:main"},
            {"d": "2026-11-02", "trigger_group": "pull_request"},
            {"d": "2026-11-02", "trigger_group": "other"},
        ]
        self.assertEqual(check_test_cost.classified_days(rows), {"2026-11-02"})
        self.assertEqual(check_test_cost.classified_days([]), set())

    def test_unclassified_days_fold_pull_request_into_other(self):
        source = [
            source_row("2026-11-01", "pull_request", 10),
            source_row("2026-11-01", "other", 5),
            source_row("2026-11-01", "push:main", 7),
            source_row("2026-11-02", "pull_request", 10),
            source_row("2026-11-02", "other", 5),
        ]
        got = check_test_cost.regrouped(source, {"2026-11-02"})
        self.assertEqual(
            [(r["d"], r["trigger_group"]) for r in got],
            [
                ("2026-11-01", "other"),
                ("2026-11-01", "other"),
                ("2026-11-01", "push:main"),
                ("2026-11-02", "pull_request"),
                ("2026-11-02", "other"),
            ],
        )
        self.assertEqual(source[0]["trigger_group"], "pull_request")
        folded = check_test_cost.Checker.fold(got, ("d", "trigger_group"))
        self.assertEqual(
            {(r["d"], r["trigger_group"]): r["test_job_wall"] for r in folded},
            {
                ("2026-11-01", "other"): 15.0,
                ("2026-11-01", "push:main"): 7.0,
                ("2026-11-02", "pull_request"): 10.0,
                ("2026-11-02", "other"): 5.0,
            },
        )

    def test_at_least_allows_rounding_only(self):
        at_least = check_test_cost.Checker.at_least
        self.assertTrue(at_least(10.0, 10.0))
        self.assertTrue(at_least(11.0, 10.0))
        self.assertTrue(at_least(9.9995, 10.0, rows=1))
        self.assertFalse(at_least(9.99, 10.0, rows=1))
        self.assertFalse(at_least(9.0, 10.0))


class RenamingChecker(check_test_cost.Checker):
    """The checker, its queries reading renamed databases."""

    renames: Dict[str, str] = {}

    def rows(self, sql: str) -> List[dict]:
        for old, new in self.renames.items():
            sql = re.sub(rf"\b{old}\.(\w+)", rf"{new}.\1", sql)
        return super().rows(sql)


# (job id, workflow file, event, head branch, wall hours, trigger)
CLASSIFIED = [
    (21, "pull", "pull_request", "my-feature", 1, "pull_request"),
    (22, "trunk", "push", "main", 2, "push:main"),
]
UNCLASSIFIED = [
    (31, "pull", "pull_request", "my-feature", 1, "pull_request"),
    (32, "trunk", "push", "ciflow/trunk/123", 2, "pull_request"),
    (33, "periodic", "schedule", "main", 1, "other"),
]
EXPIRED = [
    (41, "pull", "pull_request", "my-feature", 1, "pull_request"),
    (42, "trunk", "push", "main", 1, "push:main"),
]
COLUMNS = (
    "day, repo, workflow_path, test_file, test_module, environments_id, "
    "runner_labels, trigger, owners, executed_test_milliseconds, "
    "skipped_test_milliseconds, held_milliseconds, occupancy_runner_milliseconds, "
    "test_ratio_runner_milliseconds, computed_at"
)


class CheckerOnTestTables(E2ECase):
    """Days: today - 2 as the view computes it (pull_request rows); today - 1
    recomputed by 000005's two triggers; today - 20, past ci.runs retention,
    jobs without runs and rows written by hand, with a backup copy."""

    def setUp(self):
        super().setUp()
        self.backup = self.create("test_cost_e2e_fortesting")
        apply(self.db, ci_migrations(self.database, self.sources))
        sources = server(self.sources)
        insert_jobs(sources, CLASSIFIED, "today() - 2")
        insert_jobs(sources, UNCLASSIFIED, "today() - 1")
        insert_jobs(sources, EXPIRED, "today() - 20")
        insert_runs(self.db, CLASSIFIED, "today() - 2")
        self.db.run(
            "INSERT INTO runs (id, tests_id, environments_id, env_vars_id, "
            "github_workflow_job_id, report_uuid, rerun_number, outcome, started_at, "
            "ended_at) VALUES "
            + ", ".join(
                f"(generateUUIDv4(), 1, 1, 0, {job}, generateUUIDv4(), 0, 'passed', "
                f"toDateTime64(today() - 1, 3) + {job}, "
                f"toDateTime64(today() - 1, 3) + {job} + {hours * 1800})"
                for job, _, _, _, hours, _ in UNCLASSIFIED
            )
        )
        self.db.run("SYSTEM REFRESH VIEW test_cost_mv")
        self.db.run("SYSTEM WAIT VIEW test_cost_mv")
        # today - 1's computation as 000005 wrote it: pull_request is other.
        self.db.run(
            f"INSERT INTO test_cost ({COLUMNS}) SELECT day, repo, workflow_path, "
            "test_file, test_module, environments_id, runner_labels, "
            "if(trigger = 'push:main', 'push:main', 'other') AS t, any(owners), "
            "sum(executed_test_milliseconds), sum(skipped_test_milliseconds), "
            "sum(held_milliseconds), sum(occupancy_runner_milliseconds), "
            "sum(test_ratio_runner_milliseconds), max(computed_at) + 1 "
            "FROM test_cost WHERE day = today() - 1 "
            "GROUP BY day, repo, workflow_path, test_file, test_module, "
            "environments_id, runner_labels, t"
        )
        self.renames = {
            "ci": self.database,
            "default": self.sources,
            "fortesting": self.backup,
        }

    def expired_rows(
        self, table: str, pull_request_s: int, push_main_s: int, copy: str = ""
    ) -> None:
        """today - 20's rows, one computation newer than the last one written:
        test jobs' wall time is 3600 s per trigger. A VALUES row evaluates
        now64() on its own, so the computation's time is fetched once. copy,
        "<backed_up_at>, <source_table>" as SQL, writes them as a backup copy."""
        (now,) = rows_of(self.db, "SELECT toString(now64(3, 'UTC')) AS t")
        columns = COLUMNS + (", backed_up_at, source_table" if copy else "")
        server(self.database).run(
            f"INSERT INTO {table} ({columns}) VALUES "
            + ", ".join(
                f"(today() - 20, '{REPO}', '.github/workflows/{workflow}.yml', "
                f"'test_nn.py', '', 1, ['linux.2xlarge'], '{trigger}', ['nn'], "
                f"1000, 0, 1000, {ms}, {ms}, toDateTime64('{now['t']}', 3, 'UTC')"
                + (f", {copy})" if copy else ")")
                for workflow, trigger, ms in (
                    ("pull", "pull_request", pull_request_s * 1000),
                    ("trunk", "push:main", push_main_s * 1000),
                )
            )
        )

    def backup_table(self) -> str:
        """The backfill's backup table, as backfill_test_cost.py creates it."""
        table = f"{self.backup}.test_cost_backfill_backup"
        server(self.database).run(
            f"CREATE TABLE {table} ENGINE = MergeTree ORDER BY (repo, day, backed_up_at) "
            f"AS SELECT {COLUMNS}, toDateTime64('2026-01-01 00:00:00', 3, 'UTC') "
            f"AS backed_up_at, 'fortesting.test_cost' AS source_table "
            f"FROM {self.database}.test_cost LIMIT 0"
        )
        return table

    def copy(self, at: str, source: str = "") -> str:
        """A copy's backed_up_at and source_table, the checked table by default."""
        return f"toDateTime64('{at}', 3, 'UTC'), '{source or self.database + '.test_cost'}'"

    def run_checks(self, days: str) -> Dict[str, List[str]]:
        """The checker's lines by check name, and its exit code under 'exit'."""
        port = os.environ.get("CLICKHOUSE_E2E_PORT", "8123")
        env = {
            "CLICKHOUSE_ENDPOINT": f"http://{os.environ['CLICKHOUSE_E2E_HOST']}:{port}",
            "CLICKHOUSE_USERNAME": os.environ.get("CLICKHOUSE_E2E_USER", "e2e"),
            "CLICKHOUSE_PASSWORD": os.environ.get("CLICKHOUSE_E2E_PASSWORD", "e2e"),
        }
        args = argparse.Namespace(
            days=days, repo=REPO, table=f"{self.database}.test_cost", sample=0
        )
        printed = io.StringIO()
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(printed):
            checker = RenamingChecker(args)
            checker.renames = self.renames
            code = checker.run()
        lines: Dict[str, List[str]] = {"exit": [str(code)]}
        for line in printed.getvalue().splitlines():
            status, _, rest = line.partition(" ")
            name = rest.strip().split(":")[0]
            lines.setdefault(name, []).append(f"{status} {rest.strip()}")
        return lines

    def status(self, lines: Dict[str, List[str]], name: str) -> List[str]:
        return [line.split()[0] for line in lines.get(name, [])]

    def test_retained_days_take_each_days_rule(self):
        lines = self.run_checks(f"{self.day(-2)}:{self.day(-1)}")
        self.assertEqual(lines["exit"], ["0"], lines)
        for name in (
            "1 freshness",
            "2 methods agree",
            "3 totals match workflow_job",
            "4 row sanity",
            "5 no-report rows",
            "6 executed time",
            "9 triggers",
        ):
            self.assertEqual(self.status(lines, name), ["PASS"], lines.get(name))
        (triggers,) = lines["9 triggers"]
        self.assertIn(
            f"{self.day(-2)} pull_request: table 1.0 h vs jobs 1.0 h", triggers
        )
        self.assertIn(f"{self.day(-1)} other: table 4.0 h vs jobs 4.0 h", triggers)
        self.assertIn(f"no pull_request rows): {self.day(-1)}", triggers)
        self.assertNotIn("retention", triggers)

    def test_expired_days_are_lower_bounds_and_match_their_backup(self):
        self.expired_rows(f"{self.database}.test_cost", 3600, 4200)
        backup_table = self.backup_table()
        # The first copy of the checked table is the reference; a later copy
        # and a copy of another table (the sandbox's) are not.
        self.expired_rows(
            backup_table,
            1000,
            1000,
            self.copy("2026-12-01 00:00:00", "fortesting.test_cost"),
        )
        self.expired_rows(backup_table, 3000, 4800, self.copy("2026-12-02 00:00:00"))
        self.expired_rows(backup_table, 3600, 3600, self.copy("2026-12-03 00:00:00"))
        day = self.day(-20)
        lines = self.run_checks(day)
        self.assertEqual(lines["exit"], ["0"], lines)
        self.assertEqual(self.status(lines, "5 no-report rows"), ["INFO"])
        self.assertIn("past ci.runs retention", lines["5 no-report rows"][0])
        self.assertEqual(self.status(lines, "6 executed time"), ["INFO"])
        (totals,) = lines["3 totals match workflow_job"]
        self.assertTrue(totals.startswith("PASS"), totals)
        self.assertIn(f"{day}: table 7800.000 s vs test jobs 7200.000 s", totals)
        self.assertIn("backup 7800.000 s", totals)
        (triggers,) = lines["9 triggers"]
        self.assertTrue(triggers.startswith("PASS"), triggers)
        self.assertIn(f"{day} push:main: table 1.2 h vs test jobs 1.0 h", triggers)

        # A first copy whose total differs fails check 3.
        server(self.database).run(f"TRUNCATE TABLE {backup_table}")
        self.expired_rows(backup_table, 3600, 3600, self.copy("2026-12-02 00:00:00"))
        self.expired_rows(backup_table, 3000, 4800, self.copy("2026-12-03 00:00:00"))
        lines = self.run_checks(day)
        self.assertEqual(self.status(lines, "3 totals match workflow_job"), ["FAIL"])
        self.assertEqual(lines["exit"], ["1"])

    def test_expired_day_below_its_test_jobs_fails(self):
        self.expired_rows(f"{self.database}.test_cost", 3000, 4200)
        lines = self.run_checks(self.day(-20))
        self.assertEqual(self.status(lines, "9 triggers"), ["FAIL"], lines)
        self.assertEqual(
            self.status(lines, "3 totals match workflow_job"), ["PASS"], lines
        )
        self.assertEqual(lines["exit"], ["1"])

    def day(self, offset: int) -> str:
        (row,) = rows_of(self.db, f"SELECT toString(today() + {offset}) AS d")
        return row["d"]


if __name__ == "__main__":
    unittest.main()
