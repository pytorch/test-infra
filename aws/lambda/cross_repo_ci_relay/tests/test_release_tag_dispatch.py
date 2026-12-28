import unittest
from threading import Lock
from unittest.mock import MagicMock, patch

from utils.allowlist import AllowlistMap
from utils.misc import HTTPException
from utils.release_dispatch import RELEASE_INDEX, tag_targets, TEST_INDEX
from webhook.event_handler import handle


SHA = "a" * 40
SOURCE_REPO = "TorchedHat/pytorch-redhat-ci"


def _config():
    config = MagicMock()
    config.upstream_repo = "pytorch/pytorch"
    config.max_dispatch_workers = 4
    return config


def _push(tag, **overrides):
    return {
        "ref": f"refs/tags/{tag}",
        "created": True,
        "deleted": False,
        "after": SHA,
        **overrides,
    }


class FakeRedis:
    def __init__(self):
        self.values = {}
        self.lock = Lock()

    def set(self, key, value, *, nx, ex):
        with self.lock:
            if nx and key in self.values:
                return False
            self.values[key] = value
            return True

    def get(self, key):
        with self.lock:
            return self.values.get(key)

    def eval(self, script, _numkeys, key, claim, *args):
        with self.lock:
            if self.values.get(key) != claim:
                return 0
            if "redis.call('DEL'" in script:
                del self.values[key]
            else:
                self.values[key] = "sent"
            return 1


