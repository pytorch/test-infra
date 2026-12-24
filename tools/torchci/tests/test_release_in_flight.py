import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import main, TestCase
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError


sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from datetime import datetime, timezone

import analytics.github_analyze as github_analyze  # noqa: E402
from analytics.github_analyze import (  # noqa: E402
    find_missing_reverts,
    find_release_only_changes_prs,
    find_release_test_prs,
    gh_pr_signal,
    gh_release_candidates,
    gh_release_for,
    gh_tag_workflow_runs,
    github_step_rows,
    GitRepo,
    issue_checklist_step_rows,
    milestone_issue_statuses,
    milestone_pr_step_rows,
    milestone_step_rows,
    pr_signal_result,
    recently_shipped_releases,
    record_release_test_pr_steps,
    release_in_preparation,
    release_only_changes_step_rows,
    release_test_pr_step_rows,
    releases_in_flight,
    releases_just_shipped,
    revert_step_rows,
    SHIPPED_GITHUB_STEP_CHECK_TYPES,
    tag_workflow_step_rows,
    tracker_cherry_pick_requests,
    tracker_cherry_pick_step_rows,
    write_step_summary,
)


def git(path, *args):
    subprocess.run(
        ["git", "-C", str(path), *args],
        check=True,
        capture_output=True,
        env={
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.com",
            "PATH": "/usr/bin:/bin:/usr/local/bin",
            "HOME": str(path),
        },
    )


class ReleasesInFlight(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp.name)
        subprocess.run(["git", "init", "-q", str(self.work)], check=True)
        self.branch("main", "main", "2.16.0a0")

    def tearDown(self):
        self.tmp.cleanup()

    def branch(self, name, start, version):
        """Commit version.txt on the branch (created from start if it is new) and make
        it the remote's, as origin/<name>, without a remote."""
        if name == "main" and not self.has("refs/heads/main"):
            git(self.work, "checkout", "-q", "--orphan", "main")
        elif name == "main":
            git(self.work, "checkout", "-q", "main")
        else:
            git(self.work, "checkout", "-q", "-B", name, f"refs/remotes/origin/{start}")
        (self.work / "version.txt").write_text(version + "\n")
        git(self.work, "add", "version.txt")
        git(self.work, "commit", "-q", "--allow-empty", "-m", f"{name} {version}")
        git(self.work, "update-ref", f"refs/remotes/origin/{name}", "HEAD")

    def has(self, ref):
        return (
            subprocess.run(
                ["git", "-C", str(self.work), "rev-parse", "-q", "--verify", ref],
                capture_output=True,
            ).returncode
            == 0
        )

    def tag(self, name):
        git(self.work, "tag", name)

    def repo(self):
        return GitRepo(str(self.work), "origin")

    def test_main_is_preparing_its_own_version(self):
        self.assertEqual(release_in_preparation(self.repo(), "main"), "2.16.0")

    def test_a_branch_after_its_release_prepares_the_next_patch(self):
        # release/2.15 keeps its a0 version after 2.15.0 ships
        self.branch("release/2.15", "main", "2.15.0a0")
        self.assertEqual(release_in_preparation(self.repo(), "release/2.15"), "2.15.0")
        self.tag("v2.15.0")
        self.assertEqual(release_in_preparation(self.repo(), "release/2.15"), "2.15.1")
        self.tag("v2.15.1")
        self.assertEqual(release_in_preparation(self.repo(), "release/2.15"), "2.15.2")

    def test_a_ref_that_does_not_exist_prepares_nothing(self):
        self.assertIsNone(release_in_preparation(self.repo(), "release/2.99"))

    def test_the_next_minor_and_the_patch_of_the_last_one_are_in_flight(self):
        self.branch("release/2.15", "main", "2.15.0a0")
        self.tag("v2.15.0")
        self.assertEqual(
            releases_in_flight(self.repo(), ["2.16.0", "2.15.1", "2.10.0"]),
            ["2.16.0", "2.15.1"],
        )

    def test_a_release_without_an_open_milestone_is_not_in_flight(self):
        self.branch("release/2.15", "main", "2.15.0a0")
        self.tag("v2.15.0")
        self.branch("release/2.14", "main", "2.14.1a0")
        self.tag("v2.14.0")
        self.tag("v2.14.1")
        # 2.14.2 has no milestone, 2.15.1's is closed
        self.assertEqual(releases_in_flight(self.repo(), ["2.16.0"]), ["2.16.0"])

    def test_a_release_being_prepared_on_its_branch_is_in_flight(self):
        # 2.16 is cut and main moved on; 2.16.0 is not tagged yet
        self.branch("release/2.16", "main", "2.16.0a0")
        self.branch("main", "main", "2.17.0a0")
        self.branch("release/2.15", "main", "2.15.0a0")
        self.tag("v2.15.0")
        self.assertEqual(
            releases_in_flight(self.repo(), ["2.16.0", "2.15.1"]),
            ["2.16.0", "2.15.1"],
        )

    def test_nothing_is_in_flight_without_a_main_version(self):
        self.assertEqual(releases_in_flight(GitRepo(self.tmp.name, "origin"), []), [])

    def test_a_shipped_release_with_an_open_milestone_is_just_shipped(self):
        self.branch("release/2.15", "main", "2.15.0a0")
        self.tag("v2.15.0")
        self.assertEqual(
            releases_just_shipped(self.repo(), ["2.16.0", "2.15.0", "2.15.1"]),
            ["2.15.0"],
        )

    def test_every_shipped_patch_of_a_line_with_an_open_milestone_is_listed(self):
        self.branch("release/2.15", "main", "2.15.0a0")
        self.tag("v2.15.0")
        self.tag("v2.15.1")
        self.assertEqual(
            releases_just_shipped(self.repo(), ["2.15.0", "2.15.1", "2.15.2"]),
            ["2.15.1", "2.15.0"],
        )

    def test_a_closed_milestone_or_an_old_line_is_not_just_shipped(self):
        self.branch("release/2.15", "main", "2.15.0a0")
        self.tag("v2.15.0")
        self.branch("release/2.12", "main", "2.12.0a0")
        self.tag("v2.12.0")
        # 2.15.0's milestone is closed; 2.12 is more than three lines back
        self.assertEqual(
            releases_just_shipped(self.repo(), ["2.16.0", "2.12.0"]),
            [],
        )

    def test_the_latest_shipped_release_is_found_on_each_recent_release_line(self):
        for minor in (15, 14, 13):
            self.branch(f"release/2.{minor}", "main", f"2.{minor}.0a0")
            self.tag(f"v2.{minor}.0")
        self.assertEqual(
            recently_shipped_releases(self.repo()),
            ["2.15.0", "2.14.0", "2.13.0"],
        )

    def test_nothing_is_just_shipped_without_a_main_version(self):
        self.assertEqual(
            releases_just_shipped(GitRepo(self.tmp.name, "origin"), ["2.15.0"]),
            [],
        )


class JustCutBranch(TestCase):
    """A release branch just cut from main has no commits of its own yet."""

    setUp = ReleasesInFlight.setUp
    tearDown = ReleasesInFlight.tearDown
    branch = ReleasesInFlight.branch
    has = ReleasesInFlight.has
    repo = ReleasesInFlight.repo

    def cut(self, name):
        git(self.work, "update-ref", f"refs/remotes/origin/{name}", "HEAD")

    def test_an_empty_range_has_no_commits(self):
        self.cut("release/2.16")
        self.cut("orig/release/2.16")
        self.assertEqual(self.repo().get_commit_list("main", "release/2.16"), [])
        self.assertEqual(
            self.repo().get_commit_list("orig/release/2.16", "release/2.16"), []
        )

    def test_the_reverts_of_a_branch_with_no_commits_of_its_own(self):
        self.cut("release/2.16")
        self.branch("main", "main", "2.17.0a0")
        found = find_missing_reverts(self.repo(), "release/2.16")
        self.assertEqual(found["main_only"], 1)
        self.assertEqual(found["branch_only"], 0)
        self.assertEqual(found["reverts"], [])


class _Commit:
    def __init__(self, commit_hash, title, pr_url="", body=""):
        self.commit_hash = commit_hash
        self.title = title
        self.pr_url = pr_url
        self.body = body


def _revert(status, number=None, tags=(), title="Revert something", body=""):
    return {
        "commit": _Commit(
            "a" * 40,
            title,
            f"https://github.com/pytorch/pytorch/pull/{number}" if number else "",
            body,
        ),
        "phabricator_revision": None,
        "reverted_commit": "b" * 40,
        "rc_tags": list(tags),
        "status": status,
    }


# A mergebot revert's body as parse_fuller_format keeps it: git log --format=fuller
# indents every line of the message by four spaces.
MERGEBOT_REVERT_BODY = (
    "    This reverts commit 5bfe0ca40fa9a347463e1948e100ebc072579a95.\n"
    "    \n"
    "    Reverted https://github.com/pytorch/pytorch/pull/206196 on behalf of "
    "https://github.com/atalman due to breaks aarch64"
)


