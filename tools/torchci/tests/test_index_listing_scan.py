import io
import json
import sys
from contextlib import redirect_stdout
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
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
)
from analytics.artifact_sources import download_wheels  # noqa: E402


RELEASE = "2.16.0"
KEY = ArtifactKey("wheel", "torch", "cpu", "3.11", "linux", "x86_64")
URL = "https://download.pytorch.org/whl/test/cpu/torch.whl"
START = datetime(2026, 12, 1, 10, tzinfo=timezone.utc)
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
                    START,
                )
                self.assertEqual([row["verdict"] for row in rows], ["missing"])
                self.assertEqual(event["status"], "todo")
                self.assertIn(folder, json.loads(event["details"])["warnings"][0])

    def test_unfamiliar_wheels_and_docker_tags_produce_unexpected_rows(self):
        upload = "2026-12-01T11:00:00Z"
        for source in ("download.pytorch.org", "pypi", "dockerhub"):
            if source == "dockerhub":
                known = "2.16.0-cuda13.2-cudnn9-runtime"
                extras = ("2.16.0-debug", "2.16.0-debug-devel")
                reader = partial(scan.observed_docker, release=RELEASE)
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
            RELEASE, "rc1", STEP, [ExpectedArtifact(KEY, URL)], [], {}, {}, START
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
            RELEASE, "rc1", STEP, expected, observed, {KEY: 100}, {}, START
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

    def test_older_or_unknown_upload_time_preserves_the_previous_rc_state(self):
        for upload in (None, "2026-11-30T10:00:00Z"):
            with self.subTest(upload=upload):
                with self.assertRaisesRegex(
                    ValueError, "leaving prior observations unchanged"
                ):
                    scan.observation_rows(
                        RELEASE,
                        "rc2",
                        STEP,
                        [ExpectedArtifact(KEY, URL)],
                        [ListedArtifact(KEY, URL, 100, upload)],
                        {},
                        {},
                        START,
                    )

    def test_final_artifacts_need_no_rc_time_evidence(self):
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


class TestRcEvidence(TestCase):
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
    def test_incomplete_or_failed_workflows_are_inconclusive(self, runs):
        for result in ([], [{"conclusion": "failure"}], [{"conclusion": None}]):
            runs.return_value = result
            self.assertIsNone(
                scan.rc_started_at({"ref": "v2.16.0-rc1", "sha": "a" * 40})
            )

    @patch.object(scan, "rc_runs")
    def test_successful_workflows_define_the_upload_window(self, runs):
        runs.return_value = [
            {"conclusion": "success", "created_at": "2026-12-01T10:00:00Z"},
            {"conclusion": "success", "created_at": "2026-12-01T10:01:00Z"},
        ]
        self.assertEqual(
            scan.rc_started_at({"ref": "v2.16.0-rc1", "sha": "a" * 40}), START
        )


class TestCommand(TestCase):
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
                    rc_started_at=Mock(return_value=START),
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

    def test_inconclusive_rc_evidence_never_refreshes_rows_or_fails_the_daily_scan(
        self,
    ):
        sha = "a" * 40
        for started in (None, START):
            with self.subTest(started=started):
                writer = Mock()
                collector = Mock(
                    return_value=(
                        [ExpectedArtifact(KEY, URL)],
                        [ListedArtifact(KEY, URL, 100, "2026-11-30T10:00:00Z")],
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
                    rc_started_at=Mock(return_value=started),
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
                self.assertEqual(result, 0)
                self.assertIn("leaving prior observations unchanged", output.getvalue())
                writer.assert_not_called()
                if started is None:
                    collector.assert_not_called()
                else:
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