class TestReleaseTagDispatch(unittest.TestCase):
    def setUp(self):
        self.config = _config()
        self.allowlist = AllowlistMap._parse(
            {
                "L2": [
                    {SOURCE_REPO: {"events": ["release"]}},
                    {"other/wheel-ci": {"events": ["release"]}},
                    {"other/no-release": {"events": ["nightly"]}},
                ]
            }
        )
        patches = {
            "providers": patch(
                "utils.release_dispatch.jwt_helper.get_ci_providers",
                return_value={
                    "providers": {
                        "github": {
                            "release_tag_targets": [
                                SOURCE_REPO.lower(),
                                "other/no-release",
                            ]
                        }
                    }
                },
            ),
            "allowlist": patch(
                "utils.release_dispatch.load_allowlist", return_value=self.allowlist
            ),
            "commit": patch("utils.release_tag.commit_of", return_value=SHA),
            "token": patch(
                "utils.release_dispatch.gh_helper.get_repo_access_token",
                return_value="token",
            ),
            "dispatch": patch(
                "utils.release_dispatch.gh_helper.create_repository_dispatch"
            ),
            "redis": patch(
                "utils.release_dispatch.redis_helper.create_client",
                return_value=FakeRedis(),
            ),
        }
        self.mocks = {}
        for name, patcher in patches.items():
            self.mocks[name] = patcher.start()
            self.addCleanup(patcher.stop)

    def test_rc_and_ga_tag_creation_dispatch_only_source_subscribers(self):
        for tag, index in (("v2.16.0-rc3", TEST_INDEX), ("v2.16.0", RELEASE_INDEX)):
            with self.subTest(tag=tag):
                self.mocks["dispatch"].reset_mock()
                result = handle(self.config, _push(tag), "push", f"delivery-{tag}")
                self.assertEqual(result["dispatched"], [{"repo": SOURCE_REPO}])
                self.mocks["dispatch"].assert_called_once()
                sent = self.mocks["dispatch"].call_args.kwargs
                self.assertEqual(sent["repo_full_name"], SOURCE_REPO)
                self.assertEqual(sent["event_type"], "release")
                self.assertEqual(sent["client_payload"]["release_tag"], tag)
                self.assertEqual(sent["client_payload"]["delivery_id"], SHA)
                self.assertEqual(sent["client_payload"]["index_base_url"], index)

    def test_deleted_or_updated_release_tag_is_not_dispatched(self):
        for fields in ({"created": False}, {"deleted": True}):
            with self.subTest(fields=fields):
                result = handle(
                    self.config, _push("v2.16.0-rc3", **fields), "push", "d"
                )
                self.assertTrue(result["ignored"])
        self.mocks["dispatch"].assert_not_called()
        self.mocks["commit"].assert_not_called()

    def test_stale_tag_push_does_not_dispatch_a_different_commit(self):
        self.mocks["commit"].return_value = "b" * 40
        with self.assertRaises(HTTPException) as caught:
            handle(self.config, _push("v2.16.0-rc3"), "push", "delivery")
        self.assertEqual(caught.exception.status_code, 409)
        self.mocks["dispatch"].assert_not_called()

    def test_release_tag_requires_a_full_commit_sha(self):
        with self.assertRaises(HTTPException) as caught:
            handle(self.config, _push("v2.16.0-rc3", after="abc"), "push", "delivery")
        self.assertEqual(caught.exception.status_code, 400)
        self.mocks["commit"].assert_not_called()

    def test_release_tag_requires_a_delivery_id(self):
        with self.assertRaises(HTTPException) as caught:
            handle(self.config, _push("v2.16.0-rc3"), "push", "")
        self.assertEqual(caught.exception.status_code, 400)
        self.mocks["commit"].assert_not_called()

    def test_unrelated_push_keeps_its_existing_dispatch_path(self):
        with patch(
            "webhook.event_handler._dispatch_to_allowlist", return_value=([], [])
        ) as dispatch:
            handle(self.config, _push("ciflow/trunk/123"), "push", "delivery")
        dispatch.assert_called_once()
        self.mocks["providers"].assert_not_called()

    def test_invalid_source_target_configuration_fails_closed(self):
        for raw in (
            None,
            {"providers": {"github": {"release_tag_targets": "org/repo"}}},
        ):
            with self.subTest(raw=raw):
                self.mocks["providers"].return_value = raw
                with self.assertRaises(RuntimeError):
                    tag_targets(self.config)

    def test_independent_release_roster_is_supported(self):
        roster = MagicMock()
        roster.get_release_repos.return_value = {SOURCE_REPO}
        self.mocks["allowlist"].return_value = roster
        result = handle(self.config, _push("v2.16.0-rc3"), "push", "delivery")
        self.assertEqual(result["dispatched"], [{"repo": SOURCE_REPO}])
        roster.get_release_repos.assert_called_once()

    def test_redelivery_does_not_trigger_the_same_repo_twice(self):
        first = handle(self.config, _push("v2.16.0-rc3"), "push", "delivery")
        second = handle(self.config, _push("v2.16.0-rc3"), "push", "another-delivery")

        self.assertEqual(first["dispatched"], [{"repo": SOURCE_REPO}])
        self.assertEqual(second["dispatched"], [])
        self.assertEqual(second["already_dispatched"], [{"repo": SOURCE_REPO}])
        self.mocks["dispatch"].assert_called_once()

    def test_redis_failure_does_not_dispatch_without_a_deduplication_claim(self):
        self.mocks["redis"].side_effect = RuntimeError("redis unavailable")
        with self.assertRaises(HTTPException) as caught:
            handle(self.config, _push("v2.16.0-rc3"), "push", "delivery")
        self.assertEqual(caught.exception.status_code, 502)
        self.mocks["dispatch"].assert_not_called()

    def test_redelivery_retries_only_the_failed_repo(self):
        self.mocks["providers"].return_value = {
            "providers": {
                "github": {"release_tag_targets": [SOURCE_REPO, "other/wheel-ci"]}
            }
        }

        def fail_one(**kwargs):
            if kwargs["repo_full_name"] == "other/wheel-ci":
                raise RuntimeError("dispatch failed")

        self.mocks["dispatch"].side_effect = fail_one
        with self.assertRaises(HTTPException) as caught:
            handle(self.config, _push("v2.16.0-rc3"), "push", "delivery")
        self.assertEqual(caught.exception.status_code, 502)

        self.mocks["dispatch"].reset_mock(side_effect=True)
        result = handle(self.config, _push("v2.16.0-rc3"), "push", "delivery")
        self.assertEqual(result["dispatched"], [{"repo": "other/wheel-ci"}])
        self.assertEqual(result["already_dispatched"], [{"repo": SOURCE_REPO}])
        self.mocks["dispatch"].assert_called_once()
        self.assertEqual(
            self.mocks["dispatch"].call_args.kwargs["repo_full_name"], "other/wheel-ci"
        )


if __name__ == "__main__":
    unittest.main()