class RevertStepRows(TestCase):
    def rows(self, reverts):
        return revert_step_rows(
            "2.15.1",
            "release/2.15",
            [{"id": "2.14"}],
            {"main_only": 9, "branch_only": 1, "reverts": reverts},
            "0" * 40,
            "1-1",
            "https://github.com/pytorch/test-infra/actions/runs/1",
            datetime(2026, 11, 12, tzinfo=timezone.utc),
        )

    def test_a_revert_of_a_release_candidate_commit_keeps_the_step_open(self):
        (row,) = self.rows(
            [
                _revert("in_release_candidate", 11, ["v2.15.0-rc3"]),
                _revert("not_needed"),
                _revert("cherry_picked"),
            ]
        )
        self.assertEqual((row["step_id"], row["status"]), ("2.14", "in_progress"))
        self.assertIn("#11", row["evidence_text"])
        self.assertEqual(row["check_type"], "reverts_missing_from_branch")
        self.assertEqual(row["rc"], "")
        self.assertEqual(
            row["evidence_url"],
            "https://github.com/pytorch/test-infra/actions/runs/1",
        )

    def test_no_such_revert_is_done_whatever_else_is_on_main(self):
        (row,) = self.rows([_revert("not_needed"), _revert("cherry_picked")])
        self.assertEqual(row["status"], "done")
        self.assertEqual(
            row["evidence_text"],
            "No revert of a release candidate commit is missing from release/2.15",
        )
        # the reverts that need nothing are counted, not listed
        details = json.loads(row["details"])
        self.assertEqual(details["reverts"], [])
        self.assertEqual(details["reverts_on_main_not_on_branch"], 2)
        self.assertEqual(details["by_status"], {"not_needed": 1, "cherry_picked": 1})

    def test_the_details_list_only_the_reverts_to_cherry_pick(self):
        (row,) = self.rows(
            [
                _revert("in_release_candidate", 11, ["v2.15.0-rc3"]),
                _revert("not_needed"),
                _revert("cherry_picked"),
            ]
        )
        details = json.loads(row["details"])
        self.assertEqual(details["reverts_on_main_not_on_branch"], 3)
        self.assertEqual(
            details["by_status"],
            {"in_release_candidate": 1, "not_needed": 1, "cherry_picked": 1},
        )
        self.assertEqual(
            [r["status"] for r in details["reverts"]], ["in_release_candidate"]
        )
        self.assertEqual(details["reverts"][0]["rc_tags"], ["v2.15.0-rc3"])

    def test_a_mergebot_revert_is_named_by_the_pr_it_reverts(self):
        (row,) = self.rows(
            [
                _revert(
                    "in_release_candidate",
                    None,
                    ["v2.16.0-rc1"],
                    'Revert "Generalize ensureDeviceGuardSet to any device type (#206196)"',
                    MERGEBOT_REVERT_BODY,
                )
            ]
        )
        self.assertEqual(
            row["evidence_text"],
            "1 revert(s) on main of release candidate commits may need to be "
            "cherry-picked to release/2.15: revert of #206196",
        )
        details = json.loads(row["details"])
        self.assertEqual(details["reverts"][0]["reverted_pr"], 206196)

    def test_the_pr_named_in_mergebots_body_is_found_without_one_in_the_title(self):
        (row,) = self.rows(
            [
                _revert(
                    "in_release_candidate",
                    None,
                    ["v2.16.0-rc1"],
                    'Revert "Generalize ensureDeviceGuardSet to any device type"',
                    MERGEBOT_REVERT_BODY,
                )
            ]
        )
        self.assertEqual(
            json.loads(row["details"])["reverts"][0]["reverted_pr"], 206196
        )

    def test_a_hand_made_revert_is_named_by_the_pr_in_its_title(self):
        (row,) = self.rows(
            [
                _revert(
                    "in_release_candidate",
                    None,
                    ["v2.16.0-rc1"],
                    'Revert "[MPS] Fix the amin slowdown (#206241)"',
                )
            ]
        )
        self.assertIn("revert of #206241", row["evidence_text"])
        self.assertEqual(
            json.loads(row["details"])["reverts"][0]["reverted_pr"], 206241
        )

    def test_a_revert_without_a_pr_is_named_by_its_commit(self):
        (row,) = self.rows([_revert("in_release_candidate", None, ["v2.15.0-rc1"])])
        self.assertIn("aaaaaaaaa", row["evidence_text"])
        self.assertIsNone(json.loads(row["details"])["reverts"][0]["reverted_pr"])

    def test_without_a_run_the_evidence_is_the_comparison(self):
        (row,) = revert_step_rows(
            "2.15.1",
            "release/2.15",
            [{"id": "2.14"}],
            {"main_only": 0, "branch_only": 0, "reverts": []},
            "0" * 40,
            "-1",
            "",
            datetime(2026, 11, 12, tzinfo=timezone.utc),
        )
        self.assertEqual(
            row["evidence_url"],
            "https://github.com/pytorch/pytorch/compare/release/2.15...main",
        )


def _issue(number, outstanding):
    return {
        "issue": {
            "number": number,
            "title": "An RFC",
            "html_url": f"https://github.com/pytorch/pytorch/issues/{number}",
            "state": "open",
        },
        "outstanding": outstanding,
        "reason": "open_issue" if outstanding else "closed_in_branch",
    }


class MilestoneStepRows(TestCase):
    def rows(self, statuses, released):
        return milestone_step_rows(
            "2.15.0",
            "release/2.15",
            7,
            [{"id": "1.2", "check": {"max_outstanding": 0}}],
            statuses,
            True,
            "0" * 40,
            "1-1",
            "https://github.com/pytorch/test-infra/actions/runs/1",
            datetime(2026, 11, 17, tzinfo=timezone.utc),
            released,
        )

    def test_an_outstanding_item_keeps_the_step_open_before_the_release(self):
        (row,) = self.rows([_issue(190875, True)], False)
        self.assertEqual(row["status"], "in_progress")
        self.assertEqual(
            row["evidence_text"], "1 outstanding in milestone 2.15.0: #190875"
        )
        self.assertFalse(json.loads(row["details"])["released"])

    def test_the_step_is_done_once_the_release_tag_exists(self):
        (row,) = self.rows([_issue(190875, True)], True)
        self.assertEqual(row["status"], "done")
        self.assertEqual(
            row["evidence_text"],
            "Release tag v2.15.0 exists, so the step is done; "
            "1 outstanding in milestone 2.15.0: #190875",
        )
        details = json.loads(row["details"])
        self.assertTrue(details["released"])
        self.assertEqual([i["number"] for i in details["outstanding"]], [190875])

    def test_a_clean_milestone_reads_the_same_after_the_release(self):
        (row,) = self.rows([_issue(1, False)], True)
        self.assertEqual(row["status"], "done")
        self.assertEqual(
            row["evidence_text"], "No outstanding items in milestone 2.15.0"
        )


class IssueChecklistStepRows(TestCase):
    ISSUE = {
        "number": 208911,
        "url": "https://github.com/pytorch/pytorch/issues/208911",
        "state": "open",
    }
    STEP = {"id": "2.8", "check": {"repo": "pytorch/pytorch", "max_unchecked": 0}}

    def rows(self, issue, body):
        observed = datetime(2026, 12, 10)
        return issue_checklist_step_rows(
            "2.16.0", [self.STEP], issue, body, "0" * 40, "1", "", observed
        )

    def test_unchecked_boxes_keep_the_step_in_progress(self):
        body = "## CPU\n- [ ] fix one #1\n  * [x] fix two\n- [X] fix three\n"
        body += "text - [ ] not a task item\n"
        (row,) = self.rows(self.ISSUE, body)
        self.assertEqual(row["status"], "in_progress")
        evidence = "#208911 is open: 1 of 3 items unchecked"
        self.assertEqual(row["evidence_text"], evidence)
        self.assertEqual(row["evidence_url"], self.ISSUE["url"])
        self.assertEqual(json.loads(row["details"])["unchecked"], ["fix one #1"])

    def test_all_boxes_checked_is_done(self):
        (row,) = self.rows(self.ISSUE, "- [x] a\n- [x] b\n")
        self.assertEqual(row["status"], "done")

    def test_no_issue_yet_is_todo(self):
        (row,) = self.rows(None, "")
        self.assertEqual(row["status"], "todo")
        self.assertEqual(row["evidence_text"], "no issue found yet")


class TrackerCherryPickStepRows(TestCase):
    TRACKER = {
        "number": 207155,
        "title": "[v.2.16.0] Release Tracker",
        "url": "https://github.com/pytorch/pytorch/issues/207155",
        "state": "open",
    }
    COMMENTS = [
        {
            "html_url": "https://github.com/pytorch/pytorch/issues/207155#issuecomment-1",
            "user": {"login": "release-manager"},
            "body": """Link to landed trunk PR (if applicable):
* https://github.com/pytorch/pytorch/pull/207900

Link to release branch PR:
* https://github.com/pytorch/pytorch/pull/207999

Criteria Category:
* release-blocking""",
        },
        {
            "html_url": "https://github.com/pytorch/pytorch/issues/207155#issuecomment-2",
            "user": {"login": "release-manager"},
            "body": """Link to release branch PR:
* #208000""",
        },
    ]

    def prs(self, number):
        return {
            207999: {
                "state": "open",
                "html_url": "https://github.com/pytorch/pytorch/pull/207999",
                "title": "Fix the release blocker",
                "base": {"ref": "release/2.16"},
            },
            208000: {
                "state": "open",
                "html_url": "https://github.com/pytorch/pytorch/pull/208000",
                "title": "Targets main by mistake",
                "base": {"ref": "main"},
            },
        }[number]

    def rows(self, tracker=TRACKER):
        return tracker_cherry_pick_step_rows(
            "2.16.0",
            "release/2.16",
            [
                {
                    "id": "2.16",
                    "check": {
                        "repo": "pytorch/pytorch",
                        "max_outstanding": 0,
                    },
                },
                {
                    "id": "3.3",
                    "check": {
                        "repo": "pytorch/pytorch",
                        "max_outstanding": 1,
                    },
                },
            ],
            tracker,
            self.COMMENTS,
            self.prs,
            "0" * 40,
            "1-1",
            "https://github.com/pytorch/test-infra/actions/runs/1",
            datetime(2026, 12, 3, tzinfo=timezone.utc),
        )

    def test_open_requests_are_recorded_for_each_step(self):
        rows = {row["step_id"]: row for row in self.rows()}
        self.assertEqual(rows["2.16"]["status"], "in_progress")
        self.assertEqual(rows["3.3"]["status"], "in_progress")
        self.assertEqual(
            rows["2.16"]["evidence_text"],
            "2 outstanding cherry-pick requests in #207155: #207999, #208000",
        )
        requests = json.loads(rows["2.16"]["details"])["open"]
        self.assertEqual(requests[0]["trunk_pr"], 207900)
        self.assertEqual(requests[0]["category"], "release-blocking")
        self.assertEqual(requests[1]["status"], "wrong_branch")

    def test_closed_prs_do_not_stay_outstanding(self):
        def closed_prs(number):
            pr = self.prs(number)
            return {**pr, "state": "closed"}

        rows = tracker_cherry_pick_step_rows(
            "2.16.0",
            "release/2.16",
            [
                {
                    "id": "2.16",
                    "check": {
                        "repo": "pytorch/pytorch",
                        "max_outstanding": 0,
                    },
                }
            ],
            self.TRACKER,
            self.COMMENTS,
            closed_prs,
            "0" * 40,
            "1-1",
            "https://github.com/pytorch/test-infra/actions/runs/1",
            datetime(2026, 12, 3, tzinfo=timezone.utc),
        )
        self.assertEqual(rows[0]["status"], "done")
        self.assertEqual(json.loads(rows[0]["details"])["open"], [])

    def test_missing_tracker_keeps_the_steps_todo(self):
        rows = self.rows(tracker=None)
        self.assertEqual({row["status"] for row in rows}, {"todo"})
        self.assertEqual(
            json.loads(rows[0]["details"]),
            {"tracker": None, "branch": "release/2.16", "open": []},
        )

    def test_only_the_standard_tracker_field_is_collected(self):
        comments = [
            {
                "body": "See https://github.com/pytorch/pytorch/pull/207999",
                "html_url": "https://github.com/pytorch/pytorch/issues/207155#issuecomment-3",
                "user": {"login": "release-manager"},
            }
        ]
        self.assertEqual(
            tracker_cherry_pick_requests(
                comments, "pytorch/pytorch", "release/2.16", self.prs
            ),
            [],
        )


def _milestone_item(number, state, reason, pull_request=True):
    item = {
        "number": number,
        "title": f"item {number}",
        "html_url": f"https://github.com/pytorch/pytorch/"
        f"{'pull' if pull_request else 'issues'}/{number}",
        "state": state,
    }
    if pull_request:
        item["pull_request"] = {}
    return {"issue": item, "outstanding": False, "reason": reason}


