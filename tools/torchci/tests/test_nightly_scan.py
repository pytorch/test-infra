import base64
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from unittest import main, mock, TestCase


sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "analytics"))

from analytics.nightly_scan import (  # noqa: E402
    docs_build_result,
    docs_published,
    docs_runs,
    docs_step_rows,
    failed_job_lines,
    job_category,
    JOBS_PER_PAGE,
    latest_finished_commit,
    latest_rc,
    main as scan_main,
    nightly_result,
    nightly_step_rows,
    rc_runs,
    rc_step_rows,
    rc_validation_result,
    rc_validation_step_rows,
    resolved_workflow_check,
    run_jobs,
    RUNS_PER_PAGE,
    scan_release,
    viable_strict_result,
    viable_strict_step_rows,
    workflow_run_result,
    workflow_runs,
    workflow_stable_version,
    workflow_step_rows,
)

from torchci import release_portal_config as cfg  # noqa: E402


NOW = datetime(2026, 11, 17, 14, 0, tzinfo=timezone.utc)
DOCKER = ".github/workflows/docker-release.yml"
WHEEL = ".github/workflows/generated-linux-binary-manywheel-nightly.yml"


def run(
    rid, sha, created, name="linux-binary-manywheel", path=WHEEL, status="completed"
):
    return {
        "id": rid,
        "head_sha": sha * 40,
        "created_at": created,
        "status": status,
        "name": name,
        "path": path,
    }


def job(name, conclusion="success"):
    return {"name": name, "conclusion": conclusion, "status": "completed"}


def workflow_run(rid, started, conclusion, **overrides):
    run = {
        "id": rid,
        "status": "completed",
        "conclusion": conclusion,
        "run_started_at": started,
        "created_at": started,
        "html_url": f"https://github.com/actions/runs/{rid}",
    }
    run.update(overrides)
    return run


GREEN_JOBS = {
    1: [
        job("manywheel-py3_10-cpu-build"),
        job("libtorch-cpu-shared-with-deps-release-build"),
    ],
    2: [job("build (cpu, runtime)"), job("generate-matrix", "skipped")],
}


def finished(sha="a", day="2026-11-16"):
    return [
        run(1, sha, f"{day}T07:00:00Z"),
        run(2, sha, f"{day}T07:01:00Z", "Build Official Docker Images", DOCKER),
    ]


def result(runs, jobs):
    return nightly_result("pytorch/pytorch", "nightly", runs, lambda r: jobs[r["id"]])


class TestJobCategory(TestCase):
    def test_docker_libtorch_and_wheel(self):
        self.assertEqual(job_category(DOCKER, "build (cpu)"), "docker")
        self.assertEqual(
            job_category(WHEEL, "libtorch-cpu-shared-build / build"), "libtorch"
        )
        self.assertEqual(
            job_category(WHEEL, "manywheel-py3_10-cuda13_4-build"), "wheel"
        )


class TestLatestFinishedCommit(TestCase):
    def test_the_newest_commit_when_it_has_finished(self):
        runs = finished("a", "2026-11-15") + finished("b", "2026-11-16")
        sha, found, passed_over = latest_finished_commit(runs)
        self.assertEqual(sha, "b" * 40)
        self.assertEqual(len(found), 2)
        self.assertIsNone(passed_over)

    def test_an_unfinished_newest_commit_is_passed_over(self):
        runs = finished("a", "2026-11-16") + [
            run(3, "b", "2026-11-17T07:00:00Z", status="in_progress")
        ]
        sha, _, passed_over = latest_finished_commit(runs)
        self.assertEqual(sha, "a" * 40)
        self.assertEqual(passed_over, "b" * 40)

    def test_nothing_finished_and_nothing_at_all(self):
        sha, found, newest = latest_finished_commit(
            [run(3, "b", "2026-11-17T07:00:00Z", status="queued")]
        )
        self.assertEqual((sha, found, newest), (None, [], "b" * 40))
        self.assertEqual(latest_finished_commit([]), (None, [], None))


class TestResult(TestCase):
    def test_done_when_all_three_builds_are_green(self):
        status, text, url, details = result(finished(), GREEN_JOBS)
        self.assertEqual(status, "done")
        self.assertIn("wheel, libtorch and docker builds are green", text)
        self.assertIn("nightly 2026-11-16", text)
        self.assertEqual(
            url, "https://hud.pytorch.org/hud/pytorch/pytorch/nightly/1?per_page=50"
        )
        self.assertEqual(details["jobs"], {"wheel": 1, "libtorch": 1, "docker": 1})
        self.assertEqual(details["failed"], [])

    def test_a_failed_job_blocks_the_step_and_is_listed(self):
        jobs = {**GREEN_JOBS, 2: [job("build (13.4, runtime)", "failure")]}
        status, text, _, details = result(finished(), jobs)
        self.assertEqual(status, "blocked")
        self.assertIn("docker 1 failed", text)
        self.assertEqual(
            details["failed"][0]["workflow"], "Build Official Docker Images"
        )
        self.assertEqual(details["failed"][0]["conclusion"], "failure")

    def test_a_cancelled_job_is_not_green(self):
        jobs = {
            **GREEN_JOBS,
            1: [
                job("manywheel-py3_10-cpu-build", "cancelled"),
                job("libtorch-cpu-build"),
            ],
        }
        status, text, _, _ = result(finished(), jobs)
        self.assertEqual(status, "blocked")
        self.assertIn("wheel 1 failed", text)

    def test_a_missing_category_is_not_green(self):
        jobs = {1: [job("manywheel-py3_10-cpu-build")], 2: GREEN_JOBS[2]}
        status, text, _, _ = result(finished(), jobs)
        self.assertEqual(status, "blocked")
        self.assertIn("no libtorch jobs", text)

    def test_the_latest_finished_commit_replaces_older_results(self):
        old = [dict(r, id=r["id"] + 10) for r in finished("a", "2026-11-15")]
        jobs = {
            1: GREEN_JOBS[1],
            2: [job("build (cpu)", "failure")],
            11: GREEN_JOBS[1],
            12: GREEN_JOBS[2],
        }
        # the old commit was red and the new one is green, and the other way round
        status, _, _, details = result(old + finished("b", "2026-11-16"), jobs)
        self.assertEqual((status, details["sha"]), ("blocked", "b" * 40))
        jobs[1], jobs[2] = GREEN_JOBS[1], GREEN_JOBS[2]
        jobs[12] = [job("build (cpu)", "failure")]
        status, _, _, details = result(old + finished("b", "2026-11-16"), jobs)
        self.assertEqual((status, details["sha"]), ("done", "b" * 40))

    def test_a_running_newest_commit_is_reported_beside_the_finished_one(self):
        runs = finished("a") + [
            run(3, "b", "2026-11-17T07:00:00Z", status="in_progress")
        ]
        status, _, _, details = result(runs, {**GREEN_JOBS, 3: []})
        self.assertEqual(status, "done")
        self.assertEqual(details["newer_commit_running"], "b" * 40)

    def test_a_failure_on_the_running_newest_commit_is_reported_at_once(self):
        # a run that is re-run stays open, but the job that failed is what the nightly is
        runs = finished("a") + [
            run(3, "b", "2026-11-17T07:00:00Z", status="completed"),
            run(
                4,
                "b",
                "2026-11-17T07:01:00Z",
                "windows-binary-wheel",
                status="in_progress",
            ),
        ]
        jobs = {
            **GREEN_JOBS,
            3: [job("manywheel-py3_11-xpu-test / test", "failure")],
            4: [
                job("wheel-py3_11-cpu-build"),
                {
                    "name": "wheel-py3_11-cuda13_5-test",
                    "conclusion": None,
                    "status": "in_progress",
                },
            ],
        }
        status, text, _, details = result(runs, jobs)
        self.assertEqual(status, "blocked")
        self.assertIn("nightly 2026-11-17", text)
        self.assertIn("wheel 1 failed", text)
        self.assertIn("still going", text)
        self.assertEqual(details["sha"], "b" * 40)
        self.assertTrue(details["still_running"])
        # the job that is running is not counted, neither as run nor as failed
        self.assertEqual(details["jobs"]["wheel"], 2)

    def test_a_running_commit_with_nothing_failed_yet_leaves_the_finished_result(self):
        runs = finished("a") + [
            run(3, "b", "2026-11-17T07:00:00Z", status="in_progress")
        ]
        jobs = {
            **GREEN_JOBS,
            3: [
                {
                    "name": "wheel-py3_11-cpu-build",
                    "conclusion": None,
                    "status": "in_progress",
                }
            ],
        }
        status, _, _, details = result(runs, jobs)
        self.assertEqual((status, details["sha"]), ("done", "a" * 40))
        self.assertFalse(details["still_running"])

    def test_a_failure_on_a_commit_with_nothing_finished_is_reported(self):
        runs = [run(3, "b", "2026-11-17T07:00:00Z", status="in_progress")]
        jobs = {3: [job("wheel-py3_11-cpu-build", "failure")]}
        status, text, _, _ = result(runs, jobs)
        self.assertEqual(status, "blocked")
        self.assertIn("not green", text)

    def test_nothing_finished_yet_and_no_runs(self):
        status, text, _, _ = result(
            [run(3, "b", "2026-11-17T07:00:00Z", status="in_progress")], {3: []}
        )
        self.assertEqual(status, "in_progress")
        self.assertIn("still running", text)
        status, text, _, _ = result([], {})
        self.assertEqual(status, "todo")


