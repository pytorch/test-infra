import io
import sys
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock, TestCase
from urllib.error import HTTPError


sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "analytics"))

from analytics import release_validation_scan as scan  # noqa: E402


CHECK = {
    "type": "github_workflow_run",
    "repo": "pytorch/test-infra",
    "workflow": "validate-release-binaries.yml",
    "ref": "main",
}
SHA = "a" * 40
OLD_SHA = "b" * 40
TARGET = {"sha": SHA, "ref": "v2.16.0-rc4"}


def jobs(sha, attempt=1):
    return [
        {
            "id": attempt * 100 + i,
            "name": f"release / {platform} / Promotion matrix {platform} at PyTorch {sha}",
            "run_attempt": attempt,
            "conclusion": "success",
        }
        for i, platform in enumerate(
            ("linux", "linux-aarch64", "windows", "macos-arm64")
        )
    ]


def run(run_id, title, conclusion="success", *, event="workflow_dispatch"):
    return {
        "id": run_id,
        "display_title": title,
        "status": "completed",
        "conclusion": conclusion,
        "event": event,
        "created_at": f"2026-12-05T12:{run_id:02d}:00Z",
        "html_url": f"https://example.com/runs/{run_id}",
        "jobs": jobs(SHA),
    }


TITLE = "Validate promoted PyTorch 2.16.0 (channel=release, os=all, index=download.pytorch.org)"


class TestPromotionValidation(TestCase):
    def setUp(self):
        patcher = mock.patch.object(
            scan, "run_jobs", side_effect=lambda repo, run, **kwargs: run["jobs"]
        )
        self.run_jobs = patcher.start()
        self.addCleanup(patcher.stop)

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
        status, text, url, details = scan.validation_result(
            CHECK, "2.16.0", TARGET, runs
        )
        self.assertEqual(
            (status, url, details["run_id"]), ("done", runs[0]["html_url"], 1)
        )
        self.assertEqual(details["tested_pytorch_sha"], SHA)
        self.assertIn("Linux x86_64, Linux aarch64, Windows x86_64, macOS arm64", text)

    def test_failure_before_the_rc_exists_stays_linked_and_pending_after_tagging(self):
        failed = run(1, TITLE, "failure")
        failed["jobs"] = []
        for target in (None, TARGET):
            with self.subTest(target=target):
                status, text, url, details = scan.validation_result(
                    CHECK, "2.16.0", target, [failed]
                )
                self.assertEqual((status, url), ("todo", failed["html_url"]))
                self.assertEqual(details["diagnostic_run_id"], 1)
                self.assertIsNone(details.get("tested_pytorch_sha"))
                self.assertIn("before recording a PyTorch commit", text)

    def test_unattributed_failure_does_not_replace_a_current_success(self):
        newer = run(2, TITLE, "failure")
        newer["jobs"] = []
        verified = run(1, TITLE)
        status, _, url, details = scan.validation_result(
            CHECK, "2.16.0", TARGET, [newer, verified]
        )
        self.assertEqual(
            (status, url, details["run_id"]), ("done", verified["html_url"], 1)
        )

    def test_legacy_success_without_metadata_is_written_as_unverified(self):
        status, text, url, details = scan.validation_result(
            CHECK, "2.15.0", None, [run(1, "Release Binaries Validations")]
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

    def test_earlier_rc_success_cannot_complete_a_new_target(self):
        previous = run(1, TITLE)
        previous["jobs"] = jobs(OLD_SHA)
        for ref in ("v2.16.0-rc4", "v2.16.0"):
            with self.subTest(ref=ref):
                status, text, _, details = scan.validation_result(
                    CHECK, "2.16.0", {**TARGET, "ref": ref}, [previous]
                )
                self.assertEqual(status, "todo")
                self.assertIn(ref, text)
                self.assertEqual(details["target_sha"], SHA)

    def test_ga_can_share_the_validated_rc_commit_after_a_retry(self):
        retried = run(1, TITLE)
        retried.update(run_attempt=2, jobs=jobs(OLD_SHA) + jobs(SHA, attempt=2))
        status, _, _, details = scan.validation_result(
            CHECK, "2.16.0", {**TARGET, "ref": "v2.16.0"}, [retried]
        )
        self.assertEqual((status, details["tested_pytorch_sha"]), ("done", SHA))
        self.run_jobs.assert_called_once_with(CHECK["repo"], retried, all_attempts=True)

    def test_success_requires_consistent_commit_evidence_from_all_four_platforms(self):
        candidate = run(1, TITLE)
        for incomplete in ([], jobs(SHA)[:-1], jobs(SHA)[:-1] + jobs(OLD_SHA)[-1:]):
            with self.subTest(matrix_count=len(incomplete)):
                candidate["jobs"] = incomplete
                status, _, _, _ = scan.validation_result(
                    CHECK, "2.16.0", TARGET, [candidate]
                )
                self.assertEqual(status, "todo")

    def test_unavailable_github_jobs_leave_validation_unverified(self):
        self.run_jobs.side_effect = HTTPError(
            "https://api.github.com/", 410, "Gone", {}, None
        )
        with redirect_stdout(io.StringIO()):
            status, text, _, _ = scan.validation_result(
                CHECK, "2.16.0", TARGET, [run(1, TITLE)]
            )
        self.assertEqual(status, "todo")
        self.assertIn("GitHub job metadata is unavailable", text)

    def test_finished_artifacts_and_a_ga_tag_do_not_prevent_a_new_validation_write(
        self,
    ):
        runs = [run(2, TITLE, "failure"), run(1, TITLE)]
        with mock.patch.object(
            scan, "workflow_runs", return_value=runs
        ) as get, mock.patch.object(
            scan, "release_target", return_value=TARGET
        ), mock.patch.object(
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

    def test_scan_writes_todo_over_the_old_rcs_green_result(self):
        previous = run(1, TITLE)
        previous["jobs"] = jobs(OLD_SHA)
        failed = run(2, TITLE, "failure")
        failed["jobs"] = []
        with mock.patch.object(
            scan, "workflow_runs", return_value=[previous, failed]
        ), mock.patch.object(
            scan, "release_target", return_value=TARGET
        ), mock.patch.object(
            scan, "release_step_states", return_value={("4.1", ""): "done"}
        ), mock.patch.object(scan, "insert_clickhouse_rows") as insert, redirect_stdout(
            io.StringIO()
        ):
            self.assertEqual(
                scan.main(["--release", "2.16.0", "--write-to-clickhouse"]), 0
            )
        row = insert.call_args.args[1][0]
        self.assertEqual(
            (row["step_id"], row["status"], row["blocking"]), ("4.1", "todo", 0)
        )
        self.assertEqual(row["evidence_url"], failed["html_url"])
