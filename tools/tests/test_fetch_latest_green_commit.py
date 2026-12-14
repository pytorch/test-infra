import os
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Dict, List
from unittest import main, mock, TestCase

from tools.scripts import fetch_latest_green_commit as updater
from tools.scripts.fetch_latest_green_commit import is_green, WorkflowCheck


workflow_names = [
    "pull",
    "trunk",
    "Lint",
    "linux-binary-libtorch-pre-cxx11",
    "android-tests",
    "windows-binary-wheel",
    "periodic",
    "docker-release-builds",
    "nightly",
    "pr-labels",
    "Close stale pull requests",
    "Update S3 HTML indices for download.pytorch.org",
    "Create Release",
    "Apple",
    "pull-test-sandbox",
]

# Matched with re.fullmatch: exact name ("lint" matches "Lint" via IGNORECASE)
# or explicit regex ("^Apple$"). "pull" must NOT match "pull-test-sandbox".
requires = ["pull", "trunk", "lint", "linux-binary-libtorch-pre-cxx11", "^Apple$"]


def set_workflow_job_status(
    workflow: List[Dict[str, Any]], name: str, status: str
) -> List[Dict[str, Any]]:
    for check in workflow:
        if check["workflowName"] == name:
            check["conclusion"] = status
    return workflow


class TestChecks:
    def make_test_checks(self) -> List[Dict[str, Any]]:
        workflow_checks = []
        for i in range(len(workflow_names)):
            workflow_checks.append(
                WorkflowCheck(
                    workflowName=workflow_names[i],
                    name="test/job",
                    jobName="job",
                    conclusion="success",
                )._asdict()
            )
        return workflow_checks