class TestRows(TestCase):
    config = {
        "steps": [
            {"id": "1.2", "check": {"type": "milestone_outstanding_items"}},
            {
                "id": "1.5",
                "check": {
                    "type": "nightly_binaries",
                    "repo": "pytorch/pytorch",
                    "branch": "nightly",
                },
            },
        ]
    }

    def test_a_blocked_step_is_written_with_the_blocking_flag(self):
        rows = nightly_step_rows(
            "2.16.0",
            self.config,
            lambda repo, branch: ("blocked", "docker 1 failed", "https://hud", {}),
            "0" * 40,
            "1-1",
            "https://run",
            NOW,
        )
        self.assertEqual((rows[0]["status"], rows[0]["blocking"]), ("blocked", 1))
        rows = nightly_step_rows(
            "2.16.0",
            self.config,
            lambda repo, branch: ("in_progress", "still running", "https://hud", {}),
            "0" * 40,
            "1-1",
            "https://run",
            NOW,
        )
        self.assertEqual((rows[0]["status"], rows[0]["blocking"]), ("in_progress", 0))

    def test_one_collector_row_per_nightly_step(self):
        seen = []

        def result_for(repo, branch):
            seen.append((repo, branch))
            return "done", "green", "https://hud", {"sha": "a"}

        rows = nightly_step_rows(
            "2.16.0", self.config, result_for, "0" * 40, "1-1", "https://run", NOW
        )
        self.assertEqual(seen, [("pytorch/pytorch", "nightly")])
        self.assertEqual(len(rows), 1)
        self.assertEqual(
            {
                k: rows[0][k]
                for k in (
                    "release",
                    "step_id",
                    "rc",
                    "status",
                    "blocking",
                    "check_type",
                    "source",
                )
            },
            {
                "release": "2.16.0",
                "step_id": "1.5",
                "rc": "",
                "status": "done",
                "blocking": 0,
                "check_type": "nightly_binaries",
                "source": "collector",
            },
        )
        self.assertEqual(json.loads(rows[0]["details"]), {"sha": "a"})
        self.assertEqual(rows[0]["observed_at"], "2026-11-17 14:00:00.000")


def heads(base_date, branch_date):
    commits = {
        "main": {"sha": "m" * 40, "date": base_date},
        "viable/strict": {"sha": "v" * 40, "date": branch_date},
    }
    return lambda branch: commits[branch]


def lag(base_date, branch_date, max_hours=12):
    return viable_strict_result(
        "pytorch/pytorch",
        "viable/strict",
        "main",
        max_hours,
        heads(base_date, branch_date),
    )


class TestViableStrictLag(TestCase):
    def test_done_when_less_than_the_limit_behind(self):
        status, text, url, details = lag("2026-11-17T12:00:00Z", "2026-11-17T01:30:00Z")
        self.assertEqual(status, "done")
        self.assertIn("viable/strict is 10.5 hours behind main", text)
        self.assertEqual(details["hours_behind"], 10.5)
        self.assertEqual(
            url,
            "https://github.com/pytorch/pytorch/compare/" + "v" * 40 + "..." + "m" * 40,
        )

    def test_blocked_at_the_limit_and_beyond(self):
        status, text, _, details = lag("2026-11-17T12:00:00Z", "2026-11-17T00:00:00Z")
        self.assertEqual(status, "blocked")
        self.assertIn("12.0 hours behind main", text)
        self.assertIn("12 or more", text)
        self.assertEqual(details["max_hours"], 12)
        status, _, _, details = lag("2026-11-17T12:00:00Z", "2026-11-14T12:00:00Z")
        self.assertEqual((status, details["hours_behind"]), ("blocked", 72.0))

    def test_not_behind_at_all(self):
        status, _, _, details = lag("2026-11-17T12:00:00Z", "2026-11-17T12:00:00Z")
        self.assertEqual((status, details["hours_behind"]), ("done", 0.0))
        # a clock skew never gives a negative lag
        _, _, _, details = lag("2026-11-17T12:00:00Z", "2026-11-17T12:05:00Z")
        self.assertEqual(details["hours_behind"], 0.0)

    def test_rows_are_written_with_the_blocking_flag_when_blocked(self):
        config = cfg.load_resolved("2.16.0")
        for stale, blocking in ((True, 1), (False, 0)):
            rows = viable_strict_step_rows(
                "2.16.0",
                config,
                lambda check: lag(
                    "2026-11-17T12:00:00Z",
                    "2026-11-16T00:00:00Z" if stale else "2026-11-17T11:00:00Z",
                    check["max_hours"],
                ),
                "0" * 40,
                "1-1",
                "https://run",
                NOW,
            )
            self.assertEqual([r["step_id"] for r in rows], ["1.4"])
            self.assertEqual(rows[0]["check_type"], "viable_strict_lag")
            self.assertEqual(rows[0]["blocking"], blocking)
            self.assertEqual(rows[0]["status"], "blocked" if stale else "done")


