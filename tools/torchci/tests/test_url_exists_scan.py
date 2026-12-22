import sys
from copy import deepcopy
from datetime import date
from pathlib import Path
from unittest import main, TestCase
from urllib.error import HTTPError, URLError


sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "analytics"))

from analytics.url_exists_scan import (  # noqa: E402
    link_values,
    probe_url,
    release_refs,
    step_rows,
)
from torchci.release_portal_config import discover_links, load_resolved  # noqa: E402


RELEASE = "2.16.0"
DOCS = "https://docs.pytorch.org/docs/2.16/"
STABLE_DOCS = "https://docs.pytorch.org/docs/stable/index.html"
START = "https://pytorch.org/get-started/locally/"
CONFIG = load_resolved(RELEASE)
CONFIG["steps"] = [
    step
    for step in CONFIG["steps"]
    if step["id"] in {"2.1", "2.12", "4.5", "4.6", "4.9"}
]
# Step 2.12 is a docs_build check; keep an informational RC-scoped url_exists step in its place.
CONFIG["steps"][1] = {
    **CONFIG["steps"][1],
    "informational": True,
    "check": {
        "type": "url_exists",
        "url": "https://docs-preview.pytorch.org/pytorch/pytorch/{minor}",
    },
}


class Response:
    def __init__(self, body=b"", status=200):
        self.body = body
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def getcode(self):
        return self.status

    def read(self, *_):
        return self.body


class TestProbe(TestCase):
    def test_success_and_content(self):
        opener = lambda *_args, **_kwargs: Response(b"Current version 2.16.0")
        self.assertEqual(
            probe_url(START, "2.16.0", opener),
            (True, "HTTP 200; page contains 2.16.0"),
        )
        self.assertEqual(
            probe_url(START, "2.17.0", opener),
            (False, "HTTP 200; page does not contain 2.17.0"),
        )

    def test_404_is_todo(self):
        def missing(*_args, **_kwargs):
            raise HTTPError(DOCS, 404, "missing", {}, None)

        self.assertEqual(probe_url(DOCS, opener=missing), (False, "HTTP 404"))

    def test_transient_failure_does_not_make_todo(self):
        calls = []

        def temporary(*_args, **_kwargs):
            calls.append(1)
            raise URLError("timeout")

        result, _ = probe_url(DOCS, opener=temporary, pause=lambda _seconds: None)
        self.assertIsNone(result)
        self.assertEqual(len(calls), 3)

    def test_retry_then_success(self):
        calls = []

        def flaky(*_args, **_kwargs):
            calls.append(1)
            if len(calls) == 1:
                raise HTTPError(DOCS, 503, "unavailable", {}, None)
            return Response()

        self.assertEqual(
            probe_url(DOCS, opener=flaky, pause=lambda _seconds: None),
            (True, "HTTP 200"),
        )
        self.assertEqual(len(calls), 2)