class MilestoneIgnoredIssues(TestCase):
    def reasons(self, items):
        class _Repo:
            def ref_exists(self, ref):
                return False  # before the cut: only open items are outstanding

        issues = [
            {
                "number": number,
                "title": title,
                "html_url": f"https://github.com/pytorch/pytorch/issues/{number}",
                "state": state,
                "labels": [],
                **({"pull_request": {}} if is_pr else {}),
            }
            for number, title, state, is_pr in items
        ]
        with patch(
            "analytics.github_analyze.gh_get_milestone_issues", return_value=issues
        ):
            statuses = milestone_issue_statuses(
                _Repo(), "release/2.15", "orig/release/2.15", 69
            )
        return {s["issue"]["number"]: (s["reason"], s["outstanding"]) for s in statuses}

    def test_the_rfc_the_tracker_and_the_validation_issue_are_not_counted(self):
        reasons = self.reasons(
            [
                (190875, "[RFC] Integrating FlyDSL with PyTorch DSL", "open", False),
                (
                    204614,
                    "[RFC][ONNX] Own native ONNX operator translations",
                    "open",
                    False,
                ),
                (199813, "[v.2.15.0] Release Tracker", "open", False),
                (
                    201644,
                    "Release 2.15 validations checklist and cherry-picks",
                    "open",
                    False,
                ),
            ]
        )
        self.assertEqual(set(reasons.values()), {("ignored_issue", False)}, reasons)

    def test_other_open_items_and_every_pr_are_still_counted(self):
        reasons = self.reasons(
            [
                (1, "Python 3.15 support for PyTorch", "open", False),
                (2, "[RFC] looks like an RFC but is a PR", "open", True),
                (3, "Release tracker fix", "open", True),
            ]
        )
        self.assertEqual(reasons[1], ("open", True))
        self.assertEqual(reasons[2], ("open", True))
        self.assertEqual(reasons[3], ("open", True))


class MilestonePicksReferencingIssues(TestCase):
    """#207185: the pick to release/2.16 (#207578) named the issue only in its PR body,
    which its squashed commit did not keep, while the revert on main kept the URL."""

    ISSUE = "https://github.com/pytorch/pytorch/issues/207185"

    def statuses(self, state, fixed_by):
        def commit(sha, body):
            return github_analyze.GitCommit(
                sha, "a", datetime(2026, 12, 2), "Revert something", body, ""
            )

        class _Repo:
            def ref_exists(self, ref):
                return True

            def get_commit_list(self, from_ref, to_ref):
                if to_ref == "main":
                    return [commit("main1", f"due to confirmed caused {self_.ISSUE}")]
                return [commit("rel1", "Reverted on main by main1.")]

        self_ = self
        issue = {
            "number": 207185,
            "title": "[aarch64] static TLS",
            "html_url": self.ISSUE,
            "state": state,
            "labels": [],
        }
        with (
            patch(
                "analytics.github_analyze.gh_get_milestone_issues",
                return_value=[issue],
            ),
            patch(
                "analytics.github_analyze.gh_milestone_issue_prs_on_branch",
                return_value={207185: fixed_by} if fixed_by else {},
            ) as prs,
        ):
            statuses = milestone_issue_statuses(
                _Repo(), "release/2.16", "orig/release/2.16", 71
            )
        prs.assert_called_once_with("pytorch", "pytorch", 71, "release/2.16")
        return statuses[0]

    def test_a_closed_issue_a_merged_pick_references_is_on_the_branch(self):
        status = self.statuses("closed", [207578])
        self.assertEqual(status["reason"], "on_release_branch")
        self.assertFalse(status["outstanding"])
        self.assertEqual(status["fixed_by"], [207578])

    def test_without_the_reference_the_closed_issue_is_missing(self):
        status = self.statuses("closed", [])
        self.assertEqual(status["reason"], "not_on_release_branch")
        self.assertTrue(status["outstanding"])

    def test_an_open_issue_a_merged_pick_references_needs_closing(self):
        status = self.statuses("open", [207578])
        self.assertEqual(status["reason"], "open_fixed_on_release_branch")
        self.assertTrue(status["outstanding"])
        row = milestone_step_rows(
            "2.16.0",
            "release/2.16",
            71,
            [{"id": "3.1", "check": {"max_outstanding": 0}}],
            [status],
            True,
            "0" * 40,
            "1",
            "url",
            datetime(2026, 12, 2, tzinfo=timezone.utc),
        )[0]
        self.assertEqual(
            json.loads(row["details"])["outstanding"][0]["fixed_by"], [207578]
        )

    def test_the_query_keeps_only_merged_prs_into_the_branch(self):
        def source(number, merged, base, repo="pytorch/pytorch"):
            return {
                "source": {
                    "number": number,
                    "merged": merged,
                    "baseRefName": base,
                    "repository": {"nameWithOwner": repo},
                }
            }

        response = {
            "data": {
                "repository": {
                    "milestone": {
                        "issues": {
                            "pageInfo": {"hasNextPage": False, "endCursor": None},
                            "nodes": [
                                {
                                    "number": 207185,
                                    "timelineItems": {
                                        "nodes": [
                                            source(207578, True, "release/2.16"),
                                            source(207191, False, "main"),
                                            source(205894, True, "main"),
                                            source(207000, False, "release/2.16"),
                                            source(
                                                9011,
                                                True,
                                                "release/2.16",
                                                "pytorch/audio",
                                            ),
                                            {"source": {}},  # an issue, not a PR
                                        ]
                                    },
                                },
                                {
                                    "number": 1,
                                    "timelineItems": {
                                        "nodes": [source(2, True, "main")]
                                    },
                                },
                            ],
                        }
                    }
                }
            }
        }
        reply = MagicMock()
        reply.__enter__.return_value = reply
        reply.read.return_value = json.dumps(response).encode()
        with (
            patch.dict(os.environ, {"GITHUB_TOKEN": "t"}),
            patch("analytics.github_analyze.urlopen", return_value=reply),
        ):
            prs = github_analyze.gh_milestone_issue_prs_on_branch(
                "pytorch", "pytorch", 71, "release/2.16"
            )
        self.assertEqual(prs, {207185: [207578]})

    def test_the_query_is_skipped_without_a_token_or_on_errors(self):
        with patch.dict(os.environ, {"GITHUB_TOKEN": ""}):
            self.assertEqual(
                github_analyze.gh_milestone_issue_prs_on_branch(
                    "pytorch", "pytorch", 71, "release/2.16"
                ),
                {},
            )
        with (
            patch.dict(os.environ, {"GITHUB_TOKEN": "t"}),
            patch("analytics.github_analyze.urlopen", side_effect=OSError("offline")),
        ):
            self.assertEqual(
                github_analyze.gh_milestone_issue_prs_on_branch(
                    "pytorch", "pytorch", 71, "release/2.16"
                ),
                {},
            )


class GithubIssueStateCli(TestCase):
    def test_issue_state_dry_run_uses_the_shared_collector_without_a_checkout(self):
        issue_step = {
            "id": "1.6",
            "check": {
                "type": "github_issue_state",
                "repo": "pytorch/pytorch",
                "issue": "{tracker_issue}",
                "expect": "exists",
            },
        }
        config = {
            "branch": "release/2.15",
            "steps": [
                issue_step,
                {
                    "id": "1.8",
                    "check": {
                        "type": "github_ref_exists",
                        "repos": ["pytorch/pytorch"],
                        "ref": "release/2.15",
                        "kind": "branch",
                    },
                },
            ],
        }
        args = SimpleNamespace(
            github_issue_state=True,
            release="2.15.0",
            write_to_clickhouse=False,
        )
        with (
            patch.object(github_analyze, "parse_arguments", return_value=args),
            patch("torchci.release_portal_config.load_resolved", return_value=config),
            patch.object(github_analyze, "record_github_steps") as record,
            patch.object(github_analyze, "GitRepo") as repo,
        ):
            github_analyze.main()

        repo.assert_not_called()
        record.assert_called_once_with(
            "2.15.0",
            {**config, "steps": [issue_step]},
            False,
        )

    def test_issue_link_overrides_accept_a_number_or_url(self):
        self.assertEqual(github_analyze._issue_number(199813), 199813)
        self.assertEqual(
            github_analyze._issue_number(
                "https://github.com/pytorch/pytorch/issues/199813"
            ),
            199813,
        )

    def test_shared_collector_uses_an_issue_link_override(self):
        config = {
            "branch": "release/2.15",
            "discovery": {"tracker_issue": {"repo": "pytorch/pytorch"}},
            "steps": [
                {
                    "id": "1.6",
                    "check": {
                        "type": "github_issue_state",
                        "repo": "pytorch/pytorch",
                        "issue": "{tracker_issue}",
                        "expect": "exists",
                    },
                }
            ],
        }
        with (
            patch(
                "torchci.release_portal_config.discover_issue_links",
                return_value={
                    "tracker_issue": "https://github.com/pytorch/pytorch/issues/199813"
                },
            ) as discover,
            patch(
                "analytics.github_analyze.fetch_json",
                return_value={
                    "number": 199813,
                    "title": "Release Tracker",
                    "html_url": "https://github.com/pytorch/pytorch/issues/199813",
                    "state": "open",
                },
            ) as fetch,
        ):
            github_analyze.record_github_steps("2.15.0", config, False)

        discover.assert_called_once_with(config, kinds=("tracker_issue",))
        fetch.assert_called_once_with(
            "https://api.github.com/repos/pytorch/pytorch/issues/199813"
        )

    def test_shared_collector_records_open_tracker_cherry_picks(self):
        config = {
            "branch": "release/2.16",
            "discovery": {"tracker_issue": {"repo": "pytorch/pytorch"}},
            "steps": [
                {
                    "id": "2.16",
                    "check": {
                        "type": "release_tracker_cherry_picks",
                        "repo": "pytorch/pytorch",
                        "issue": "{tracker_issue}",
                        "branch": "{branch}",
                        "max_outstanding": 0,
                    },
                },
                {
                    "id": "3.3",
                    "check": {
                        "type": "release_tracker_cherry_picks",
                        "repo": "pytorch/pytorch",
                        "issue": "{tracker_issue}",
                        "branch": "release/2.15",
                        "max_outstanding": 0,
                    },
                },
            ],
        }
        tracker = {
            "number": 207155,
            "title": "Release Tracker",
            "html_url": "https://github.com/pytorch/pytorch/issues/207155",
            "state": "open",
        }
        request = {
            "state": "open",
            "html_url": "https://github.com/pytorch/pytorch/pull/207999",
            "title": "Fix the release blocker",
            "base": {"ref": "release/2.16"},
        }
        with (
            patch(
                "torchci.release_portal_config.discover_issue_links",
                return_value={
                    "tracker_issue": "https://github.com/pytorch/pytorch/issues/207155"
                },
            ),
            patch.object(
                github_analyze,
                "get_issue_comments",
                return_value=[
                    {
                        "html_url": "https://github.com/pytorch/pytorch/issues/207155#issuecomment-1",
                        "user": {"login": "release-manager"},
                        "body": """Link to release branch PR:
* https://github.com/pytorch/pytorch/pull/207999""",
                    }
                ],
            ),
            patch(
                "analytics.github_analyze.fetch_json",
                side_effect=[tracker, request, tracker, request],
            ) as fetch,
            patch.object(github_analyze, "write_step_summary") as summary,
        ):
            github_analyze.record_github_steps("2.16.0", config, False)

        self.assertEqual(
            [call.args[0] for call in fetch.call_args_list],
            [
                "https://api.github.com/repos/pytorch/pytorch/issues/207155",
                "https://api.github.com/repos/pytorch/pytorch/pulls/207999",
                "https://api.github.com/repos/pytorch/pytorch/issues/207155",
                "https://api.github.com/repos/pytorch/pytorch/pulls/207999",
            ],
        )
        rows = summary.call_args.args[1]
        self.assertEqual([row["step_id"] for row in rows], ["2.16", "3.3"])
        self.assertEqual(
            [row["status"] for row in rows], ["in_progress", "in_progress"]
        )
        self.assertEqual(
            json.loads(rows[0]["details"])["open"][0]["release_pr"], 207999
        )
        self.assertEqual(
            json.loads(rows[1]["details"])["open"][0]["status"], "wrong_branch"
        )

    def test_missing_tracker_pr_does_not_stop_other_github_steps(self):
        config = {
            "branch": "release/2.16",
            "discovery": {"tracker_issue": {"repo": "pytorch/pytorch"}},
            "steps": [
                {
                    "id": "1.1",
                    "check": {
                        "type": "github_ref_exists",
                        "repo": "pytorch/pytorch",
                        "ref": "release/2.16",
                        "kind": "branch",
                    },
                },
                {
                    "id": "2.16",
                    "check": {
                        "type": "release_tracker_cherry_picks",
                        "repo": "pytorch/pytorch",
                        "issue": "{tracker_issue}",
                        "branch": "{branch}",
                        "max_outstanding": 0,
                    },
                },
            ],
        }
        tracker = {
            "number": 207155,
            "title": "Release Tracker",
            "html_url": "https://github.com/pytorch/pytorch/issues/207155",
            "state": "open",
        }
        simple_row = {
            "step_id": "1.1",
            "rc": "",
            "status": "done",
            "evidence_text": "release/2.16 exists",
        }
        missing_pr = HTTPError(
            "https://api.github.com/repos/pytorch/pytorch/pulls/207999",
            404,
            "Not Found",
            {},
            None,
        )
        with (
            patch(
                "torchci.release_portal_config.discover_issue_links",
                return_value={
                    "tracker_issue": "https://github.com/pytorch/pytorch/issues/207155"
                },
            ),
            patch.object(
                github_analyze,
                "github_step_rows",
                return_value=[simple_row],
            ),
            patch.object(
                github_analyze,
                "get_issue_comments",
                return_value=[
                    {
                        "html_url": "https://github.com/pytorch/pytorch/issues/207155#issuecomment-1",
                        "user": {"login": "release-manager"},
                        "body": "Link to release branch PR:\n* https://github.com/pytorch/pytorch/pull/207999",
                    }
                ],
            ),
            patch(
                "analytics.github_analyze.fetch_json",
                side_effect=[tracker, missing_pr],
            ),
            patch.object(github_analyze, "write_step_summary") as summary,
        ):
            github_analyze.record_github_steps("2.16.0", config, False)

        rows = summary.call_args.args[1]
        self.assertEqual([row["step_id"] for row in rows], ["1.1", "2.16"])
        self.assertEqual([row["status"] for row in rows], ["done", "in_progress"])
        self.assertEqual(
            rows[1]["evidence_text"],
            "1 outstanding cherry-pick request in #207155: #207999 (unresolved)",
        )
        self.assertEqual(
            json.loads(rows[1]["details"])["open"][0]["status"], "unresolved"
        )