TAG = "v2.15.0-rc10"
RC_URL = "https://hud.pytorch.org/hud/pytorch/pytorch/release%2F2.15/1?per_page=50"


def rc_result(runs, jobs):
    return nightly_result("pytorch/pytorch", TAG, runs, lambda r: jobs[r["id"]], RC_URL)


class TestRcBinaries(TestCase):
    def test_rc_run_discovery_reads_every_page(self):
        def tagged(rid, path):
            return {"id": rid, "path": path, "event": "push", "head_branch": TAG}

        with mock.patch("analytics.nightly_scan.RUNS_PER_PAGE", 2), mock.patch(
            "analytics.nightly_scan.github_get",
            side_effect=[
                {
                    "workflow_runs": [
                        tagged(1, WHEEL),
                        tagged(2, ".github/workflows/pull.yml"),
                    ]
                },
                {"workflow_runs": [tagged(3, DOCKER)]},
            ],
        ) as get:
            found = rc_runs("pytorch/pytorch", TAG, "d" * 40)
        self.assertEqual([run["id"] for run in found], [1, 3])
        self.assertIn("page=1", get.call_args_list[0].args[0])
        self.assertIn("page=2", get.call_args_list[1].args[0])

    def test_green_candidate_is_done_and_links_to_the_release_branch(self):
        status, text, url, details = rc_result(finished(), GREEN_JOBS)
        self.assertEqual(status, "done")
        self.assertIn(f"green on {TAG} 2026-11-16", text)
        self.assertEqual(url, RC_URL)
        self.assertEqual(details["branch"], TAG)

    def test_a_failed_build_is_blocked(self):
        jobs = {**GREEN_JOBS, 1: [job("wheel-py3_11-cuda13_5-build", "failure")]}
        status, text, _, _ = rc_result(finished(), jobs)
        self.assertEqual(status, "blocked")
        self.assertIn(f"not green on {TAG}", text)

    def test_runs_of_the_tag_are_the_binary_and_docker_workflows(self):
        windows = ".github/workflows/generated-windows-binary-wheel-nightly.yml"
        images = ".github/workflows/build-manywheel-images.yml"

        def tagged(rid, path, branch=TAG, event="push"):
            return dict(
                run(rid, "d", "2026-11-16T07:00:00Z", path=path),
                **{
                    "head_branch": branch,
                    "event": event,
                },
            )

        listed = [
            tagged(1, WHEEL),
            tagged(2, windows),
            tagged(3, DOCKER),
            tagged(4, images),
            tagged(5, ".github/workflows/pull.yml"),
            tagged(6, WHEEL, branch="release/2.15"),
            tagged(7, WHEEL, event="workflow_dispatch"),
        ]
        with mock.patch(
            "analytics.nightly_scan.github_get",
            return_value={"workflow_runs": listed},
        ) as get:
            found = rc_runs("pytorch/pytorch", TAG, "d" * 40)
        self.assertEqual([r["id"] for r in found], [1, 2, 3])
        self.assertIn("head_sha=" + "d" * 40, get.call_args[0][0])

    def refs(self, names, kind="commit"):
        return [
            {
                "ref": f"refs/tags/{n}",
                "object": {"sha": f"{i:040d}", "type": kind},
            }
            for i, n in enumerate(names)
        ]

    def test_the_newest_candidate_is_found_by_number(self):
        refs = self.refs(
            ["v2.15.0-rc2", "v2.15.0-rc10", "v2.15.0-rc9", "v2.15.0-rc10-x"]
        )
        with mock.patch("analytics.nightly_scan.github_get", return_value=refs):
            rc, tag, sha = latest_rc("pytorch/pytorch", "2.15.0")
        self.assertEqual((rc, tag, sha), ("rc10", "v2.15.0-rc10", f"{1:040d}"))

    def test_no_candidate_yet(self):
        with mock.patch("analytics.nightly_scan.github_get", return_value=[]):
            self.assertIsNone(latest_rc("pytorch/pytorch", "2.16.0"))

    def test_an_annotated_tag_is_followed_to_its_commit(self):
        calls = []

        def get(path):
            calls.append(path)
            if "matching-refs" in path:
                return self.refs(["v2.15.0-rc1"], "tag")
            return {"object": {"sha": "c" * 40}}

        with mock.patch("analytics.nightly_scan.github_get", get):
            self.assertEqual(
                latest_rc("pytorch/pytorch", "2.15.0"),
                ("rc1", "v2.15.0-rc1", "c" * 40),
            )
        self.assertEqual(calls[1], f"repos/pytorch/pytorch/git/tags/{0:040d}")

    def test_only_the_newest_annotated_candidate_is_followed(self):
        calls = []

        def get(path):
            calls.append(path)
            if "matching-refs" in path:
                return self.refs(["v2.15.0-rc1", "v2.15.0-rc10", "v2.15.0-rc2"], "tag")
            return {"object": {"sha": "c" * 40}}

        with mock.patch("analytics.nightly_scan.github_get", get):
            rc, _, _ = latest_rc("pytorch/pytorch", "2.15.0")
        self.assertEqual(rc, "rc10")
        # one lookup for the tags and one for rc10's annotated tag, none for rc1 or rc2
        self.assertEqual(calls[1:], [f"repos/pytorch/pytorch/git/tags/{1:040d}"])

    config = {
        "steps": [
            {"id": "2.1", "check": {"type": "github_ref_exists"}},
            {"id": "2.3", "check": {"type": "rc_binaries", "repo": "pytorch/pytorch"}},
        ]
    }

    def rows(self, found):
        return rc_step_rows(
            "2.15.0",
            self.config,
            lambda repo, version: found,
            "0" * 40,
            "1-1",
            "",
            NOW,
        )

    def test_the_row_is_rc_scoped_and_blocking_when_blocked(self):
        blocked = ("blocked", "not green", RC_URL, {})
        rows = self.rows(("rc10", blocked))
        self.assertEqual(len(rows), 1)
        self.assertEqual(
            {
                k: rows[0][k]
                for k in ("step_id", "rc", "status", "blocking", "check_type")
            },
            {
                "step_id": "2.3",
                "rc": "rc10",
                "status": "blocked",
                "blocking": 1,
                "check_type": "rc_binaries",
            },
        )
        rows = self.rows(("rc10", ("done", "green", RC_URL, {})))
        self.assertEqual((rows[0]["status"], rows[0]["blocking"]), ("done", 0))

    def test_no_row_before_the_first_candidate(self):
        self.assertEqual(self.rows(None), [])

    def test_failed_jobs_of_the_candidate_are_listed_under_its_tag(self):
        jobs = {**GREEN_JOBS, 1: [job("wheel-py3_11-cuda13_5-build", "failure")]}
        status, text, url, details = rc_result(finished(), jobs)
        rows = self.rows(("rc10", (status, text, url, details)))
        lines = failed_job_lines(rows)
        self.assertEqual(lines[0], f"Failed jobs on {TAG}:")
        self.assertIn("wheel-py3_11-cuda13_5-build: failure", lines[2])


