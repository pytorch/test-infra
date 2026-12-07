import io
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest import main, mock, TestCase
from urllib.error import HTTPError


sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "analytics"))

from analytics import crcr_release_dispatch as dispatch  # noqa: E402


SHA = "a" * 40
MODULE = "analytics.crcr_release_dispatch"


def http_error(code, body="", headers=None):
    return HTTPError(
        "https://relay", code, "x", headers or {}, io.BytesIO(body.encode())
    )


class Response:
    def __init__(self, payload):
        self.payload = json.dumps(payload).encode()

    def __enter__(self):
        return io.BytesIO(self.payload)

    def __exit__(self, *exc):
        return False


class TestNewestCandidate(TestCase):
    def test_the_newest_release_with_a_candidate_wins(self):
        with mock.patch(
            f"{MODULE}.releases_in_flight", return_value=["2.17.0", "2.16.0"]
        ), mock.patch(
            f"{MODULE}.latest_rc",
            side_effect=lambda repo, version: {
                "2.16.0": ("rc9", "v2.16.0-rc9", SHA)
            }.get(version),
        ):
            # 2.17.0 is not branched yet: no candidate, so the next release is used.
            self.assertEqual(dispatch.newest_candidate(), ("v2.16.0-rc9", SHA))

    def test_none_when_no_release_has_a_candidate(self):
        with mock.patch(
            f"{MODULE}.releases_in_flight", return_value=["2.17.0"]
        ), mock.patch(f"{MODULE}.latest_rc", return_value=None):
            self.assertIsNone(dispatch.newest_candidate())

    def test_none_when_no_release_is_in_flight(self):
        with mock.patch(f"{MODULE}.releases_in_flight", return_value=[]):
            self.assertIsNone(dispatch.newest_candidate())


class TestBuildsFinished(TestCase):
    def finished(self, runs):
        with mock.patch(f"{MODULE}.rc_runs", return_value=runs) as rc_runs:
            result = dispatch.builds_finished("v2.16.0-rc9", SHA)
        rc_runs.assert_called_once_with("pytorch/pytorch", "v2.16.0-rc9", SHA)
        return result

    def test_not_while_a_build_is_running(self):
        self.assertFalse(
            self.finished([{"status": "completed"}, {"status": "in_progress"}])
        )
        self.assertFalse(self.finished([{"status": "queued"}]))

    def test_not_before_any_build_started(self):
        self.assertFalse(self.finished([]))

    def test_when_every_build_finished_whatever_the_result(self):
        self.assertTrue(
            self.finished([{"status": "completed", "conclusion": "failure"}] * 2)
        )


