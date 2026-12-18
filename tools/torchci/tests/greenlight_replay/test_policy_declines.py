"""Tests for the repo-aware workflow's deterministic declines and the replay's layout.

The decisions run the repository's own ``stage-policy.py``, copied into a throwaway hooks
directory beside the shipped schema, so a case proves the replay drives the script CI
runs. A case needing an answer the real script never gives swaps in a stand-in script.
"""

import dataclasses
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from test_inputs import make_policy
from torchci.greenlight_replay import policy_declines
from torchci.greenlight_replay.checkout import PYTORCH_REPO_URL


REPO_ROOT = Path(__file__).resolve().parents[4]
SHIPPED_HOOKS = REPO_ROOT / ".claude/hooks/greenlight"
VALID_POLICY = "# Review\n\n- LAND: `clean`\n- NO_LAND: `not_trivial`, `review_error`\n"
OTHER_REPO = "pytorch/test-infra"


def diff_of(*paths):
    return "".join(
        f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n-a\n+b\n"
        for path in paths
    ).encode()


class DeclinesTestCase(unittest.TestCase):
    """A repo-aware policy whose hooks directory holds the shipped script and schema."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        hooks = self.root / "policy" / ".claude/hooks/greenlight"
        hooks.mkdir(parents=True)
        for name in (policy_declines.STAGE_POLICY_FILENAME, "verdict-schema.json"):
            shutil.copy(SHIPPED_HOOKS / name, hooks / name)
        no_policy = SHIPPED_HOOKS / policy_declines.NO_POLICY_FILENAME
        self.policy = dataclasses.replace(
            make_policy(),
            root=self.root / "policy",
            hooks_dir=hooks,
            repo_aware=True,
            max_diff_files=200,
            stage_policy_script=hooks / policy_declines.STAGE_POLICY_FILENAME,
            no_policy_verdict=json.loads(no_policy.read_text(encoding="utf-8")),
        )

    def stand_in(self, body):
        """Replace the script with one running ``body``, for answers it never gives."""
        self.policy.stage_policy_script.write_text(
            f"import sys\n{body}\n", encoding="utf-8"
        )

    def write_diff(self, *paths):
        path = self.root / "pr.diff"
        path.write_bytes(diff_of(*paths))
        return path

    def trusted(self, policy_text=VALID_POLICY):
        trusted = self.root / "trusted"
        skill = trusted / ".github/greenlight/SKILL.md"
        skill.parent.mkdir(parents=True, exist_ok=True)
        if policy_text is not None:
            skill.write_text(policy_text, encoding="utf-8")
        return trusted


class RepoAwareTest(unittest.TestCase):
    def test_only_a_target_output_makes_a_prompt_repo_aware(self):
        target = "PR ${{ steps.target.outputs.pr_number }}"
        self.assertTrue(policy_declines.is_repo_aware(target))
        legacy = "PR ${{ github.event.inputs.pr_number }}"
        self.assertFalse(policy_declines.is_repo_aware(legacy))

    def test_the_target_substitutions_name_each_output(self):
        self.assertEqual(
            policy_declines.target_substitutions(OTHER_REPO, 7, "a" * 40, "target"),
            {
                "steps.target.outputs.repo": OTHER_REPO,
                "steps.target.outputs.pr_number": "7",
                "steps.target.outputs.head_sha": "a" * 40,
                "steps.target.outputs.checkout": "target",
            },
        )


class SizeGateTest(unittest.TestCase):
    """The file count is the workflow's ``grep -a -c '^diff --git '``."""

    def test_files_are_the_lines_opening_a_files_diff(self):
        diff = diff_of("a.py", "b.py") + b"+ diff --git a/c b/c\n" + b"diff --git x"
        self.assertEqual(policy_declines.diff_files(diff), 3)
        self.assertEqual(policy_declines.diff_files(b"\0diff --git a/x b/x\n"), 0)
        self.assertEqual(policy_declines.diff_files(b""), 0)

    def test_the_file_cap_declines_only_past_it_and_only_when_stated(self):
        policy = dataclasses.replace(make_policy(), max_diff_files=2)
        for files, too_large in ((2, False), (3, True)):
            with self.subTest(files=files):
                diff = diff_of(*(f"f{n}" for n in range(files)))
                gate = policy_declines.size_gate(policy, OTHER_REPO, 7, diff)
                self.assertEqual((gate.files, gate.too_large), (files, too_large))
        uncapped = policy_declines.size_gate(make_policy(), OTHER_REPO, 7, diff)
        self.assertFalse(uncapped.too_large)

    def test_the_line_and_byte_caps_still_decline(self):
        diff = diff_of("a.py")
        lines = dataclasses.replace(make_policy(), max_diff_lines=5)
        size = dataclasses.replace(make_policy(), max_diff_bytes=len(diff) - 1)
        for policy in (lines, size):
            self.assertTrue(policy_declines.size_gate(policy, OTHER_REPO, 7, diff)[3])