VALIDATION_CHECK = {
    "type": "rc_validation",
    "repo": "pytorch/pytorch",
    "manual_repo": "pytorch/test-infra",
    "manual_workflow": "validate-binaries.yml",
    "manual_ref": "release/2.15",
}
VALIDATION_JOBS = {
    1: [
        job("manywheel-py3_11-cpu-build"),
        job("validate / linux / manywheel-py3_11-cpu / manywheel-py3_11-cpu"),
        job("validate / win", "skipped"),
    ],
    2: [job("build (cpu, runtime)")],
}


def validation_result(jobs, manual_runs=(), runs=None):
    return rc_validation_result(
        VALIDATION_CHECK,
        TAG,
        finished() if runs is None else runs,
        lambda r: jobs[r["id"]],
        list(manual_runs),
        RC_URL,
    )


def manual_run(rid, started, conclusion, channel="test"):
    title = f"Validate binaries (channel={channel}, os=all)"
    return workflow_run(rid, started, conclusion, display_title=title)


class TestRcValidation(TestCase):
    def test_green_validation_jobs_of_the_tag_are_done(self):
        status, text, url, details = validation_result(VALIDATION_JOBS)
        self.assertEqual(status, "done")
        self.assertEqual(text, f"1 validation jobs are green on {TAG}")
        self.assertEqual((url, details["jobs"]), (RC_URL, 1))

    def test_a_failed_validation_job_blocks(self):
        jobs = {**VALIDATION_JOBS, 2: [job("validate / mac-arm64 / x", "failure")]}
        status, text, _, details = validation_result(jobs)
        self.assertEqual(status, "blocked")
        self.assertEqual(text, f"1 of 2 validation jobs failed on {TAG}")
        self.assertEqual(details["failed"][0]["job"], "validate / mac-arm64 / x")

    def test_running_validation_jobs_are_in_progress(self):
        going = {"name": "validate / linux / x", "conclusion": None, "status": "queued"}
        status, _, _, _ = validation_result({**VALIDATION_JOBS, 2: [going]})
        self.assertEqual(status, "in_progress")

    def test_green_jobs_wait_for_the_binary_workflows_still_building(self):
        # A workflow still building has no validation jobs yet
        runs = finished() + [run(3, "a", "2026-11-16T07:02:00Z", status="in_progress")]
        jobs = {**VALIDATION_JOBS, 3: [job("manywheel-py3_12-cuda13_5-build")]}
        status, text, _, _ = validation_result(jobs, runs=runs)
        self.assertEqual(status, "in_progress")
        self.assertEqual(text, f"1 of 2 binary workflows still running on {TAG}")
        # unless one of the finished workflows' validation jobs failed
        jobs[1] = [job("validate / linux / x", "failure")]
        self.assertEqual(validation_result(jobs, runs=runs)[0], "blocked")

    def test_the_docker_workflow_is_not_waited_for(self):
        runs = [
            run(1, "a", "2026-11-16T07:00:00Z"),
            run(2, "a", "2026-11-16T07:01:00Z", "docker", DOCKER, status="in_progress"),
        ]
        self.assertEqual(validation_result(VALIDATION_JOBS, runs=runs)[0], "done")

    def test_a_manual_run_is_optional_and_reported(self):
        manual = [manual_run(7, "2026-11-16T09:00:00Z", "success")]
        status, text, _, details = validation_result(VALIDATION_JOBS, manual)
        self.assertEqual(status, "done")
        self.assertIn("manual validate-binaries.yml run 7 success", text)
        self.assertEqual(details["manual_run"]["id"], 7)

    def test_a_failed_manual_run_blocks(self):
        manual = [manual_run(7, "2026-11-16T09:00:00Z", "failure")]
        status, text, url, _ = validation_result(VALIDATION_JOBS, manual)
        self.assertEqual(status, "blocked")
        self.assertEqual(text, f"manual validate-binaries.yml run 7 failure for {TAG}")
        self.assertEqual(url, "https://github.com/actions/runs/7")

    def test_without_validation_jobs_a_manual_run_validates(self):
        jobs = {1: [job("manywheel-py3_11-cpu-build")], 2: [job("build (cpu)")]}
        status, text, _, _ = validation_result(jobs)
        self.assertEqual(status, "todo")
        self.assertIn("dispatch validate-binaries.yml on release/2.15", text)
        ignored = [
            # before the tag's runs, for another channel, or cancelled
            manual_run(5, "2026-11-15T09:00:00Z", "success"),
            manual_run(6, "2026-11-16T09:00:00Z", "success", channel="release"),
            manual_run(8, "2026-11-16T10:00:00Z", "cancelled"),
        ]
        self.assertEqual(validation_result(jobs, ignored)[0], "todo")
        manual = ignored + [manual_run(7, "2026-11-16T09:30:00Z", "success")]
        status, text, url, _ = validation_result(jobs, manual)
        self.assertEqual(status, "done")
        self.assertEqual(
            text, f"{TAG} validated by manual validate-binaries.yml run 7 success"
        )
        self.assertEqual(url, "https://github.com/actions/runs/7")

    def test_no_runs_of_the_tag_yet(self):
        self.assertEqual(validation_result({}, runs=[])[0], "todo")

    def test_the_scan_splits_the_tag_jobs_between_build_and_validation(self):
        jobs = {
            1: VALIDATION_JOBS[1]
            + [job("libtorch-cpu-shared-with-deps-release-build")],
            2: [job("build (cpu)"), job("validate / mac-arm64 / x", "failure")],
        }
        run_jobs_mock = mock.Mock(side_effect=lambda repo, r: jobs[r["id"]])
        workflow_runs_mock = mock.Mock(return_value=[])
        rows = []
        with mock.patch.multiple(
            "analytics.nightly_scan",
            github_get=mock.Mock(return_value=None),
            branch_exists=mock.Mock(return_value=True),
            latest_rc=mock.Mock(return_value=("rc1", "v2.17.0-rc1", "a" * 40)),
            rc_runs=mock.Mock(return_value=finished()),
            run_jobs=run_jobs_mock,
            workflow_runs=workflow_runs_mock,
            docs_runs=mock.Mock(return_value=[]),
            docs_published=mock.Mock(return_value=False),
        ):
            self.assertTrue(scan_release("2.17.0", False, {}, {}, rows))
        found = {row["step_id"]: row["status"] for row in rows}
        # the failed validation job is 2.5's and 3.4's, not the build's
        self.assertEqual(found["2.3"], "done")
        self.assertEqual((found["2.5"], found["3.4"]), ("blocked", "blocked"))
        workflow_runs_mock.assert_any_call(
            "pytorch/test-infra", "validate-binaries.yml", "release/2.17"
        )
        # each run's jobs are fetched once
        self.assertEqual(run_jobs_mock.call_count, 2)

    def test_rows_are_rc_scoped(self):
        config = {"steps": [{"id": "2.5", "check": VALIDATION_CHECK}]}
        rows = rc_validation_step_rows(
            "2.15.0",
            config,
            lambda check: ("rc10", validation_result(VALIDATION_JOBS)),
            "0" * 40,
            "1-1",
            "",
            NOW,
        )
        self.assertEqual(
            [(r["step_id"], r["rc"], r["status"], r["check_type"]) for r in rows],
            [("2.5", "rc10", "done", "rc_validation")],
        )


