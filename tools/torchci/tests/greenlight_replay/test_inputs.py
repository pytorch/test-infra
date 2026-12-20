"""Tests for rebuilding one pull request's reviewer inputs.

``_run`` is the module's only process spawn and ``_gh_version`` its only environment
probe; every test of the module patches one or both, so none shells out or reaches
GitHub. ``DiffStepBaseRefTest`` runs the workflow's own diff step, against a fake ``gh``.

The comment cases carry the corpus defect they exist to keep: ``vercel`` is an App
whose GraphQL login has no ``[bot]`` suffix, so CI's glob lets it through. The
expectation below is that it still does. This harness reproduces the reviewer's
inputs rather than correcting them, and a "fixed" filter would make every replay
differ from the run it claims to reproduce.
"""

import dataclasses
import json
import os
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from torchci.greenlight_replay import (
    inputs as inputs_mod,
    policy_declines,
    workflow as workflow_mod,
)
from torchci.greenlight_replay.inputs import build_inputs
from torchci.greenlight_replay.policy import GIT_REF_PATTERN, Policy


RUN_SEAM = "_run"
GH_VERSION_SEAM = "_gh_version"

REPO = "pytorch/pytorch"
PR_NUMBER = 193118
HEAD_SHA = "a" * 40
BASE_SHA = "c" * 40
GHSTACK_BASE_REF = "gh/jeanschmidt/42/base"

CUTOFF = datetime(2026, 9, 1, 12, 0, 0)
BEFORE = "2026-08-30T10:00:00Z"
AFTER = "2026-09-02T10:00:00Z"

DIFF = b"diff --git a/a.py b/a.py\n+one\n-two\n"

SHIPPED_HOOKS = Path(__file__).resolve().parents[4] / ".claude/hooks/greenlight"


def completed(stdout=b"", returncode=0, stderr=b""):
    return subprocess.CompletedProcess(
        args=["gh"], returncode=returncode, stdout=stdout, stderr=stderr
    )


def comment(login, created_at=BEFORE, body="hello"):
    return {"author": {"login": login}, "body": body, "createdAt": created_at}


def pr_payload(comments=()):
    return {
        "number": PR_NUMBER,
        "title": "Fix the thing",
        "body": "Fixes it.",
        "comments": list(comments),
    }


def make_policy(max_diff_lines=2000, max_diff_bytes=500000) -> Policy:
    return Policy(
        root=Path("/nonexistent"),
        prompt_template="",
        max_diff_lines=max_diff_lines,
        max_diff_bytes=max_diff_bytes,
        review_budget_minutes=(20, 25, 33),
        too_large_verdict={
            "status": "NO_LAND",
            "reason": "scope_too_large",
            "message": "-",
        },
        schema_path=Path("/nonexistent/schema.json"),
        sanitize_script=Path("/nonexistent/sanitize.sh"),
        hooks_dir=Path("/nonexistent/hooks"),
        model="global.anthropic.claude-opus-5",
        effort="high",
        tools="Read,Glob,Grep,Write",
    )


class FakeGh:
    """A ``_run`` stand-in that answers the commands this module issues.

    GraphQL is routed apart from the REST diff. The body read-back queries it for a
    ghstack PR under every policy; these payloads carry no ``headRefName``, so nothing
    here asks, and a query is a failure by default. ``test_stack`` answers them.
    """

    def __init__(self, diff=DIFF, payload=None, pr_returncode=0) -> None:
        self.diff = diff
        self.payload = pr_payload() if payload is None else payload
        self.pr_returncode = pr_returncode
        self.calls: list[list[str]] = []

    def __call__(self, argv):
        self.calls.append(list(argv))
        if argv[:3] == ["gh", "api", "graphql"]:
            return self.graphql(argv)
        if argv[:2] == ["gh", "api"]:
            return completed(self.diff)
        if argv[:3] == ["gh", "pr", "view"]:
            if self.pr_returncode:
                return completed(b"", self.pr_returncode, b"no such pull request")
            return completed(json.dumps(self.payload).encode("utf-8"))
        raise AssertionError(f"unexpected command: {argv}")

    def graphql(self, argv):
        raise AssertionError(f"unexpected GraphQL query: {argv}")

    def call_matching(self, prefix):
        return next(call for call in self.calls if call[: len(prefix)] == prefix)


