import json
import sys
from copy import deepcopy
from datetime import date
from pathlib import Path
from unittest import main, TestCase
from urllib.error import HTTPError, URLError


sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "analytics"))

from analytics.url_exists_scan import probe_url, release_refs, step_rows  # noqa: E402
from torchci.release_portal_config import discover_links, load_resolved  # noqa: E402


RELEASE = "2.16.0"
DOCS = "https://docs.pytorch.org/docs/2.16/"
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
        rows, observed = self.rows(["rc3"], True, date(2026, 12, 17))
        self.assertEqual((rows, observed), ([], []))
        rows, observed = self.rows(
            ["rc3"],
            True,
            date(2026, 12, 18),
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
                    "https://docs.pytorch.org/docs/pytorch-versions.json",
                    '"name": "v2.16.0 (stable)",\n'
                    '    "version": "2.16",\n'
                    '    "url": "https://docs.pytorch.org/docs/2.16/",\n'
                    '    "preferred": true',
                ),
                ("https://docs.pytorch.org/docs/2.16/index.html", None),
                (START, RELEASE),
            ],
        )

    def test_late_actual_ga_delays_get_started(self):
        rows, observed = self.rows(
            [], True, date(2026, 12, 20), ga_date=date(2026, 12, 20)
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

    def test_ga_window_waits_for_release_publication(self):
        config = deepcopy(CONFIG)
        config["steps"] = [
            {
                "id": "4.6",
                "window": {"opens": "ga"},
                "check": {"type": "url_exists", "url": DOCS},
            }
        ]
        calls = []

        def check(url, contains):
            calls.append((url, contains))
            return True, "HTTP 200"

        self.assertEqual(
            step_rows(
                RELEASE,
                config,
                [],
                True,
                date(2026, 12, 17),
                False,
                RELEASE,
                {},
                date(2026, 12, 16),
                check,
            ),
            [],
        )
        rows = step_rows(
            RELEASE,
            config,
            [],
            True,
            date(2026, 12, 17),
            False,
            RELEASE,
            {},
            date(2026, 12, 17),
            check,
        )
        self.assertEqual(rows[0]["status"], "done")
        self.assertEqual(calls, [(DOCS, None)])

    def test_required_urls_must_exist(self):
        config = deepcopy(CONFIG)
        config["steps"] = [
            {
                "id": "4.6",
                "check": {
                    "type": "url_exists",
                    "url": "https://example.test/catalogue",
                    "contains": "stable",
                    "required_urls": ["https://example.test/{minor}/index.html"],
                },
            }
        ]
        observed = []

        def check(url, contains):
            observed.append((url, contains))
            if url.endswith("index.html"):
                return False, "HTTP 404"
            return True, "HTTP 200; page contains stable"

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
        self.assertEqual(rows[0]["status"], "todo")
        self.assertEqual(
            rows[0]["evidence_url"], "https://example.test/2.16/index.html"
        )
        self.assertEqual(
            observed,
            [
                ("https://example.test/catalogue", "stable"),
                ("https://example.test/2.16/index.html", None),
            ],
        )
        self.assertEqual(
            json.loads(rows[0]["details"])["http_checks"],
            [
                {
                    "url": "https://example.test/catalogue",
                    "evidence": "HTTP 200; page contains stable",
                },
                {
                    "url": "https://example.test/2.16/index.html",
                    "evidence": "HTTP 404",
                },
            ],
        )

    def test_primary_failure_does_not_probe_required_urls(self):
        config = deepcopy(CONFIG)
        config["steps"] = [
            {
                "id": "4.6",
                "check": {
                    "type": "url_exists",
                    "url": "https://example.test/catalogue",
                    "contains": "stable",
                    "required_urls": ["https://example.test/{minor}/index.html"],
                },
            }
        ]
        observed = []

        def check(url, contains):
            observed.append((url, contains))
            return False, "HTTP 200; page does not contain stable"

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
        self.assertEqual(rows[0]["status"], "todo")
        self.assertEqual(
            observed, [("https://example.test/catalogue", "stable")]
        )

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

    def test_minor_docs_stable_check_waits_for_ga(self):
        for release in ("2.15.0", "2.16.0"):
            with self.subTest(release=release):
                config = load_resolved(release)
                config["steps"] = [
                    step for step in config["steps"] if step["id"] == "4.6"
                ]
                self.assertEqual(config["steps"][0]["check"]["type"], "url_exists")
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
                self.assertEqual((rows, observed), ([], []))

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