class TestWorkflowRuns(TestCase):
    def test_the_release_branch_is_substituted_before_requesting_runs(self):
        check = resolved_workflow_check(
            {
                "type": "github_workflow_run",
                "repo": "pytorch/test-infra",
                "workflow": "validate-binaries.yml",
                "ref": "{branch}",
            },
            "release/2.16",
        )
        self.assertEqual(check["ref"], "release/2.16")

    def test_all_completed_workflow_run_pages_are_collected(self):
        first = [
            workflow_run(index, "2026-11-17T07:00:00Z", "success")
            for index in range(RUNS_PER_PAGE)
        ]
        second = [workflow_run(RUNS_PER_PAGE, "2026-11-16T07:00:00Z", "failure")]
        calls = []

        def get(path):
            calls.append(path)
            return {"workflow_runs": first if path.endswith("page=1") else second}

        with mock.patch("analytics.nightly_scan.github_get", get):
            runs = workflow_runs(
                "pytorch/test-infra", "validate-binaries.yml", "release/2.16"
            )
        self.assertEqual([run["id"] for run in runs], list(range(RUNS_PER_PAGE + 1)))
        self.assertEqual(len(calls), 2)
        self.assertIn("branch=release%2F2.16", calls[0])
        self.assertIn("status=completed", calls[0])


class TestWorkflowRunResult(TestCase):
    check = {
        "type": "github_workflow_run",
        "repo": "pytorch/test-infra",
        "workflow": "validate-binaries.yml",
        "ref": "release/2.16",
    }

    def test_the_latest_actual_result_wins_and_cancelled_runs_are_ignored(self):
        status, _, url, details = workflow_run_result(
            self.check,
            [
                workflow_run(1, "2026-11-17T07:00:00Z", "success"),
                workflow_run(2, "2026-11-17T08:00:00Z", "failure"),
                workflow_run(3, "2026-11-17T09:00:00Z", "cancelled"),
                workflow_run(4, "2026-11-17T10:00:00Z", "skipped"),
                workflow_run(
                    5,
                    "2026-11-17T11:00:00Z",
                    "failure",
                    status="in_progress",
                ),
            ],
        )
        self.assertEqual(
            (status, url), ("blocked", "https://github.com/actions/runs/2")
        )
        self.assertEqual((details["run_id"], details["conclusion"]), (2, "failure"))

    def test_the_latest_run_is_not_limited_to_a_binary_build_window(self):
        status, _, _, details = workflow_run_result(
            self.check,
            [
                workflow_run(1, "2026-11-17T07:10:00Z", "failure"),
                workflow_run(2, "2026-11-17T07:30:00Z", "neutral"),
                workflow_run(3, "2026-11-17T08:10:00Z", "failure"),
            ],
        )
        self.assertEqual(status, "blocked")
        self.assertEqual((details["run_id"], details["conclusion"]), (3, "failure"))

    def test_no_qualifying_run_is_todo(self):
        status, text, url, _ = workflow_run_result(
            self.check,
            [workflow_run(1, "2026-11-17T07:00:00Z", "cancelled")],
        )
        self.assertEqual((status, url), ("todo", ""))
        self.assertIn("no qualifying validate-binaries.yml", text)


class TestWorkflowStepRows(TestCase):
    config = {
        "steps": [
            {
                "id": "2.5",
                "rc_scoped": True,
                "depends_on": ["2.4"],
                "check": {
                    "type": "github_workflow_run",
                    "repo": "pytorch/test-infra",
                    "workflow": "validate-binaries.yml",
                    "ref": "release/2.16",
                },
            },
            {
                "id": "2.6",
                "rc_scoped": True,
                "depends_on": ["1.8"],
                "check": {
                    "type": "github_workflow_run",
                    "repo": "pytorch/pytorch",
                    "workflow": "pull.yml",
                    "ref": "release/2.16",
                },
            },
        ]
    }
    candidates = [
        {
            "rc": "rc1",
            "tag": "v2.16.0-rc1",
        },
        {
            "rc": "rc2",
            "tag": "v2.16.0-rc2",
        },
    ]

    def rows(self):
        def runs_for(check):
            if check["workflow"] == "validate-binaries.yml":
                return [
                    workflow_run(1, "2026-11-17T07:30:00Z", "success"),
                    workflow_run(2, "2026-11-17T09:10:00Z", "success"),
                    workflow_run(3, "2026-11-17T09:30:00Z", "failure"),
                ]
            return [workflow_run(4, "2026-11-17T10:00:00Z", "failure")]

        return workflow_step_rows(
            "2.16.0",
            self.config,
            self.candidates,
            runs_for,
            False,
            False,
            "0" * 40,
            "1-1",
            "https://run",
            NOW,
        )

    def test_a_row_is_written_for_each_workflow_step_for_the_newest_candidate(self):
        rows = self.rows()
        self.assertEqual(
            [(row["step_id"], row["rc"], row["status"]) for row in rows],
            [
                ("2.5", "rc2", "blocked"),
                ("2.6", "rc2", "blocked"),
            ],
        )
        self.assertEqual(
            [row["check_type"] for row in rows], ["github_workflow_run"] * 2
        )
        self.assertEqual([row["blocking"] for row in rows], [1, 1])
        self.assertEqual(
            json.loads(rows[0]["details"]),
            {
                "repo": "pytorch/test-infra",
                "workflow": "validate-binaries.yml",
                "ref": "release/2.16",
                "run_id": 3,
                "conclusion": "failure",
                "started_at": "2026-11-17T09:30:00Z",
                "head_sha": "",
                "event": "",
                "rc": "rc2",
                "depends_on": ["2.4"],
            },
        )

    def test_validate_binaries_can_complete_before_binary_builds_finish(self):
        rows = workflow_step_rows(
            "2.16.0",
            {"steps": [self.config["steps"][0]]},
            self.candidates,
            lambda check: [workflow_run(1, "2026-11-17T07:00:00Z", "success")],
            False,
            False,
            "0" * 40,
            "1-1",
            "https://run",
            NOW,
        )
        self.assertEqual((rows[0]["rc"], rows[0]["status"]), ("rc2", "done"))

    def test_only_the_newest_candidate_is_written(self):
        rows = workflow_step_rows(
            "2.16.0",
            {"steps": [self.config["steps"][0]]},
            self.candidates,
            lambda check: [workflow_run(1, "2026-11-17T09:10:00Z", "success")],
            False,
            False,
            "0" * 40,
            "1-1",
            "https://run",
            NOW,
        )
        self.assertEqual(
            [(row["rc"], row["status"]) for row in rows],
            [("rc2", "done")],
        )
        self.assertEqual(json.loads(rows[0]["details"])["run_id"], 1)


