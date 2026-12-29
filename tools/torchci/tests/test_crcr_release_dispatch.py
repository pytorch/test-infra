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
BINARY = ".github/workflows/generated-linux-binary-manywheel-nightly.yml"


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
        ), mock.patch(
            f"{MODULE}.github_get", return_value=None
        ):
            # 2.17.0 is not branched yet: no candidate, so the next release is used.
            self.assertEqual(dispatch.newest_candidate(), ("v2.16.0-rc9", SHA))

    def test_skip_a_candidate_when_its_ga_tag_exists(self):
        with mock.patch(
            f"{MODULE}.releases_in_flight", return_value=["2.16.0", "2.15.1"]
        ), mock.patch(
            f"{MODULE}.latest_rc",
            side_effect=lambda repo, version: ("rc1", f"v{version}-rc1", SHA),
        ), mock.patch(
            f"{MODULE}.github_get", side_effect=[{"ref": "v2.16.0"}, None]
        ) as github_get:
            self.assertEqual(dispatch.newest_candidate(), ("v2.15.1-rc1", SHA))
        github_get.assert_has_calls(
            [
                mock.call("repos/pytorch/pytorch/git/ref/tags/v2.16.0", allow_404=True),
                mock.call("repos/pytorch/pytorch/git/ref/tags/v2.15.1", allow_404=True),
            ]
        )

    def test_no_candidate_when_every_release_has_a_ga_tag(self):
        with mock.patch(
            f"{MODULE}.releases_in_flight", return_value=["2.15.0"]
        ), mock.patch(
            f"{MODULE}.latest_rc", return_value=("rc10", "v2.15.0-rc10", SHA)
        ), mock.patch(f"{MODULE}.github_get", return_value={"ref": "v2.15.0"}):
            self.assertIsNone(dispatch.newest_candidate())

    def test_a_ga_tag_lookup_error_does_not_dispatch(self):
        with mock.patch(
            f"{MODULE}.releases_in_flight", return_value=["2.16.0"]
        ), mock.patch(
            f"{MODULE}.latest_rc", return_value=("rc1", "v2.16.0-rc1", SHA)
        ), mock.patch(f"{MODULE}.github_get", side_effect=http_error(503)):
            with self.assertRaises(HTTPError):
                dispatch.newest_candidate()

    def test_none_when_no_release_has_a_candidate(self):
        with mock.patch(
            f"{MODULE}.releases_in_flight", return_value=["2.17.0"]
        ), mock.patch(f"{MODULE}.latest_rc", return_value=None):
            self.assertIsNone(dispatch.newest_candidate())

    def test_none_when_no_release_is_in_flight(self):
        with mock.patch(f"{MODULE}.releases_in_flight", return_value=[]):
            self.assertIsNone(dispatch.newest_candidate())


def run(status="completed", conclusion="success", name="build", path=BINARY):
    return {
        "path": path,
        "status": status,
        "conclusion": conclusion,
        "name": name,
        "html_url": f"https://github.com/runs/{name}",
    }


class TestBuildsNotReady(TestCase):
    def not_ready(self, runs):
        with mock.patch(f"{MODULE}.rc_runs", return_value=runs) as rc_runs:
            result = dispatch.builds_not_ready("v2.16.0-rc9", SHA)
        rc_runs.assert_called_once_with("pytorch/pytorch", "v2.16.0-rc9", SHA)
        return result

    def test_not_while_a_build_is_running(self):
        self.assertIn(
            "have not all finished",
            self.not_ready([run(), run("in_progress", None)]),
        )
        self.assertIn("have not all finished", self.not_ready([run("queued", None)]))

    def test_not_before_any_build_started(self):
        self.assertIn("have not all finished", self.not_ready([]))

    def test_not_when_a_build_failed_or_was_cancelled(self):
        reason = self.not_ready(
            [
                run(),
                run(conclusion="failure", name="linux"),
                run(conclusion="cancelled", name="win"),
            ]
        )
        self.assertIn("did not succeed: nothing sent.", reason)
        self.assertIn("- linux: failure https://github.com/runs/linux", reason)
        self.assertIn("- win: cancelled https://github.com/runs/win", reason)

    def test_the_docker_images_do_not_count(self):
        docker = ".github/workflows/docker-release.yml"
        self.assertIsNone(
            self.not_ready([run(), run(conclusion="failure", path=docker)])
        )
        self.assertIn("have not all finished", self.not_ready([run(path=docker)]))

    def test_ready_when_every_build_succeeded(self):
        self.assertIsNone(self.not_ready([run(), run()]))


class TestMain(TestCase):
    def setUp(self):
        patchers = {
            "candidate": mock.patch(
                f"{MODULE}.newest_candidate", return_value=("v2.16.0-rc9", SHA)
            ),
            "not_ready": mock.patch(f"{MODULE}.builds_not_ready", return_value=None),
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
        self.mocks["not_ready"].assert_called_once_with("v2.16.0-rc9", SHA)
        self.assertIn("sent to 2 repos", out)

    def test_nothing_is_sent_when_there_is_no_candidate(self):
        self.mocks["candidate"].return_value = None
        code, out = self.run_main()

        self.assertEqual(code, 0)
        self.mocks["send"].assert_not_called()
        self.assertIn("nothing sent", out)

    def test_nothing_is_sent_until_the_builds_succeeded(self):
        self.mocks["not_ready"].return_value = "not ready: nothing sent."
        code, out = self.run_main()

        self.assertEqual(code, 0)
        self.mocks["send"].assert_not_called()
        self.assertIn("not ready: nothing sent.", out)

    def test_a_given_tag_is_sent_without_looking_for_a_candidate(self):
        code, _ = self.run_main("--tag", "v2.15.0-rc3")

        self.assertEqual(code, 0)
        self.mocks["send"].assert_called_once_with("v2.15.0-rc3", dispatch.RELAY_URL)
        self.mocks["candidate"].assert_not_called()
        self.mocks["not_ready"].assert_not_called()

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
            self.mocks["not_ready"].return_value = "not ready: nothing sent."
            self.run_main()
            summary = Path(f"{folder}/summary.md").read_text()

        self.assertIn(
            f"v2.16.0-rc9 ({SHA}): sent to 2 repos\n- org/a\n- org/b", summary
        )
        self.assertIn("not ready: nothing sent.", summary)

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
