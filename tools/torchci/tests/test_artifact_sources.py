import json
import sys
from email.message import Message
from pathlib import Path
from unittest import TestCase
from urllib.error import HTTPError


sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from analytics.artifact_listing import (  # noqa: E402
    ArtifactKey,
    ExpectedArtifact,
    PublishedFile,
)
from analytics.artifact_sources import (  # noqa: E402
    download_libtorch,
    download_wheels,
    file_metadata,
    ghcr_docker_files,
    pypi_cuda,
    read_url,
    wheel_accelerator,
)


class TestHttpMetadata(TestCase):
    def test_head_does_not_download_the_binary(self):
        class Response:
            status = 200
            headers = {"Content-Length": "150"}

            def __enter__(self):
                return self

            def __exit__(self, *_):
                pass

            def read(self):
                raise AssertionError("a binary body must not be downloaded")

        def opener(request, **_):
            self.assertEqual(request.get_method(), "HEAD")
            return Response()

        self.assertEqual(
            read_url("https://example.test/a.whl", "HEAD", opener),
            (200, {"content-length": "150"}, b""),
        )

    def test_access_denied_is_not_treated_as_missing(self):
        def denied(request, **_):
            raise HTTPError(request.full_url, 403, "denied", Message(), None)

        with self.assertRaises(HTTPError):
            read_url("https://example.test/a.whl", opener=denied)

    def test_transient_error_is_retried(self):
        calls = []

        def opener(request, **_):
            calls.append(request.full_url)
            status = 503 if len(calls) == 1 else 404
            raise HTTPError(request.full_url, status, "unavailable", Message(), None)

        delays = []
        self.assertEqual(
            read_url("https://example.test/a.whl", opener=opener, pause=delays.append),
            (404, {}, b""),
        )
        self.assertEqual(delays, [1])

    def test_file_size_and_upload_time_come_from_headers(self):
        file = PublishedFile("a.whl", "https://example.test/a.whl", None, None)
        observed = file_metadata(
            file,
            lambda *_: (
                200,
                {
                    "content-length": "123",
                    "last-modified": "Tue, 01 Dec 2026 10:00:00 GMT",
                },
                b"",
            ),
        )
        self.assertEqual(observed.size_bytes, 123)
        self.assertEqual(observed.uploaded_at, "2026-12-01T10:00:00+00:00")