class TestReleaseChannelValidation(TestCase):
    title = (
        "Validate binaries (channel=release, os=all, version=default, "
        "torchonly=false, include-torchaudio=false, use-only-dl-pytorch-org=false, "
        "use-wheel-variants=false, use-extra-index-url=false)"
    )

    def test_title_filter_keeps_legacy_rc_runs_and_checks_release_version_at_sha(self):
        check = TestWorkflowStepRows.config["steps"][0]["check"]
        title = self.title
        sha = "a" * 40
        old_sha = "b" * 40
        runs = [
            workflow_run(1, "2026-11-17T07:00:00Z", "success"),
            workflow_run(2, "2026-11-17T08:00:00Z", "failure", display_title=title),
            workflow_run(
                3, "2026-11-17T09:00:00Z", "success", head_sha=sha, display_title=title
            ),
            workflow_run(
                4,
                "2026-11-17T10:00:00Z",
                "failure",
                head_sha=old_sha,
                display_title=title,
            ),
            workflow_run(
                5,
                "2026-11-17T11:00:00Z",
                "failure",
                head_sha=sha,
                display_title=title.replace("version=default", "version=explicit"),
            ),
            workflow_run(
                6,
                "2026-11-17T12:00:00Z",
                "failure",
                head_sha=sha,
                display_title=title.replace("os=all", "os=linux"),
            ),
        ]

        def get_version(path, allow_404=False):
            version = "2.16.0" if path.endswith(sha) else "2.15.0"
            content = base64.b64encode(
                f'CURRENT_STABLE_VERSION = "{version}"\n'.encode()
            )
            return {"content": content.decode()}

        workflow_stable_version.cache_clear()
        self.addCleanup(workflow_stable_version.cache_clear)
        with mock.patch(
            "analytics.nightly_scan.github_get", side_effect=get_version
        ) as get:
            status, _, _, details = workflow_run_result(
                {**check, "channel": "test"}, runs
            )
            self.assertEqual((status, details["run_id"]), ("done", 1))
            get.assert_not_called()
            release_check = {**check, "channel": "release"}
            status, _, _, details = workflow_run_result(release_check, runs, "2.16.0")
            self.assertEqual(
                (status, details["run_id"], details["version"]), ("done", 3, "2.16.0")
            )
            self.assertEqual(
                [call.args[0] for call in get.call_args_list],
                [
                    f"repos/pytorch/test-infra/contents/tools/scripts/generate_binary_build_matrix.py?ref={ref}"
                    for ref in (old_sha, sha)
                ],
            )
            status, evidence, _, _ = workflow_run_result(
                release_check, runs[:2], "2.16.0"
            )
            self.assertEqual(status, "todo")
            self.assertIn("Dispatch Validate binaries", evidence)

    def test_step_4_17_requires_all_os_groups_and_default_coverage_options(self):
        check = {
            **TestWorkflowStepRows.config["steps"][0]["check"],
            "channel": "release",
        }
        invalid_titles = [
            self.title.replace("os=all", f"os={os_name}")
            for os_name in ("linux", "linux-aarch64", "macos", "windows")
        ] + [
            self.title.replace(f"{option}=false", f"{option}=true")
            for option in (
                "torchonly",
                "include-torchaudio",
                "use-wheel-variants",
                "use-extra-index-url",
            )
        ]
        invalid_titles.append(
            "Validate binaries (channel=release, os=all, version=default)"
        )
        with mock.patch("analytics.nightly_scan.workflow_stable_version") as version:
            for title in invalid_titles:
                with self.subTest(title=title):
                    run = workflow_run(
                        1,
                        "2026-11-17T07:00:00Z",
                        "success",
                        head_sha="a" * 40,
                        display_title=title,
                    )
                    status, evidence, _, _ = workflow_run_result(check, [run], "2.16.0")
                    self.assertEqual(status, "todo")
                    self.assertIn("os=all", evidence)
            version.assert_not_called()

    def test_step_4_17_accepts_a_download_pytorch_org_only_run(self):
        check = {
            **TestWorkflowStepRows.config["steps"][0]["check"],
            "channel": "release",
        }
        for value, evidence_note in (("true", True), ("false", False)):
            with self.subTest(value=value):
                run = workflow_run(
                    1,
                    "2026-11-17T07:00:00Z",
                    "success",
                    head_sha="a" * 40,
                    display_title=self.title.replace(
                        "use-only-dl-pytorch-org=false",
                        f"use-only-dl-pytorch-org={value}",
                    ),
                )
                with mock.patch(
                    "analytics.nightly_scan.workflow_stable_version",
                    return_value="2.16.0",
                ):
                    status, evidence, _, details = workflow_run_result(
                        check, [run], "2.16.0"
                    )
                self.assertEqual((status, details["run_id"]), ("done", 1))
                self.assertIs(details["use_only_dl_pytorch_org"], evidence_note)
                self.assertEqual("download.pytorch.org only" in evidence, evidence_note)

    def test_steps_4_17_and_4_18_each_need_their_own_index_choice(self):
        base = {
            **TestWorkflowStepRows.config["steps"][0]["check"],
            "channel": "release",
        }
        dl_only_run = workflow_run(
            1,
            "2026-11-17T07:00:00Z",
            "success",
            head_sha="a" * 40,
            display_title=self.title.replace(
                "use-only-dl-pytorch-org=false", "use-only-dl-pytorch-org=true"
            ),
        )
        with mock.patch(
            "analytics.nightly_scan.workflow_stable_version", return_value="2.16.0"
        ):
            status, evidence, _, details = workflow_run_result(
                {**base, "use_only_dl_pytorch_org": True}, [dl_only_run], "2.16.0"
            )
            self.assertEqual((status, details["run_id"]), ("done", 1))
            self.assertIn("download.pytorch.org only", evidence)
            status, evidence, _, _ = workflow_run_result(
                {**base, "use_only_dl_pytorch_org": False}, [dl_only_run], "2.16.0"
            )
            self.assertEqual(status, "todo")
            self.assertIn("os=all and use-only-dl-pytorch-org=false", evidence)
            pypi_run = {**dl_only_run, "id": 2, "display_title": self.title}
            status, evidence, _, details = workflow_run_result(
                {**base, "use_only_dl_pytorch_org": False},
                [dl_only_run, pypi_run],
                "2.16.0",
            )
            self.assertEqual((status, details["run_id"]), ("done", 2))
            self.assertIn("download.pytorch.org and PyPI", evidence)

    def test_tagged_only_scan_skips_archived_releases_before_network_requests(self):
        tags = mock.Mock(side_effect=OSError("GitHub unavailable"))
        events = mock.Mock(side_effect=OSError("ClickHouse unavailable"))
        with mock.patch.dict(
            "os.environ", {"CLICKHOUSE_ENDPOINT": "https://unused"}
        ), mock.patch.multiple(
            "analytics.nightly_scan", github_get=tags, release_step_events=events
        ):
            for release in ("2.15.0", "2.15.1"):
                with self.subTest(release=release):
                    self.assertTrue(
                        scan_release(release, False, {}, {}, [], tagged_only=True)
                    )
        tags.assert_not_called()
        events.assert_not_called()

    def test_tagged_release_scans_only_pending_validation(self):
        rows = []
        run = workflow_run(
            1,
            "2026-11-17T07:00:00Z",
            "success",
            head_sha="a" * 40,
            display_title=self.title,
        )
        runs = mock.Mock(side_effect=[[], [run]])
        with mock.patch.dict(
            "os.environ", {"CLICKHOUSE_ENDPOINT": "https://unused"}
        ), mock.patch.multiple(
            "analytics.nightly_scan",
            release_step_events=mock.Mock(
                side_effect=[
                    {},
                    {},
                    {
                        (step_id, ""): {
                            "status": "done",
                            "check_type": "github_workflow_run",
                        }
                        for step_id in ("4.17", "4.18")
                    },
                ]
            ),
            github_get=mock.Mock(return_value={"ref": "refs/tags/v2.16.0"}),
            workflow_runs=runs,
            workflow_stable_version=mock.Mock(return_value="2.16.0"),
            latest_rc=mock.Mock(side_effect=AssertionError("an RC is not needed")),
        ):
            self.assertTrue(
                scan_release("2.16.0", False, {}, {}, rows, tagged_only=True)
            )
            self.assertEqual(rows, [])
            self.assertTrue(
                scan_release("2.16.0", False, {}, {}, rows, tagged_only=True)
            )
            self.assertTrue(
                scan_release("2.16.0", False, {}, {}, rows, tagged_only=True)
            )
            self.assertEqual(
                runs.call_args_list,
                [
                    mock.call(
                        "pytorch/test-infra", "validate-binaries.yml", "release/2.16"
                    )
                ]
                * 2,
            )
        self.assertEqual(
            [(row["step_id"], row["rc"], row["status"]) for row in rows],
            # the run installs from PyPI too (use-only-dl-pytorch-org=false)
            [("4.18", "", "done")],
        )

    def test_explicit_ga_scan_preserves_2_15_and_replaces_legacy_green_for_2_16(self):
        writer = mock.Mock()
        runs = mock.Mock(return_value=[])
        events = mock.Mock(
            return_value={
                ("4.17", ""): {"status": "done", "check_type": "index_listing"}
            }
        )
        with mock.patch.dict(
            "os.environ", {"CLICKHOUSE_ENDPOINT": "https://unused"}
        ), mock.patch.multiple(
            "analytics.nightly_scan",
            release_step_events=events,
            github_get=mock.Mock(return_value={"object": {"sha": "a" * 40}}),
            workflow_runs=runs,
            insert_clickhouse_rows=writer,
            write_step_summary=mock.Mock(),
            latest_rc=mock.Mock(side_effect=AssertionError("an RC is not needed")),
        ):
            for release in ("2.15.0", "2.15.1"):
                self.assertEqual(
                    scan_main(["--release", release, "--write-to-clickhouse"]), 0
                )
            writer.assert_not_called()
            runs.assert_not_called()
            events.assert_not_called()
            self.assertEqual(
                scan_main(["--release", "2.16.0", "--write-to-clickhouse"]), 0
            )
        writer.assert_called_once()
        table, rows = writer.call_args.args
        self.assertEqual(table, "misc.release_event")
        self.assertEqual(
            [
                (
                    row["release"],
                    row["step_id"],
                    row["rc"],
                    row["status"],
                    row["check_type"],
                )
                for row in rows
            ],
            [("2.16.0", "4.17", "", "todo", "github_workflow_run")],
        )


