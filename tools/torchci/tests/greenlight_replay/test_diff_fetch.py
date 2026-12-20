"""Tests for choosing the judged diff of a pull request, whichever way it landed.

``judged_diff`` takes its fetch as an argument, so a recording stand-in answers each
compare here and nothing reaches GitHub.
"""

import logging
import unittest

from torchci.greenlight_replay.diff_fetch import judged_diff


REPO = "pytorch/vision"
BASE_REF = "main"
BASE_SHA = "c" * 40
HEAD_SHA = "a" * 40
DIFF = b"diff --git a/a.py b/a.py\n+one\n"


def setUpModule():
    logging.disable(logging.CRITICAL)


def tearDownModule():
    logging.disable(logging.NOTSET)


class FakeFetch:
    """Answers each ``(base, head)`` compare from ``answers``; empty when unlisted."""

    def __init__(self, answers):
        self.answers = answers
        self.calls = []

    def __call__(self, repo, base, head):
        self.calls.append((repo, base, head))
        answer = self.answers.get(base, b"")
        if isinstance(answer, Exception):
            raise answer
        return answer


class JudgedDiffTest(unittest.TestCase):
    def test_a_non_empty_base_ref_compare_is_the_diff_and_nothing_else_is_asked(self):
        fetch = FakeFetch({BASE_REF: DIFF, BASE_SHA: b"other"})
        self.assertEqual(judged_diff(REPO, BASE_REF, BASE_SHA, HEAD_SHA, fetch), DIFF)
        self.assertEqual(fetch.calls, [(REPO, BASE_REF, HEAD_SHA)])

    def test_a_merge_commit_landing_falls_back_to_the_base_sha(self):
        fetch = FakeFetch({BASE_SHA: DIFF})
        self.assertEqual(judged_diff(REPO, BASE_REF, BASE_SHA, HEAD_SHA, fetch), DIFF)
        self.assertEqual(
            fetch.calls, [(REPO, BASE_REF, HEAD_SHA), (REPO, BASE_SHA, HEAD_SHA)]
        )

    def test_an_empty_fallback_is_refused(self):
        fetch = FakeFetch({})
        with self.assertRaises(RuntimeError) as caught:
            judged_diff(REPO, BASE_REF, BASE_SHA, HEAD_SHA, fetch)
        message = str(caught.exception)
        for part in (REPO, BASE_REF, BASE_SHA, HEAD_SHA):
            self.assertIn(part, message)
        self.assertEqual(len(fetch.calls), 2)

    def test_an_empty_diff_without_a_usable_base_sha_is_refused_unfetched(self):
        for base_sha in ("", "c" * 39, "C" * 40, "c" * 41, "release", "-" + "c" * 39):
            with self.subTest(base_sha=base_sha):
                fetch = FakeFetch({base_sha: DIFF})
                with self.assertRaises(RuntimeError) as caught:
                    judged_diff(REPO, BASE_REF, base_sha, HEAD_SHA, fetch)
                self.assertIn(HEAD_SHA, str(caught.exception))
                self.assertEqual(fetch.calls, [(REPO, BASE_REF, HEAD_SHA)])

    def test_a_failed_base_ref_compare_propagates_without_a_fallback(self):
        failure = RuntimeError("gh api compare exited 1: HTTP 502")
        fetch = FakeFetch({BASE_REF: failure, BASE_SHA: DIFF})
        with self.assertRaises(RuntimeError) as caught:
            judged_diff(REPO, BASE_REF, BASE_SHA, HEAD_SHA, fetch)
        self.assertIs(caught.exception, failure)
        self.assertEqual(len(fetch.calls), 1)

    def test_a_failed_fallback_compare_propagates_unchanged(self):
        failure = ValueError("refusing to build a compare endpoint")
        fetch = FakeFetch({BASE_SHA: failure})
        with self.assertRaises(ValueError) as caught:
            judged_diff(REPO, BASE_REF, BASE_SHA, HEAD_SHA, fetch)
        self.assertIs(caught.exception, failure)


if __name__ == "__main__":
    unittest.main()
