import json
import os
import sys
import tempfile
from pathlib import Path
from unittest import main, mock, TestCase


sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "analytics"))

from analytics import crcr_scan as scan  # noqa: E402


MODULE = "analytics.crcr_scan"
VLLM = scan.Backend("vllm-project/vllm", "L2", "vLLM oncall")

ALLOWLIST = """
L1:
  - org/l1
L2:
  - org/default-events
  - vllm-project/vllm:
      oncalls: [vLLM oncall]
      events: [pull_request, release]
  - org/no-release:
      events: [pull_request]
L3:
  ascend:
    Ascend/pytorch:
      oncalls: a, b
      events: [release]
L4:
  - org/l4:
      events: [release]
"""


def job(name="build", run_id="100", attempt=1, workflow="CI", **over):
    return {
        "downstream_repo": "vllm-project/vllm",
        "workflow_name": workflow,
        "job_name": name,
        "run_id": run_id,
        "run_attempt": attempt,
        "check_run_id": f"9{run_id}{attempt}",
        "conclusion": "success",
        "workflow_run_url": "https://evil.example/run",
        "completed_at": "2026-12-15 10:00:00.000000000",
        **over,
    }


class TestParseAllowlist(TestCase):
    def test_release_opt_in_at_l2_and_above(self):
        self.assertEqual(
            scan.parse_allowlist(ALLOWLIST),
            [
                scan.Backend("vllm-project/vllm", "L2", "vLLM oncall"),
                scan.Backend("Ascend/pytorch", "L3", "a, b"),
                scan.Backend("org/l4", "L4", None),
            ],
        )

    def test_per_pr_layout_lists_the_release_roster(self):
        text = """
PerPR:
  L3:
    npu:
      Ascend/pytorch: [a, b]
Release:
  - Ascend/pytorch
  - Org/Release-Only
  - org/release-only  # listed twice
"""
        self.assertEqual(
            scan.parse_allowlist(text),
            [
                scan.Backend("Ascend/pytorch", "L3", "a, b"),
                scan.Backend("org/release-only", None, None),
            ],
        )


class TestRepoResult(TestCase):
    def test_no_rows_is_no_result(self):
        entry = scan.repo_result(VLLM, "rc9", [])
        self.assertEqual(entry["result"], "no_result")
        self.assertEqual(entry["owner"], "vLLM oncall")

    def test_each_job_at_its_newest_report(self):
        rows = [
            job(name="test", run_id="100", conclusion="failure"),
            job(
                name="test", run_id="100", attempt=2, completed_at="2026-12-15 11:00:00"
            ),
            job(name="b", workflow="Build", run_id="101"),
        ]
        jobs = scan.canonical_jobs(rows)
        self.assertEqual(
            [(j["job_name"], j["run_id"], j["run_attempt"]) for j in jobs],
            [("b", "101", 1), ("test", "100", 2)],
        )

    def test_a_resent_run_that_has_not_finished_keeps_earlier_failures(self):
        rows = [
            job(name="test", run_id="100", conclusion="failure"),
            job(name="build", run_id="100"),
            job(name="build", run_id="101", completed_at="2026-12-16 10:00:00"),
        ]
        entry = scan.repo_result(VLLM, "rc9", rows)
        self.assertEqual(entry["result"], "failed")
        self.assertEqual(entry["summary"], "1/2 jobs failed")
        self.assertEqual([j["name"] for j in entry["failing_jobs"]], ["test"])

    def test_a_failure_is_not_hidden_by_a_newer_workflow(self):
        rows = [
            job(name="test", run_id="200", conclusion="failure", check_run_id="7"),
            job(
                name="b",
                workflow="Build",
                run_id="201",
                completed_at="2026-12-15 11:00:00.000000000",
            ),
        ]
        entry = scan.repo_result(VLLM, "rc9", rows)
        self.assertEqual(entry["result"], "failed")
        self.assertEqual(entry["summary"], "1/2 jobs failed")
        run = "https://github.com/vllm-project/vllm/actions/runs/"
        # The run that finished last; the failing job links to its own run.
        self.assertEqual(entry["run_url"], run + "201")
        self.assertEqual(
            entry["failing_jobs"], [{"name": "test", "url": run + "200/job/7"}]
        )
        self.assertEqual(entry["finished_at"], "2026-12-15T11:00:00Z")

    def test_buildkite_keeps_its_link(self):
        url = "https://buildkite.com/org/pipe/builds/7"
        rows = [job(run_id="0198-ab", workflow_run_url=url, conclusion="failure")]
        entry = scan.repo_result(VLLM, "rc9", rows)
        self.assertEqual(entry["run_url"], url)
        self.assertIsNone(entry["failing_jobs"][0]["url"])