class LayoutTest(DeclinesTestCase):
    def test_a_legacy_ref_keeps_pytorchs_layout_but_keys_its_clone_by_repo(self):
        legacy = make_policy()
        for repo, clone in (
            ("pytorch/pytorch", "pytorch.git"),
            (OTHER_REPO, "pytorch+test-infra.git"),
        ):
            with self.subTest(repo):
                self.assertEqual(
                    policy_declines.layout(legacy, repo),
                    policy_declines.Layout(
                        "pytorch", clone, "pytorch-main-skills", PYTORCH_REPO_URL
                    ),
                )

    def test_pytorch_keeps_its_cache_names_under_a_repo_aware_ref(self):
        self.assertEqual(
            policy_declines.layout(self.policy, "pytorch/pytorch"),
            policy_declines.Layout(
                "pytorch",
                "pytorch.git",
                "pytorch-main-skills",
                "https://github.com/pytorch/pytorch.git",
            ),
        )

    def test_another_repo_is_keyed_by_its_name_and_checked_out_where_ci_does(self):
        self.assertEqual(
            policy_declines.layout(self.policy, OTHER_REPO),
            policy_declines.Layout(
                "target",
                "pytorch+test-infra.git",
                "pytorch+test-infra-main-skills",
                "https://github.com/pytorch/test-infra.git",
            ),
        )

    def test_two_repos_never_share_a_cache_directory(self):
        for policy in (self.policy, make_policy()):
            with self.subTest(repo_aware=policy.repo_aware):
                one = policy_declines.layout(policy, "pytorch-test/infra")
                two = policy_declines.layout(policy, "pytorch/test-infra")
                self.assertNotEqual(one.bare_clone_dirname, two.bare_clone_dirname)

    def test_a_repo_that_is_not_owner_slash_name_is_refused(self):
        for policy in (self.policy, make_policy()):
            for repo in ("pytorch", "pytorch/a/b", "-x/y", "pytorch/a b"):
                with self.subTest(repo=repo, repo_aware=policy.repo_aware):
                    with self.assertRaises(ValueError):
                        policy_declines.layout(policy, repo)

    def test_the_trees_checkout_directory_is_taken_from_its_script(self):
        self.stand_in("print('elsewhere')")
        self.assertEqual(
            policy_declines.checkout_dirname(self.policy, OTHER_REPO), "elsewhere"
        )

    def test_a_checkout_directory_restrict_read_would_refuse_is_refused(self):
        for answer in ("..", "a/b", "-x", ".git", ".GIT"):
            with self.subTest(answer):
                self.stand_in(f"print({answer!r})")
                with self.assertRaises(ValueError):
                    policy_declines.checkout_dirname(self.policy, OTHER_REPO)

    def test_anything_but_one_line_or_a_clean_exit_is_refused(self):
        for body in ("print('a'); print('b')", "sys.exit(3)", "pass"):
            with self.subTest(body):
                self.stand_in(body)
                with self.assertRaises(RuntimeError):
                    policy_declines.checkout_dirname(self.policy, OTHER_REPO)

    def test_the_script_runs_isolated_from_its_own_directory(self):
        planted = self.policy.stage_policy_script.with_name("json.py")
        planted.write_text("raise SystemExit('planted module imported')\n")
        self.assertEqual(
            policy_declines.checkout_dirname(self.policy, OTHER_REPO), "target"
        )