class TestDownloadIndex(TestCase):
    def test_libtorch_listing_denied_still_checks_the_expected_file(self):
        url = "https://download.pytorch.org/libtorch/test/cpu/libtorch-shared-with-deps-2.16.0%2Bcpu.zip"
        expected = [
            ExpectedArtifact(
                ArtifactKey(
                    "libtorch",
                    "libtorch",
                    "cpu",
                    "",
                    "linux",
                    "x86_64",
                    variant="shared-with-deps",
                ),
                url,
            )
        ]

        def read(url, method="GET"):
            return (
                (403, {}, b"")
                if method == "GET"
                else (200, {"content-length": "100"}, b"")
            )

        files, warnings = download_libtorch("2.16.0", expected, read)
        self.assertEqual(files[0].size_bytes, 100)
        self.assertIn("unexpected-file coverage unavailable", warnings[0])

    def test_pypi_cuda_is_inferred_from_the_pinned_runtime(self):
        self.assertEqual(
            pypi_cuda(
                {
                    "info": {
                        "requires_dist": [
                            'cuda-toolkit[cudart,cublas]==13.2.2; platform_system == "Linux"'
                        ]
                    }
                }
            ),
            "cu132",
        )
        self.assertIsNone(
            pypi_cuda({"info": {"requires_dist": ["cuda-bindings>=13.0.3,<14"]}})
        )

    def test_only_exact_release_files_are_probed(self):
        index = "https://download.pytorch.org/whl/test/torch/"
        wanted = "https://download.pytorch.org/whl/test/cpu/torch-2.16.0%2Bcpu-cp311-cp311-linux_x86_64.whl"
        html = (
            f'<a href="{wanted}">current</a>'
            '<a href="/whl/test/cpu/torch-2.16.1%2Bcpu-cp311-cp311-linux_x86_64.whl">patch</a>'
            '<a href="not-a-wheel.whl">other</a>'
        ).encode()
        calls = []

        def read(url, method="GET"):
            calls.append((url, method))
            return (
                (200, {}, html)
                if url == index
                else (200, {"content-length": "123"}, b"")
            )

        files, warnings = download_wheels("2.16.0", "test", read)
        self.assertEqual(calls, [(index, "GET"), (wanted, "HEAD")])
        self.assertEqual(files[0].size_bytes, 123)
        self.assertEqual(warnings, [])

    def test_the_index_sha256_survives_the_head_request(self):
        digest = "0123456789abcdef" * 4
        html = f'<a href="/whl/cpu/torch-2.16.0%2Bcpu-cp311-cp311-linux_x86_64.whl#sha256={digest}">current</a>'.encode()
        files, _ = download_wheels(
            "2.16.0",
            "release",
            lambda _url, method="GET": (200, {}, html)
            if method == "GET"
            else (200, {"content-length": "123"}, b""),
        )
        self.assertEqual((files[0].size_bytes, files[0].sha256), (123, digest))

    def test_stale_index_entry_is_absent_after_404(self):
        html = b'<a href="/whl/test/cpu/torch-2.16.0%2Bcpu-cp311-cp311-linux_x86_64.whl">current</a>'
        files, warnings = download_wheels(
            "2.16.0",
            "test",
            lambda _url, method="GET": (200, {}, html)
            if method == "GET"
            else (404, {}, b""),
        )
        self.assertEqual(files, [])
        self.assertEqual(warnings, [])

    def test_wheels_outside_the_channel_or_accelerator_folder_are_not_probed(self):
        filename = "torch-2.16.0%2Bcu132-cp311-cp311-linux_x86_64.whl"
        for channel, folder in (
            ("test", "nightly/cu132"),
            ("test", "cu132"),
            ("release", "test/cu132"),
            ("release", "nightly/cu132"),
            ("test", "testing/cu132"),
            ("test", "test/cu134"),
            ("test", "test/cu132-extra"),
            ("test", "test/cu132/torch"),
        ):
            with self.subTest(channel=channel, folder=folder):
                link_url = f"https://download.pytorch.org/whl/{folder}/{filename}"
                calls = []

                def read(url, method="GET"):
                    calls.append((url, method))
                    return (
                        200,
                        {"content-length": "100"},
                        f'<a href="{link_url}">torch</a>'.encode(),
                    )

                files, warnings = download_wheels("2.16.0", channel, read)
                self.assertEqual(files, [])
                self.assertEqual(len(warnings), 1)
                self.assertIn(link_url, warnings[0])
                self.assertIn(f"channel {channel}", warnings[0])
                self.assertIn("expected HTTPS in", warnings[0])
                self.assertEqual(len(calls), 1)
                self.assertEqual(calls[0][1], "GET")

    def test_correct_channel_mirror_links_and_cpu_wheels_without_local_suffix_work(
        self,
    ):
        filenames = (
            "torch-2.16.0%2Bcu132-cp311-cp311-linux_x86_64.whl",
            "torch-2.16.0-cp311-cp311-macosx_14_0_arm64.whl",
            "torch-2.16.0-py3-none-any.whl",
        )
        for channel in ("test", "release", "nightly"):
            prefix = "/whl/" + (f"{channel}/" if channel != "release" else "")
            urls = [
                f"https://download-r2.pytorch.org{prefix}{folder}/{filename}"
                for folder, filename in zip(("cu132", "cpu", "cpu"), filenames)
            ]
            html = "".join(f'<a href="{url}">torch</a>' for url in urls).encode()
            with self.subTest(channel=channel):
                files, warnings = download_wheels(
                    "2.16.0",
                    channel,
                    lambda _url, method="GET": (
                        200,
                        {"content-length": "100"},
                        html if method == "GET" else b"",
                    ),
                )
                self.assertEqual({file.url for file in files}, set(urls))
                self.assertEqual(warnings, [])

    def test_pypi_accelerator_matches_its_publication_selection(self):
        linux = PublishedFile(
            "torch-2.16.0-cp311-cp311-manylinux_2_28_x86_64.whl",
            "https://files.pythonhosted.org/a.whl",
            100,
            None,
        )
        self.assertEqual(wheel_accelerator(linux, "cu132"), "cu132")