class TestMain(TestCase):
    def setUp(self):
        patchers = {
            "candidate": mock.patch(
                f"{MODULE}.newest_candidate", return_value=("v2.16.0-rc9", SHA)
            ),
            "finished": mock.patch(f"{MODULE}.builds_finished", return_value=True),
            "send": mock.patch(
                f"{MODULE}.send",
                return_value={
                    "ok": True,
                    "tag": "v2.16.0-rc9",
                    "sha": SHA,
                    "dispatched": [{"repo": "org/a"}, {"repo": "org/b"}],
                    "failed": [],
                },
            ),
            # no summary file, unless a test gives one (CI has its own)
            "env": mock.patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": ""}),
        }
        self.mocks = {}
        for name, patcher in patchers.items():
            self.mocks[name] = patcher.start()
            self.addCleanup(patcher.stop)

    def run_main(self, *argv):
        with mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            code = dispatch.main(list(argv))
        return code, out.getvalue()

    def test_the_newest_candidate_is_sent(self):
        code, out = self.run_main()

        self.assertEqual(code, 0)
        self.mocks["send"].assert_called_once_with("v2.16.0-rc9", dispatch.RELAY_URL)
        self.mocks["finished"].assert_called_once_with("v2.16.0-rc9", SHA)
        self.assertIn("sent to 2 repos", out)

    def test_nothing_is_sent_when_there_is_no_candidate(self):
        self.mocks["candidate"].return_value = None
        code, out = self.run_main()

        self.assertEqual(code, 0)
        self.mocks["send"].assert_not_called()
        self.assertIn("nothing sent", out)

    def test_nothing_is_sent_before_the_builds_finished(self):
        self.mocks["finished"].return_value = False
        code, out = self.run_main()

        self.assertEqual(code, 0)
        self.mocks["send"].assert_not_called()
        self.assertIn("have not all finished", out)

    def test_a_given_tag_is_sent_without_looking_for_a_candidate(self):
        code, _ = self.run_main("--tag", "v2.15.0-rc3")

        self.assertEqual(code, 0)
        self.mocks["send"].assert_called_once_with("v2.15.0-rc3", dispatch.RELAY_URL)
        self.mocks["candidate"].assert_not_called()
        self.mocks["finished"].assert_not_called()

    def test_a_dry_run_sends_nothing(self):
        code, out = self.run_main("--dry-run")

        self.assertEqual(code, 0)
        self.mocks["send"].assert_not_called()
        self.assertIn("Would send v2.16.0-rc9", out)

    def test_a_repo_that_could_not_be_reached_fails_the_run(self):
        self.mocks["send"].return_value = {
            "sha": SHA,
            "dispatched": [{"repo": "org/a"}],
            "failed": [{"repo": "org/b", "error": "GitHub dispatch failed: 404"}],
        }
        code, out = self.run_main()

        self.assertEqual(code, 1)
        self.assertIn("::error::org/b: GitHub dispatch failed: 404", out)

    def test_no_repo_opted_in_is_not_a_failure(self):
        self.mocks["send"].return_value = {"sha": SHA, "dispatched": [], "failed": []}
        code, out = self.run_main()

        self.assertEqual(code, 0)
        self.assertIn("No repo has opted in", out)

    def test_the_summary_of_the_run_says_what_was_sent_or_why_not(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(
            os.environ, {"GITHUB_STEP_SUMMARY": f"{folder}/summary.md"}
        ):
            self.run_main()
            self.mocks["finished"].return_value = False
            self.run_main()
            summary = Path(f"{folder}/summary.md").read_text()

        self.assertIn(
            f"v2.16.0-rc9 ({SHA}): sent to 2 repos\n- org/a\n- org/b", summary
        )
        self.assertIn("have not all finished", summary)

    def test_the_relay_url_can_be_changed(self):
        self.run_main("--relay-url", "https://example.com/dispatch")

        self.mocks["send"].assert_called_once_with(
            "v2.16.0-rc9", "https://example.com/dispatch"
        )


class TestRequests(TestCase):
    def setUp(self):
        sleep = mock.patch(f"{MODULE}.time.sleep")
        self.sleep = sleep.start()
        self.addCleanup(sleep.stop)

    def test_the_token_is_asked_for_the_relay_audience(self):
        env = {
            "ACTIONS_ID_TOKEN_REQUEST_URL": "https://token?api-version=2",
            "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "runtime",
        }
        with mock.patch.dict("os.environ", env), mock.patch(
            f"{MODULE}.urlopen", return_value=Response({"value": "jwt"})
        ) as urlopen:
            self.assertEqual(dispatch.oidc_token(), "jwt")

        req = urlopen.call_args[0][0]
        self.assertEqual(
            req.full_url,
            "https://token?api-version=2&audience=pytorch-cross-repo-ci-relay",
        )
        self.assertEqual(req.get_header("Authorization"), "Bearer runtime")

    def test_without_id_token_permission_there_is_no_token(self):
        with mock.patch.dict("os.environ", {}, clear=True), self.assertRaisesRegex(
            RuntimeError, "id-token: write"
        ):
            dispatch.oidc_token()

    def test_the_tag_is_posted_with_the_token(self):
        with mock.patch(f"{MODULE}.oidc_token", return_value="jwt"), mock.patch(
            f"{MODULE}.urlopen", return_value=Response({"ok": True})
        ) as urlopen:
            self.assertEqual(
                dispatch.send("v2.16.0-rc9", "https://relay"), {"ok": True}
            )

        req = urlopen.call_args[0][0]
        self.assertEqual(req.get_method(), "POST")
        self.assertEqual(json.loads(req.data), {"tag": "v2.16.0-rc9"})
        self.assertEqual(req.get_header("Authorization"), "Bearer jwt")

    def test_a_refusal_is_not_retried_and_says_why(self):
        with mock.patch(f"{MODULE}.oidc_token", return_value="jwt"), mock.patch(
            f"{MODULE}.urlopen",
            side_effect=http_error(403, '{"detail": "may not dispatch"}'),
        ) as urlopen, self.assertRaisesRegex(
            RuntimeError, "HTTP 403.*may not dispatch"
        ):
            dispatch.send("v2.16.0-rc9", "https://relay")
        self.assertEqual(urlopen.call_count, 1)

    def test_a_server_error_is_retried_after_the_time_it_asks_for(self):
        with mock.patch(f"{MODULE}.oidc_token", return_value="jwt"), mock.patch(
            f"{MODULE}.urlopen",
            side_effect=[
                http_error(503, "", {"Retry-After": "60"}),
                Response({"ok": True}),
            ],
        ) as urlopen:
            self.assertEqual(
                dispatch.send("v2.16.0-rc9", "https://relay"), {"ok": True}
            )
        self.assertEqual(urlopen.call_count, 2)
        self.sleep.assert_called_once_with(60)

    def test_it_gives_up_after_the_attempts(self):
        with mock.patch(f"{MODULE}.oidc_token", return_value="jwt"), mock.patch(
            f"{MODULE}.urlopen", side_effect=http_error(502, "no dispatch succeeded")
        ) as urlopen, self.assertRaisesRegex(RuntimeError, "HTTP 502"):
            dispatch.send("v2.16.0-rc9", "https://relay")
        self.assertEqual(urlopen.call_count, dispatch.ATTEMPTS)


if __name__ == "__main__":
    main()