class TouchesTest(DeclinesTestCase):
    def test_a_diff_naming_the_guarded_directory_touches_it(self):
        touching = self.write_diff("src/a.py", ".github/greenlight/config.yml")
        self.assertTrue(policy_declines.touches(self.policy, touching))
        sibling = self.write_diff("src/a.py", ".github/greenlightx/a")
        self.assertFalse(policy_declines.touches(self.policy, sibling))

    def test_an_answer_but_true_or_false_is_refused(self):
        self.stand_in("print('maybe')")
        with self.assertRaises(RuntimeError):
            policy_declines.touches(self.policy, self.write_diff("a.py"))

    def test_an_unreadable_diff_fails_rather_than_passing(self):
        with self.assertRaises(RuntimeError):
            policy_declines.touches(self.policy, self.root / "absent.diff")


class StageTest(DeclinesTestCase):
    def setUp(self):
        super().setUp()
        self.dest = self.root / "staged" / "SKILL.md"

    def test_a_valid_policy_is_staged_byte_for_byte(self):
        trusted = self.trusted()
        self.assertFalse(
            policy_declines.stage(self.policy, OTHER_REPO, trusted, self.dest)
        )
        self.assertEqual(self.dest.read_text(encoding="utf-8"), VALID_POLICY)

    def test_another_repo_without_a_valid_policy_has_its_policy_missing(self):
        for text in (None, "", "- LAND: `clean`\n"):
            with self.subTest(text=text):
                self.dest.parent.mkdir(exist_ok=True)
                self.dest.write_text("an earlier sweep's policy\n")
                trusted = self.trusted(text)
                self.assertTrue(
                    policy_declines.stage(self.policy, OTHER_REPO, trusted, self.dest)
                )
                self.assertFalse(self.dest.exists())

    def test_pytorch_without_a_valid_policy_stops_the_sweep(self):
        with self.assertRaises(RuntimeError) as caught:
            policy_declines.stage(
                self.policy, "pytorch/pytorch", self.trusted(None), self.dest
            )
        self.assertIn("exited 1", str(caught.exception))

    def test_a_missing_trusted_checkout_stops_the_sweep(self):
        with self.assertRaises(RuntimeError):
            policy_declines.stage(
                self.policy, OTHER_REPO, self.root / "absent", self.dest
            )

    def test_a_staged_answer_without_the_file_is_refused(self):
        self.stand_in("print('policy_missing=false')")
        with self.assertRaises(RuntimeError):
            policy_declines.stage(self.policy, OTHER_REPO, self.trusted(), self.dest)


class CannedDeclineTest(DeclinesTestCase):
    def test_a_legacy_ref_declines_nothing_and_runs_no_script(self):
        legacy = dataclasses.replace(self.policy, repo_aware=False)
        self.stand_in("sys.exit('ran')")
        touching = self.write_diff(".github/greenlight/SKILL.md")
        self.assertIsNone(
            policy_declines.canned_decline(legacy, touching, policy_missing=True)
        )

    def test_a_self_change_is_declined_before_the_policy_is_considered(self):
        touching = self.write_diff(".github/greenlight/SKILL.md")
        for missing in (False, True):
            with self.subTest(policy_missing=missing):
                self.assertEqual(
                    policy_declines.canned_decline(
                        self.policy, touching, policy_missing=missing
                    ),
                    policy_declines.SELF_CHANGE_VERDICT,
                )

    def test_a_missing_policy_gets_the_trees_canned_verdict(self):
        diff = self.write_diff("src/a.py")
        verdict = policy_declines.canned_decline(self.policy, diff, policy_missing=True)
        self.assertEqual(verdict, self.policy.no_policy_verdict)
        self.assertEqual(verdict["message"], policy_declines.NO_POLICY_MESSAGE)

    def test_anything_else_is_reviewed(self):
        diff = self.write_diff("src/a.py")
        self.assertIsNone(
            policy_declines.canned_decline(self.policy, diff, policy_missing=False)
        )


if __name__ == "__main__":
    unittest.main()
