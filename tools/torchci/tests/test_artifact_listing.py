import sys
from pathlib import Path
from unittest import main, TestCase


sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "analytics"))

from analytics.artifact_listing import (  # noqa: E402
    ArtifactKey,
    docker_tags,
    ExpectedArtifact,
    list_docker_tags,
    ListedArtifact,
    parse_simple_index,
    pypi_files,
    PYPI_WARNING_SIZE_BYTES,
    reconcile,
    wheel_key,
)


class TestSimpleIndex(TestCase):
    def test_upload_time_and_fragment_are_parsed(self):
        html = (
            '<a href="/whl/test/cpu/torch-2.15.0%2Bcpu-cp311-cp311-linux_s390x.whl'
            '#sha256=abc" data-upload-time="2026-10-27T22:25:11Z">torch</a>'
            '<a href="https://elsewhere.example/a.whl">foreign</a>'
        )
        links = parse_simple_index(
            html, "https://download.pytorch.org/whl/test/cpu/torch/"
        )
        self.assertEqual(len(links), 1)
        self.assertEqual(
            links[0].url,
            "https://download.pytorch.org/whl/test/cpu/torch-2.15.0%2Bcpu-cp311-cp311-linux_s390x.whl",
        )
        self.assertEqual(links[0].uploaded_at, "2026-10-27T22:25:11Z")

    def test_only_a_pep_503_sha256_fragment_is_kept(self):
        digest = "0123456789abcdef" * 4
        links = parse_simple_index(
            f'<a href="/whl/cpu/a.whl#sha256={digest}">a</a>'
            '<a href="/whl/cpu/b.whl#sha256=abc">b</a>'
            '<a href="/whl/cpu/c.whl">c</a>',
            "https://download.pytorch.org/whl/torch/",
        )
        self.assertEqual([link.sha256 for link in links], [digest, None, None])

    def test_download_mirror_links_are_preserved(self):
        links = parse_simple_index(
            '<a href="https://download-r2.pytorch.org/whl/cpu/torch.whl">torch</a>',
            "https://download.pytorch.org/whl/torch/",
        )
        self.assertEqual(len(links), 1)


class TestPublishedApis(TestCase):
    def test_docker_platform_images_keep_their_own_sizes(self):
        files = docker_tags(
            {
                "results": [
                    {
                        "name": "2.16.0-cuda13.2-cudnn9-runtime",
                        "full_size": 999,
                        "images": [
                            {"architecture": "amd64", "os": "linux", "size": 100},
                            {"architecture": "arm64", "os": "linux", "size": 90},
                        ],
                    }
                ]
            }
        )
        self.assertEqual(
            [(file.arch, file.size_bytes) for file in files],
            [("x86_64", 100), ("aarch64", 90)],
        )

    def test_pypi_file_metadata(self):
        files = pypi_files(
            {
                "urls": [
                    {
                        "filename": "torch-2.15.0-cp311-cp311-macosx_14_0_arm64.whl",
                        "url": "https://files.pythonhosted.org/torch.whl",
                        "size": 138527954,
                        "upload_time_iso_8601": "2026-10-28T15:16:30Z",
                    }
                ]
            }
        )
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0].size_bytes, 138527954)
        self.assertEqual(files[0].uploaded_at, "2026-10-28T15:16:30Z")

    def test_docker_tag_metadata(self):
        tags = docker_tags(
            {
                "results": [
                    {
                        "name": "2.15.0-cuda13.2-cudnn9-runtime",
                        "full_size": 3290864099,
                        "last_updated": "2026-10-28T18:51:54Z",
                    }
                ]
            }
        )
        self.assertEqual(len(tags), 1)
        self.assertEqual(tags[0].size_bytes, 3290864099)
        self.assertIn("2.15.0-cuda13.2-cudnn9-runtime", tags[0].url)

    def test_docker_pages_are_complete_and_release_scoped(self):
        first = "https://hub.docker.com/v2/repositories/pytorch/pytorch/tags?page_size=100&name=2.15.0"
        second = "https://hub.docker.com/v2/repositories/pytorch/pytorch/tags?name=2.15.0&page=2&page_size=100"
        pages = {
            first: {
                "results": [
                    {"name": "2.15.0-cuda13.2-cudnn9-runtime"},
                    {"name": "2.15.1-cuda13.2-cudnn9-runtime"},
                ],
                "next": second,
            },
            second: {
                "results": [{"name": "2.15.0-cuda13.4-cudnn9-devel"}],
                "next": None,
            },
        }
        seen = []

        def get_json(url):
            seen.append(url)
            return pages[url]

        self.assertEqual(
            [file.filename for file in list_docker_tags("2.15.0", get_json)],
            ["2.15.0-cuda13.2-cudnn9-runtime", "2.15.0-cuda13.4-cudnn9-devel"],
        )
        self.assertEqual(seen, [first, second])

    def test_docker_pagination_rejects_cycles_and_foreign_hosts(self):
        first = "https://hub.docker.com/v2/repositories/pytorch/pytorch/tags?page_size=100&name=2.15.0"
        with self.assertRaisesRegex(ValueError, "pagination"):
            list_docker_tags("2.15.0", lambda _: {"results": [], "next": first})
        with self.assertRaisesRegex(ValueError, "pagination"):
            list_docker_tags(
                "2.15.0",
                lambda _: {"results": [], "next": "https://elsewhere.example/tags"},
            )