class TestGhcrDockerTags(TestCase):
    def test_reads_all_pages_with_the_registry_token(self):
        tags_url = "https://ghcr.io/v2/pytorch/pytorch-test/tags/list?n=100"
        second = tags_url + "&last=2.16.0-cuda13.2-cudnn9-runtime"
        cuda_tag = "2.16.0-cuda13.2-cudnn9-runtime"
        cpu_tag = "2.16.0-runtime"
        manifests = {
            f"https://ghcr.io/v2/pytorch/pytorch-test/manifests/{cuda_tag}": {
                "manifests": [{"platform": {"os": "linux", "architecture": "amd64"}}]
            },
            f"https://ghcr.io/v2/pytorch/pytorch-test/manifests/{cpu_tag}": {
                "manifests": [{"platform": {"os": "linux", "architecture": "arm64"}}]
            },
        }
        calls = []

        def read(url, method="GET", headers=None):
            calls.append((url, method, headers))
            if url.startswith("https://ghcr.io/token?"):
                return 200, {}, b'{"token": "registry-token"}'
            if url == tags_url:
                return (
                    200,
                    {"link": f'<{second}>; rel="next"'},
                    b'{"tags": ["2.16.0-cuda13.2-cudnn9-runtime", "2.16.1-runtime"]}',
                )
            if url == second:
                return 200, {}, b'{"tags": ["2.16.0-runtime"]}'
            return 200, {}, json.dumps(manifests[url]).encode()

        files = ghcr_docker_files("2.16.0", read)

        self.assertEqual(
            [(file.filename, file.arch) for file in files],
            [(cuda_tag, "x86_64"), (cpu_tag, "aarch64")],
        )
        self.assertEqual(calls[1][2], {"Authorization": "Bearer registry-token"})
        self.assertEqual(calls[2][2]["Authorization"], "Bearer registry-token")
        self.assertEqual(calls[3][2]["Authorization"], "Bearer registry-token")
        self.assertEqual(calls[4][2]["Authorization"], "Bearer registry-token")

    def test_lists_the_named_package(self):
        tag = "2.16.0-cuda13.5-cudnn9-runtime"
        calls = []

        def read(url, method="GET", headers=None):
            calls.append(url)
            if url.startswith("https://ghcr.io/token?"):
                return 200, {}, b'{"token": "registry-token"}'
            if url == "https://ghcr.io/v2/pytorch/pytorch/tags/list?n=100":
                return 200, {}, json.dumps({"tags": [tag]}).encode()
            if url == f"https://ghcr.io/v2/pytorch/pytorch/manifests/{tag}":
                body = {
                    "manifests": [
                        {"platform": {"os": "linux", "architecture": "amd64"}},
                        {"platform": {"os": "unknown", "architecture": "unknown"}},
                    ]
                }
                return 200, {}, json.dumps(body).encode()
            raise AssertionError(url)

        files = ghcr_docker_files("2.16.0", read, package="pytorch")

        self.assertIn("repository%3Apytorch%2Fpytorch%3Apull", calls[0])
        self.assertEqual(
            [(file.filename, file.arch, file.url) for file in files],
            [
                (
                    tag,
                    "x86_64",
                    "https://github.com/orgs/pytorch/packages/container/package/pytorch",
                )
            ],
        )

    def test_rejects_a_foreign_pagination_url(self):
        def read(url, method="GET", headers=None):
            if url.startswith("https://ghcr.io/token?"):
                return 200, {}, b'{"token": "registry-token"}'
            return (
                200,
                {"link": '<https://example.test/tags>; rel="next"'},
                b'{"tags": []}',
            )

        with self.assertRaisesRegex(ValueError, "invalid GHCR pagination URL"):
            ghcr_docker_files("2.16.0", read)