class TestSummary(TestCase):
    def rows(self, jobs):
        status, text, url, details = result(finished(), jobs)
        return nightly_step_rows(
            "2.16.0",
            {
                "steps": [
                    {
                        "id": "1.5",
                        "check": {
                            "type": "nightly_binaries",
                            "repo": "pytorch/pytorch",
                            "branch": "nightly",
                        },
                    }
                ]
            },
            lambda repo, branch: (status, text, url, details),
            "0" * 40,
            "1-1",
            "",
            NOW,
        )

    def test_the_failed_jobs_are_listed_with_their_links(self):
        failing = job("build (13.4, runtime)", "failure")
        failing["html_url"] = "https://github.com/pytorch/pytorch/actions/runs/1/job/2"
        lines = failed_job_lines(self.rows({**GREEN_JOBS, 2: [failing]}))
        self.assertEqual(lines[0], "Failed jobs on nightly 2026-11-16:")
        self.assertEqual(
            lines[2],
            "- [Build Official Docker Images / build (13.4, runtime): failure]"
            "(https://github.com/pytorch/pytorch/actions/runs/1/job/2)",
        )

    def test_a_green_nightly_lists_nothing(self):
        self.assertEqual(failed_job_lines(self.rows(GREEN_JOBS)), [])
        self.assertEqual(failed_job_lines([]), [])