class StepSummary(TestCase):
    def write(self, rows, written=True, extra=None, env=True):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "summary.md"
            old = os.environ.pop("GITHUB_STEP_SUMMARY", None)
            if env:
                os.environ["GITHUB_STEP_SUMMARY"] = str(path)
            try:
                write_step_summary("Title", rows, written, extra)
            finally:
                os.environ.pop("GITHUB_STEP_SUMMARY", None)
                if old is not None:
                    os.environ["GITHUB_STEP_SUMMARY"] = old
            return path.read_text() if path.exists() else None

    ROW = {
        "release": "2.15.0",
        "step_id": "1.11",
        "status": "done",
        "evidence_text": "#1 [release 2.15] Apply | changes\nmerged",
        "evidence_url": "https://github.com/pytorch/pytorch/pull/1",
    }

    def test_a_table_of_the_steps_with_linked_evidence(self):
        text = self.write([self.ROW], True, ["- extra"])
        self.assertIn("## Title", text)
        self.assertIn("| Release | Step | Status | Evidence |", text)
        # one line, the pipe and the brackets escaped, linked to the evidence
        self.assertIn(
            "| 2.15.0 | 1.11 | ✅ done | "
            "[#1 \\[release 2.15\\] Apply \\| changes merged]"
            "(https://github.com/pytorch/pytorch/pull/1) |",
            text,
        )
        self.assertIn("Recorded in `misc.release_event`.", text)
        self.assertTrue(text.rstrip().endswith("- extra"))

    def test_a_run_that_does_not_write_says_so(self):
        text = self.write(
            [dict(self.ROW, status="in_progress", evidence_url="")], False
        )
        self.assertIn("🟡 in progress", text)
        self.assertIn("Not recorded", text)

    def test_nothing_is_written_without_rows_or_a_summary_file(self):
        self.assertIsNone(self.write([]))
        self.assertIsNone(self.write([self.ROW], env=False))


class MilestonePrStepRows(TestCase):
    def rows(self, statuses, branch_cut=True, released=False):
        return milestone_pr_step_rows(
            "2.15.0",
            "release/2.15",
            69,
            [{"id": "3.2"}],
            statuses,
            branch_cut,
            "0" * 40,
            "1-1",
            "https://github.com/pytorch/test-infra/actions/runs/1",
            datetime(2026, 10, 20, tzinfo=timezone.utc),
            released,
        )

    def test_every_closed_pr_on_the_branch_makes_the_step_done(self):
        (row,) = self.rows(
            [
                _milestone_item(1, "closed", "on_release_branch"),
                _milestone_item(2, "closed", "landed_before_cut"),
            ]
        )
        self.assertEqual((row["step_id"], row["status"]), ("3.2", "done"))
        self.assertEqual(row["check_type"], "milestone_prs_on_branch")
        self.assertEqual(row["blocking"], 0)
        self.assertEqual(
            row["evidence_text"],
            "All 2 closed PR(s) of milestone 2.15.0 are on release/2.15",
        )
        self.assertEqual(
            row["evidence_url"],
            "https://github.com/pytorch/pytorch/milestone/69?closed=1",
        )

    def test_a_closed_pr_that_is_not_on_the_branch_keeps_the_step_open(self):
        (row,) = self.rows(
            [
                _milestone_item(1, "closed", "on_release_branch"),
                _milestone_item(2, "closed", "not_on_release_branch"),
            ]
        )
        self.assertEqual(row["status"], "in_progress")
        self.assertEqual(
            row["evidence_text"],
            "1 closed PR(s) of milestone 2.15.0 not on release/2.15: #2",
        )
        details = json.loads(row["details"])
        self.assertEqual([m["number"] for m in details["missing"]], [2])
        self.assertEqual(
            details["by_reason"], {"on_release_branch": 1, "not_on_release_branch": 1}
        )

    def test_open_issues_are_not_looked_at_but_are_listed(self):
        # an [RFC], the release tracker and the validation issue stay open until the end
        (row,) = self.rows(
            [
                _milestone_item(1, "closed", "on_release_branch"),
                _milestone_item(190875, "open", "open", pull_request=False),
                _milestone_item(199813, "open", "open", pull_request=False),
            ]
        )
        self.assertEqual(row["status"], "done")
        details = json.loads(row["details"])
        self.assertEqual(
            [i["number"] for i in details["open_issues_not_checked"]], [190875, 199813]
        )
        self.assertEqual(details["pull_requests"], 1)

    def test_an_open_pr_is_not_a_closed_one(self):
        # open PRs are what the milestone check (3.1) holds the release for
        (row,) = self.rows([_milestone_item(5, "open", "open")])
        self.assertEqual(row["status"], "done")
        self.assertEqual(json.loads(row["details"])["closed_pull_requests"], 0)

    def test_before_the_branch_cut_there_is_nothing_to_check(self):
        (row,) = self.rows(
            [_milestone_item(1, "closed", "closed_before_cut")], branch_cut=False
        )
        self.assertEqual(row["status"], "todo")
        self.assertIn("is not cut yet", row["evidence_text"])

    def test_the_step_is_done_once_the_release_tag_exists(self):
        (row,) = self.rows(
            [_milestone_item(2, "closed", "not_on_release_branch")], released=True
        )
        self.assertEqual(row["status"], "done")
        self.assertEqual(
            row["evidence_text"],
            "Release tag v2.15.0 exists, so the step is done; "
            "1 closed PR(s) of milestone 2.15.0 not on release/2.15: #2",
        )


def _pr(number, title, state="closed", merged_at=None):
    return {
        "number": number,
        "title": title,
        "state": state,
        "merged_at": merged_at,
        "html_url": f"https://github.com/pytorch/pytorch/pull/{number}",
    }


class ReleaseOnlyChanges(TestCase):
    TITLE = "[release 2.15] Apply Release only changes to 2.15 branch"

    def rows(self, prs):
        return release_only_changes_step_rows(
            "2.15.0",
            "release/2.15",
            "pytorch/pytorch",
            [{"id": "1.11"}],
            prs,
            "0" * 40,
            "1-1",
            "https://github.com/pytorch/test-infra/actions/runs/1",
            datetime(2026, 10, 6, tzinfo=timezone.utc),
        )

    def test_a_merged_pr_makes_the_step_done(self):
        (row,) = self.rows([_pr(199819, self.TITLE, "closed", "2026-10-05T21:55:46Z")])
        self.assertEqual((row["step_id"], row["status"]), ("1.11", "done"))
        self.assertEqual(row["check_type"], "release_only_changes")
        self.assertEqual(row["blocking"], 0)
        self.assertEqual(row["rc"], "")
        self.assertEqual(
            row["evidence_url"], "https://github.com/pytorch/pytorch/pull/199819"
        )
        self.assertIn("#199819", row["evidence_text"])
        self.assertIn("2026-10-05", row["evidence_text"])
        details = json.loads(row["details"])
        self.assertEqual(details["branch"], "release/2.15")
        self.assertEqual(details["pull_requests"][0]["number"], 199819)

    def test_an_open_pr_keeps_the_step_in_progress(self):
        (row,) = self.rows([_pr(5, self.TITLE, "open")])
        self.assertEqual(row["status"], "in_progress")
        self.assertIn("is open", row["evidence_text"])
        self.assertEqual(
            row["evidence_url"], "https://github.com/pytorch/pytorch/pull/5"
        )

    def test_a_pr_closed_without_merging_keeps_the_step_in_progress(self):
        (row,) = self.rows([_pr(5, self.TITLE, "closed", None)])
        self.assertEqual(row["status"], "in_progress")
        self.assertIn("closed without merging", row["evidence_text"])

    def test_a_merged_pr_wins_over_an_earlier_closed_one(self):
        (row,) = self.rows(
            [
                _pr(5, self.TITLE, "closed", None),
                _pr(6, self.TITLE, "closed", "2026-10-05T21:55:46Z"),
            ]
        )
        self.assertEqual(row["status"], "done")
        self.assertIn("#6", row["evidence_text"])
        self.assertEqual(len(json.loads(row["details"])["pull_requests"]), 2)

    def test_no_pr_yet_links_to_the_pulls_of_the_branch(self):
        (row,) = self.rows([])
        self.assertEqual(row["status"], "in_progress")
        self.assertEqual(
            row["evidence_text"], "no release-only changes PR into release/2.15 yet"
        )
        self.assertEqual(
            row["evidence_url"],
            "https://github.com/pytorch/pytorch/pulls?q=is%3Apr+base%3Arelease/2.15",
        )

    def test_the_pulls_of_the_branch_are_filtered_by_title(self):
        pulls = [
            _pr(1, "[release 2.15] Cherry pick something"),
            _pr(2, "[RELEASE 2.10] Release only changes"),
            _pr(3, self.TITLE),
        ]
        with patch(
            "analytics.github_analyze.fetch_multipage_json", return_value=pulls
        ) as fetch:
            found = find_release_only_changes_prs(
                "pytorch/pytorch", "release/2.15", "(?i)release[- ]only changes"
            )
        self.assertEqual([pr["number"] for pr in found], [2, 3])
        url, params = fetch.call_args.args
        self.assertEqual(url, "https://api.github.com/repos/pytorch/pytorch/pulls")
        self.assertEqual(params["base"], "release/2.15")
        self.assertEqual(params["state"], "all")


