import io
import sys
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock, TestCase


sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "analytics"))

from analytics import release_validation_scan as scan  # noqa: E402


CHECK = {
    "type": "github_workflow_run",
    "repo": "pytorch/test-infra",
    "workflow": "validate-release-binaries.yml",
    "ref": "main",
}


def run(run_id, title, conclusion="success", *, event="workflow_dispatch"):
    return {
        "id": run_id,
        "display_title": title,
        "status": "completed",
        "conclusion": conclusion,
        "event": event,
        "created_at": f"2026-12-05T12:{run_id:02d}:00Z",
        "html_url": f"https://example.com/runs/{run_id}",
    }


TITLE = "Validate promoted PyTorch 2.16.0 (channel=release, os=all, index=download.pytorch.org)"


class TestPromotionValidation(TestCase):
    def test_partial_pypi_test_channel_and_other_version_cannot_replace_a_full_run(
        self,
    ):
        runs = [
            run(1, TITLE),
            run(2, TITLE.replace("os=all", "os=linux"), "failure"),
            run(3, TITLE.replace("download.pytorch.org", "pypi.org"), "failure"),
            run(4, TITLE.replace("channel=release", "channel=test"), "failure"),
            run(5, TITLE.replace("2.16.0", "2.16.1"), "failure"),
            run(6, TITLE, "cancelled"),
            run(7, TITLE, "failure", event="schedule"),
        ]
        status, _, url, details = scan.validation_result(CHECK, "2.16.0", runs)
        self.assertEqual(
            (status, url, details["run_id"]), ("done", runs[0]["html_url"], 1)
        )

    def test_run_that_failed_before_matrix_generation_still_blocks(self):
        newer = run(2, TITLE, "failure")
        newer["jobs"] = []
        status, _, url, details = scan.validation_result(
            CHECK, "2.16.0", [newer, run(1, TITLE)]
        )
        self.assertEqual(
            (status, url, details["run_id"]), ("blocked", newer["html_url"], 2)
        )

    def test_legacy_success_without_metadata_is_written_as_unverified(self):
        status, text, url, details = scan.validation_result(
            CHECK, "2.15.0", [run(1, "Release Binaries Validations")]
        )
        self.assertEqual(
            (status, details["validation_evidence"]), ("todo", "unavailable")
        )
        self.assertIn("No verified promotion validation for PyTorch 2.15.0", text)
        self.assertIn("on main with version=2.15.0", text)
        self.assertEqual(
            url,
            "https://github.com/pytorch/test-infra/actions/workflows/validate-release-binaries.yml",
        )

    def test_finished_artifacts_and_a_ga_tag_do_not_prevent_a_new_validation_write(
        self,
    ):
        runs = [run(2, TITLE, "failure"), run(1, TITLE)]
        with mock.patch.object(
            scan, "workflow_runs", return_value=runs
        ) as get, mock.patch.object(
            scan,
            "release_step_states",
            return_value={
                ("4.1", ""): "done",
                ("4.1:artifacts", ""): "done",
                ("4.5", ""): "done",
            },
        ), mock.patch.object(scan, "insert_clickhouse_rows") as insert, redirect_stdout(
            io.StringIO()
        ):
            self.assertEqual(
                scan.main(["--release", "2.16.0", "--write-to-clickhouse"]), 0
            )
        get.assert_called_once_with(
            "pytorch/test-infra",
            "validate-release-binaries.yml",
            "main",
            event="workflow_dispatch",
        )
        table, rows = insert.call_args.args
        self.assertEqual(table, "misc.release_event")
        self.assertEqual(
            [(row["step_id"], row["rc"], row["status"]) for row in rows],
            [("4.1", "", "blocked")],
        )