class InputsTestCase(unittest.TestCase):
    def setUp(self):
        inputs_mod._gh_version.cache_clear()
        self.addCleanup(inputs_mod._gh_version.cache_clear)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.run_dir = Path(self._tmp.name) / "run"

    def build(
        self,
        gh,
        policy=None,
        base_ref=GHSTACK_BASE_REF,
        cutoff=CUTOFF,
        gh_version=(2, 93, 0),
        policy_missing=False,
        tree_declines=True,
        base_sha="",
    ):
        with mock.patch.object(inputs_mod, RUN_SEAM, side_effect=gh), mock.patch.object(
            inputs_mod, GH_VERSION_SEAM, return_value=gh_version
        ):
            return build_inputs(
                REPO,
                PR_NUMBER,
                base_ref,
                HEAD_SHA,
                cutoff,
                self.run_dir,
                policy or make_policy(),
                tree_declines=tree_declines,
                policy_missing=policy_missing,
                base_sha=base_sha,
            )

    def build_logging(self, level, gh, **kwargs):
        """``build`` for the paths that degrade, asserting they say so as they do.

        ``assertLogs`` also keeps the expected traceback out of the test output, so a
        run that prints one is reporting a real fault rather than a covered case.
        """
        with self.assertLogs(inputs_mod.logger, level):
            return self.build(gh, **kwargs)


class DiffFetchTest(InputsTestCase):
    """The reviewed change is the PR's own diff, against its own base ref."""

    def test_the_compare_uses_the_base_ref_rather_than_the_default_branch(self):
        gh = FakeGh()
        self.build(gh)
        endpoint = gh.call_matching(["gh", "api"])[-1]
        self.assertEqual(
            endpoint, f"repos/{REPO}/compare/{GHSTACK_BASE_REF}...{HEAD_SHA}"
        )

    def test_the_endpoint_is_rooted_at_repos_so_gh_cannot_be_sent_elsewhere(self):
        gh = FakeGh()
        self.build(gh)
        self.assertTrue(gh.call_matching(["gh", "api"])[-1].startswith("repos/"))

    def test_the_diff_accept_header_is_sent(self):
        gh = FakeGh()
        self.build(gh)
        call = gh.call_matching(["gh", "api"])
        self.assertIn("application/vnd.github.diff", call[call.index("-H") + 1])

    def test_the_diff_is_written_verbatim_under_the_ci_basename(self):
        gh = FakeGh()
        result = self.build(gh)
        self.assertEqual(result.diff_path.name, inputs_mod.DIFF_FILENAME)
        self.assertEqual(result.diff_path.read_bytes(), DIFF)

    def test_a_base_ref_carrying_parent_traversal_is_refused(self):
        with self.assertRaises(ValueError):
            self.build(FakeGh(), base_ref="../../../etc/passwd")

    def test_a_failed_diff_fetch_raises_rather_than_writing_an_empty_diff(self):
        def failing(argv):
            return completed(b"", 1, b"HTTP 404")

        with self.assertRaises(RuntimeError) as caught:
            self.build(failing)
        self.assertIn("404", str(caught.exception))