def _tutorials_issue(number, title, state="closed", merged_at=None, pull=True):
    """An item of GET /repos/pytorch/tutorials/issues: a PR carries pull_request."""
    issue = {
        "number": number,
        "title": title,
        "state": state,
        "html_url": f"https://github.com/pytorch/tutorials/pull/{number}",
    }
    if pull:
        issue["pull_request"] = {"merged_at": merged_at}
    return issue


class ReleaseTestPr(TestCase):
    """Step 2.13: the tutorials PR that tests the RC, like pytorch/tutorials#4008."""

    TITLE = "Enable nightly build to test 2.16"
    # as in steps.yml
    PATTERN = r"(?<![\d.]){minor}(?:\.0)?(?!\.?\d)"

    def rows(self, prs):
        return release_test_pr_step_rows(
            "2.16.0",
            "pytorch/tutorials",
            "release-test",
            [{"id": "2.13"}],
            prs,
            "0" * 40,
            "1-1",
            "https://github.com/pytorch/test-infra/actions/runs/1",
            datetime(2026, 12, 3, tzinfo=timezone.utc),
        )

    def find(self, issues):
        with patch(
            "analytics.github_analyze.fetch_multipage_json", return_value=issues
        ) as fetch:
            found = find_release_test_prs(
                "pytorch/tutorials", "release-test", self.PATTERN, "2.16.0"
            )
        return found, fetch

    def test_a_merged_pr_makes_the_step_done(self):
        (row,) = self.rows([_pr(4008, self.TITLE, "closed", "2026-12-04T10:00:00Z")])
        self.assertEqual((row["step_id"], row["status"]), ("2.13", "done"))
        self.assertEqual(row["check_type"], "release_test_pr")
        self.assertEqual((row["blocking"], row["rc"]), (0, ""))
        self.assertIn("pytorch/tutorials#4008", row["evidence_text"])
        self.assertIn("2026-12-04", row["evidence_text"])
        details = json.loads(row["details"])
        self.assertEqual(details["repo"], "pytorch/tutorials")
        self.assertEqual(details["label"], "release-test")
        self.assertEqual(details["pull_requests"][0]["number"], 4008)

    def test_an_open_pr_is_flagged_in_progress_with_its_link(self):
        pr = _pr(4008, self.TITLE, "open")
        pr["html_url"] = "https://github.com/pytorch/tutorials/pull/4008"
        (row,) = self.rows([pr])
        self.assertEqual(row["status"], "in_progress")
        self.assertIn("is open", row["evidence_text"])
        self.assertEqual(
            row["evidence_url"], "https://github.com/pytorch/tutorials/pull/4008"
        )

    def test_a_pr_closed_without_merging_keeps_the_step_in_progress(self):
        (row,) = self.rows([_pr(4008, self.TITLE, "closed", None)])
        self.assertEqual(row["status"], "in_progress")
        self.assertIn("closed without merging", row["evidence_text"])

    def test_no_pr_yet_links_to_the_labelled_prs(self):
        (row,) = self.rows([])
        self.assertEqual(row["status"], "in_progress")
        self.assertEqual(
            row["evidence_text"],
            "no pytorch/tutorials PR labelled release-test for 2.16.0 yet",
        )
        self.assertEqual(
            row["evidence_url"],
            "https://github.com/pytorch/tutorials/pulls?q=is%3Apr+label%3Arelease-test",
        )

    def test_the_labelled_prs_are_filtered_by_the_release_in_the_title(self):
        found, fetch = self.find(
            [
                _tutorials_issue(3983, "Enable nightly build to test 2.15"),
                _tutorials_issue(4008, self.TITLE, "open"),
                _tutorials_issue(
                    4010, "Test 2.16.0 RC2", "closed", "2026-12-08T00:00:00Z"
                ),
                _tutorials_issue(4011, "Test 2.160"),
                _tutorials_issue(4012, "Test 2.16.1"),
                _tutorials_issue(4013, "Tutorials fail on 2.16", pull=False),
            ]
        )
        self.assertEqual([pr["number"] for pr in found], [4008, 4010])
        self.assertEqual(found[0]["state"], "open")
        self.assertIsNone(found[0]["merged_at"])
        self.assertEqual(found[1]["merged_at"], "2026-12-08T00:00:00Z")
        url, params = fetch.call_args.args
        self.assertEqual(url, "https://api.github.com/repos/pytorch/tutorials/issues")
        self.assertEqual(params["labels"], "release-test")
        self.assertEqual(params["state"], "all")

    def test_the_steps_yml_check_finds_the_tutorials_pr(self):
        from torchci.release_portal_config import load_resolved

        (step,) = [s for s in load_resolved("2.16.0")["steps"] if s["id"] == "2.13"]
        self.assertEqual(step["phase"], 2)
        check = step["check"]
        self.assertEqual(
            (check["type"], check["repo"], check["label"]),
            ("release_test_pr", "pytorch/tutorials", "release-test"),
        )
        with patch(
            "analytics.github_analyze.fetch_multipage_json",
            return_value=[_tutorials_issue(4008, self.TITLE, "open")],
        ):
            found = find_release_test_prs(
                check["repo"], check["label"], check["title_regex"], "2.16.0"
            )
        self.assertEqual([pr["number"] for pr in found], [4008])
        # a patch release has no tutorials PR of its own
        self.assertNotIn("2.13", [s["id"] for s in load_resolved("2.15.1")["steps"]])

    def green_rows(self, prs, signal):
        check = {"done_when": "green"}
        return release_test_pr_step_rows(
            "2.16.0",
            "pytorch/tutorials",
            "release-test",
            [{"id": "2.13", "check": check}, {"id": "4.15", "check": {}}],
            prs,
            "0" * 40,
            "1-1",
            "https://github.com/pytorch/test-infra/actions/runs/1",
            datetime(2026, 12, 3, tzinfo=timezone.utc),
            {4008: signal} if signal else {},
        )

    def test_done_when_green_an_open_pr_whose_checks_all_passed_is_ready_to_land(self):
        signal = _signal(
            [
                _check_run("build"),
                _check_run("lint", "neutral"),
                _check_run("docs", "skipped"),
            ],
            [{"context": "EasyCLA", "state": "success"}],
        )
        green, landed = self.green_rows([_pr(4008, self.TITLE, "open")], signal)
        self.assertEqual((green["step_id"], green["status"]), ("2.13", "done"))
        self.assertIn("ready to land: all 4 checks passed", green["evidence_text"])
        # the step that waits for the merge is still in progress
        self.assertEqual((landed["step_id"], landed["status"]), ("4.15", "in_progress"))
        self.assertIn("is open, not merged yet", landed["evidence_text"])

    def test_done_when_green_a_failing_check_blocks_the_step(self):
        signal = _signal(
            [_check_run("build"), _check_run("tutorials (3)", "failure")], []
        )
        green, _ = self.green_rows([_pr(4008, self.TITLE, "open")], signal)
        self.assertEqual(green["status"], "blocked")
        self.assertIn("1 failing checks: tutorials (3)", green["evidence_text"])

    def test_done_when_green_a_running_check_or_no_check_is_in_progress(self):
        running = _signal([_check_run("build"), _check_run("tutorials (1)", None)], [])
        green, _ = self.green_rows([_pr(4008, self.TITLE, "open")], running)
        self.assertEqual(green["status"], "in_progress")
        self.assertIn("1 checks running: tutorials (1)", green["evidence_text"])
        green, _ = self.green_rows([_pr(4008, self.TITLE, "open")], _signal([], []))
        self.assertEqual(green["status"], "in_progress")
        self.assertIn("no checks have run yet", green["evidence_text"])

    def test_done_when_green_a_draft_is_not_ready_to_land(self):
        pr = {**_pr(4008, self.TITLE, "open"), "draft": True}
        green, _ = self.green_rows([pr], _signal([_check_run("build")], []))
        self.assertEqual(green["status"], "in_progress")
        self.assertIn("is a draft", green["evidence_text"])

    def test_done_when_green_a_merged_pr_is_done_without_reading_its_checks(self):
        merged = _pr(4008, self.TITLE, "closed", "2026-12-10T00:00:00Z")
        green, landed = self.green_rows([merged], None)
        self.assertEqual((green["status"], landed["status"]), ("done", "done"))

    def test_a_failing_status_counts_like_a_failing_check_run(self):
        state, summary = pr_signal_result(
            _signal(
                [_check_run("build")], [{"context": "ci/circleci", "state": "error"}]
            )
        )
        self.assertEqual((state, summary), ("failing", "1 failing checks: ci/circleci"))

    def test_the_signal_is_read_from_the_head_commit(self):
        pages = {
            "https://api.github.com/repos/pytorch/tutorials/pulls/4008": {
                "head": {"sha": "abc"}
            },
            "https://api.github.com/repos/pytorch/tutorials/commits/abc/check-runs": {
                "check_runs": [_check_run("build")]
            },
            "https://api.github.com/repos/pytorch/tutorials/commits/abc/status": {
                "statuses": [{"context": "EasyCLA", "state": "success"}]
            },
        }
        with patch(
            "analytics.github_analyze.fetch_json",
            side_effect=lambda url, params=None: pages[url],
        ):
            signal = gh_pr_signal("pytorch/tutorials", 4008)
        self.assertEqual(signal["sha"], "abc")
        self.assertEqual(pr_signal_result(signal), ("green", "all 2 checks passed"))

    def test_the_scan_reads_the_checks_of_the_newest_open_pr_only_for_a_green_step(
        self,
    ):
        from torchci.release_portal_config import load_resolved

        config = load_resolved("2.16.0")
        prs = [_pr(4008, self.TITLE, "open")]
        with patch(
            "analytics.github_analyze.find_release_test_prs", return_value=prs
        ), patch(
            "analytics.github_analyze.gh_pr_signal",
            return_value=_signal([_check_run("build")], []),
        ) as signal:
            record_release_test_pr_steps("2.16.0", config, False)
        signal.assert_called_once_with("pytorch/tutorials", 4008)

    def test_the_stable_binaries_pr_is_found_by_a_title_search(self):
        from torchci.release_portal_config import load_resolved

        (step,) = [s for s in load_resolved("2.16.0")["steps"] if s["id"] == "4.16"]
        check = step["check"]
        self.assertEqual(
            (check["repo"], check.get("label")), ("pytorch/tutorials", None)
        )
        items = [
            _tutorials_issue(4008, self.TITLE, "open"),
            _tutorials_issue(
                4020, "Move to stable binaries 2.16", "closed", "2026-12-18T00:00:00Z"
            ),
            _tutorials_issue(4021, "Move to stable binaries 2.160"),
            _tutorials_issue(4022, "Move to Stable Binaries 2.16.0"),
        ]
        with patch(
            "analytics.github_analyze.fetch_json", return_value={"items": items}
        ) as fetch:
            found = find_release_test_prs(
                check["repo"], None, check["title_regex"], "2.16.0"
            )
        self.assertEqual([pr["number"] for pr in found], [4020, 4022])
        url, params = fetch.call_args.args
        self.assertEqual(url, "https://api.github.com/search/issues")
        self.assertEqual(
            params["q"], "repo%3Apytorch/tutorials%20is%3Apr%20in%3Atitle%202.16"
        )
        (row,) = release_test_pr_step_rows(
            "2.16.0",
            "pytorch/tutorials",
            None,
            [step],
            [],
            "0" * 40,
            "1-1",
            "https://github.com/pytorch/test-infra/actions/runs/1",
            datetime(2026, 12, 3, tzinfo=timezone.utc),
        )
        self.assertEqual(
            row["evidence_text"],
            "no pytorch/tutorials PR with the release in its title for 2.16.0 yet",
        )
        self.assertEqual(
            row["evidence_url"],
            "https://github.com/pytorch/tutorials/pulls?q=is%3Apr+in%3Atitle+2.16",
        )

    def test_phase_4_checks_that_the_tutorials_prs_landed(self):
        from torchci.release_portal_config import load_resolved

        steps = {s["id"]: s for s in load_resolved("2.16.0")["steps"]}
        self.assertEqual(steps["2.13"]["check"]["done_when"], "green")
        self.assertEqual(steps["4.15"]["phase"], 4)
        self.assertNotIn("done_when", steps["4.15"]["check"])
        landed = {k: v for k, v in steps["4.15"]["check"].items()}
        tested = {k: v for k, v in steps["2.13"]["check"].items() if k != "done_when"}
        # the same PR as 2.13, done once it is merged
        self.assertEqual(landed, tested)
        self.assertEqual(steps["4.16"]["phase"], 4)
        patch_ids = [s["id"] for s in load_resolved("2.15.1")["steps"]]
        self.assertNotIn("4.15", patch_ids)
        self.assertNotIn("4.16", patch_ids)