@mock.patch(
    "tools.scripts.fetch_latest_green_commit.fetch_unstable_issues",
    return_value=[],
)
class TestPrintCommits(TestCase):
    @mock.patch(
        "tools.scripts.fetch_latest_green_commit.get_commit_results",
        return_value=TestChecks().make_test_checks(),
    )
    def test_all_successful(
        self, mock_get_commit_results: Any, mock_fetch_unstable_issues: Any
    ) -> None:
        """Test with workflows are successful"""
        workflow_checks = mock_get_commit_results()
        self.assertTrue(is_green("sha", requires, workflow_checks)[0])

    @mock.patch(
        "tools.scripts.fetch_latest_green_commit.get_commit_results",
        return_value=TestChecks().make_test_checks(),
    )
    def test_necessary_successful(
        self, mock_get_commit_results: Any, mock_fetch_unstable_issues: Any
    ) -> None:
        """Test with necessary workflows are successful"""
        workflow_checks = mock_get_commit_results()
        workflow_checks = set_workflow_job_status(
            workflow_checks, workflow_names[8], "failed"
        )
        workflow_checks = set_workflow_job_status(
            workflow_checks, workflow_names[9], "failed"
        )
        workflow_checks = set_workflow_job_status(
            workflow_checks, workflow_names[10], "failed"
        )
        workflow_checks = set_workflow_job_status(
            workflow_checks, workflow_names[11], "failed"
        )
        workflow_checks = set_workflow_job_status(
            workflow_checks, workflow_names[12], "failed"
        )
        self.assertTrue(is_green("sha", requires, workflow_checks)[0])

    @mock.patch(
        "tools.scripts.fetch_latest_green_commit.get_commit_results",
        return_value=TestChecks().make_test_checks(),
    )
    def test_necessary_skipped(
        self, mock_get_commit_results: Any, mock_fetch_unstable_issues: Any
    ) -> None:
        """Test with necessary job (ex: pull) skipped"""
        workflow_checks = mock_get_commit_results()
        workflow_checks = set_workflow_job_status(workflow_checks, "pull", "skipped")
        result = is_green("sha", requires, workflow_checks)
        self.assertTrue(result[0])

    @mock.patch(
        "tools.scripts.fetch_latest_green_commit.get_commit_results",
        return_value=TestChecks().make_test_checks(),
    )
    def test_skippable_skipped(
        self, mock_get_commit_results: Any, mock_fetch_unstable_issues: Any
    ) -> None:
        """Test with skippable jobs (periodic and docker-release-builds skipped"""
        workflow_checks = mock_get_commit_results()
        workflow_checks = set_workflow_job_status(
            workflow_checks, "periodic", "skipped"
        )
        workflow_checks = set_workflow_job_status(
            workflow_checks, "docker-release-builds", "skipped"
        )
        self.assertTrue(is_green("sha", requires, workflow_checks)[0])

    @mock.patch(
        "tools.scripts.fetch_latest_green_commit.get_commit_results",
        return_value=TestChecks().make_test_checks(),
    )
    def test_necessary_failed(
        self, mock_get_commit_results: Any, mock_fetch_unstable_issues: Any
    ) -> None:
        """Test with necessary job (ex: Lint) failed"""
        workflow_checks = mock_get_commit_results()
        workflow_checks = set_workflow_job_status(workflow_checks, "Lint", "failed")
        result = is_green("sha", requires, workflow_checks)
        self.assertFalse(result[0])
        self.assertEqual(result[1], "Lint was not successful, test/job failed")

    @mock.patch(
        "tools.scripts.fetch_latest_green_commit.get_commit_results",
        return_value=TestChecks().make_test_checks(),
    )
    def test_skippable_failed(
        self, mock_get_commit_results: Any, mock_fetch_unstable_issues: Any
    ) -> None:
        """Test with failing skippable jobs (ex: docker-release-builds) should pass"""
        workflow_checks = mock_get_commit_results()
        workflow_checks = set_workflow_job_status(
            workflow_checks, "periodic", "skipped"
        )
        workflow_checks = set_workflow_job_status(
            workflow_checks, "docker-release-builds", "failed"
        )
        result = is_green("sha", requires, workflow_checks)
        self.assertTrue(result[0])

    @mock.patch(
        "tools.scripts.fetch_latest_green_commit.get_commit_results", return_value={}
    )
    def test_no_workflows(
        self, mock_get_commit_results: Any, mock_fetch_unstable_issues: Any
    ) -> None:
        """Test with missing workflows"""
        workflow_checks = mock_get_commit_results()
        result = is_green("sha", requires, workflow_checks)
        self.assertFalse(result[0])
        self.assertEqual(
            result[1],
            "missing required workflows: pull, trunk, lint, "
            "linux-binary-libtorch-pre-cxx11, ^Apple$",
        )

    @mock.patch(
        "tools.scripts.fetch_latest_green_commit.get_commit_results",
        return_value=TestChecks().make_test_checks(),
    )
    def test_prefix_does_not_match(
        self, mock_get_commit_results: Any, mock_fetch_unstable_issues: Any
    ) -> None:
        """A required "pull" must not match "pull-test-sandbox"."""
        workflow_checks = mock_get_commit_results()
        workflow_checks = set_workflow_job_status(
            workflow_checks, "pull-test-sandbox", "failed"
        )
        result = is_green("sha", requires, workflow_checks)
        self.assertTrue(result[0])

    @mock.patch(
        "tools.scripts.fetch_latest_green_commit.get_commit_results",
        return_value=TestChecks().make_test_checks(),
    )
    def test_regex_required_check(
        self, mock_get_commit_results: Any, mock_fetch_unstable_issues: Any
    ) -> None:
        """An explicit regex required check (ex: "^Apple$") still matches."""
        workflow_checks = mock_get_commit_results()
        workflow_checks = set_workflow_job_status(workflow_checks, "Apple", "failed")
        result = is_green("sha", requires, workflow_checks)
        self.assertFalse(result[0])
        self.assertEqual(result[1], "Apple was not successful, test/job failed")

    @mock.patch(
        "tools.scripts.fetch_latest_green_commit.get_commit_results",
        return_value=[
            WorkflowCheck(
                workflowName="pull-test-sandbox",
                name="test/job",
                jobName="job",
                conclusion="success",
            )._asdict()
        ],
    )
    def test_prefix_success_does_not_satisfy(
        self, mock_get_commit_results: Any, mock_fetch_unstable_issues: Any
    ) -> None:
        """A prefix-named workflow does not satisfy an exact required check."""
        result = is_green("sha", ["pull"], mock_get_commit_results())
        self.assertFalse(result[0])
        self.assertEqual(result[1], "missing required workflows: pull")

    @mock.patch(
        "tools.scripts.fetch_latest_green_commit.get_commit_results",
        return_value=TestChecks().make_test_checks(),
    )
    def test_empty_required_check_ignored(
        self, mock_get_commit_results: Any, mock_fetch_unstable_issues: Any
    ) -> None:
        """An empty required-check entry is skipped, not left unsatisfiable."""
        workflow_checks = mock_get_commit_results()
        result = is_green("sha", requires + [""], workflow_checks)
        self.assertTrue(result[0])


