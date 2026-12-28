import unittest
from unittest.mock import MagicMock, patch

from callback.release_dispatch_handler import handle
from utils.allowlist import AllowlistMap
from utils.misc import HTTPException
from utils.release_dispatch import RELEASE_INDEX, TEST_INDEX


SHA = "a" * 40
WORKFLOW = (
    "pytorch/test-infra/.github/workflows/crcr-release-dispatch.yml@refs/heads/main"
)
CLAIMS = {"repository": "pytorch/test-infra", "job_workflow_ref": WORKFLOW}

ALLOWLIST = {
    # Only the repos at L2 or above that list `release` are sent a run.
    "L1": [{"l1/release": {"events": ["release"]}}],
    "L2": [
        "l2/plain",
        {"l2/release": {"events": ["release"]}},
        {"l2/all": {"events": ["pull_request", "nightly", "release"]}},
    ],
    "L3": {"npu": {"l3/release": {"events": ["pull_request", "release"]}}},
    "L4": [{"l4/nightly-only": {"events": ["nightly"]}}],
}
TARGETS = ["l2/all", "l2/release", "l3/release"]


def _cfg():
    cfg = MagicMock()
    cfg.upstream_repo = "pytorch/pytorch"
    cfg.max_dispatch_workers = 4
    return cfg