def _check_run(name, conclusion="success"):
    status = "completed" if conclusion else "in_progress"
    return {"name": name, "status": status, "conclusion": conclusion}


def _signal(check_runs, statuses):
    return {"sha": "abc", "check_runs": check_runs, "statuses": statuses}


def _check_step(step_id, check_type, **check):
    return {"id": step_id, "check": {"type": check_type, **check}}


class GithubStepRows(TestCase):
    """Selected GitHub-backed steps of 2.16.0, as configured in steps.yml."""

    PT, TI = "pytorch/pytorch", "pytorch/test-infra"
    CONFIG = {
        "branch": "release/2.16",
        "steps": [
            _check_step(
                "1.6",
                "github_issue_state",
                repo=PT,
                issue="{tracker_issue}",
                expect="exists",
            ),
            _check_step(
                "1.8", "github_ref_exists", repos=[PT], ref="{branch}", kind="branch"
            ),
            _check_step(
                "1.10", "github_ref_exists", repos=[TI], ref="{branch}", kind="branch"
            ),
            _check_step("1.11", "release_only_changes", repo=PT, title_regex="x"),
            _check_step(
                "1.12", "version_bumped", repo=PT, branch="main", path="version.txt"
            ),
            dict(
                _check_step(
                    "2.1",
                    "github_ref_exists",
                    repos=[PT],
                    ref="v{version}-{rc}",
                    kind="tag",
                ),
                rc_scoped=True,
            ),
            _check_step(
                "2.7",
                "github_issue_state",
                repo=PT,
                issue="{validation_issue}",
                expect="exists",
            ),
            _check_step(
                "4.5", "github_ref_exists", repos=[PT], ref="v{version}", kind="tag"
            ),
            _check_step(
                "4.8",
                "github_issue_state",
                repo="googlecolab/colabtools",
                issue="{google_colab_issue}",
                expect="exists",
                after_release_tag=True,
            ),
            _check_step("4.11", "github_release_exists", repo=PT, tag="v{version}"),
            _check_step(
                "5.1",
                "github_issue_state",
                repo=PT,
                issue="{tracker_issue}",
                expect="closed",
            ),
        ],
    }
    TRACKER = {
        "number": 207155,
        "title": "[v.2.16.0] Release Tracker",
        "url": "https://github.com/pytorch/pytorch/issues/207155",
        "state": "open",
    }

    def raw_rows(self, refs=(), releases=None, issues=None, version="2.17.0a0", rcs=()):
        issues = issues if issues is not None else {"{tracker_issue}": self.TRACKER}
        releases = releases or {}
        return github_step_rows(
            "2.16.0",
            self.CONFIG,
            lambda repo, ref, kind: (repo, ref, kind) in refs,
            lambda repo, tag: releases.get((repo, tag)),
            lambda issue, repo: issues.get(issue),
            lambda repo, branch, path: version,
            list(rcs),
            "0" * 40,
            "1-1",
            "https://github.com/pytorch/test-infra/actions/runs/1",
            datetime(2026, 11, 30, tzinfo=timezone.utc),
        )

    def rows(self, **kwargs):
        return {row["step_id"]: row for row in self.raw_rows(**kwargs)}

    CUT = {
        ("pytorch/pytorch", "release/2.16", "branch"),
        ("pytorch/test-infra", "release/2.16", "branch"),
    }

    def test_after_the_cut_the_branches_tracker_and_version_are_done(self):
        rows = self.rows(refs=self.CUT)
        for step in ("1.6", "1.8", "1.10", "1.12"):
            self.assertEqual(rows[step]["status"], "done", step)
        self.assertEqual(
            rows["1.8"]["evidence_url"],
            "https://github.com/pytorch/pytorch/tree/release/2.16",
        )
        self.assertEqual(rows["1.10"]["check_type"], "github_ref_exists")
        # HUD takes the tracker link from this evidence
        self.assertEqual(rows["1.6"]["evidence_url"], self.TRACKER["url"])
        self.assertIn("version.txt on main is 2.17.0a0", rows["1.12"]["evidence_text"])

    def test_only_its_own_check_types_get_rows(self):
        self.assertNotIn("1.11", self.rows(refs=self.CUT))

    def test_before_the_cut_nothing_is_done(self):
        rows = self.rows(issues={}, version="2.16.0a0")
        self.assertEqual(rows["1.8"]["status"], "todo")
        self.assertIn("is not in pytorch/pytorch yet", rows["1.8"]["evidence_text"])
        self.assertEqual(rows["1.6"]["status"], "todo")
        self.assertEqual(rows["1.6"]["evidence_text"], "no tracker issue found yet")
        self.assertEqual(rows["1.12"]["status"], "in_progress")
        self.assertIn("not past 2.16.0 yet", rows["1.12"]["evidence_text"])

    def test_a_closed_tracker_and_validation_issue_stay_created(self):
        # 1.6 / 2.7 expect "exists": closing the issues when the release is over
        # must not undo "created"
        closed = dict(self.TRACKER, state="closed")
        validation = {
            "number": 201644,
            "title": "Release 2.16 validations checklist and cherry-picks",
            "url": "https://github.com/pytorch/pytorch/issues/201644",
            "state": "closed",
        }
        rows = self.rows(
            refs=self.CUT,
            issues={"{tracker_issue}": closed, "{validation_issue}": validation},
        )
        for step in ("1.6", "2.7", "5.1"):
            self.assertEqual(rows[step]["status"], "done", step)
        self.assertEqual(
            rows["1.6"]["evidence_text"], "#207155 [v.2.16.0] Release Tracker is closed"
        )

    def test_the_release_notes_issue_is_read_from_the_steps_repo(self):
        # 2.18 is done once the review issue exists; 3.8 once it is closed
        notes = "meta-pytorch/torch-release-notes"
        config = {
            "branch": "release/2.16",
            "steps": [
                _check_step(
                    step_id,
                    "github_issue_state",
                    repo=notes,
                    issue="{release_notes_issue}",
                    expect=expect,
                )
                for step_id, expect in (("2.18", "exists"), ("3.8", "closed"))
            ],
        }
        issue = {
            "number": 481,
            "title": "[2.16.0] Release notes review",
            "url": f"https://github.com/{notes}/issues/481",
            "state": "open",
        }
        asked = []

        def rows(found):
            return {
                row["step_id"]: row
                for row in github_step_rows(
                    "2.16.0",
                    config,
                    lambda repo, ref, kind: False,
                    lambda repo, tag: None,
                    lambda number, repo: (asked.append((number, repo)), found)[1],
                    lambda repo, branch, path: None,
                    [],
                    "0" * 40,
                    "1-1",
                    "https://github.com/pytorch/test-infra/actions/runs/1",
                    datetime(2026, 12, 9, tzinfo=timezone.utc),
                )
            }

        none = rows(None)
        self.assertEqual([none[s]["status"] for s in ("2.18", "3.8")], ["todo"] * 2)
        self.assertEqual(
            none["3.8"]["evidence_text"], "no release notes issue found yet"
        )
        self.assertEqual(asked[0], ("{release_notes_issue}", notes))
        open_ = rows(issue)
        self.assertEqual(
            [open_[s]["status"] for s in ("2.18", "3.8")], ["done", "in_progress"]
        )
        self.assertEqual(open_["3.8"]["evidence_url"], issue["url"])
        closed = rows(dict(issue, state="closed"))
        self.assertEqual([closed[s]["status"] for s in ("2.18", "3.8")], ["done"] * 2)

    def test_an_open_tracker_is_not_closed_yet(self):
        row = self.rows(refs=self.CUT)["5.1"]
        self.assertEqual(row["status"], "in_progress")
        self.assertIn("is open, not closed yet", row["evidence_text"])
        closed = dict(self.TRACKER, state="closed")
        rows = self.rows(refs=self.CUT, issues={"{tracker_issue}": closed})
        self.assertEqual(rows["5.1"]["status"], "done")

    def test_google_colab_is_not_looked_up_before_the_release_tag(self):
        asked = []
        config = {"branch": "release/2.16", "steps": [self.CONFIG["steps"][8]]}
        rows = github_step_rows(
            "2.16.0",
            config,
            lambda repo, ref, kind: False,
            lambda repo, tag: None,
            lambda issue, repo: asked.append((issue, repo)),
            lambda repo, branch, path: None,
            [],
            "0" * 40,
            "1-1",
            "https://github.com/pytorch/test-infra/actions/runs/1",
            datetime(2026, 12, 9, tzinfo=timezone.utc),
        )
        self.assertEqual(rows, [])
        self.assertEqual(asked, [])

    def test_google_colab_issue_is_collected_after_the_release_tag(self):
        colab = {
            "number": 6191,
            "title": "Upgrading PyTorch v2.15.0 and v2.16.0",
            "url": "https://github.com/googlecolab/colabtools/issues/6191",
            "state": "open",
        }
        rows = self.rows(
            refs={(self.PT, "v2.16.0", "tag")},
            issues={"{tracker_issue}": self.TRACKER, "{google_colab_issue}": colab},
        )
        self.assertEqual(rows["4.8"]["status"], "done")
        self.assertEqual(rows["4.8"]["evidence_url"], colab["url"])

    def test_the_rc_tag_step_is_scoped_to_each_release_candidate(self):
        rows = self.rows(refs=self.CUT)
        self.assertEqual((rows["2.1"]["status"], rows["2.1"]["rc"]), ("todo", ""))
        refs = self.CUT | {("pytorch/pytorch", "v2.16.0-rc2", "tag")}
        row = self.rows(refs=refs, rcs=("rc2",))["2.1"]
        self.assertEqual((row["status"], row["rc"]), ("done", "rc2"))
        self.assertIn("tag v2.16.0-rc2 exists", row["evidence_text"])
        # an unscoped step keeps rc ""
        self.assertEqual(self.rows(refs=refs, rcs=("rc2",))["1.8"]["rc"], "")

    def test_the_rc_tag_step_keeps_each_candidate_history(self):
        rows = self.raw_rows(refs=self.CUT, rcs=("rc1", "rc2", "rc10"))
        self.assertEqual(
            [row["rc"] for row in rows if row["step_id"] == "2.1"],
            ["rc1", "rc2", "rc10"],
        )

    def test_release_candidates_are_sorted_numerically(self):
        refs = [
            {"ref": "refs/tags/v2.16.0-rc10"},
            {"ref": "refs/tags/v2.16.0-rc2"},
            {"ref": "refs/tags/v2.16.0-rc1"},
            {"ref": "refs/tags/v2.16.0-rc1-test"},
        ]
        with patch("analytics.github_analyze.fetch_json", return_value=refs):
            self.assertEqual(
                gh_release_candidates("pytorch/pytorch", "2.16.0"),
                ["rc1", "rc2", "rc10"],
            )

    def test_a_draft_github_release_is_not_published(self):
        draft = {"tag_name": "v2.16.0", "draft": True}
        with patch("analytics.github_analyze.fetch_json", return_value=draft):
            self.assertIsNone(gh_release_for(self.PT, "v2.16.0"))

    def test_the_release_tag_marks_4_5_done(self):
        self.assertEqual(self.rows(refs=self.CUT)["4.5"]["status"], "todo")
        refs = self.CUT | {("pytorch/pytorch", "v2.16.0", "tag")}
        self.assertEqual(self.rows(refs=refs)["4.5"]["status"], "done")

    def test_a_tag_without_a_github_release_leaves_4_11_todo(self):
        refs = self.CUT | {("pytorch/pytorch", "v2.16.0", "tag")}
        row = self.rows(refs=refs)["4.11"]
        self.assertEqual(row["status"], "todo")
        self.assertIn("has not been published", row["evidence_text"])

    def test_a_published_github_release_marks_4_11_done(self):
        published = {
            (self.PT, "v2.16.0"): {
                "tag_name": "v2.16.0",
                "html_url": "https://github.com/pytorch/pytorch/releases/tag/v2.16.0",
                "published_at": "2026-12-17T00:00:00Z",
            }
        }
        row = self.rows(releases=published)["4.11"]
        self.assertEqual(row["status"], "done")
        self.assertEqual(
            row["evidence_url"], published[(self.PT, "v2.16.0")]["html_url"]
        )

    def test_an_unreadable_version_file_is_todo(self):
        row = self.rows(refs=self.CUT, version=None)["1.12"]
        self.assertEqual(row["status"], "todo")