class MergeCommitLandingTest(InputsTestCase):
    """A PR landed through "Create a merge commit" has an empty compare against its
    base ref once its head is an ancestor of it; its base SHA still yields the diff."""

    def merged_gh(self, from_base_sha=DIFF):
        gh = FakeGh()
        answers = {
            f"repos/{REPO}/compare/main...{HEAD_SHA}": b"",
            f"repos/{REPO}/compare/{BASE_SHA}...{HEAD_SHA}": from_base_sha,
        }

        def answer(argv):
            if argv[:2] == ["gh", "api"] and argv[-1] in answers:
                gh.calls.append(list(argv))
                return completed(answers[argv[-1]])
            return gh(argv)

        return gh, answer

    def test_the_base_sha_reaches_the_compare_when_the_base_ref_yields_nothing(self):
        gh, answer = self.merged_gh()
        result = self.build(answer, base_ref="main", base_sha=BASE_SHA)
        self.assertEqual(result.diff_path.read_bytes(), DIFF)
        compares = [call[-1] for call in gh.calls if call[:2] == ["gh", "api"]]
        self.assertEqual(
            compares,
            [
                f"repos/{REPO}/compare/main...{HEAD_SHA}",
                f"repos/{REPO}/compare/{BASE_SHA}...{HEAD_SHA}",
            ],
        )
        self.assertTrue(GIT_REF_PATTERN.fullmatch(BASE_SHA))

    def test_an_empty_diff_from_both_writes_nothing_and_raises(self):
        _, answer = self.merged_gh(from_base_sha=b"")
        with self.assertRaises(RuntimeError):
            self.build(answer, base_ref="main", base_sha=BASE_SHA)
        self.assertFalse((self.run_dir / inputs_mod.DIFF_FILENAME).exists())

    def test_an_empty_diff_without_a_base_sha_raises(self):
        _, answer = self.merged_gh()
        with self.assertRaises(RuntimeError):
            self.build(answer, base_ref="main")


class EscapeSequenceFlagTest(InputsTestCase):
    """The gh escape-sequence flag is passed only to a gh that has it."""

    def test_gh_2_93_0_does_not_receive_the_flag(self):
        gh = FakeGh()
        self.build(gh, gh_version=(2, 93, 0))
        self.assertNotIn(
            inputs_mod.ESCAPE_SEQUENCE_FLAG, gh.call_matching(["gh", "api"])
        )

    def test_gh_2_96_9_does_not_receive_the_flag(self):
        gh = FakeGh()
        self.build(gh, gh_version=(2, 96, 9))
        self.assertNotIn(
            inputs_mod.ESCAPE_SEQUENCE_FLAG, gh.call_matching(["gh", "api"])
        )

    def test_gh_2_97_0_receives_the_flag(self):
        gh = FakeGh()
        self.build(gh, gh_version=(2, 97, 0))
        self.assertIn(inputs_mod.ESCAPE_SEQUENCE_FLAG, gh.call_matching(["gh", "api"]))

    def test_gh_3_0_0_receives_the_flag(self):
        gh = FakeGh()
        self.build(gh, gh_version=(3, 0, 0))
        self.assertIn(inputs_mod.ESCAPE_SEQUENCE_FLAG, gh.call_matching(["gh", "api"]))

    def test_an_unreadable_gh_version_omits_the_flag(self):
        gh = FakeGh()
        self.build_logging("WARNING", gh, gh_version=None)
        self.assertNotIn(
            inputs_mod.ESCAPE_SEQUENCE_FLAG, gh.call_matching(["gh", "api"])
        )

    def test_the_version_is_parsed_out_of_ghs_banner(self):
        banner = b"gh version 2.93.0 (2026-05-27)\nhttps://github.com/cli/cli\n"
        with mock.patch.object(inputs_mod, RUN_SEAM, return_value=completed(banner)):
            self.assertEqual(inputs_mod._gh_version(), (2, 93, 0))

    def test_a_gh_that_will_not_run_reports_no_version(self):
        with mock.patch.object(inputs_mod, RUN_SEAM, return_value=completed(b"", 127)):
            self.assertIsNone(inputs_mod._gh_version())


class SizeGateTest(InputsTestCase):
    """The gate matches the workflow's comparison, including wc's line semantics."""

    def test_a_diff_inside_both_caps_is_not_too_large(self):
        result = self.build(FakeGh(), policy=make_policy(2000, 500000))
        self.assertFalse(result.too_large)

    def test_a_cap_equal_to_the_measurement_is_not_a_breach(self):
        result = self.build(FakeGh(), policy=make_policy(3, len(DIFF)))
        self.assertEqual((result.diff_lines, result.diff_bytes), (3, len(DIFF)))
        self.assertFalse(result.too_large)

    def test_one_line_over_the_line_cap_is_a_breach(self):
        result = self.build(FakeGh(), policy=make_policy(2, 500000))
        self.assertTrue(result.too_large)

    def test_one_byte_over_the_byte_cap_is_a_breach(self):
        result = self.build(FakeGh(), policy=make_policy(2000, len(DIFF) - 1))
        self.assertTrue(result.too_large)

    def test_an_unterminated_final_line_is_not_counted_as_wc_would_not(self):
        gh = FakeGh(diff=b"one\ntwo\nthree")
        result = self.build(gh)
        self.assertEqual(result.diff_lines, 2)
        self.assertEqual(result.diff_bytes, 13)


