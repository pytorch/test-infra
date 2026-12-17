import io
import json
import sys
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch


sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "analytics"))

from analytics import index_listing_scan as scan  # noqa: E402
from analytics.artifact_listing import (  # noqa: E402
    ArtifactKey,
    docker_key,
    ExpectedArtifact,
    ListedArtifact,
    PublishedFile,
    PYPI_WARNING_SIZE_BYTES,
)
from analytics.artifact_sources import download_wheels  # noqa: E402


RELEASE = "2.16.0"
KEY = ArtifactKey("wheel", "torch", "cpu", "3.11", "linux", "x86_64")
URL = "https://download.pytorch.org/whl/test/cpu/torch.whl"
TARGET = {"release": RELEASE, "ref": "v2.16.0-rc1", "sha": "a" * 40, "rc": "rc1"}
EVIDENCE = {
    "method": "successful_rc_binary_workflows",
    "ref": TARGET["ref"],
    "sha": TARGET["sha"],
    "runs": [],
}
STEP = {
    "id": "2.4",
    "check": {
        "type": "index_listing",
        "index": "download.pytorch.org",
        "channel": "test",
        "package_types": ["wheel", "libtorch"],
    },
}


class TestObservations(TestCase):
    def test_wrong_channel_or_folder_cannot_complete_the_rc_publication_step(self):
        filename = "torch-2.16.0%2Bcu132-cp311-cp311-linux_x86_64.whl"
        key = ArtifactKey("wheel", "torch", "cu132", "3.11", "linux", "x86_64")
        expected = [
            ExpectedArtifact(key, "https://download.pytorch.org/whl/test/cu132/torch/")
        ]
        for folder in ("nightly/cu132", "cu132", "test/cu134"):
            html = f'<a href="https://download.pytorch.org/whl/{folder}/{filename}">torch</a>'.encode()
            with self.subTest(folder=folder):
                files, warnings = download_wheels(
                    RELEASE,
                    "test",
                    lambda _url, method="GET": (
                        200,
                        {
                            "content-length": "100",
                            "last-modified": "Tue, 01 Dec 2026 11:00:00 GMT",
                        },
                        html,
                    ),
                )
                rows, event = scan.observation_rows(
                    RELEASE,
                    "rc1",
                    STEP,
                    expected,
                    scan.observed_wheels(files, RELEASE, "download.pytorch.org"),
                    {},
                    {"warnings": warnings},
                    EVIDENCE,
                )
                self.assertEqual([row["verdict"] for row in rows], ["missing"])
                self.assertEqual(event["status"], "todo")
                self.assertIn(folder, json.loads(event["details"])["warnings"][0])

    def test_unfamiliar_wheels_and_docker_tags_produce_unexpected_rows(self):
        upload = "2026-12-01T11:00:00Z"
        for source in ("download.pytorch.org", "pypi", "dockerhub", "ghcr"):
            if source in ("dockerhub", "ghcr"):
                known = "2.16.0-cuda13.2-cudnn9-runtime"
                extras = ("2.16.0-debug", "2.16.0-debug-devel")
                reader = partial(scan.observed_docker, release=RELEASE, source=source)
            else:
                known = "torch-2.16.0+cpu-cp311-cp311-linux_x86_64.whl"
                extras = (
                    "torch-2.16.0-py3-none-any.whl",
                    "torch-2.16.0-1-py3-none-any.whl",
                )
                reader = partial(scan.observed_wheels, release=RELEASE, source=source)
            files = [
                PublishedFile(name, f"https://example.test/{name}", 100, upload)
                for name in (known, *extras)
            ]
            with self.subTest(source=source):
                expected = [ExpectedArtifact(reader(files[:1])[0].key, files[0].url)]
                rows, event = scan.observation_rows(
                    RELEASE, "", STEP, expected, reader(files), {}, {}
                )
                self.assertEqual(len(rows), 3)
                self.assertEqual(
                    [row["verdict"] for row in rows].count("unexpected"), 2
                )
                self.assertEqual(
                    {row["variant"] for row in rows if row["verdict"] == "unexpected"},
                    set(extras),
                )
                self.assertEqual(
                    {row["observed_url"] for row in rows}, {file.url for file in files}
                )
                self.assertEqual({row["source"] for row in rows}, {source})
                self.assertEqual(event["status"], "done")
                missing, event = scan.observation_rows(
                    RELEASE, "", STEP, expected, reader(files[1:]), {}, {}
                )
                self.assertEqual(
                    [row["verdict"] for row in missing].count("missing"), 1
                )
                self.assertEqual(event["status"], "todo")

    def test_missing_rows_and_step_status_are_written_together(self):
        artifacts, event = scan.observation_rows(
            RELEASE, "rc1", STEP, [ExpectedArtifact(KEY, URL)], [], {}, {}, EVIDENCE
        )
        self.assertEqual(artifacts[0]["verdict"], "missing")
        self.assertEqual(artifacts[0]["rc"], "rc1")
        self.assertEqual(artifacts[0]["source"], "download.pytorch.org")
        self.assertEqual(event["status"], "todo")
        self.assertEqual(event["check_type"], "index_listing")

    def test_flags_are_visible_and_a_new_artifact_has_no_size_comparison(self):
        other = ArtifactKey("wheel", "torch", "cpu", "3.12", "linux", "x86_64")
        expected = [ExpectedArtifact(KEY, URL)]
        observed = [
            ListedArtifact(KEY, URL, 140, "2026-12-01T11:00:00Z"),
            ListedArtifact(other, URL + "2", 200, "2026-12-01T11:00:00Z"),
        ]
        artifacts, event = scan.observation_rows(
            RELEASE, "rc1", STEP, expected, observed, {KEY: 100}, {}, EVIDENCE
        )
        self.assertEqual(
            {row["verdict"] for row in artifacts}, {"size_anomalous", "unexpected"}
        )
        self.assertEqual(event["status"], "done")
        details = json.loads(event["details"])
        self.assertEqual(details["counts"]["size_anomalous"], 1)
        self.assertEqual(details["counts"]["unexpected"], 1)
        self.assertEqual(details["size_comparison_unavailable"], 1)
        self.assertIn("1 unexpected", event["evidence_text"])

    def test_older_or_unknown_upload_time_is_accepted_after_successful_workflows(self):
        for upload in (None, "2026-11-30T10:00:00Z"):
            with self.subTest(upload=upload):
                rows, event = scan.observation_rows(
                    RELEASE,
                    "rc1",
                    STEP,
                    [ExpectedArtifact(KEY, URL)],
                    [ListedArtifact(KEY, URL, 100, upload)],
                    {},
                    {},
                    EVIDENCE,
                )
                self.assertEqual(rows[0]["verdict"], "present")
                self.assertEqual(event["status"], "done")
                self.assertEqual(json.loads(event["details"])["rc_evidence"], EVIDENCE)

    def test_test_artifacts_require_workflow_evidence(self):
        with self.assertRaisesRegex(ValueError, "successful workflow evidence"):
            scan.observation_rows(
                RELEASE, "rc1", STEP, [ExpectedArtifact(KEY, URL)], [], {}, {}
            )

    def test_rc_size_limit_follows_only_the_pypi_publication_subset(self):
        keys = [
            replace(KEY, accelerator=accelerator)
            for accelerator in ("cpu", "cu132", "cu134")
        ]
        keys.append(replace(KEY, os="windows"))
        wheels = [
            ExpectedArtifact(
                key, f"https://download.pytorch.org/whl/test/{key.accelerator}/torch/"
            )
            for key in keys
        ]
        files = [
            PublishedFile(
                f"torch-{RELEASE}+{key.accelerator}-cp311-cp311-{'win_amd64' if key.os == 'windows' else 'linux_x86_64'}.whl",
                f"https://example.test/{key.os}/{key.accelerator}.whl",
                900_000_000,
                None,
            )
            for key in keys
        ]
        step = {**STEP, "check": {**STEP["check"], "package_types": ["wheel"]}}
        with patch.object(
            scan, "wheel_expectations", return_value=wheels
        ), patch.object(
            scan, "pypi_publication_cuda", return_value="cu132"
        ), patch.object(scan, "download_wheels", return_value=(files, [])):
            expected, observed, warnings = scan.collect_step(
                RELEASE, step, object(), {}
            )
        rows, event = scan.observation_rows(
            RELEASE,
            "rc1",
            step,
            expected,
            observed,
            {},
            {"warnings": warnings},
            EVIDENCE,
        )
        oversized = {
            (row["os"], row["accelerator"])
            for row in rows
            if row["verdict"] == "size_anomalous"
        }
        self.assertEqual(oversized, {("linux", "cu132"), ("windows", "cpu")})
        self.assertEqual(event["status"], "done")
        details = json.loads(event["details"])
        self.assertEqual(len(details["size_warnings"]), 2)
        self.assertTrue(
            all(
                warning["limit_bytes"] == PYPI_WARNING_SIZE_BYTES
                for warning in details["size_warnings"]
            )
        )
        self.assertIn("850 MB", event["evidence_text"])

    def test_final_artifacts_need_no_rc_workflow_evidence(self):
        artifacts, event = scan.observation_rows(
            RELEASE,
            "",
            STEP,
            [ExpectedArtifact(KEY, URL)],
            [ListedArtifact(KEY, URL, 100)],
            {},
            {},
        )
        self.assertEqual(event["status"], "done")
        self.assertIsNone(artifacts[0]["vs_previous_pct"])

    def test_docker_runtime_and_devel_have_distinct_identities(self):
        runtime = docker_key(
            PublishedFile("2.16.0-cuda13.2-cudnn9-runtime", URL, 100, None), RELEASE
        )
        devel = docker_key(
            PublishedFile("2.16.0-cuda13.2-cudnn9-devel", URL, 100, None), RELEASE
        )
        self.assertNotEqual(runtime, devel)
        self.assertEqual(runtime.source, "dockerhub")
        self.assertEqual(runtime.variant, "cudnn9-runtime")

    def test_docker_collection_does_not_use_libtorch_publication_policy(self):
        step = {
            "id": "4.4",
            "check": {
                "type": "index_listing",
                "index": "dockerhub",
                "channel": "release",
                "package_types": ["docker"],
            },
        }
        tag = f"{RELEASE}-cuda13.2-cudnn9-runtime"
        url = f"https://hub.docker.com/r/pytorch/pytorch/tags?name={tag}"
        expected = [
            ExpectedArtifact(
                docker_key(PublishedFile(tag, url, None, None), RELEASE), url
            )
        ]
        with patch.object(
            scan,
            "promotion_exclusions",
            side_effect=AssertionError("wheel policy used"),
        ), patch.object(
            scan,
            "built_libtorch_expectations",
            side_effect=AssertionError("libtorch used"),
        ), patch.object(
            scan, "libtorch_expectations", side_effect=AssertionError("libtorch used")
        ), patch.object(
            scan, "docker_expectations", return_value=expected
        ) as policy, patch.object(scan, "docker_files", return_value=[]):
            found, observed, warnings = scan.collect_step(RELEASE, step, object(), {})
        self.assertEqual(found, expected)
        self.assertEqual(observed, [])
        self.assertEqual(warnings, [])
        policy.assert_called_once_with(RELEASE)

    def test_ghcr_collection_uses_rc_docker_policy(self):
        step = {
            "id": "2.17",
            "check": {
                "type": "index_listing",
                "index": "ghcr",
                "channel": "test",
                "package_types": ["docker"],
            },
        }
        expected = [
            ExpectedArtifact(
                ArtifactKey(
                    "docker",
                    "pytorch",
                    "cpu",
                    "",
                    "linux",
                    "aarch64",
                    "ghcr",
                    "runtime",
                ),
                "https://github.com/orgs/pytorch/packages/container/package/pytorch-test",
            )
        ]
        with patch.object(
            scan,
            "ghcr_docker_expectations",
            return_value=expected,
        ) as policy, patch.object(scan, "ghcr_docker_files", return_value=[]) as files:
            found, observed, warnings = scan.collect_step(RELEASE, step, object(), {})
        self.assertEqual(found, expected)
        self.assertEqual(observed, [])
        self.assertEqual(warnings, [])
        policy.assert_called_once_with(RELEASE, "test")
        files.assert_called_once_with(RELEASE, package="pytorch-test")

    def test_ghcr_release_collection_lists_the_production_package(self):
        step = {
            "id": "4.4",
            "check": {
                "type": "index_listing",
                "index": "ghcr",
                "channel": "release",
                "package_types": ["docker"],
            },
        }
        key = ArtifactKey(
            "docker",
            "pytorch",
            "cu135",
            "",
            "linux",
            "x86_64",
            "ghcr",
            "cudnn9-runtime",
        )
        url = "https://github.com/orgs/pytorch/packages/container/package/pytorch"
        tag = PublishedFile(
            f"{RELEASE}-cuda13.5-cudnn9-runtime", url, None, None, "linux", "x86_64"
        )
        with patch.object(
            scan,
            "ghcr_docker_expectations",
            return_value=[ExpectedArtifact(key, url)],
        ) as policy, patch.object(
            scan, "ghcr_docker_files", return_value=[tag]
        ) as files:
            found, observed, _ = scan.collect_step(RELEASE, step, object(), {})
        policy.assert_called_once_with(RELEASE, "release")
        files.assert_called_once_with(RELEASE, package="pytorch")
        self.assertEqual([artifact.key for artifact in found], [key])
        self.assertEqual([artifact.key for artifact in observed], [key])