class TestRunJobs(TestCase):
    def fetch(self, total):
        """run_jobs of a run with `total` jobs, and the URLs it asked for."""
        urls = []

        def github_get(path):
            urls.append(path)
            query = dict(p.split("=") for p in path.split("?")[1].split("&"))
            per_page, page = int(query["per_page"]), int(query["page"])
            first = (page - 1) * per_page
            return {
                "jobs": [{"id": i} for i in range(first, min(first + per_page, total))]
            }

        with mock.patch("analytics.nightly_scan.github_get", github_get):
            return run_jobs("pytorch/pytorch", {"id": 7}), urls

    def test_pages_are_small_enough_for_github_to_answer(self):
        # a page of 100 jobs of the manywheel nightly (112 jobs, 228 with the earlier
        # attempts) is a 502 from GitHub every time; 30 is not
        self.assertLessEqual(JOBS_PER_PAGE, 30)

    def test_every_page_is_read_and_the_latest_attempts_are_asked_for(self):
        jobs, urls = self.fetch(112)
        self.assertEqual([j["id"] for j in jobs], list(range(112)))
        self.assertEqual(len(urls), -(-112 // JOBS_PER_PAGE))
        for url in urls:
            self.assertIn("filter=latest", url)

    def test_a_run_with_a_whole_number_of_pages_ends_on_an_empty_one(self):
        jobs, urls = self.fetch(2 * JOBS_PER_PAGE)
        self.assertEqual(len(jobs), 2 * JOBS_PER_PAGE)
        self.assertEqual(len(urls), 3)


DOCS_TAG = "v2.16.0-rc2"
DOCS_CHECK = {
    "type": "docs_build",
    "repo": "pytorch/pytorch",
    "workflow": "docs-build.yml",
    "docs_repo": "pytorch/docs",
    "docs_branch": "site",
    "docs_path": "2.16",
}
DOCS_SITE = "https://github.com/pytorch/docs/tree/site/2.16"


class TestDocsBuild(TestCase):
    def docs(self, runs, published=True):
        return docs_build_result(DOCS_CHECK, DOCS_TAG, runs, published)

    def test_done_when_green_and_published(self):
        status, text, url, details = self.docs(
            [workflow_run(7, "2026-12-03T00:26:50Z", "success")]
        )
        self.assertEqual(status, "done")
        self.assertIn(f"run 7 on {DOCS_TAG} green", text)
        self.assertEqual(url, DOCS_SITE)
        self.assertEqual((details["run_id"], details["published"]), (7, True))

    def test_green_but_not_published_is_in_progress(self):
        status, text, url, _ = self.docs(
            [workflow_run(7, "2026-12-03T00:26:50Z", "success")], published=False
        )
        self.assertEqual(status, "in_progress")
        self.assertIn(f"{DOCS_SITE} not found", text)
        self.assertEqual(url, "https://github.com/actions/runs/7")

    def test_a_failed_run_is_blocked(self):
        status, text, _, _ = self.docs(
            [workflow_run(7, "2026-12-03T00:26:50Z", "failure")]
        )
        self.assertEqual(status, "blocked")
        self.assertIn("failure", text)

    def test_a_running_run_is_in_progress(self):
        running = workflow_run(7, "2026-12-03T00:26:50Z", None, status="in_progress")
        self.assertEqual(self.docs([running])[0], "in_progress")

    def test_the_latest_run_wins_and_cancelled_runs_are_ignored(self):
        runs = [
            workflow_run(6, "2026-12-03T00:00:00Z", "failure"),
            workflow_run(7, "2026-12-03T01:00:00Z", "success"),
            workflow_run(8, "2026-12-03T02:00:00Z", "cancelled"),
        ]
        status, _, _, details = self.docs(runs)
        self.assertEqual((status, details["run_id"]), ("done", 7))

    def test_no_run_is_todo(self):
        status, text, url, _ = self.docs(
            [workflow_run(8, "2026-12-03T02:00:00Z", "cancelled")]
        )
        self.assertEqual((status, url), ("todo", ""))
        self.assertIn(f"no docs-build.yml run on {DOCS_TAG}", text)

    def test_runs_are_the_push_runs_of_the_commit(self):
        with mock.patch(
            "analytics.nightly_scan.github_get", return_value={"workflow_runs": []}
        ) as get:
            docs_runs("pytorch/pytorch", "docs-build.yml", "c" * 40)
        url = get.call_args.args[0]
        self.assertIn("actions/workflows/docs-build.yml/runs?event=push", url)
        self.assertIn(f"head_sha={'c' * 40}", url)

    def test_published_reads_the_path_on_the_site_branch(self):
        with mock.patch(
            "analytics.nightly_scan.github_get",
            side_effect=[[{"name": "index.html"}], None],
        ) as get:
            self.assertTrue(docs_published("pytorch/docs", "site", "2.16"))
            self.assertFalse(docs_published("pytorch/docs", "site", "2.17"))
        self.assertEqual(
            get.call_args_list[0].args[0], "repos/pytorch/docs/contents/2.16?ref=site"
        )
        self.assertTrue(get.call_args_list[0].kwargs["allow_404"])

    def test_the_row_is_rc_scoped_and_none_before_the_first_candidate(self):
        config = {"steps": [{"id": "2.12", "check": DOCS_CHECK}]}

        def rows(found):
            return docs_step_rows(
                "2.16.0", config, lambda check: found, "0" * 40, "1-1", "", NOW
            )

        blocked = rows(("rc2", ("blocked", "failure", "", {})))
        self.assertEqual(
            {k: blocked[0][k] for k in ("step_id", "rc", "blocking", "check_type")},
            {"step_id": "2.12", "rc": "rc2", "blocking": 1, "check_type": "docs_build"},
        )
        self.assertEqual(rows(None), [])


class TestConfig(TestCase):
    def test_step_2_12_checks_the_docs_of_the_release_candidate(self):
        steps = {s["id"]: s for s in cfg.load_resolved("2.16.0")["steps"]}
        self.assertEqual(steps["2.12"]["check"], {**DOCS_CHECK, "docs_path": "{minor}"})
        self.assertTrue(steps["2.12"]["rc_scoped"])
        self.assertFalse(steps["2.12"].get("informational", False))

    def test_workflow_checks_follow_the_release_branch(self):
        steps = {step["id"]: step for step in cfg.load_resolved("2.16.0")["steps"]}
        for step_id, channel in (
            ("2.6", None),
            ("4.17", "release"),
            ("4.18", "release"),
        ):
            with self.subTest(step_id=step_id):
                self.assertEqual(steps[step_id]["check"]["ref"], "{branch}")
                self.assertEqual(steps[step_id]["check"].get("channel"), channel)
        self.assertFalse(steps["4.17"].get("rc_scoped"))

    def test_step_2_3_checks_the_binaries_of_the_release_candidate(self):
        for release in ("2.16.0", "2.15.1"):
            steps = {s["id"]: s for s in cfg.load_resolved(release)["steps"]}
            self.assertEqual(
                steps["2.3"]["check"],
                {"type": "rc_binaries", "repo": "pytorch/pytorch"},
            )
            self.assertTrue(steps["2.3"]["rc_scoped"])

    def test_steps_2_5_and_3_4_check_the_validation_of_the_release_candidate(self):
        steps = {s["id"]: s for s in cfg.load_resolved("2.17.0")["steps"]}
        for step_id in ("2.5", "3.4"):
            with self.subTest(step_id=step_id):
                self.assertEqual(
                    steps[step_id]["check"],
                    {
                        "type": "rc_validation",
                        "repo": "pytorch/pytorch",
                        "manual_repo": "pytorch/test-infra",
                        "manual_workflow": "validate-binaries.yml",
                        "manual_ref": "{branch}",
                    },
                )
                self.assertTrue(steps[step_id]["rc_scoped"])

    def test_step_1_4_checks_how_far_viable_strict_is_behind_main(self):
        steps = {s["id"]: s for s in cfg.load_resolved("2.16.0")["steps"]}
        self.assertEqual(
            steps["1.4"]["check"],
            {
                "type": "viable_strict_lag",
                "repo": "pytorch/pytorch",
                "branch": "viable/strict",
                "base": "main",
                "max_hours": 12,
            },
        )
        for step_id in ("1.4", "1.5"):
            self.assertTrue(steps[step_id]["blocks_until_branch_cut"])
        patch = {s["id"] for s in cfg.load_resolved("2.15.1")["steps"]}
        self.assertNotIn("1.4", patch)

    def test_step_1_5_checks_the_pytorch_nightly(self):
        steps = {s["id"]: s for s in cfg.load_resolved("2.16.0")["steps"]}
        self.assertEqual(
            steps["1.5"]["check"],
            {
                "type": "nightly_binaries",
                "repo": "pytorch/pytorch",
                "branch": "nightly",
            },
        )
        patch = {s["id"] for s in cfg.load_resolved("2.15.1")["steps"]}
        self.assertNotIn("1.5", patch)


if __name__ == "__main__":
    main()