class FileCapTest(InputsTestCase):
    """The file cap counts the diff's file headers, as the workflow's grep does."""

    def test_one_file_over_the_file_cap_is_a_breach(self):
        two_files = DIFF + b"diff --git a/b.py b/b.py\n+three\n"
        for cap, too_large in ((2, False), (1, True)):
            with self.subTest(cap=cap):
                policy = dataclasses.replace(make_policy(), max_diff_files=cap)
                result = self.build(FakeGh(diff=two_files), policy=policy)
                self.assertEqual(result.too_large, too_large)

    def test_a_policy_without_a_file_cap_declines_on_lines_and_bytes_alone(self):
        many = b"".join(b"diff --git a/%d b/%d\n" % (n, n) for n in range(300))
        self.assertFalse(self.build(FakeGh(diff=many)).too_large)


class DeterministicDeclineTest(InputsTestCase):
    """A repo-aware tree's self-change and no-policy declines, in the workflow's order,
    with nothing read for the stack of a pull request no model will review."""

    TOUCHING = (
        b"diff --git a/.github/greenlight/SKILL.md b/.github/greenlight/SKILL.md\n"
    )

    def setUp(self):
        super().setUp()
        self.read_back = mock.MagicMock(return_value=(None, None))
        patched = mock.patch.object(inputs_mod, "read_back", self.read_back)
        patched.start()
        self.addCleanup(patched.stop)

    def repo_aware(self, **caps):
        return dataclasses.replace(
            make_policy(**caps),
            root=Path(self._tmp.name),
            repo_aware=True,
            stage_policy_script=SHIPPED_HOOKS / policy_declines.STAGE_POLICY_FILENAME,
            no_policy_verdict={
                "status": "NO_LAND",
                "reason": "review_error",
                "message": "-",
            },
        )

    def test_a_change_to_the_greenlight_directory_gets_the_self_change_verdict(self):
        for missing in (False, True):
            with self.subTest(policy_missing=missing):
                result = self.build(
                    FakeGh(diff=self.TOUCHING),
                    policy=self.repo_aware(),
                    policy_missing=missing,
                )
                self.assertFalse(result.too_large)
                self.assertEqual(
                    result.canned_verdict, policy_declines.SELF_CHANGE_VERDICT
                )
        self.read_back.assert_not_called()

    def test_a_missing_policy_gets_the_trees_no_policy_verdict(self):
        policy = self.repo_aware()
        result = self.build(FakeGh(), policy=policy, policy_missing=True)
        self.assertEqual(result.canned_verdict, policy.no_policy_verdict)
        self.read_back.assert_not_called()
        self.assertIsNotNone(result.metadata_path)

    def test_the_size_gate_declines_first(self):
        result = self.build(
            FakeGh(diff=self.TOUCHING),
            policy=self.repo_aware(max_diff_lines=0),
            policy_missing=True,
        )
        self.assertTrue(result.too_large)
        self.assertIsNone(result.canned_verdict)

    def test_anything_else_is_reviewed_with_its_stack(self):
        result = self.build(FakeGh(), policy=self.repo_aware())
        self.assertIsNone(result.canned_verdict)
        self.read_back.assert_called_once()

    def test_without_tree_declines_the_trees_script_never_runs(self):
        marker = Path(self._tmp.name) / "ran"
        script = Path(self._tmp.name) / policy_declines.STAGE_POLICY_FILENAME
        script.write_text(
            f"import pathlib\npathlib.Path({str(marker)!r}).touch()\nprint('true')\n",
            encoding="utf-8",
        )
        policy = dataclasses.replace(self.repo_aware(), stage_policy_script=script)
        result = self.build(
            FakeGh(diff=self.TOUCHING),
            policy=policy,
            policy_missing=True,
            tree_declines=False,
        )
        self.assertFalse(marker.exists())
        self.assertIsNone(result.canned_verdict)
        self.read_back.assert_called_once()
        result = self.build(FakeGh(diff=self.TOUCHING), policy=policy)
        self.assertTrue(marker.exists())
        self.assertEqual(result.canned_verdict, policy_declines.SELF_CHANGE_VERDICT)

    def test_without_tree_declines_the_size_gate_still_declines(self):
        result = self.build(
            FakeGh(), policy=self.repo_aware(max_diff_lines=0), tree_declines=False
        )
        self.assertTrue(result.too_large)
        self.read_back.assert_not_called()

    def test_a_legacy_tree_declines_neither(self):
        result = self.build(
            FakeGh(diff=self.TOUCHING), policy=make_policy(), policy_missing=True
        )
        self.assertIsNone(result.canned_verdict)
        self.read_back.assert_called_once()