class ReleaseDayTagChecks(TestCase):
    """Steps 4.13 (create_release.yml on the tag) and 4.14 (sdists on the release)."""

    PT = "pytorch/pytorch"
    CREATE_RELEASE = _check_step(
        "4.13",
        "tag_workflow_run",
        repo=PT,
        workflow="create_release.yml",
        tag="v{version}",
        events=["push", "release"],
    )
    SDISTS = _check_step(
        "4.14",
        "github_release_exists",
        repo=PT,
        tag="v{version}",
        assets=["pytorch-v{version}.tar.gz", "torch-{version}.tar.gz"],
    )
    RELEASE = {
        "tag_name": "v2.16.0",
        "html_url": "https://github.com/pytorch/pytorch/releases/tag/v2.16.0",
        "tarball_url": "https://api.github.com/repos/pytorch/pytorch/tarball/v2.16.0",
        "zipball_url": "https://api.github.com/repos/pytorch/pytorch/zipball/v2.16.0",
        "assets": [
            {"name": "pytorch-v2.16.0.tar.gz", "state": "uploaded"},
            {"name": "torch-2.16.0.tar.gz", "state": "uploaded"},
        ],
    }

    def sdist_row(self, published):
        (row,) = github_step_rows(
            "2.16.0",
            {"branch": "release/2.16", "steps": [self.SDISTS]},
            lambda repo, ref, kind: True,
            lambda repo, tag: published,
            lambda issue, repo: None,
            lambda repo, branch, path: None,
            [],
            "0" * 40,
            "1-1",
            "https://github.com/pytorch/test-infra/actions/runs/1",
            datetime(2026, 12, 16, tzinfo=timezone.utc),
        )
        return row

    def wf_run(self, rid, event, conclusion, created="2026-12-16T17:00:00Z", **extra):
        return {
            "id": rid,
            "event": event,
            "status": "completed" if conclusion else "in_progress",
            "conclusion": conclusion,
            "created_at": created,
            "html_url": f"https://github.com/pytorch/pytorch/actions/runs/{rid}",
            **extra,
        }

    def workflow_row(self, runs):
        asked = []
        (row,) = tag_workflow_step_rows(
            "2.16.0",
            {"branch": "release/2.16", "steps": [self.CREATE_RELEASE]},
            lambda repo, workflow, tag: (asked.append((repo, workflow, tag)), runs)[1],
            "0" * 40,
            "1-1",
            "https://github.com/pytorch/test-infra/actions/runs/1",
            datetime(2026, 12, 16, tzinfo=timezone.utc),
        )
        self.assertEqual(asked, [(self.PT, "create_release.yml", "v2.16.0")])
        return row

    def test_a_release_with_both_sdists_marks_4_14_done(self):
        row = self.sdist_row(self.RELEASE)
        self.assertEqual(row["status"], "done")
        self.assertEqual(
            row["evidence_text"],
            "release v2.16.0 has pytorch-v2.16.0.tar.gz, torch-2.16.0.tar.gz and the Source code (zip, tar.gz) archives",  # noqa: B950
        )
        self.assertEqual(row["evidence_url"], self.RELEASE["html_url"])
        self.assertEqual(json.loads(row["details"])["missing"], [])

    def test_a_missing_or_unfinished_sdist_leaves_4_14_in_progress(self):
        partial = dict(
            self.RELEASE,
            assets=[
                {"name": "pytorch-v2.16.0.tar.gz", "state": "uploaded"},
                {"name": "torch-2.16.0.tar.gz", "state": "starter"},
            ],
        )
        row = self.sdist_row(partial)
        self.assertEqual(row["status"], "in_progress")
        self.assertEqual(
            row["evidence_text"], "release v2.16.0 is missing torch-2.16.0.tar.gz"
        )
        self.assertEqual(json.loads(row["details"])["missing"], ["torch-2.16.0.tar.gz"])

    def test_the_source_code_archives_are_required(self):
        row = self.sdist_row(dict(self.RELEASE, assets=[], zipball_url=None))
        self.assertEqual(
            json.loads(row["details"])["missing"],
            ["pytorch-v2.16.0.tar.gz", "torch-2.16.0.tar.gz", "Source code (zip)"],
        )

    def test_without_a_published_release_4_14_is_todo(self):
        row = self.sdist_row(None)
        self.assertEqual(row["status"], "todo")
        self.assertIn("has not been published", row["evidence_text"])

    def test_no_run_on_the_tag_is_todo(self):
        row = self.workflow_row([])
        self.assertEqual(row["status"], "todo")
        self.assertEqual(
            row["evidence_text"],
            "no create_release.yml run on v2.16.0 yet (push, release)",
        )
        self.assertEqual(row["rc"], "")
        self.assertEqual(row["check_type"], "tag_workflow_run")

    def test_the_tag_push_alone_waits_for_the_release_run(self):
        row = self.workflow_row([self.wf_run(1, "push", "success")])
        self.assertEqual(row["status"], "todo")
        self.assertIn("(release)", row["evidence_text"])

    def test_both_runs_green_marks_4_13_done(self):
        row = self.workflow_row(
            [self.wf_run(1, "push", "success"), self.wf_run(2, "release", "success")]
        )
        self.assertEqual(row["status"], "done")
        self.assertEqual(
            row["evidence_text"],
            "create_release.yml on v2.16.0: push run 1 success, release run 2 success",
        )
        self.assertEqual([r["id"] for r in json.loads(row["details"])["runs"]], [1, 2])

    def test_a_failed_release_run_blocks_4_13(self):
        # 2.15.0: the release run failed, and the sdists were uploaded by hand
        row = self.workflow_row(
            [self.wf_run(1, "push", "success"), self.wf_run(2, "release", "failure")]
        )
        self.assertEqual(row["status"], "blocked")
        self.assertEqual(
            row["evidence_url"], "https://github.com/pytorch/pytorch/actions/runs/2"
        )

    def test_a_running_run_is_in_progress(self):
        row = self.workflow_row(
            [self.wf_run(1, "push", "success"), self.wf_run(2, "release", None)]
        )
        self.assertEqual(row["status"], "in_progress")

    def test_the_newest_run_of_an_event_counts_and_cancelled_runs_do_not(self):
        runs = [
            self.wf_run(1, "push", "success"),
            self.wf_run(2, "release", "failure", created="2026-12-16T17:00:00Z"),
            self.wf_run(3, "release", "success", created="2026-12-16T18:00:00Z"),
            self.wf_run(4, "release", "cancelled", created="2026-12-16T19:00:00Z"),
        ]
        row = self.workflow_row(runs)
        self.assertEqual(row["status"], "done")
        self.assertIn("release run 3 success", row["evidence_text"])

    def test_runs_of_other_refs_are_not_the_tags(self):
        page = {
            "workflow_runs": [
                {"id": 1, "head_branch": "v2.16.0"},
                {"id": 2, "head_branch": "v2.16.0-rc1"},
            ]
        }
        with patch("analytics.github_analyze.fetch_json", return_value=page) as fetch:
            runs = gh_tag_workflow_runs(self.PT, "create_release.yml", "v2.16.0")
        self.assertEqual([run["id"] for run in runs], [1])
        url, params = fetch.call_args.args
        self.assertEqual(
            url,
            "https://api.github.com/repos/pytorch/pytorch/actions/workflows/create_release.yml/runs",
        )
        self.assertEqual(params["branch"], "v2.16.0")