class TestChecksums(TestCase):
    STEP = {
        "id": "4.12",
        "check": {
            "type": "index_listing",
            "index": "download.pytorch.org",
            "channel": "release",
            "package_types": ["wheel"],
            "require_sha256": True,
        },
    }
    OTHER = replace(KEY, python="3.12")

    def event(self, observed):
        expected = [ExpectedArtifact(KEY, URL), ExpectedArtifact(self.OTHER, URL)]
        return scan.checksum_event(RELEASE, self.STEP, expected, observed)

    def test_every_expected_wheel_needs_a_listed_sha256(self):
        listed = ListedArtifact(KEY, URL + "/a.whl", 100, sha256="0" * 64)
        event = self.event([listed, ListedArtifact(self.OTHER, URL + "/b.whl", 100)])
        self.assertEqual(event["status"], "todo")
        self.assertEqual(
            event["evidence_text"],
            "1/2 expected wheels listed with a SHA256; 1 without one; 0 not listed",
        )
        self.assertEqual(
            json.loads(event["details"]),
            {
                "without_sha256": [URL + "/b.whl"],
                "not_listed": [],
                "missing_artifacts": 0,
            },
        )
        done = replace(listed, key=self.OTHER)
        self.assertEqual(self.event([listed, done])["status"], "done")

    def test_an_unlisted_wheel_cannot_be_done(self):
        event = self.event([ListedArtifact(KEY, URL, 100, sha256="0" * 64)])
        self.assertEqual(event["status"], "todo")
        self.assertEqual(
            json.loads(event["details"])["not_listed"], ["cpu py3.12 linux-x86_64"]
        )