class CommentFilterTest(InputsTestCase):
    """Only human comments the replayed verdict could have seen reach the model."""

    def metadata(self, comments, cutoff=CUTOFF, dropped_unreadably=False):
        gh = FakeGh(payload=pr_payload(comments))
        if dropped_unreadably:
            result = self.build_logging("WARNING", gh, cutoff=cutoff)
        else:
            result = self.build(gh, cutoff=cutoff)
        self.assertIsNotNone(result.metadata_path)
        return json.loads(result.metadata_path.read_text(encoding="utf-8"))

    def test_a_comment_created_after_the_verdict_is_dropped(self):
        document = self.metadata([comment("alice", AFTER)])
        self.assertEqual(document["comments"], [])

    def test_a_comment_created_before_the_verdict_is_kept(self):
        document = self.metadata([comment("alice", BEFORE)])
        self.assertEqual([c["author"] for c in document["comments"]], ["alice"])

    def test_a_comment_created_at_the_verdict_instant_is_dropped(self):
        exact = "2026-09-01T12:00:00Z"
        self.assertEqual(self.metadata([comment("alice", exact)])["comments"], [])

    def test_an_aware_cutoff_is_compared_in_utc(self):
        cutoff = datetime(2026, 9, 1, 5, 0, 0, tzinfo=timezone(timedelta(hours=-7)))
        document = self.metadata([comment("alice", "2026-09-01T11:59:00Z")], cutoff)
        self.assertEqual([c["author"] for c in document["comments"]], ["alice"])

    def test_a_comment_with_an_unparseable_timestamp_is_dropped(self):
        document = self.metadata(
            [comment("alice", "last tuesday")], dropped_unreadably=True
        )
        self.assertEqual(document["comments"], [])

    def test_a_comment_with_no_timestamp_is_dropped(self):
        stripped = comment("alice")
        del stripped["createdAt"]
        document = self.metadata([stripped], dropped_unreadably=True)
        self.assertEqual(document["comments"], [])

    def test_the_bot_suffix_is_excluded_case_insensitively(self):
        authors = [comment("pytorchgreenlight[bot]"), comment("Dependabot[Bot]")]
        self.assertEqual(self.metadata(authors)["comments"], [])

    def test_the_two_named_bots_are_excluded(self):
        authors = [comment("pytorchmergebot"), comment("facebook-github-bot")]
        self.assertEqual(self.metadata(authors)["comments"], [])

    def test_a_graphql_shaped_app_login_still_reaches_the_model_as_ci_lets_it(self):
        document = self.metadata([comment("vercel")])
        self.assertEqual([c["author"] for c in document["comments"]], ["vercel"])

    def test_the_author_keeps_its_original_case(self):
        document = self.metadata([comment("AlbanD")])
        self.assertEqual(document["comments"][0]["author"], "AlbanD")

    def test_a_comment_with_no_author_object_is_kept_as_an_empty_login(self):
        anonymous = {"body": "ghost", "createdAt": BEFORE}
        self.assertEqual(self.metadata([anonymous])["comments"][0]["author"], "")