class TestWheelCoordinates(TestCase):
    def test_real_free_threaded_wheel_uses_its_abi_tag(self):
        key = wheel_key("torch-2.16.0+cpu-cp314-cp314t-linux_x86_64.whl", "cpu")
        self.assertEqual(key.python, "3.14t")

    def test_platforms_and_python_abi(self):
        examples = [
            (
                "torch-2.15.0+cpu-cp311-cp311-linux_s390x.whl",
                "cpu",
                "3.11",
                "linux",
                "s390x",
            ),
            (
                "torch-2.15.0-cp314t-cp314t-macosx_14_0_arm64.whl",
                "cpu",
                "3.14t",
                "macos",
                "arm64",
            ),
            (
                "torch-2.15.0-cp315-cp315-win_amd64.whl",
                "cpu",
                "3.15",
                "windows",
                "x86_64",
            ),
        ]
        for filename, accelerator, python, os, arch in examples:
            with self.subTest(filename=filename):
                self.assertEqual(
                    wheel_key(filename, accelerator),
                    ArtifactKey("wheel", "torch", accelerator, python, os, arch),
                )

    def test_release_version_is_exact_and_ignores_local_accelerator_suffix(self):
        filename = "torch-2.15.0+cpu-cp311-cp311-linux_x86_64.whl"
        self.assertEqual(
            wheel_key(filename, "cpu", "2.15.0"),
            ArtifactKey("wheel", "torch", "cpu", "3.11", "linux", "x86_64"),
        )
        self.assertIsNone(wheel_key(filename, "cpu", "2.15.1"))
        self.assertIsNone(wheel_key(filename, "cpu", "2.15"))