class TestReleaseDispatch(unittest.TestCase):
    def setUp(self):
        from utils import jwt_helper

        jwt_helper.load_ci_provider_mappings(
            {
                "providers": {
                    "github": {
                        "release_dispatchers": [
                            {
                                "repository": "pytorch/test-infra",
                                "job_workflow_ref": WORKFLOW,
                            }
                        ]
                    }
                }
            }
        )
        self.addCleanup(jwt_helper.RELEASE_DISPATCHERS.clear)

        patchers = {
            "allowlist": patch(
                "utils.release_dispatch.load_allowlist",
                return_value=AllowlistMap._parse(ALLOWLIST),
            ),
            "lookup": patch(
                "utils.release_tag.gh_helper.get_tag_commit", return_value=SHA
            ),
            # One token per repo: the upstream repo (the tag look-up) and each downstream.
            "token": patch(
                "utils.release_dispatch.gh_helper.get_repo_access_token",
                side_effect=lambda app_id, key, repo: f"token-for-{repo}",
            ),
            "dispatch": patch(
                "utils.release_dispatch.gh_helper.create_repository_dispatch"
            ),
        }
        self.mocks = {}
        for name, patcher in patchers.items():
            self.mocks[name] = patcher.start()
            self.addCleanup(patcher.stop)

    def _sent(self):
        return {
            call.kwargs["repo_full_name"]: call.kwargs
            for call in self.mocks["dispatch"].call_args_list
        }

    def test_the_repos_that_opted_in_are_sent_the_run(self):
        result = handle(_cfg(), CLAIMS, {"tag": "v2.16.0-rc9"})

        self.assertEqual(
            result,
            {
                "ok": True,
                "tag": "v2.16.0-rc9",
                "sha": SHA,
                "dispatched": [{"repo": repo} for repo in TARGETS],
                "failed": [],
            },
        )
        self.assertEqual(sorted(self._sent()), TARGETS)

    def test_the_payload_names_the_tag_its_commit_and_the_index(self):
        handle(_cfg(), CLAIMS, {"tag": "v2.16.0-rc9"})

        sent = self._sent()["l2/release"]
        self.assertEqual(sent["event_type"], "release")
        self.assertEqual(sent["token"], "token-for-l2/release")
        self.assertEqual(
            sent["client_payload"],
            {
                "event_type": "release",
                "delivery_id": SHA,
                "release_tag": "v2.16.0-rc9",
                "release": "2.16.0",
                "index_base_url": TEST_INDEX,
                "payload": {
                    "repository": {"full_name": "pytorch/pytorch"},
                    "head_sha": SHA,
                },
            },
        )

    def test_the_release_itself_is_on_the_release_index(self):
        handle(_cfg(), CLAIMS, {"tag": "v2.16.0"})

        payload = self._sent()["l2/release"]["client_payload"]
        self.assertEqual(payload["release_tag"], "v2.16.0")
        self.assertEqual(payload["index_base_url"], RELEASE_INDEX)

    def test_the_tag_is_looked_up_on_the_upstream_repo(self):
        handle(_cfg(), CLAIMS, {"tag": "v2.16.0-rc9"})

        self.mocks["lookup"].assert_called_once_with(
            token="token-for-pytorch/pytorch",
            repo_full_name="pytorch/pytorch",
            tag="v2.16.0-rc9",
        )

    def test_nothing_is_sent_when_no_repo_opted_in(self):
        self.mocks["allowlist"].return_value = AllowlistMap._parse(
            {"L2": ["l2/plain"], "L1": [{"l1/release": {"events": ["release"]}}]}
        )
        result = handle(_cfg(), CLAIMS, {"tag": "v2.16.0-rc9"})

        self.assertEqual(result["dispatched"], [])
        self.assertEqual(result["failed"], [])
        self.mocks["dispatch"].assert_not_called()

    def test_a_repo_that_could_not_be_reached_is_listed_and_the_rest_are_sent(self):
        def fail_for_one(**kwargs):
            if kwargs["repo_full_name"] == "l2/release":
                raise RuntimeError("404 Not Found")

        self.mocks["dispatch"].side_effect = fail_for_one
        result = handle(_cfg(), CLAIMS, {"tag": "v2.16.0-rc9"})

        self.assertEqual(
            result["dispatched"], [{"repo": "l2/all"}, {"repo": "l3/release"}]
        )
        self.assertEqual(len(result["failed"]), 1)
        self.assertEqual(result["failed"][0]["repo"], "l2/release")
        self.assertIn("404 Not Found", result["failed"][0]["error"])

    def test_when_no_repo_could_be_reached_the_answer_is_a_502(self):
        self.mocks["dispatch"].side_effect = RuntimeError("GitHub is down")

        with self.assertRaises(HTTPException) as ctx:
            handle(_cfg(), CLAIMS, {"tag": "v2.16.0-rc9"})
        self.assertEqual(ctx.exception.status_code, 502)
        self.assertEqual([f["repo"] for f in ctx.exception.detail["failed"]], TARGETS)

    def _refused(self, claims, body, status):
        with self.assertRaises(HTTPException) as ctx:
            handle(_cfg(), claims, body)
        self.assertEqual(ctx.exception.status_code, status)
        self.mocks["dispatch"].assert_not_called()
        return str(ctx.exception.detail)

    def test_only_the_listed_workflow_may_ask_for_a_run(self):
        for name, claims in {
            "another repo": {**CLAIMS, "repository": "someone/test-infra"},
            "another workflow": {
                **CLAIMS,
                "job_workflow_ref": WORKFLOW.replace("crcr-release-dispatch", "other"),
            },
            "another ref": {
                **CLAIMS,
                "job_workflow_ref": WORKFLOW.replace("refs/heads/main", "refs/heads/x"),
            },
            "a downstream repo": {"repository": "l2/release"},
        }.items():
            with self.subTest(name):
                self._refused(claims, {"tag": "v2.16.0-rc9"}, 403)
        # Before any look-up: a caller that may not ask costs no GitHub call.
        self.mocks["lookup"].assert_not_called()

    def test_nobody_may_ask_without_config(self):
        from utils import jwt_helper

        jwt_helper.RELEASE_DISPATCHERS.clear()
        self._refused(CLAIMS, {"tag": "v2.16.0-rc9"}, 403)

    def test_a_name_that_is_not_a_release_tag_is_rejected_without_a_lookup(self):
        for tag in (
            None,
            "",
            9,
            "2.16.0-rc9",
            "v2.16-rc9",
            "v2.16.0rc9",
            "v2.16.0-rc9\n",
            "viable/strict/1",
            "v2.16.0-rc9/../v2.15.0",
        ):
            with self.subTest(tag=tag):
                self.assertIn(
                    "tag must be vX.Y.Z-rcN or vX.Y.Z",
                    self._refused(CLAIMS, {"tag": tag}, 400),
                )
        self.mocks["lookup"].assert_not_called()

    def test_a_request_without_a_tag_is_rejected(self):
        self.assertIn("tag must be", self._refused(CLAIMS, {}, 400))

    def test_a_tag_the_upstream_repo_does_not_have_is_rejected(self):
        self.mocks["lookup"].return_value = None
        self.assertIn(
            "has no tag v2.16.0-rc9", self._refused(CLAIMS, {"tag": "v2.16.0-rc9"}, 400)
        )

    def test_when_github_cannot_be_asked_the_answer_is_a_retryable_503(self):
        self.mocks["lookup"].side_effect = RuntimeError("timeout")

        with self.assertRaises(HTTPException) as ctx:
            handle(_cfg(), CLAIMS, {"tag": "v2.16.0-rc9"})
        self.assertEqual(ctx.exception.status_code, 503)
        self.assertEqual(ctx.exception.headers["Retry-After"], "60")
        self.mocks["dispatch"].assert_not_called()


if __name__ == "__main__":
    unittest.main()