class TimestampSuffixTest(unittest.TestCase):
    """GitHub's Z suffix must parse on interpreters older than 3.11 too."""

    def test_a_trailing_z_becomes_an_explicit_utc_offset(self):
        self.assertEqual(
            inputs_mod._normalize_utc_suffix("2026-09-17T22:17:04Z"),
            "2026-09-17T22:17:04+00:00",
        )

    def test_a_lowercase_z_is_handled_too(self):
        self.assertTrue(
            inputs_mod._normalize_utc_suffix("2026-09-17T22:17:04z").endswith("+00:00")
        )

    def test_an_explicit_offset_is_left_alone(self):
        text = "2026-09-17T22:17:04-07:00"
        self.assertEqual(inputs_mod._normalize_utc_suffix(text), text)

    def test_the_normalized_form_is_what_the_filter_parses(self):
        # Belt and braces for the 3.10 case we cannot reproduce on this interpreter:
        # the filter must keep an old comment even when fromisoformat cannot read "Z".
        self.assertTrue(inputs_mod._predates("2026-08-30T10:00:00Z", CUTOFF))
        self.assertFalse(inputs_mod._predates("2026-09-02T10:00:00Z", CUTOFF))


class MetadataDocumentTest(InputsTestCase):
    """The document is the workflow's jq shape, pinned to the judged commit."""

    def test_the_keys_are_the_jq_keys_in_the_jq_order(self):
        gh = FakeGh(payload=pr_payload([comment("alice")]))
        result = self.build(gh)
        document = json.loads(result.metadata_path.read_text(encoding="utf-8"))
        self.assertEqual(
            list(document), ["number", "title", "body", "head_sha", "comments"]
        )
        self.assertEqual(list(document["comments"][0]), ["author", "body", "createdAt"])

    def test_the_head_sha_is_the_judged_commit_not_the_prs_current_head(self):
        gh = FakeGh(payload=dict(pr_payload(), head_sha="f" * 40))
        result = self.build(gh)
        document = json.loads(result.metadata_path.read_text(encoding="utf-8"))
        self.assertEqual(document["head_sha"], HEAD_SHA)

    def test_the_file_lands_under_the_ci_basename(self):
        result = self.build(FakeGh())
        self.assertEqual(result.metadata_path.name, inputs_mod.METADATA_FILENAME)

    def test_non_ascii_bodies_survive_as_utf_8(self):
        gh = FakeGh(payload=pr_payload([comment("alice", body="fix the em—dash")]))
        result = self.build(gh)
        raw = result.metadata_path.read_text(encoding="utf-8")
        self.assertIn("em—dash", raw)


class MetadataFailureTest(InputsTestCase):
    """Metadata is optional context; losing it must not lose the review."""

    def test_a_failed_gh_pr_view_yields_no_metadata_path_and_no_exception(self):
        result = self.build_logging("ERROR", FakeGh(pr_returncode=1))
        self.assertIsNone(result.metadata_path)

    def test_the_diff_is_still_written_when_metadata_fails(self):
        result = self.build_logging("ERROR", FakeGh(pr_returncode=1))
        self.assertEqual(result.diff_path.read_bytes(), DIFF)

    def test_unparseable_metadata_json_yields_no_metadata_path(self):
        def gh(argv):
            if argv[:2] == ["gh", "api"]:
                return completed(DIFF)
            return completed(b"not json at all")

        self.assertIsNone(self.build_logging("ERROR", gh).metadata_path)

    def test_a_metadata_payload_that_is_not_an_object_yields_no_metadata_path(self):
        def gh(argv):
            if argv[:2] == ["gh", "api"]:
                return completed(DIFF)
            return completed(b"[]")

        self.assertIsNone(self.build_logging("ERROR", gh).metadata_path)


if __name__ == "__main__":
    unittest.main()


REPO_ROOT = Path(__file__).resolve().parents[4]
DIFF_STEP = "Produce PR diff pinned to head_sha"
CI_DIFF_PATH = "/tmp/greenlight-pr.diff"