class TestReconcile(TestCase):
    KEY = ArtifactKey("wheel", "torch", "cpu", "3.11", "linux", "x86_64")
    OTHER = ArtifactKey("wheel", "torch", "cpu", "3.12", "linux", "x86_64")

    def test_pypi_size_warning_applies_with_or_without_a_previous_size(self):
        expected = [
            ExpectedArtifact(
                self.KEY, "https://example.test/torch.whl", PYPI_WARNING_SIZE_BYTES
            )
        ]
        for baseline in ({}, {self.KEY: 800_000_000}):
            for size, verdict in (
                (849_999_999, "present"),
                (850_000_000, "present"),
                (850_000_001, "size_anomalous"),
            ):
                with self.subTest(baseline=baseline, size=size):
                    rows = reconcile(
                        expected,
                        [ListedArtifact(self.KEY, expected[0].url, size)],
                        baseline,
                    )
                    self.assertEqual(rows[0]["verdict"], verdict)
                    if not baseline:
                        self.assertIsNone(rows[0]["vs_previous_pct"])
        rows = reconcile(
            expected,
            [ListedArtifact(self.KEY, expected[0].url, 140_000_000)],
            {self.KEY: 100_000_000},
        )
        self.assertEqual(rows[0]["verdict"], "size_anomalous")

    def test_other_publications_do_not_inherit_the_pypi_size_limit(self):
        for package, project, source in (
            ("wheel", "torch", "download.pytorch.org"),
            ("libtorch", "libtorch", "download.pytorch.org"),
            ("docker", "pytorch", "dockerhub"),
        ):
            key = ArtifactKey(package, project, "cpu", "", "linux", "x86_64", source)
            rows = reconcile(
                [ExpectedArtifact(key, "https://example.test/artifact")],
                [ListedArtifact(key, "https://example.test/artifact", 3_000_000_000)],
                {},
            )
            self.assertEqual(rows[0]["verdict"], "present")

    def test_another_destination_cannot_satisfy_a_missing_artifact(self):
        pypi = ArtifactKey("wheel", "torch", "cpu", "3.11", "linux", "x86_64", "pypi")
        rows = reconcile(
            [ExpectedArtifact(pypi, "https://pypi.org/torch")],
            [ListedArtifact(self.KEY, "https://download.pytorch.org/torch.whl", 100)],
            {},
        )
        self.assertEqual(
            {(row["source"], row["verdict"]) for row in rows},
            {("pypi", "missing"), ("download.pytorch.org", "unexpected")},
        )

    def test_missing_anomalous_and_unexpected(self):
        expected = [ExpectedArtifact(self.KEY, "https://example.test/torch311.whl")]
        observed = [
            ListedArtifact(self.OTHER, "https://example.test/torch312.whl", 200)
        ]
        rows = reconcile(expected, observed, {}, 50)
        self.assertEqual({row["verdict"] for row in rows}, {"missing", "unexpected"})
        rows = reconcile(
            expected,
            [ListedArtifact(self.KEY, expected[0].url, 170)],
            {self.KEY: 100},
            50,
        )
        self.assertEqual(rows[0]["verdict"], "size_anomalous")
        self.assertEqual(rows[0]["vs_previous_pct"], 70)

    def test_duplicate_coordinates_fail_closed(self):
        expected = [ExpectedArtifact(self.KEY, "https://example.test/torch311.whl")]
        with self.assertRaisesRegex(ValueError, "coordinates are not unique"):
            reconcile(expected * 2, [], {}, 50)
        with self.assertRaisesRegex(ValueError, "expected artifact set is empty"):
            reconcile([], [], {}, 50)

    def test_design_threshold_is_strictly_more_than_35_percent(self):
        expected = [ExpectedArtifact(self.KEY, "https://example.test/torch.whl")]
        for size, verdict in (
            (1350000, "present"),
            (1350001, "size_anomalous"),
            (649999, "size_anomalous"),
        ):
            with self.subTest(size=size):
                rows = reconcile(
                    expected,
                    [ListedArtifact(self.KEY, expected[0].url, size)],
                    {self.KEY: 1000000},
                )
                self.assertEqual(rows[0]["verdict"], verdict)

    def test_no_baseline_is_explicitly_unavailable(self):
        expected = [ExpectedArtifact(self.KEY, "https://example.test/torch.whl")]
        rows = reconcile(expected, [ListedArtifact(self.KEY, expected[0].url, 100)], {})
        self.assertEqual(rows[0]["verdict"], "present")
        self.assertIsNone(rows[0]["previous_size_bytes"])
        self.assertIsNone(rows[0]["vs_previous_pct"])


if __name__ == "__main__":
    main()