class TestRows(TestCase):
    def rows(
        self,
        rcs,
        ga,
        today,
        result=None,
        states=None,
        latest_ga=RELEASE,
        ga_date=date(2026, 12, 17),
    ):
        observed = []

        def check(url, contains):
            observed.append((url, contains))
            return result or (True, "HTTP 200")

        rows = step_rows(
            RELEASE,
            CONFIG,
            rcs,
            ga,
            ga_date,
            bool(rcs),
            latest_ga,
            states or {},
            today,
            check,
        )
        return rows, observed

    def test_informational_rc_docs_are_not_checked(self):
        rows, observed = self.rows(["rc3"], False, date(2026, 12, 10))
        self.assertEqual((rows, observed), ([], []))

    def test_rc_url_check_can_complete_when_enabled_in_config(self):
        config = deepcopy(CONFIG)
        config["steps"][1]["informational"] = False
        config["steps"][1]["check"]["url"] = "https://example.test/docs/{version}/{rc}"
        observed = []

        def check(url, contains):
            observed.append((url, contains))
            return True, "HTTP 200"

        rows = step_rows(
            RELEASE,
            config,
            ["rc1", "rc3"],
            False,
            None,
            True,
            None,
            {},
            date(2026, 12, 10),
            check,
        )
        self.assertEqual(
            [(row["step_id"], row["rc"], row["status"]) for row in rows],
            [("2.12", "rc1", "done"), ("2.12", "rc3", "done")],
        )
        self.assertEqual(
            observed,
            [
                ("https://example.test/docs/2.16.0/rc1", None),
                ("https://example.test/docs/2.16.0/rc3", None),
            ],
        )

    def test_before_first_rc_no_url_checks_run(self):
        rows, observed = self.rows([], False, date(2026, 12, 10))
        self.assertEqual((rows, observed), ([], []))

    def test_ga_publication_gates_post_release_steps(self):
        rows, observed = self.rows(["rc3"], True, date(2026, 12, 17), ga_date=None)
        self.assertEqual((rows, observed), ([], []))
        rows, observed = self.rows(
            ["rc3"],
            True,
            date(2026, 12, 17),
            states={("4.5", ""): "done"},
        )
        self.assertEqual(
            [(row["step_id"], row["status"]) for row in rows],
            [("4.6", "done"), ("4.9", "done")],
        )
        self.assertEqual(
            observed,
            [
                (
                    STABLE_DOCS,
                    "url=../2.16/index.html",
                ),
                (START, RELEASE),
            ],
        )

    def test_get_started_is_checked_on_the_publication_day(self):
        # The page is updated on release day: 2.16.0 showed it the day it shipped.
        rows, observed = self.rows(
            [], True, date(2026, 12, 20), ga_date=date(2026, 12, 20)
        )
        self.assertEqual([row["step_id"] for row in rows], ["4.9"])
        self.assertEqual(observed, [(START, RELEASE)])

    def test_late_actual_ga_delays_get_started(self):
        rows, observed = self.rows(
            [], True, date(2026, 12, 19), ga_date=date(2026, 12, 20)
        )
        self.assertEqual((rows, observed), ([], []))

    def test_early_actual_ga_uses_publication_date(self):
        rows, _ = self.rows(
            [],
            True,
            date(2026, 12, 16),
            states={("4.5", ""): "done", ("4.6", ""): "done"},
            ga_date=date(2026, 12, 15),
        )
        self.assertEqual([row["step_id"] for row in rows], ["4.9"])

    def test_done_state_prevents_rechecking(self):
        rows, observed = self.rows(
            ["rc3"],
            True,
            date(2026, 12, 19),
            states={("4.9", ""): "done"},
        )
        self.assertEqual((rows, observed), ([], []))

    def test_newer_ga_stops_get_started_check(self):
        rows, observed = self.rows(
            ["rc3"],
            True,
            date(2026, 12, 19),
            latest_ga="2.17.0",
        )
        self.assertEqual((rows, observed), ([], []))

    def test_timeout_writes_no_row(self):
        rows, observed = self.rows(
            ["rc3"], True, date(2026, 12, 18), result=(None, "HTTP 503")
        )
        self.assertEqual(rows, [])
        self.assertEqual(observed, [(START, RELEASE)])

    def test_missing_version_is_todo(self):
        rows, _ = self.rows(
            [],
            True,
            date(2026, 12, 18),
            result=(False, "HTTP 200; page does not contain 2.16.0"),
        )
        self.assertEqual([row["status"] for row in rows], ["todo"])

    def test_branch_window_opens_before_first_rc(self):
        config = deepcopy(CONFIG)
        config["steps"] = [
            {
                "id": "1.1",
                "window": {"opens": "branch_cut"},
                "check": {"type": "url_exists", "url": DOCS},
            }
        ]
        calls = []
        check = lambda url, contains: (calls.append(url) or True, "HTTP 200")
        self.assertEqual(
            step_rows(
                RELEASE,
                config,
                [],
                False,
                None,
                False,
                None,
                {},
                date(2026, 11, 30),
                check,
            ),
            [],
        )
        rows = step_rows(
            RELEASE,
            config,
            [],
            False,
            None,
            True,
            None,
            {},
            date(2026, 11, 30),
            check,
        )
        self.assertEqual(rows[0]["status"], "done")
        self.assertEqual(calls, [DOCS])

    def test_override_dependency_must_be_done(self):
        config = deepcopy(CONFIG)
        next(step for step in config["steps"] if step["id"] == "4.9")["depends_on"] = [
            "4.6"
        ]
        check = lambda _url, _contains: (True, "HTTP 200")
        rows = step_rows(
            RELEASE,
            config,
            [],
            True,
            date(2026, 12, 17),
            False,
            RELEASE,
            {},
            date(2026, 12, 18),
            check,
        )
        self.assertEqual(rows, [])
        rows = step_rows(
            RELEASE,
            config,
            [],
            True,
            date(2026, 12, 17),
            False,
            RELEASE,
            {("4.6", ""): "done"},
            date(2026, 12, 18),
            check,
        )
        self.assertEqual([row["step_id"] for row in rows], ["4.9"])

    def test_valid_triton_template_renders(self):
        config = deepcopy(CONFIG)
        config["versions"] = {"triton": "3.9.0"}
        config["steps"] = [
            {
                "id": "1.1",
                "check": {
                    "type": "url_exists",
                    "url": "https://example.test/{triton_version}",
                },
            }
        ]
        observed = []

        def check(url, contains):
            observed.append((url, contains))
            return True, "HTTP 200"

        rows = step_rows(
            RELEASE,
            config,
            [],
            False,
            None,
            False,
            None,
            {},
            date(2026, 11, 30),
            check,
        )
        self.assertEqual(observed, [("https://example.test/3.9.0", None)])
        self.assertEqual(rows[0]["status"], "done")

    def test_missing_template_value_skips_only_affected_step(self):
        config = deepcopy(CONFIG)
        config["versions"]["triton"] = None
        config["steps"] = [
            {
                "id": "1.1",
                "check": {
                    "type": "url_exists",
                    "url": "https://example.test/{triton_version}",
                },
            },
            {
                "id": "1.2",
                "check": {"type": "url_exists", "url": "https://example.test/ready"},
            },
        ]
        observed = []

        def check(url, contains):
            observed.append(url)
            return True, "HTTP 200"

        rows = step_rows(
            RELEASE,
            config,
            [],
            False,
            None,
            False,
            None,
            {},
            date(2026, 11, 30),
            check,
        )
        self.assertEqual([row["step_id"] for row in rows], ["1.2"])
        self.assertEqual(observed, ["https://example.test/ready"])

    def test_discovered_link_templates_render(self):
        config = deepcopy(CONFIG)
        config["steps"] = [
            {
                "id": "1.1",
                "check": {
                    "type": "url_exists",
                    "url": "https://example.test/{milestone}/{tracker_issue}",
                    "contains": "{validation_issue_url}",
                },
            }
        ]
        observed = []

        def check(url, contains):
            observed.append((url, contains))
            return True, "HTTP 200"

        def links(_config):
            return {
                "milestone": {"number": 72, "url": "https://github.com/milestone/72"},
                "tracker_issue": {
                    "number": 123,
                    "url": "https://github.com/issues/123",
                },
                "validation_issue": {
                    "number": 456,
                    "url": "https://github.com/issues/456",
                },
            }

        rows = step_rows(
            RELEASE,
            config,
            [],
            False,
            None,
            False,
            None,
            {},
            date(2026, 11, 30),
            check,
            links,
        )
        self.assertEqual(
            observed,
            [("https://example.test/72/123", "https://github.com/issues/456")],
        )
        self.assertEqual(rows[0]["status"], "done")

    def test_google_colab_link_templates_render(self):
        config = deepcopy(CONFIG)
        config["steps"] = [
            {
                "id": "1.1",
                "check": {
                    "type": "url_exists",
                    "url": "https://example.test/{google_colab_issue}",
                    "contains": "{google_colab_issue_url}",
                },
            }
        ]
        observed = []

        def check(url, contains):
            observed.append((url, contains))
            return True, "HTTP 200"

        rows = step_rows(
            RELEASE,
            config,
            [],
            False,
            None,
            False,
            None,
            {},
            date(2026, 11, 30),
            check,
            lambda _config: {
                "google_colab_issue": {
                    "number": 6191,
                    "url": "https://github.com/googlecolab/colabtools/issues/6191",
                }
            },
        )
        self.assertEqual(
            observed,
            [
                (
                    "https://example.test/6191",
                    "https://github.com/googlecolab/colabtools/issues/6191",
                )
            ],
        )
        self.assertEqual(rows[0]["status"], "done")

    def test_google_colab_numeric_override_uses_its_repository(self):
        self.assertEqual(
            link_values(
                {"google_colab_issue": 6191},
                {"google_colab_issue": "googlecolab/colabtools"},
            ),
            {
                "milestone": None,
                "tracker_issue": None,
                "tracker_issue_url": None,
                "validation_issue": None,
                "validation_issue_url": None,
                "release_notes_issue": None,
                "release_notes_issue_url": None,
                "google_colab_issue": 6191,
                "google_colab_issue_url": "https://github.com/googlecolab/colabtools/issues/6191",
            },
        )

    def test_unavailable_discovered_link_skips_only_affected_step(self):
        config = deepcopy(CONFIG)
        config["steps"] = [
            {
                "id": "1.1",
                "check": {
                    "type": "url_exists",
                    "url": "https://example.test/{tracker_issue}",
                },
            },
            {
                "id": "1.2",
                "check": {"type": "url_exists", "url": "https://example.test/ready"},
            },
        ]
        observed = []

        def check(url, _contains):
            observed.append(url)
            return True, "HTTP 200"

        rows = step_rows(
            RELEASE,
            config,
            [],
            False,
            None,
            False,
            None,
            {},
            date(2026, 11, 30),
            check,
            lambda _config: {
                "milestone": None,
                "tracker_issue": None,
                "validation_issue": None,
            },
        )
        self.assertEqual([row["step_id"] for row in rows], ["1.2"])
        self.assertEqual(observed, ["https://example.test/ready"])

    def test_release_file_scalar_link_overrides_render(self):
        config = load_resolved("2.15.1")
        config["links"].update(
            {
                "milestone": 72,
                "tracker_issue": 123456,
                "validation_issue": "https://github.com/pytorch/pytorch/issues/123457",
            }
        )
        config["steps"] = [
            {
                "id": "1.99",
                "check": {
                    "type": "url_exists",
                    "url": "https://example.test/{milestone}/{tracker_issue}/{validation_issue}",
                    "contains": "{tracker_issue_url}",
                },
            }
        ]
        observed = []

        def check(url, contains):
            observed.append((url, contains))
            return True, "HTTP 200"

        def links(resolved):
            return discover_links(
                resolved,
                milestones=lambda _repo: [],
                search=lambda _repo, _query: [],
            )

        rows = step_rows(
            "2.15.1",
            config,
            [],
            False,
            None,
            False,
            None,
            {},
            date(2026, 11, 30),
            check,
            links,
        )
        self.assertEqual(
            observed,
            [
                (
                    "https://example.test/72/123456/123457",
                    "https://github.com/pytorch/pytorch/issues/123456",
                )
            ],
        )
        self.assertEqual(rows[0]["status"], "done")

    def test_release_file_milestone_title_renders_literally(self):
        config = load_resolved("2.16.0")
        config["links"]["milestone"] = "2.16.0"
        config["steps"] = [
            {
                "id": "1.99",
                "check": {
                    "type": "url_exists",
                    "url": "https://example.test/releases/{milestone}/plan",
                },
            }
        ]
        observed = []

        def check(url, contains):
            observed.append((url, contains))
            return True, "HTTP 200"

        rows = step_rows(
            "2.16.0",
            config,
            [],
            False,
            None,
            False,
            None,
            {},
            date(2026, 11, 30),
            check,
            lambda resolved: discover_links(
                resolved,
                milestones=lambda _repo: [],
                search=lambda _repo, _query: [],
            ),
        )
        self.assertEqual(
            observed, [("https://example.test/releases/2.16.0/plan", None)]
        )
        self.assertEqual(rows[0]["status"], "done")

    def test_minor_docs_stable_check_requires_the_release_tag(self):
        for release in ("2.15.0", "2.16.0"):
            with self.subTest(release=release):
                config = load_resolved(release)
                step = next(step for step in config["steps"] if step["id"] == "4.6")
                self.assertEqual(step["check"]["type"], "url_exists")
                self.assertEqual(step["check"]["url"], STABLE_DOCS)
                self.assertEqual(step["check"]["contains"], "url=../{minor}/index.html")
                observed = []
                rows = step_rows(
                    release,
                    config,
                    [],
                    False,
                    date(2026, 12, 17),
                    True,
                    release,
                    {},
                    date(2026, 12, 16),
                    lambda url, _contains: (observed.append(url) or True, "HTTP 200"),
                )
                self.assertNotIn("4.6", [row["step_id"] for row in rows])
                self.assertNotIn(STABLE_DOCS, observed)

    def test_patch_release_excludes_docs_publication_step(self):
        config = load_resolved("2.15.1")
        self.assertNotIn("4.6", [step["id"] for step in config["steps"]])


class TestRefs(TestCase):
    def test_rc_discovery(self):
        from analytics import url_exists_scan

        old = url_exists_scan.github_get
        try:

            def github(path, allow_404=False):
                if "matching-refs" in path:
                    return [
                        {"ref": "refs/tags/v2.16.0-rc3"},
                        {"ref": "refs/tags/v2.16.0-rc1"},
                        {"ref": "refs/tags/v2.16.0-rc4-other"},
                    ]
                return None

            url_exists_scan.github_get = github
            self.assertEqual(release_refs(RELEASE), (["rc1", "rc3"], False, None))
        finally:
            url_exists_scan.github_get = old


if __name__ == "__main__":
    main()