@mock.patch.object(updater, "fetch_unstable_issues", return_value=[])
class TestBlockerLogs(TestCase):
    @staticmethod
    def check(
        sha: str, workflow: str, job: str, status: str, id_: int
    ) -> dict[str, Any]:
        return {
            "sha": sha,
            "workflowName": workflow,
            "name": f"{workflow} / {job}",
            "jobName": job,
            "conclusion": status,
            "htmlUrl": f"https://github.com/pytorch/executorch/actions/runs/{id_}/job/{id_}",
            "run_attempt": 2,
        }

    def test_logs_blockers_for_each_rejected_candidate(self, _unstable: Any) -> None:
        rows = [
            self.check("abcd", "trunk", "VKML\n linux", "failure", 1),
            self.check("abcd", "trunk", "VKML\n linux", "success", 2),
            self.check("abcd", "pull", "unittest", "pending", 3),
            self.check("abcd", "pull", "unstable job", "failure", 4),
            self.check("abcd", "periodic", "test", "failure", 5),
        ]
        required = ["pull", "trunk", "^trunk$", "viable-strict-gate"]
        self.assertEqual(
            is_green("abcd", required, rows),
            (False, "trunk was not successful, trunk / VKML\n linux failed"),
        )
        with redirect_stderr(StringIO()) as stderr:
            selected = updater.get_latest_green_commit(["abcd", "ef01"], required, rows)
        self.assertIsNone(selected)
        self.assertEqual(
            stderr.getvalue().splitlines(),
            [
                "Checking abcd",
                "RED:",
                f"  failure: trunk / VKML linux (attempt 2) — {rows[0]['htmlUrl']}",
                f"  pending: pull / unittest (attempt 2) — {rows[2]['htmlUrl']}",
                "  missing required workflows: viable-strict-gate",
                "Checking ef01",
                "RED:",
                "  missing required workflows: pull, trunk, ^trunk$, viable-strict-gate",
            ],
        )

    def test_logs_more_than_fifty_blockers(self, _unstable: Any) -> None:
        rows = [
            self.check("abcd", "trunk", f"test-{i:02}", "failure", i)
            for i in range(1, 54)
        ]
        with redirect_stderr(StringIO()) as stderr:
            selected = updater.get_latest_green_commit(["abcd"], ["trunk"], rows)
        self.assertIsNone(selected)
        self.assertEqual(stderr.getvalue().count("  failure: trunk / test-"), 53)
        self.assertIn("  failure: trunk / test-53", stderr.getvalue())

    def test_overlapping_requirements_report_a_failed_job_once(
        self, _unstable: Any
    ) -> None:
        rows = [self.check("abcd", "trunk", "test", "failure", 1)]
        blockers = list(updater.iter_blockers(rows, ["trunk", "^trunk$", "lint"]))
        self.assertEqual(len(blockers), 2)
        self.assertEqual(blockers[0][1], rows[0])
        self.assertEqual(blockers[1], ("missing required workflows: lint", None))

    def test_unexpected_job_url_is_not_logged(self, _unstable: Any) -> None:
        row = self.check("abcd", "pull", "unittest", "failure", 1)
        row["htmlUrl"] = "https://example.invalid/actions/runs/1/job/1"
        self.assertEqual(
            updater.format_blocker("", row), "failure: pull / unittest (attempt 2)"
        )

    def test_pytorch_selects_first_green_and_ignores_executorch_gate(
        self, _unstable: Any
    ) -> None:
        required = ["pull", "trunk", "lint", "docs-build"]
        rows = [self.check("abcd", "pull", "tests", "pending", 1)] + [
            self.check("ef01", workflow, "job", "success", i)
            for i, workflow in enumerate(required, start=2)
        ]
        with redirect_stderr(StringIO()) as stderr:
            selected = updater.get_latest_green_commit(
                ["abcd", "ef01", "2345"], required, rows
            )
        self.assertEqual(selected, "ef01")
        log = stderr.getvalue()
        self.assertIn("Checking abcd\nRED:", log)
        self.assertIn("Checking ef01\nGREEN", log)
        self.assertNotIn("2345", log)
        self.assertNotIn("viable-strict-gate", log)

    def test_cli_keeps_blockers_out_of_stdout_and_step_summary(
        self, _unstable: Any
    ) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "summary.md"
            path.write_text("Existing summary\n", encoding="utf-8")
            with (
                mock.patch.object(
                    updater, "get_latest_commits", return_value=["abcd", "ef01"]
                ),
                mock.patch.object(
                    updater,
                    "query_commits",
                    return_value=[
                        self.check("abcd", "pull", "test", "failure", 1),
                        self.check("ef01", "pull", "test", "success", 2),
                    ],
                ) as query,
                mock.patch.object(
                    updater.sys, "argv", ["updater", "--required-checks", '["pull"]']
                ),
                mock.patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": str(path)}),
                redirect_stdout(StringIO()) as stdout,
                redirect_stderr(StringIO()) as stderr,
            ):
                updater.main()
            self.assertEqual(stdout.getvalue(), "ef01\n")
            self.assertIn("failure: pull / test", stderr.getvalue())
            self.assertEqual(path.read_text(encoding="utf-8"), "Existing summary\n")
            query.assert_called_once_with(["abcd", "ef01"])

    def test_diagnostic_failure_does_not_change_selection(self, _unstable: Any) -> None:
        rows = [
            self.check("abcd", "pull", "test", "failure", 1),
            self.check("ef01", "pull", "test", "success", 2),
        ]
        with (
            mock.patch.object(updater, "format_blocker", side_effect=ValueError),
            redirect_stderr(StringIO()) as stderr,
        ):
            selected = updater.get_latest_green_commit(["abcd", "ef01"], ["pull"], rows)
        self.assertEqual(selected, "ef01")
        self.assertIn("Could not log all blockers", stderr.getvalue())


if __name__ == "__main__":
    main()