# `gh pr view` prints $BASE_REF; `gh api` appends its endpoint, its last argument, to
# $GH_CALLS and prints a diff.
FAKE_GH = r"""#!/usr/bin/env bash
if [ "$1" = pr ]; then
  printf '%s\n' "$BASE_REF"
  exit 0
fi
printf '%s\n' "${@: -1}" >>"$GH_CALLS"
printf 'diff --git a/a.py b/a.py\n'
"""


class DiffStepBaseRefTest(unittest.TestCase):
    """The workflow's diff step lets a base branch name into its compare URL only when
    ``GIT_REF_PATTERN`` accepts it, the rule ``_fetch_diff`` applies to the same base.

    The step's own script runs under ``bash -e``, a runner's default for a ``run:``,
    against a fake ``gh``; its one change is ``/tmp/greenlight-pr.diff`` moved into a
    temp directory.
    """

    ACCEPTED = (
        "main",
        "release/2.10",
        "gh/alice/7/base",
        "ezyang/dmz/bool-masks-in-index-tests",
    )
    REFUSED = (
        "",
        "issue#58739",
        "main%2E%2E%2E" + "b" * 40 + "#",
        "a..b",
        "-x",
        ".x",
        "pr/\u0663",
        "pr/\uff13",
        "caf\u00e9",
        "a b",
        "a\tb",
        "a\nb",
    )
    # [0-9] matches the Arabic-Indic and full-width digits above in a UTF-8 locale.
    LOCALES = ("C", "C.UTF-8", "en_US.UTF-8")

    @classmethod
    def setUpClass(cls):
        document = workflow_mod.load(REPO_ROOT / workflow_mod.WORKFLOW_RELPATH)
        steps = workflow_mod._steps(document)
        (step,) = [step for step in steps if step.get("name") == DIFF_STEP]
        cls.script = step["run"]

    def run_step(self, base_ref, locale="C.UTF-8"):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            gh = root / "gh"
            gh.write_text(FAKE_GH)
            gh.chmod(0o755)
            calls = root / "calls"
            outputs = root / "github_output"
            script = self.script.replace(CI_DIFF_PATH, str(root / "pr.diff"))
            completed_run = subprocess.run(
                ["bash", "-e", "-c", script],
                env={
                    "PATH": f"{root}{os.pathsep}{os.environ['PATH']}",
                    "LC_ALL": locale,
                    "BASE_REF": base_ref,
                    "GH_CALLS": str(calls),
                    "REPO": "pytorch/pytorch",
                    "PR_NUMBER": str(PR_NUMBER),
                    "HEAD_SHA": HEAD_SHA,
                    "GITHUB_OUTPUT": str(outputs),
                },
                capture_output=True,
                check=False,
            )
            made = calls.read_text().splitlines() if calls.exists() else []
            self.outputs = outputs.read_text().splitlines() if outputs.exists() else []
            return completed_run, made

    def test_a_plain_ref_name_reaches_the_compare_url(self):
        for name in self.ACCEPTED:
            with self.subTest(name):
                completed_run, calls = self.run_step(name)
                self.assertEqual(completed_run.returncode, 0, completed_run.stderr)
                endpoint = f"repos/pytorch/pytorch/compare/{name}...{HEAD_SHA}"
                self.assertEqual(calls, [endpoint])
                self.assertEqual(self.outputs, [f"base_ref={name}"])

    def test_any_other_name_fails_the_step_before_the_compare_unechoed(self):
        for locale in self.LOCALES:
            for name in self.REFUSED:
                with self.subTest(locale=locale, name=name):
                    completed_run, calls = self.run_step(name, locale)
                    self.assertNotEqual(completed_run.returncode, 0)
                    self.assertEqual(calls, [])
                    self.assertIn(b"::error::", completed_run.stdout)
                    self.assertNotIn(b"Base ref:", completed_run.stdout)
                    self.assertEqual(self.outputs, [])

    def test_the_step_accepts_exactly_what_git_ref_pattern_accepts(self):
        for name in self.ACCEPTED + self.REFUSED + ("A9_x.y-z/w", "x.", "x//y"):
            with self.subTest(name):
                completed_run, _ = self.run_step(name)
                accepted = GIT_REF_PATTERN.fullmatch(name) is not None
                self.assertEqual(completed_run.returncode == 0, accepted)