class TestRcEvidence(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.pytorch_path = Path(temp.name)
        self.paths = (
            ".github/workflows/generated-linux-binary-manywheel-nightly.yml",
            ".github/workflows/generated-windows-binary-wheel-nightly.yml",
        )
        for name in self.paths:
            path = self.pytorch_path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("name: binary\n")
        self.runs = [
            {
                "id": index,
                "path": name,
                "status": "completed",
                "conclusion": "success",
                "created_at": "2026-12-01T10:00:00Z",
                "html_url": f"https://example.test/runs/{index}",
            }
            for index, name in enumerate(self.paths, 1)
        ]

    def test_moving_selector_cannot_add_impossible_rc_requirements(self):
        step = {**STEP, "check": {**STEP["check"], "package_types": ["libtorch"]}}
        with patch.object(
            scan, "built_libtorch_expectations", return_value=[]
        ), patch.object(
            scan, "libtorch_expectations", return_value=[ExpectedArtifact(KEY, URL)]
        ), patch.object(scan, "download_libtorch") as download:
            with self.assertRaisesRegex(
                ValueError, "absent from this RC's build matrix"
            ):
                scan.collect_step(RELEASE, step, object(), {})
        download.assert_not_called()

    @patch.object(scan, "rc_runs")
    def test_missing_or_running_binary_workflows_are_inconclusive(self, runs):
        for result in (
            [],
            self.runs[:1],
            [
                *self.runs[:-1],
                {**self.runs[-1], "conclusion": None, "status": "in_progress"},
            ],
            [*self.runs[:-1], {**self.runs[-1], "status": "in_progress"}],
        ):
            runs.return_value = result
            evidence, problems = scan.rc_workflow_evidence(TARGET, self.pytorch_path)
            self.assertIsNone(evidence)
            self.assertTrue(problems)

    @patch.object(scan, "rc_runs")
    def test_successful_workflows_record_the_rc_and_each_run(self, runs):
        runs.return_value = self.runs
        evidence, problems = scan.rc_workflow_evidence(TARGET, self.pytorch_path)
        self.assertEqual(problems, [])
        self.assertEqual(evidence["method"], "successful_rc_binary_workflows")
        self.assertEqual(evidence["sha"], TARGET["sha"])
        self.assertEqual(
            {run["url"] for run in evidence["runs"]},
            {run["html_url"] for run in self.runs},
        )
        runs.assert_called_once_with(scan.REPO, TARGET["ref"], TARGET["sha"])

    @patch.object(scan, "rc_runs")
    def test_completed_unsuccessful_runs_return_links_instead_of_rc_provenance(
        self, runs
    ):
        for conclusion in (
            "failure",
            "cancelled",
            "timed_out",
            "skipped",
            "neutral",
            "action_required",
            None,
        ):
            with self.subTest(conclusion=conclusion):
                unsuccessful = {
                    **self.runs[0],
                    "conclusion": conclusion,
                    "run_attempt": 2,
                }
                runs.return_value = [unsuccessful, *self.runs[1:]]
                evidence, problems = scan.rc_workflow_evidence(
                    TARGET, self.pytorch_path
                )
                self.assertIsNone(evidence)
                self.assertEqual(len(problems), 1)
                self.assertIn(unsuccessful["html_url"], problems[0])
                self.assertIn(conclusion or "no conclusion", problems[0])
                self.assertIn("attempt 2", problems[0])

    @patch.dict(scan.os.environ, {"CLICKHOUSE_ENDPOINT": "https://example.test"})
    def test_unattributed_rc_never_reads_or_writes_stale_test_channel_artifacts(self):
        target = {**TARGET, "ref": f"v{RELEASE}-rc2", "rc": "rc2"}
        stale_url = f"https://download.pytorch.org/whl/test/cpu/torch-{RELEASE}+cpu-cp311-cp311-linux_x86_64.whl"
        cases = {
            "failure": [*self.runs[:-1], {**self.runs[-1], "conclusion": "failure"}],
            "cancelled": [
                *self.runs[:-1],
                {**self.runs[-1], "conclusion": "cancelled"},
            ],
            "timed_out": [
                *self.runs[:-1],
                {**self.runs[-1], "conclusion": "timed_out"},
            ],
            "running": [
                *self.runs[:-1],
                {**self.runs[-1], "status": "in_progress", "conclusion": None},
            ],
            "missing": self.runs[:-1],
        }
        for reason, runs in cases.items():
            with self.subTest(reason=reason):
                summary = self.pytorch_path / f"summary-{reason}.md"
                writer = Mock()
                collector = Mock(
                    return_value=(
                        [ExpectedArtifact(KEY, URL)],
                        [ListedArtifact(KEY, stale_url, 100, "2026-11-30T10:00:00Z")],
                        [],
                    )
                )
                with patch.dict(
                    scan.os.environ, {"GITHUB_STEP_SUMMARY": str(summary)}
                ), patch.multiple(
                    scan,
                    release_target=Mock(return_value=target),
                    load_build_matrix=Mock(return_value=object()),
                    load_resolved=Mock(return_value={"steps": [STEP]}),
                    previous_release=Mock(return_value=None),
                    open_release_milestones=Mock(return_value={RELEASE}),
                    collection_stop_reason=Mock(return_value=None),
                    rc_runs=Mock(return_value=runs),
                    collect_step=collector,
                    insert_clickhouse_rows=writer,
                ), patch.object(
                    scan.subprocess, "check_output", return_value=target["sha"]
                ), redirect_stdout(io.StringIO()) as output:
                    result = scan.main(
                        [
                            "--release",
                            RELEASE,
                            "--pytorch-path",
                            str(self.pytorch_path),
                            "--write-to-clickhouse",
                        ]
                    )
                self.assertEqual(result, 1)
                collector.assert_not_called()
                writer.assert_not_called()
                self.assertIn("::error::", output.getvalue())
                self.assertIn(
                    "no observations were written for those steps",
                    summary.read_text(),
                )
                if reason == "missing":
                    self.assertIn(self.paths[-1], summary.read_text())
                else:
                    self.assertIn(self.runs[-1]["html_url"], output.getvalue())
                    self.assertIn(
                        f"]({self.runs[-1]['html_url']})", summary.read_text()
                    )

    @patch.object(scan, "rc_runs")
    def test_latest_run_of_each_required_workflow_decides_readiness(self, runs):
        pending = {
            **self.runs[0],
            "id": 99,
            "status": "in_progress",
            "conclusion": None,
        }
        runs.return_value = [*self.runs, pending]
        evidence, problems = scan.rc_workflow_evidence(TARGET, self.pytorch_path)
        self.assertIsNone(evidence)
        self.assertTrue(problems)
        failed = {**pending, "status": "completed", "conclusion": "failure"}
        runs.return_value[-1] = failed
        evidence, problems = scan.rc_workflow_evidence(TARGET, self.pytorch_path)
        self.assertIsNone(evidence)
        self.assertIn("failure", problems[0])
        retry = {**failed, "id": 100, "conclusion": "success"}
        runs.return_value.append(retry)
        evidence, problems = scan.rc_workflow_evidence(TARGET, self.pytorch_path)
        self.assertEqual(problems, [])
        self.assertIn(100, [run["id"] for run in evidence["runs"]])

    def test_missing_workflow_configuration_cannot_pass(self):
        for path in self.paths:
            (self.pytorch_path / path).unlink()
        with self.assertRaisesRegex(ValueError, "required RC binary workflows"):
            scan.rc_workflow_evidence(TARGET, self.pytorch_path)

    @patch.object(scan, "rc_runs")
    def test_failed_or_running_docker_does_not_gate_completed_binary_workflows(
        self, runs
    ):
        for status in ("completed", "in_progress"):
            with self.subTest(status=status):
                runs.return_value = [
                    *self.runs,
                    {
                        **self.runs[0],
                        "id": 3,
                        "path": ".github/workflows/docker-release.yml",
                        "status": status,
                        "conclusion": "failure",
                    },
                ]
                evidence, problems = scan.rc_workflow_evidence(
                    TARGET, self.pytorch_path
                )
                self.assertEqual(problems, [])
                self.assertIsNotNone(evidence)
                self.assertEqual(
                    {run["workflow"] for run in evidence["runs"]}, set(self.paths)
                )

    @patch.object(scan, "rc_runs")
    def test_rerunning_an_older_run_uses_its_new_attempt_start_time(self, runs):
        newer_failure = {
            **self.runs[0],
            "id": 99,
            "conclusion": "failure",
            "created_at": "2026-12-01T11:00:00Z",
        }
        retry = {**self.runs[0], "run_started_at": "2026-12-01T12:00:00Z"}
        runs.return_value = [*self.runs[1:], newer_failure, retry]
        evidence, problems = scan.rc_workflow_evidence(TARGET, self.pytorch_path)
        self.assertEqual(problems, [])
        self.assertIsNotNone(evidence)
        self.assertIn(retry["id"], [run["id"] for run in evidence["runs"]])


@patch.dict(scan.os.environ, {"CLICKHOUSE_ENDPOINT": "https://example.test"})
class TestCollectionLifetime(TestCase):
    def setUp(self) -> None:
        self.target = {**TARGET, "ref": "v2.16.0", "rc": ""}
        self.final = [
            {
                "id": step_id,
                "check": {
                    "type": "index_listing",
                    "index": source,
                    "channel": "release",
                    "package_types": packages,
                },
            }
            for step_id, source, packages in (
                ("4.1", "download.pytorch.org", ["wheel", "libtorch"]),
                ("4.2", "pypi", ["wheel"]),
                ("4.4", "ghcr", ["docker"]),
                ("4.19", "dockerhub", ["docker"]),
            )
        ]
        self.config = {
            "steps": [
                {
                    "id": "ga",
                    "check": {
                        "type": "github_ref_exists",
                        "kind": "tag",
                        "ref": "v{version}",
                    },
                },
                {
                    "id": "cancel",
                    "cancels_release": True,
                    "check": {"type": "dev_discuss_post"},
                },
                *self.final,
            ]
        }
        self.states = {("ga", ""): "done"}
        self.details: dict[tuple[str, str], dict[str, int]] = {}
        for patcher in (
            patch.object(scan, "load_resolved", return_value=self.config),
            patch.object(scan, "release_step_events", side_effect=self.events),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def events(self, _release):
        return {
            key: {"status": status, "details": json.dumps(self.details.get(key, {}))}
            for key, status in self.states.items()
        }

    def test_ga_does_not_stop_collection_before_every_final_destination_is_done(self):
        self.assertIsNone(scan.collection_stop_reason(self.target, {RELEASE}))
        for step in self.final[:-1]:
            self.states[(step["id"], "")] = "done"
        self.assertIsNone(scan.collection_stop_reason(self.target, {RELEASE}))
        self.states[(self.final[-1]["id"], "")] = "done"
        self.assertEqual(
            scan.collection_stop_reason(self.target, {RELEASE}),
            "final artifact publication is complete",
        )
        self.assertIsNone(scan.collection_stop_reason(TARGET, {RELEASE}))

    def test_cancelled_and_closed_releases_stop_collection(self):
        self.assertIn("milestone", scan.collection_stop_reason(self.target, set()))
        scan.release_step_events.assert_not_called()
        self.states[("cancel", "")] = "done"
        self.assertEqual(
            scan.collection_stop_reason(TARGET, {RELEASE}), "release is cancelled"
        )

    def test_final_checks_are_derived_from_config_and_informational_ones_are_ignored(
        self,
    ):
        self.states.update({(step["id"], ""): "done" for step in self.final})
        extra = {**self.final[0], "id": "4.9"}
        self.config["steps"].append(extra)
        self.assertIsNone(scan.collection_stop_reason(self.target, {RELEASE}))
        extra["informational"] = True
        self.assertEqual(
            scan.collection_stop_reason(self.target, {RELEASE}),
            "final artifact publication is complete",
        )

    def test_checksums_done_does_not_stop_an_incomplete_or_unrecorded_snapshot(self):
        self.states.update({(step["id"], ""): "done" for step in self.final})
        self.config["steps"].append(
            {
                **self.final[0],
                "id": "4.12",
                "check": {**self.final[0]["check"], "require_sha256": True},
            }
        )
        key = ("4.12", "")
        self.states[key] = "done"
        self.assertIsNone(scan.collection_stop_reason(self.target, {RELEASE}))
        self.details[key] = {"missing_artifacts": 1}
        self.assertIsNone(scan.collection_stop_reason(self.target, {RELEASE}))
        self.details[key] = {"missing_artifacts": 0}
        self.assertEqual(
            scan.collection_stop_reason(self.target, {RELEASE}),
            "final artifact publication is complete",
        )

    def test_closed_historical_listing_step_is_excluded_after_ga(self):
        historical = {**self.final[0], "window": {"closes": "ga"}}
        self.config["steps"].append(historical)
        self.states.update({(step["id"], ""): "done" for step in self.final[1:]})
        self.config["steps"].remove(self.final[0])
        self.assertNotIn(historical, scan.index_steps(self.config, ""))
        self.assertEqual(
            scan.collection_stop_reason(self.target, {RELEASE}),
            "final artifact publication is complete",
        )

    def test_discovery_excludes_finished_releases_and_keeps_stdout_as_json(self):
        self.states.update({(step["id"], ""): "done" for step in self.final})
        with TemporaryDirectory() as directory:
            for release in (RELEASE, "2.15.0", "2.15.1"):
                (Path(directory) / f"{release}.yml").touch()
            with patch.multiple(
                scan,
                RELEASES_DIR=Path(directory),
                open_release_milestones=Mock(return_value={RELEASE, "2.15.0"}),
                release_target=Mock(
                    side_effect=lambda release: {**self.target, "release": release}
                ),
                release_step_events=Mock(
                    side_effect=lambda release: self.events(release)
                    if release == "2.15.0"
                    else {}
                ),
            ), redirect_stdout(io.StringIO()) as output, redirect_stderr(
                io.StringIO()
            ) as log:
                result = scan.main(["--list-targets"])
            self.assertEqual(result, 0)
            self.assertEqual(json.loads(output.getvalue()), [self.target])
            self.assertIn(
                "2.15.0: final artifact publication is complete", log.getvalue()
            )

    def test_explicit_writes_stop_before_collection_when_publication_is_complete(self):
        self.states.update({(step["id"], ""): "done" for step in self.final})
        writer, collector = Mock(), Mock()
        with patch.multiple(
            scan,
            release_target=Mock(return_value=self.target),
            open_release_milestones=Mock(return_value={RELEASE}),
            collect_step=collector,
            insert_clickhouse_rows=writer,
        ), patch.object(scan.subprocess, "check_output") as checkout, redirect_stdout(
            io.StringIO()
        ) as output:
            result = scan.main(
                [
                    "--release",
                    RELEASE,
                    "--pytorch-path",
                    "/unused",
                    "--write-to-clickhouse",
                ]
            )
        self.assertEqual(result, 0)
        self.assertIn("publication is complete", output.getvalue())
        writer.assert_not_called()
        collector.assert_not_called()
        checkout.assert_not_called()

    def test_unavailable_completion_state_prevents_writes(self):
        writer = Mock()
        with patch.multiple(
            scan,
            release_target=Mock(return_value=self.target),
            open_release_milestones=Mock(return_value={RELEASE}),
            release_step_events=Mock(side_effect=OSError("state unavailable")),
            insert_clickhouse_rows=writer,
        ), redirect_stdout(io.StringIO()) as output:
            result = scan.main(
                [
                    "--release",
                    RELEASE,
                    "--pytorch-path",
                    "/unused",
                    "--write-to-clickhouse",
                ]
            )
        self.assertEqual(result, 1)
        self.assertIn("cannot verify collection is still active", output.getvalue())
        writer.assert_not_called()

    def test_completed_releases_remain_available_for_historical_dry_runs(self):
        writer = Mock()
        with patch.multiple(
            scan,
            release_target=Mock(return_value=self.target),
            load_build_matrix=Mock(return_value=object()),
            previous_release=Mock(return_value=None),
            baseline_sizes=Mock(return_value={}),
            collection_stop_reason=Mock(
                side_effect=AssertionError("a historical dry run must remain available")
            ),
            collect_step=Mock(
                return_value=(
                    [ExpectedArtifact(KEY, URL)],
                    [ListedArtifact(KEY, URL, 100)],
                    [],
                )
            ),
            insert_clickhouse_rows=writer,
            write_step_summary=Mock(),
        ), patch.object(
            scan.subprocess, "check_output", return_value=TARGET["sha"]
        ), redirect_stdout(io.StringIO()) as output:
            result = scan.main(["--release", RELEASE, "--pytorch-path", "/unused"])
        self.assertEqual(result, 0)
        self.assertIn('"misc.release_artifact_observation"', output.getvalue())
        scan.release_step_events.assert_not_called()
        writer.assert_not_called()


class TestCommand(TestCase):
    def test_ghcr_step_is_collected_without_binary_workflow_evidence(self):
        ghcr_step = {
            "id": "2.17",
            "check": {
                "type": "index_listing",
                "index": "ghcr",
                "channel": "test",
                "package_types": ["docker"],
            },
        }
        image = ArtifactKey(
            "docker", "pytorch", "cu135", "", "linux", "x86_64", "ghcr", "runtime"
        )
        expected = [ExpectedArtifact(image, URL)]
        collector = Mock(
            return_value=(expected, [ListedArtifact(image, URL, None, None)], [])
        )
        with patch.multiple(
            scan,
            release_target=Mock(return_value=TARGET),
            load_build_matrix=Mock(return_value=object()),
            load_resolved=Mock(return_value={"steps": [STEP, ghcr_step]}),
            previous_release=Mock(return_value=None),
            rc_workflow_evidence=Mock(
                return_value=(None, ["No successful binary workflow evidence"])
            ),
            collect_step=collector,
            write_step_summary=Mock(),
        ), patch.object(
            scan.subprocess, "check_output", return_value=TARGET["sha"]
        ), redirect_stdout(io.StringIO()) as output:
            result = scan.main(["--release", RELEASE, "--pytorch-path", "/unused"])
        self.assertEqual(result, 1)
        self.assertEqual([c.args[1]["id"] for c in collector.call_args_list], ["2.17"])
        events = [
            json.loads(line)["rows"][0]
            for line in output.getvalue().splitlines()
            if line.startswith('{"table": "misc.release_event"')
        ]
        self.assertEqual(
            [(e["step_id"], e["status"]) for e in events], [("2.17", "done")]
        )

    def test_no_workflow_evidence_fails_the_job_and_writes_a_skipped_summary(self):
        writer = Mock()
        with TemporaryDirectory() as directory:
            summary = Path(directory) / "summary.md"
            with patch.dict(
                scan.os.environ, {"GITHUB_STEP_SUMMARY": str(summary)}
            ), patch.multiple(
                scan,
                release_target=Mock(return_value=TARGET),
                load_build_matrix=Mock(return_value=object()),
                load_resolved=Mock(return_value={"steps": [STEP]}),
                previous_release=Mock(return_value=None),
                rc_workflow_evidence=Mock(
                    return_value=(None, ["No successful binary workflow evidence"])
                ),
                insert_clickhouse_rows=writer,
            ), patch.object(
                scan.subprocess, "check_output", return_value=TARGET["sha"]
            ), redirect_stdout(io.StringIO()) as output:
                result = scan.main(["--release", RELEASE, "--pytorch-path", "/unused"])
            self.assertEqual(result, 1)
            self.assertIn("::error::", output.getvalue())
            self.assertIn("Artifact collection skipped", summary.read_text())
            self.assertIn(
                "no observations were written for those steps", summary.read_text()
            )
            writer.assert_not_called()

    def test_stray_nightly_links_are_reported_with_and_without_the_correct_wheel(self):
        sha = "a" * 40
        filename = "torch-2.16.0%2Bcpu-cp311-cp311-linux_x86_64.whl"
        correct = f"https://download.pytorch.org/whl/test/cpu/{filename}"
        stray = f"https://download.pytorch.org/whl/nightly/cpu/{filename}"
        step = {**STEP, "check": {**STEP["check"], "package_types": ["wheel"]}}
        for links in ((correct, stray), (stray, correct), (stray,)):
            with self.subTest(links=links):
                html = "".join(f'<a href="{link}">torch</a>' for link in links).encode()

                def read(url, method="GET"):
                    if method == "GET":
                        return 200, {}, html
                    self.assertEqual(url, correct)
                    return (
                        200,
                        {
                            "content-length": "100",
                            "last-modified": "Tue, 01 Dec 2026 11:00:00 GMT",
                        },
                        b"",
                    )

                writer = Mock()
                with patch.multiple(
                    scan,
                    release_target=Mock(
                        return_value={
                            "release": RELEASE,
                            "ref": "v2.16.0-rc1",
                            "sha": sha,
                            "rc": "rc1",
                        }
                    ),
                    load_build_matrix=Mock(return_value=object()),
                    load_resolved=Mock(return_value={"steps": [step]}),
                    previous_release=Mock(return_value=None),
                    rc_workflow_evidence=Mock(return_value=(EVIDENCE, [])),
                    pypi_expectations=Mock(return_value=[]),
                    wheel_expectations=Mock(return_value=[ExpectedArtifact(KEY, URL)]),
                    download_wheels=partial(download_wheels, read=read),
                    insert_clickhouse_rows=writer,
                    write_step_summary=Mock(),
                ), patch.object(
                    scan.subprocess, "check_output", return_value=sha
                ), redirect_stdout(io.StringIO()) as output:
                    result = scan.main(
                        ["--release", RELEASE, "--pytorch-path", "/unused"]
                    )
                self.assertEqual(result, 0)
                self.assertIn("::warning::", output.getvalue())
                self.assertIn(f"rejected wheel link {stray}", output.getvalue())
                records = [
                    json.loads(line)
                    for line in output.getvalue().splitlines()
                    if line.startswith("{")
                ]
                rows = records[0]["rows"]
                event = records[1]["rows"][0]
                present = correct in links
                self.assertEqual(
                    [row["verdict"] for row in rows],
                    ["present" if present else "missing"],
                )
                self.assertEqual(event["status"], "done" if present else "todo")
                warnings = json.loads(event["details"])["warnings"]
                self.assertEqual(len(warnings), 1)
                self.assertIn(stray, warnings[0])
                writer.assert_not_called()

    @patch.dict(scan.os.environ, {"CLICKHOUSE_ENDPOINT": "https://example.test"})
    def test_explicit_write_appends_artifacts_before_the_step(self):
        sha = "a" * 40
        step = {**STEP, "check": {**STEP["check"], "channel": "release"}}
        writer = Mock()
        with patch.multiple(
            scan,
            release_target=Mock(
                return_value={
                    "release": RELEASE,
                    "ref": "v2.16.0",
                    "sha": sha,
                    "rc": "",
                }
            ),
            load_build_matrix=Mock(return_value=object()),
            load_resolved=Mock(return_value={"steps": [step]}),
            previous_release=Mock(return_value=None),
            baseline_sizes=Mock(return_value={}),
            open_release_milestones=Mock(return_value={RELEASE}),
            collection_stop_reason=Mock(return_value=None),
            collect_step=Mock(
                return_value=(
                    [ExpectedArtifact(KEY, URL)],
                    [ListedArtifact(KEY, URL, 100)],
                    [],
                )
            ),
            insert_clickhouse_rows=writer,
            write_step_summary=Mock(),
        ), patch.object(
            scan.subprocess, "check_output", return_value=sha
        ), redirect_stdout(io.StringIO()):
            result = scan.main(
                [
                    "--release",
                    RELEASE,
                    "--pytorch-path",
                    "/unused",
                    "--write-to-clickhouse",
                ]
            )
        self.assertEqual(result, 0)
        self.assertEqual(
            [call.args[0] for call in writer.call_args_list],
            ["misc.release_artifact_observation", "misc.release_event"],
        )

    @patch.dict(scan.os.environ, {"CLICKHOUSE_ENDPOINT": "https://example.test"})
    def test_a_sha256_step_saves_wheels_and_libtorch_before_its_status(self):
        sha = "a" * 40
        library = replace(KEY, package_type="libtorch", project="libtorch", python="")
        check = {
            "type": "index_listing",
            "index": "download.pytorch.org",
            "channel": "release",
            "package_types": ["wheel", "libtorch"],
            "require_sha256": True,
        }
        target = {"release": RELEASE, "ref": "v2.16.0", "sha": sha, "rc": ""}
        steps = [{"id": "4.12", "check": check}]
        writer, baseline = Mock(), Mock(return_value={})
        with patch.multiple(
            scan,
            release_target=Mock(return_value=target),
            load_build_matrix=Mock(return_value=object()),
            load_resolved=Mock(return_value={"steps": steps}),
            previous_release=Mock(return_value=None),
            baseline_sizes=baseline,
            open_release_milestones=Mock(return_value={RELEASE}),
            collection_stop_reason=Mock(return_value=None),
            collect_step=Mock(
                return_value=(
                    [ExpectedArtifact(KEY, URL), ExpectedArtifact(library, URL)],
                    [ListedArtifact(KEY, URL, 100, sha256="0" * 64)],
                    [],
                )
            ),
            insert_clickhouse_rows=writer,
            write_step_summary=Mock(),
        ), patch.object(
            scan.subprocess, "check_output", return_value=sha
        ), redirect_stdout(io.StringIO()):
            result = scan.main(
                [
                    "--release",
                    RELEASE,
                    "--pytorch-path",
                    "/unused",
                    "--write-to-clickhouse",
                ]
            )
        self.assertEqual(result, 0)
        self.assertEqual(
            [call.args[0] for call in writer.call_args_list],
            ["misc.release_artifact_observation", "misc.release_event"],
        )
        rows = writer.call_args_list[0].args[1]
        self.assertCountEqual(
            [row["package_type"] for row in rows], ["wheel", "libtorch"]
        )
        event = writer.call_args.args[1][0]
        self.assertEqual((event["step_id"], event["status"]), ("4.12", "done"))
        self.assertEqual(json.loads(event["details"])["missing_artifacts"], 1)

    @patch.dict(scan.os.environ, {"CLICKHOUSE_ENDPOINT": "https://example.test"})
    def test_steps_listing_the_same_files_record_them_once(self):
        sha = "a" * 40
        listing = {
            "type": "index_listing",
            "index": "download.pytorch.org",
            "channel": "release",
            "package_types": ["wheel", "libtorch"],
        }
        target = {"release": RELEASE, "ref": "v2.16.0", "sha": sha, "rc": ""}
        steps = [
            {"id": "4.1", "check": listing},
            {"id": "4.12", "check": {**listing, "require_sha256": True}},
        ]
        writer = Mock()
        with patch.multiple(
            scan,
            release_target=Mock(return_value=target),
            load_build_matrix=Mock(return_value=object()),
            load_resolved=Mock(return_value={"steps": steps}),
            previous_release=Mock(return_value=None),
            baseline_sizes=Mock(return_value={}),
            open_release_milestones=Mock(return_value={RELEASE}),
            collection_stop_reason=Mock(return_value=None),
            collect_step=Mock(
                return_value=(
                    [ExpectedArtifact(KEY, URL)],
                    [ListedArtifact(KEY, URL, 100, sha256="0" * 64)],
                    [],
                )
            ),
            insert_clickhouse_rows=writer,
            write_step_summary=Mock(),
        ), patch.object(
            scan.subprocess, "check_output", return_value=sha
        ), redirect_stdout(io.StringIO()):
            result = scan.main(
                [
                    "--release",
                    RELEASE,
                    "--pytorch-path",
                    "/unused",
                    "--write-to-clickhouse",
                ]
            )
        self.assertEqual(result, 0)
        self.assertEqual(
            [call.args[0] for call in writer.call_args_list],
            [
                "misc.release_artifact_observation",
                "misc.release_event",
                "misc.release_event",
            ],
        )
        self.assertEqual(
            [
                call.args[1][0]["step_id"]
                for call in writer.call_args_list
                if call.args[0] == "misc.release_event"
            ],
            ["4.1", "4.12"],
        )

    def test_release_channel_is_listed_from_the_newest_rc_before_the_ga_tag(self):
        release_step = {"id": "4.1", "check": {**STEP["check"], "channel": "release"}}
        # The GHCR and Docker Hub images are built from the GA tag, not an RC.
        ghcr = {**release_step["check"], "index": "ghcr", "package_types": ["docker"]}
        ghcr_step = {"id": "4.4", "check": ghcr}
        docker = {**release_step["check"], "index": "dockerhub", "package_types": []}
        docker_step = {"id": "4.19", "check": docker}
        listed = [ListedArtifact(KEY, URL, 100)]
        collector = Mock(return_value=([ExpectedArtifact(KEY, URL)], listed, []))
        for evidence, collected in ((EVIDENCE, ["2.4", "4.1"]), (None, ["4.1"])):
            with self.subTest(rc_evidence=evidence is not None):
                collector.reset_mock()
                with patch.multiple(
                    scan,
                    release_target=Mock(return_value=TARGET),
                    load_build_matrix=Mock(return_value=object()),
                    load_resolved=Mock(
                        return_value={
                            "steps": [STEP, release_step, ghcr_step, docker_step]
                        }
                    ),
                    previous_release=Mock(return_value=None),
                    rc_workflow_evidence=Mock(return_value=(evidence, [])),
                    collect_step=collector,
                    write_step_summary=Mock(),
                ), patch.object(
                    scan.subprocess, "check_output", return_value=TARGET["sha"]
                ), redirect_stdout(io.StringIO()) as output:
                    scan.main(["--release", RELEASE, "--pytorch-path", "/unused"])
                self.assertEqual(
                    [c.args[1]["id"] for c in collector.call_args_list], collected
                )
                events = [
                    json.loads(line)["rows"][0]
                    for line in output.getvalue().splitlines()
                    if line.startswith('{"table": "misc.release_event"')
                ]
                self.assertEqual(events[-1]["step_id"], "4.1")
                self.assertEqual(events[-1]["rc"], "")
                self.assertEqual(events[-1]["status"], "done")

    @patch.dict(
        scan.os.environ,
        {"CLICKHOUSE_ENDPOINT": "https://example.test", "GITHUB_STEP_SUMMARY": ""},
    )
    def test_rc_writes_depend_on_workflows_instead_of_upload_timestamps(
        self,
    ):
        sha = "a" * 40
        for evidence, upload in (
            (None, None),
            (EVIDENCE, None),
            (EVIDENCE, "2026-11-30T10:00:00Z"),
        ):
            with self.subTest(evidence=evidence, upload=upload):
                writer = Mock()
                collector = Mock(
                    return_value=(
                        [ExpectedArtifact(KEY, URL)],
                        [ListedArtifact(KEY, URL, 100, upload)],
                        ["rejected wheel link from nightly"],
                    )
                )
                with patch.multiple(
                    scan,
                    release_target=Mock(
                        return_value={
                            "release": RELEASE,
                            "ref": "v2.16.0-rc1",
                            "sha": sha,
                            "rc": "rc1",
                        }
                    ),
                    load_build_matrix=Mock(return_value=object()),
                    load_resolved=Mock(return_value={"steps": [STEP]}),
                    previous_release=Mock(return_value=None),
                    rc_workflow_evidence=Mock(
                        return_value=(
                            evidence,
                            []
                            if evidence
                            else ["No successful binary workflow evidence"],
                        )
                    ),
                    open_release_milestones=Mock(return_value={RELEASE}),
                    collection_stop_reason=Mock(return_value=None),
                    collect_step=collector,
                    insert_clickhouse_rows=writer,
                    write_step_summary=Mock(),
                ), patch.object(
                    scan.subprocess, "check_output", return_value=sha
                ), redirect_stdout(io.StringIO()) as output:
                    result = scan.main(
                        [
                            "--release",
                            RELEASE,
                            "--pytorch-path",
                            "/unused",
                            "--write-to-clickhouse",
                        ]
                    )
                if evidence is None:
                    self.assertEqual(result, 1)
                    self.assertIn("::error::", output.getvalue())
                    self.assertIn("artifact collection skipped", output.getvalue())
                    writer.assert_not_called()
                    collector.assert_not_called()
                else:
                    self.assertEqual(result, 0)
                    self.assertEqual(writer.call_count, 2)
                    self.assertIn(
                        "::warning::rejected wheel link from nightly", output.getvalue()
                    )

    def test_dry_run_does_not_write_and_one_failed_index_does_not_hide_another(self):
        sha = "a" * 40
        steps = [
            {
                "id": "4.1",
                "check": {
                    "type": "index_listing",
                    "index": "download.pytorch.org",
                    "channel": "release",
                    "package_types": ["wheel"],
                },
            },
            {
                "id": "4.2",
                "check": {
                    "type": "index_listing",
                    "index": "pypi",
                    "channel": "release",
                    "package_types": ["wheel"],
                },
            },
        ]
        writer = Mock()
        with patch.multiple(
            scan,
            release_target=Mock(
                return_value={
                    "release": RELEASE,
                    "ref": "v2.16.0",
                    "sha": sha,
                    "rc": "",
                }
            ),
            load_build_matrix=Mock(return_value=object()),
            load_resolved=Mock(return_value={"steps": steps}),
            previous_release=Mock(return_value="2.15.0"),
            collect_step=Mock(
                side_effect=[
                    OSError("index unavailable"),
                    ([ExpectedArtifact(KEY, URL)], [ListedArtifact(KEY, URL, 100)], []),
                ]
            ),
            baseline_sizes=Mock(return_value={}),
            insert_clickhouse_rows=writer,
            write_step_summary=Mock(),
        ), patch.object(
            scan.subprocess, "check_output", return_value=sha
        ), redirect_stdout(io.StringIO()) as output:
            result = scan.main(["--release", RELEASE, "--pytorch-path", "/unused"])
        self.assertEqual(result, 1)
        self.assertIn("index unavailable", output.getvalue())
        records = [
            json.loads(line)
            for line in output.getvalue().splitlines()
            if line.startswith("{")
        ]
        self.assertEqual(
            [
                row["step_id"]
                for record in records
                if record["table"] == "misc.release_event"
                for row in record["rows"]
            ],
            ["4.2"],
        )
        writer.assert_not_called()
