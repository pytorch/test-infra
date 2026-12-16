import argparse
import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Dict, List, Sequence, Tuple

from clickhouse_db_schema import migrate


class TestMigrationSandbox(unittest.TestCase):
    def validate_migration(self, sql: str) -> None:
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "000001-example.sql").write_text(sql, encoding="utf-8")
            migrate.migrations(folder)

    def test_rejects_qualified_delete_targets(self) -> None:
        for sql in (
            "DELETE FROM default.workflow_job WHERE 1;",
            "dElEtE\nFrOm\tdefault . workflow_job WHERE id = 123;",
            "DELETE FROM `default`.`workflow_job` WHERE 1;",
            'DELETE FROM "default"."workflow_job" WHERE 1;',
            "DELETE FROM`default`.`workflow_job` WHERE 1;",
            'DELETE FROM"default"."workflow_job" WHERE 1;',
            'DELETE FROM/* cleanup */"default"."workflow_job" WHERE 1;',
            "DELETE /* cleanup */ FROM default.workflow_job WHERE 1;",
            "DELETE -- cleanup\nFROM default.workflow_job WHERE 1;",
            "DELETE FROM default.workflow_job ON CLUSTER ci WHERE 1;",
        ):
            with self.subTest(sql=sql):
                with self.assertRaisesRegex(migrate.Failed, "names a database"):
                    self.validate_migration(sql)

    def test_allows_bare_delete_with_qualified_read(self) -> None:
        self.validate_migration(
            "DELETE FROM events WHERE id IN (SELECT id FROM default.workflow_job);"
        )

    def test_allows_qualified_reads(self) -> None:
        self.validate_migration(
            "CREATE MATERIALIZED VIEW events_mv TO events AS "
            "SELECT job.id FROM default.workflow_job AS job "
            "JOIN default.workflow_run AS run ON job.run_id = run.id;"
        )

    def test_ignores_delete_in_strings_and_comments(self) -> None:
        self.validate_migration(
            "SELECT 'DELETE FROM default.workflow_job WHERE 1' "
            "FROM default.workflow_job; "
            "/* DELETE FROM default.workflow_job WHERE 1; */"
            "-- DELETE FROM default.workflow_job WHERE 1;\n"
        )


class FakeHttp(migrate.Http):
    """Answers the ledger query with the given rows, anything else with none."""

    def __init__(self, ledger: Sequence[Dict[str, object]] = ()) -> None:
        # No endpoint: nothing leaves the process.
        self.database = migrate.SANDBOX
        self.ledger_rows = ledger
        self.sent: List[str] = []

    def run(self, sql: str) -> str:
        self.sent.append(sql)
        if f"FROM {migrate.LEDGER}" in sql:
            return "\n".join(json.dumps(row) for row in self.ledger_rows)
        return ""


class TestStatusExitCode(unittest.TestCase):
    def test_pending_is_2_edited_or_missing_is_1(self) -> None:
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "000001-a.sql").write_text("SELECT 1;", encoding="utf-8")
            files = migrate.migrations(folder)
        good = {"version": 1, "name": "000001-a.sql", "checksum": files[0].checksum}
        stamp = {"applied_at": "2026-12-16 00:00:00"}
        for ledger, expected in (
            ([], 2),  # pending only
            ([{**good, **stamp}], 0),  # everything applied
            ([{**good, **stamp, "checksum": "edited"}], 1),
            ([{**good, **stamp}, {**good, **stamp, "version": 2}], 1),  # missing
        ):
            with self.subTest(ledger=ledger), redirect_stdout(io.StringIO()):
                code = migrate.cmd_status(FakeHttp(ledger), files, None)
                self.assertEqual(code, expected)


class TestApplyOutput(unittest.TestCase):
    SQL = (
        "-- noqa: disable=CP05,LT01\n"
        "CREATE TABLE events\n"
        "(\n"
        "    -- the event's id\n"
        "    id UInt64\n"
        ")\n"
        "ENGINE = MergeTree\n"
        "ORDER BY id;\n"
    )
    SHOWN = (
        "   CREATE TABLE events\n"
        "   (\n"
        "       id UInt64\n"
        "   )\n"
        "   ENGINE = MergeTree\n"
        "   ORDER BY id;"
    )

    def apply(self, execute: bool) -> Tuple[str, List[str]]:
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "000001-create-events.sql").write_text(self.SQL, encoding="utf-8")
            files = migrate.migrations(folder)
        executor = FakeHttp()
        out = io.StringIO()
        with redirect_stdout(out):
            code = migrate.cmd_apply(
                executor, files, argparse.Namespace(execute=execute)
            )
        self.assertEqual(code, 0)
        return out.getvalue(), executor.sent

    def test_dry_run_prints_full_statements_and_runs_nothing(self) -> None:
        output, sent = self.apply(execute=False)
        self.assertIn(self.SHOWN, output)
        self.assertNotIn("the event's id", output)  # comments are not sent
        self.assertTrue(all(sql.startswith("SELECT") for sql in sent), sent)

    def test_execute_prints_and_runs_each_statement(self) -> None:
        output, sent = self.apply(execute=True)
        self.assertIn(self.SHOWN, output)
        self.assertIn(migrate.statements(self.SQL)[0], sent)
        self.assertTrue(
            any(sql.startswith("INSERT INTO schema_migrations") for sql in sent)
        )


if __name__ == "__main__":
    unittest.main()