class TestCollect(TestCase):
    def test_repos_match_case_insensitively_and_bad_names_are_dropped(self):
        backends = [VLLM, scan.Backend("bad name", "L2", None)]
        rows = [job(downstream_repo="VLLM-project/vllm")]
        repos = scan.collect_repos(backends, "rc9", rows)
        self.assertEqual(
            [(r["repo"], r["result"]) for r in repos], [(VLLM.repo, "passed")]
        )

    def test_status(self):
        def status(*results):
            repos = [{"result": r} for r in results]
            return scan.summary_result("2.16.0", "rc9", repos)[0]

        self.assertEqual(status("passed", "failed"), "done")
        self.assertEqual(status("passed", "no_result"), "in_progress")
        self.assertEqual(status("no_result"), "todo")
        self.assertEqual(status(), "done")


def ref(number):
    return {
        "ref": f"refs/tags/v2.16.0-rc{number}",
        "object": {"type": "commit", "sha": str(number) * 40},
    }


class TestReportedCandidate(TestCase):
    def reported(self, reported_rcs):
        refs = [ref(2), ref(10), ref(9), {"ref": "refs/tags/v2.16.0-rc9-x"}]

        def query(sql, params):
            return [job()] if params["rc"] in reported_rcs else []

        with mock.patch(f"{MODULE}.github_get", return_value=refs), mock.patch(
            f"{MODULE}.query_clickhouse", side_effect=query
        ) as q:
            found = scan.reported_candidate("2.16.0")
        return found, [c.args[1]["rc"] for c in q.call_args_list]

    def test_newest_rc_with_reports(self):
        found, asked = self.reported({"rc10", "rc9"})
        self.assertEqual(found, ("rc10", [job()]))
        self.assertEqual(asked, ["rc10"])

    def test_an_rc_nobody_reported_is_skipped(self):
        found, asked = self.reported({"rc9"})
        self.assertEqual(found, ("rc9", [job()]))
        self.assertEqual(asked, ["rc10", "rc9"])

    def test_none_when_nothing_was_reported(self):
        self.assertEqual(self.reported(set())[0], None)


class TestMain(TestCase):
    def test_writes_each_release_in_flight_with_reports(self):
        config = {"steps": [{"id": "2.11", "check": {"type": "crcr_summary"}}]}
        found = {"2.16.0": ("rc9", [job()]), "2.15.1": None}
        with tempfile.TemporaryDirectory() as releases:
            for release in ("2.16.0", "2.15.1"):  # 2.17.0 has no config yet
                Path(releases, f"{release}.yml").touch()
            with mock.patch.dict(os.environ, {"CLICKHOUSE_ENDPOINT": "x"}), mock.patch(
                f"{MODULE}.releases_in_flight",
                return_value=["2.17.0", "2.16.0", "2.15.1"],
            ), mock.patch(
                "torchci.release_portal_config.RELEASES_DIR", Path(releases)
            ), mock.patch(
                "torchci.release_portal_config.load_resolved", return_value=config
            ), mock.patch(
                f"{MODULE}.reported_candidate", side_effect=found.get
            ), mock.patch(
                f"{MODULE}.fetch_allowlist", return_value=ALLOWLIST
            ), mock.patch(f"{MODULE}.insert_clickhouse_rows") as insert:
                self.assertEqual(scan.main(["--write-to-clickhouse"]), 0)
        (row,) = insert.call_args.args[1]
        self.assertEqual(
            (row["release"], row["step_id"], row["rc"], row["status"]),
            ("2.16.0", "2.11", "rc9", "in_progress"),
        )
        self.assertEqual(len(json.loads(row["details"])["repos"]), 3)

    def test_without_clickhouse_only_a_writing_run_fails(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(scan.main([]), 0)
            self.assertEqual(scan.main(["--write-to-clickhouse"]), 1)


if __name__ == "__main__":
    main()