class GithubAnalyzeCli(TestCase):
    def args(self, **overrides):
        values = {
            "remote": "origin",
            "repo_path": "/tmp/test-infra",
            "in_flight": False,
            "analyze_stacks": False,
            "analyze_missing_reverts_from_branch": False,
            "write_to_clickhouse": False,
            "release": None,
            "release_only_changes": False,
            "release_test_pr": False,
            "missing_in_branch": False,
            "missing_in_release": False,
            "milestone_id": "1",
            "branch": None,
            "minor_release": None,
            "date": None,
            "issue_num": None,
            "analyze_reverts": False,
            "contributor_stats": False,
            "print_reverts": False,
            "github_issue_state": False,
        }
        values.update(overrides)
        return SimpleNamespace(**values)

    def test_release_dry_run_does_not_require_a_local_checkout(self):
        config = {"branch": "release/2.15", "steps": []}
        with (
            patch.object(
                github_analyze,
                "parse_arguments",
                return_value=self.args(release="2.15.0"),
            ),
            patch("torchci.release_portal_config.load_resolved", return_value=config),
            patch.object(github_analyze, "record_github_steps") as record,
            patch.object(github_analyze, "github_repo") as repo,
        ):
            github_analyze.main()
        repo.assert_not_called()
        record.assert_called_once_with("2.15.0", config, False)


class RecentlyShippedGithubSteps(TestCase):
    def test_closed_milestones_only_record_ref_and_issue_steps(self):
        config = {"branch": "release/2.15", "steps": []}
        with (
            patch.object(github_analyze, "gh_get_milestones", return_value=[]),
            patch.object(github_analyze, "releases_in_flight", return_value=[]),
            patch.object(github_analyze, "releases_just_shipped", return_value=[]),
            patch.object(
                github_analyze, "recently_shipped_releases", return_value=["2.15.0"]
            ),
            patch(
                "torchci.release_portal_config.load_resolved", return_value=config
            ) as load,
            patch.object(github_analyze, "record_github_steps") as record,
        ):
            self.assertTrue(
                github_analyze.analyze_releases_in_flight(MagicMock(), False)
            )
        load.assert_called_once_with("2.15.0")
        record.assert_called_once_with(
            "2.15.0", config, False, SHIPPED_GITHUB_STEP_CHECK_TYPES
        )
        self.assertIn("tag_workflow_run", SHIPPED_GITHUB_STEP_CHECK_TYPES)


class FinishedReleases(TestCase):
    CONFIG = {
        "release": "2.15.1",
        "branch": "release/2.15",
        "phases": [{"id": 1}, {"id": 2}, {"id": 4}, {"id": 5}],
        "steps": [
            {
                "id": "1.15",
                "phase": 1,
                "cancels_release": True,
                "informational": True,
                "check": {"type": "dev_discuss_post"},
            },
            {
                "id": "2.1",
                "phase": 2,
                "rc_scoped": True,
                "check": {
                    "type": "github_ref_exists",
                    "kind": "tag",
                    "ref": "v{version}-{rc}",
                },
            },
            {
                "id": "2.10",
                "phase": 2,
                "informational": True,
                "check": {"type": "manual_link"},
            },
            {
                "id": "4.5",
                "phase": 4,
                "check": {
                    "type": "github_ref_exists",
                    "kind": "tag",
                    "ref": "v{version}",
                },
            },
            {
                "id": "4.8",
                "phase": 4,
                "informational": True,
                "check": {"type": "manual_link"},
            },
            {"id": "5.1", "phase": 5, "check": {"type": "github_issue_state"}},
        ],
    }

    def outcome(self, states):
        return github_analyze.release_outcome(self.CONFIG, states)

    def test_a_release_in_progress_is_not_over(self):
        self.assertIsNone(self.outcome({}))
        self.assertIsNone(self.outcome({("2.1", "rc1"): "done", ("5.1", ""): "done"}))

    def test_a_done_cancellation_step_cancels_it(self):
        self.assertEqual(self.outcome({("1.15", ""): "done"}), "Cancelled")
        self.assertIsNone(self.outcome({("1.15", ""): "todo"}))

    def test_the_tag_and_every_release_day_and_later_step_release_it(self):
        # Steps before the tag's phase (2.1) and information steps (4.8) do not count.
        self.assertEqual(
            self.outcome({("4.5", ""): "done", ("5.1", ""): "done"}), "Released"
        )

    def test_a_release_day_or_later_step_left_keeps_it_in_flight(self):
        self.assertIsNone(self.outcome({("4.5", ""): "done"}))
        self.assertIsNone(self.outcome({("4.5", ""): "done", ("5.1", ""): "todo"}))

    def test_a_step_whose_window_closes_at_ga_does_not_count(self):
        config = {
            **self.CONFIG,
            "steps": [
                {**s, "window": {"closes": "ga"}} if s["id"] == "5.1" else s
                for s in self.CONFIG["steps"]
            ],
        }
        self.assertEqual(
            github_analyze.release_outcome(config, {("4.5", ""): "done"}), "Released"
        )

    def test_every_counted_step_done_at_the_newest_rc_is_done(self):
        config = {
            **self.CONFIG,
            "steps": [s for s in self.CONFIG["steps"] if s["id"] != "4.5"],
        }
        states = {("2.1", "rc2"): "done", ("2.1", "rc10"): "todo", ("5.1", ""): "done"}
        self.assertIsNone(github_analyze.release_outcome(config, states))
        states[("2.1", "rc10")] = "done"
        self.assertEqual(github_analyze.release_outcome(config, states), "Done")

    def test_without_clickhouse_nothing_is_finished(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(github_analyze.finished_releases(["2.15.0"]), {})

    def test_an_unreadable_state_keeps_the_release_scanned(self):
        with (
            patch.dict(os.environ, {"CLICKHOUSE_ENDPOINT": "clickhouse"}),
            patch(
                "torchci.release_portal_config.load_resolved", return_value=self.CONFIG
            ),
            patch.object(
                github_analyze, "release_step_states", side_effect=OSError("down")
            ),
        ):
            self.assertEqual(github_analyze.finished_releases(["2.15.0"]), {})

    def test_finished_releases_are_not_scanned(self):
        states = {
            "2.15.0": {("4.5", ""): "done", ("5.1", ""): "done"},
            "2.15.1": {("1.15", ""): "done"},
            # tagged, but its tracker is still open: not over, so it is scanned
            "2.16.0": {("4.5", ""): "done", ("5.1", ""): "todo"},
        }
        with (
            patch.dict(os.environ, {"CLICKHOUSE_ENDPOINT": "clickhouse"}),
            patch.object(
                github_analyze,
                "gh_get_milestones",
                return_value=[{"title": "2.16.0", "number": 71}],
            ),
            patch.object(
                github_analyze, "releases_in_flight", return_value=["2.16.0", "2.15.1"]
            ),
            patch.object(
                github_analyze, "releases_just_shipped", return_value=["2.15.0"]
            ),
            patch.object(
                github_analyze, "recently_shipped_releases", return_value=["2.15.0"]
            ),
            patch(
                "torchci.release_portal_config.load_resolved", return_value=self.CONFIG
            ),
            patch.object(
                github_analyze,
                "release_step_states",
                side_effect=lambda release: states.get(release, {}),
            ),
            patch.object(github_analyze, "record_milestone_steps") as milestone,
            patch.object(github_analyze, "record_github_steps") as record,
        ):
            repo = MagicMock()
            repo.ref_exists.return_value = False
            self.assertTrue(github_analyze.analyze_releases_in_flight(repo, False))
        self.assertEqual([c.args[1] for c in milestone.call_args_list], ["2.16.0"])
        self.assertEqual([c.args[0] for c in record.call_args_list], ["2.16.0"])

    def test_pending_post_tag_information_step_keeps_release_scanned(self):
        config = {
            **self.CONFIG,
            "steps": [
                {
                    **step,
                    "check": {
                        "type": "github_issue_state",
                        "after_release_tag": True,
                    },
                }
                if step["id"] == "4.8"
                else step
                for step in self.CONFIG["steps"]
            ],
        }
        states = {("4.5", ""): "done", ("5.1", ""): "done"}
        with (
            patch.dict(os.environ, {"CLICKHOUSE_ENDPOINT": "clickhouse"}),
            patch("torchci.release_portal_config.load_resolved", return_value=config),
            patch.object(github_analyze, "release_step_states", return_value=states),
        ):
            self.assertEqual(github_analyze.finished_releases(["2.15.0"]), {})
            states[("4.8", "")] = "done"
            self.assertEqual(
                github_analyze.finished_releases(["2.15.0"]),
                {"2.15.0": "Released"},
            )

    def test_the_other_collectors_skip_finished_releases(self):
        import analytics.dev_discuss_scan as dev_discuss_scan

        def github_get(path, allow_404=False):
            if "milestones" in path:
                return [{"title": "2.16.0"}, {"title": "2.15.1"}]
            return None  # no v2.16.0 or v2.15.1 tag

        version = MagicMock()
        version.__enter__.return_value.read.return_value = b"2.17.0a0"
        with (
            patch.object(dev_discuss_scan, "urlopen", return_value=version),
            patch.object(dev_discuss_scan, "github_get", github_get),
            patch.object(
                dev_discuss_scan,
                "finished_releases",
                return_value={"2.15.1": "Cancelled"},
            ) as finished,
        ):
            self.assertEqual(dev_discuss_scan.releases_in_flight(), ["2.16.0"])
        finished.assert_called_once_with(["2.16.0", "2.15.1"])

    def test_a_tagged_release_with_a_config_stays_in_flight_until_it_is_over(self):
        import analytics.dev_discuss_scan as dev_discuss_scan

        def github_get(path, allow_404=False):
            if "milestones" in path:
                return [{"title": "2.16.0"}, {"title": "2.15.0"}, {"title": "2.14.1"}]
            return {"ref": path}  # every tag exists

        version = MagicMock()
        version.__enter__.return_value.read.return_value = b"2.17.0a0"
        with (
            patch.object(dev_discuss_scan, "urlopen", return_value=version),
            patch.object(dev_discuss_scan, "github_get", github_get),
            patch.object(
                dev_discuss_scan,
                "finished_releases",
                return_value={"2.15.0": "Released"},
            ) as finished,
        ):
            # 2.16.0 is tagged but not over; 2.14.1 has no release config
            self.assertEqual(dev_discuss_scan.releases_in_flight(), ["2.16.0"])
        finished.assert_called_once_with(["2.16.0", "2.15.0"])


if __name__ == "__main__":
    main()
