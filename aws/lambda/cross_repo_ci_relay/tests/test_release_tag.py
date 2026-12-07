import unittest
from unittest.mock import MagicMock, patch

from utils import release_tag
from utils.misc import HTTPException


class TestParse(unittest.TestCase):
    def test_a_release_candidate_tag(self):
        self.assertEqual(
            release_tag.parse("v2.16.0-rc9"), {"release": "2.16.0", "rc": "rc9"}
        )

    def test_the_release_tag_has_an_empty_rc(self):
        self.assertEqual(release_tag.parse("v2.15.1"), {"release": "2.15.1", "rc": ""})

    def test_other_names_are_not_release_tags(self):
        for tag in (
            None,
            9,
            "",
            "2.16.0-rc9",
            "v2.16-rc9",
            "v2.16.0rc9",
            "v2.16.0-rc",
            "v2.16.0-rc9\n",
            "viable/strict/1",
            "v2.16.0-rc9/../v2.15.0",
        ):
            with self.subTest(tag=tag):
                self.assertIsNone(release_tag.parse(tag))


class TestCommitOf(unittest.TestCase):
    def setUp(self):
        self.config = MagicMock(upstream_repo="pytorch/pytorch")
        patchers = {
            "token": patch(
                "utils.release_tag.gh_helper.get_repo_access_token",
                return_value="installation-token",
            ),
            "lookup": patch(
                "utils.release_tag.gh_helper.get_tag_commit", return_value="a" * 40
            ),
        }
        self.mocks = {}
        for name, patcher in patchers.items():
            self.mocks[name] = patcher.start()
            self.addCleanup(patcher.stop)

    def test_the_commit_of_the_tag_on_the_upstream_repo(self):
        self.assertEqual(release_tag.commit_of(self.config, "v2.16.0-rc9"), "a" * 40)
        self.mocks["lookup"].assert_called_once_with(
            token="installation-token",
            repo_full_name="pytorch/pytorch",
            tag="v2.16.0-rc9",
        )

    def test_no_such_tag(self):
        self.mocks["lookup"].return_value = None
        self.assertIsNone(release_tag.commit_of(self.config, "v2.16.0-rc9"))

    def test_when_github_cannot_be_asked_the_answer_is_a_retryable_503(self):
        for failing in ("token", "lookup"):
            with self.subTest(failing):
                self.mocks[failing].side_effect = RuntimeError("timeout")
                with self.assertRaises(HTTPException) as ctx:
                    release_tag.commit_of(self.config, "v2.16.0-rc9")
                self.assertEqual(ctx.exception.status_code, 503)
                self.assertEqual(ctx.exception.headers["Retry-After"], "60")
                self.mocks[failing].side_effect = None


if __name__ == "__main__":
    unittest.main()
