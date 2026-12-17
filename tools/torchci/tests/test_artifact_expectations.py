import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from analytics.artifact_expectations import (  # noqa: E402
    docker_expectations,
    ghcr_docker_expectations,
    libtorch_expectations,
    promotion_exclusions,
    pypi_expectations,
    pypi_publication_cuda,
    wheel_expectations,
)
from scripts import generate_binary_build_matrix as install_matrix  # noqa: E402


class TestWheelExpectations(TestCase):
    def test_expected_set_includes_builds_without_observations(self):
        matrix = SimpleNamespace(
            generate_wheels_matrix=lambda platform: [
                {"desired_cuda": "cpu", "python_version": "3.11"},
                {"desired_cuda": "cu132", "python_version": "3.12"},
            ]
            if platform == "linux"
            else []
        )
        expected = wheel_expectations(matrix, "test")
        self.assertEqual(len(expected), 2)
        self.assertEqual(expected[1].key.accelerator, "cu132")
        self.assertEqual(
            expected[1].url, "https://download.pytorch.org/whl/test/cu132/torch/"
        )

    def test_nightly_only_preview_is_not_expected_from_release_tag_builds(self):
        matrix = SimpleNamespace(
            generate_wheels_matrix=lambda platform: [
                {
                    "desired_cuda": "rocmpreview",
                    "gpu_arch_version": "preview",
                    "python_version": "3.12",
                    "upload_subfolder": "rocm-preview",
                }
            ]
            if platform == "linux"
            else []
        )
        self.assertEqual(wheel_expectations(matrix, "test"), [])
        self.assertEqual(wheel_expectations(matrix, "release"), [])
        nightly = wheel_expectations(matrix, "nightly")
        self.assertEqual(
            nightly[0].url,
            "https://download.pytorch.org/whl/nightly/rocm-preview/torch/",
        )

    def test_pypi_selects_its_publication_subset(self):
        matrix = SimpleNamespace(
            generate_wheels_matrix=lambda _: [
                {"desired_cuda": accelerator, "python_version": "3.11"}
                for accelerator in ("cpu", "cu132", "cu134")
            ]
        )
        expected = pypi_expectations(
            wheel_expectations(matrix, "release"), "2.16.0", "cu132"
        )
        self.assertTrue(
            all(artifact.max_size_bytes == 850_000_000 for artifact in expected)
        )
        self.assertEqual(
            {
                (artifact.key.os, artifact.key.arch, artifact.key.accelerator)
                for artifact in expected
            },
            {
                ("linux", "x86_64", "cu132"),
                ("linux", "aarch64", "cu132"),
                ("windows", "x86_64", "cpu"),
                ("macos", "arm64", "cpu"),
            },
        )

    def test_unavailable_pypi_cuda_cannot_silently_drop_linux(self):
        matrix = SimpleNamespace(
            generate_wheels_matrix=lambda _: [
                {"desired_cuda": "cpu", "python_version": "3.11"}
            ]
        )
        with self.assertRaisesRegex(ValueError, "PyPI CUDA selection"):
            pypi_expectations(wheel_expectations(matrix, "release"), "2.16.0", "cu132")


class TestLibtorchExpectations(TestCase):
    def test_archived_selector_is_deduplicated_and_uses_candidate_urls(self):
        download = {
            "versions": {
                "Download": "https://download.pytorch.org/libtorch/cpu/libtorch-macos-arm64-2.15.0.zip"
            }
        }
        published = {
            "versions": {
                "2.15.0": {
                    "macos": {"libtorch": {"accnone": download, "cuda.x": download}}
                }
            }
        }
        expected = libtorch_expectations(published, "2.15.0", "test")
        self.assertEqual(len(expected), 1)
        self.assertEqual(expected[0].key.arch, "arm64")
        self.assertEqual(
            expected[0].url,
            "https://download.pytorch.org/libtorch/test/cpu/libtorch-macos-arm64-2.15.0.zip",
        )

    def test_current_candidate_uses_the_existing_selector_generator(self):
        version = install_matrix.CURRENT_CANDIDATE_VERSION
        expected = libtorch_expectations({"versions": {}}, version, "test")
        linux_cuda = {
            artifact.key.accelerator
            for artifact in expected
            if artifact.key.os == "linux" and artifact.key.accelerator.startswith("cu")
        }
        windows_cuda = {
            artifact.key.accelerator
            for artifact in expected
            if artifact.key.os == "windows"
            and artifact.key.accelerator.startswith("cu")
        }
        self.assertEqual(linux_cuda, windows_cuda)
        self.assertTrue(linux_cuda)
        self.assertTrue(
            all(
                "/libtorch/test/" in artifact.url and version in artifact.url
                for artifact in expected
            )
        )

    def test_unknown_version_cannot_inherit_todays_selector(self):
        with self.assertRaisesRegex(ValueError, "no installation-selector inputs"):
            libtorch_expectations({"versions": {}}, "2.99.0", "test")


class TestPypiPublicationInputs(TestCase):
    def test_archive_keeps_its_cuda_selection_after_the_default_changes(self):
        published = {
            "versions": {
                "2.15.0": {
                    "linux": {
                        "pip": {
                            "cuda.x": {"command": "pip3 install torch torchvision"},
                            "cuda.y": {
                                "command": "pip3 install torch --index-url https://download.pytorch.org/whl/cu134"
                            },
                        },
                        "libtorch": {
                            "cuda.x": {
                                "versions": {
                                    "Download": "https://download.pytorch.org/libtorch/cu132/libtorch.zip"
                                }
                            },
                            "cuda.y": {
                                "versions": {
                                    "Download": "https://download.pytorch.org/libtorch/cu134/libtorch.zip"
                                }
                            },
                        },
                    }
                }
            }
        }
        with patch.object(
            install_matrix, "STABLE_CUDA_VERSIONS", {"release": "13.4", "test": "13.4"}
        ):
            self.assertEqual(pypi_publication_cuda(published, "2.15.0"), "cu132")
            self.assertEqual(pypi_publication_cuda(published, "2.15.1"), "cu132")

    def test_unknown_release_cannot_use_the_current_pypi_default(self):
        with self.assertRaisesRegex(ValueError, "no PyPI publication inputs"):
            pypi_publication_cuda({"versions": {}}, "2.99.0")


class TestPromotionPolicy(TestCase):
    @patch(
        "analytics.artifact_expectations.subprocess.check_output",
        return_value="2.15.0\ncu130\n",
    )
    def test_release_line_exclusions_do_not_leak_into_the_next_minor(self, _command):
        self.assertEqual(promotion_exclusions("2.15.0"), ["cu130"])
        self.assertEqual(promotion_exclusions("2.15.1"), ["cu130"])
        self.assertEqual(promotion_exclusions("2.16.0"), [])


class TestDockerHubExpectations(TestCase):
    def test_uses_promotion_rows_and_excludes_cpu_arm64(self):
        rows = [
            {
                "cuda": cuda,
                "docker": f"pytorch/pytorch:2.15.0-cuda{cuda}-cudnn9-{image_type}",
                "platform": "linux/amd64",
            }
            for cuda, image_type in (
                ("13.2", "runtime"),
                ("13.2", "devel"),
                ("13.4", "runtime"),
            )
        ]
        rows.append(
            {
                "cuda": "cpu",
                "docker": "pytorch/pytorch:2.15.0-runtime",
                "platform": "linux/arm64",
            }
        )
        with patch.object(install_matrix, "CURRENT_STABLE_VERSION", "2.15.0"), patch(
            "analytics.artifact_expectations.subprocess.check_output",
            return_value=json.dumps({"include": rows}),
        ):
            expected = docker_expectations("2.15.1")
        self.assertEqual(
            {
                (artifact.key.accelerator, artifact.key.variant, artifact.key.arch)
                for artifact in expected
            },
            {
                ("cu132", "cudnn9-runtime", "x86_64"),
                ("cu132", "cudnn9-devel", "x86_64"),
                ("cu134", "cudnn9-runtime", "x86_64"),
            },
        )
        self.assertTrue(all("2.15.1-" in artifact.url for artifact in expected))

    def test_other_release_line_does_not_inherit_current_promotion_policy(self):
        with patch.object(install_matrix, "CURRENT_STABLE_VERSION", "2.15.0"):
            with self.assertRaisesRegex(ValueError, "for 2.15.0, not 2.16.0"):
                docker_expectations("2.16.0")


class TestGhcrDockerExpectations(TestCase):
    def test_uses_rc_rows_and_keeps_the_cpu_image(self):
        rows = [
            {
                "docker": "ghcr.io/pytorch/pytorch-test:2.16.0-cuda13.2-cudnn9-runtime",
                "platform": "linux/amd64",
            },
            {
                "docker": "ghcr.io/pytorch/pytorch-test:2.16.0-runtime",
                "platform": "linux/arm64",
            },
        ]
        with patch.object(install_matrix, "CURRENT_CANDIDATE_VERSION", "2.16.0"), patch(
            "analytics.artifact_expectations.subprocess.check_output",
            return_value=json.dumps({"include": rows}),
        ):
            expected = ghcr_docker_expectations("2.16.0")
        self.assertEqual(
            {
                (artifact.key.accelerator, artifact.key.variant, artifact.key.arch)
                for artifact in expected
            },
            {("cu132", "cudnn9-runtime", "x86_64"), ("cpu", "runtime", "aarch64")},
        )
        self.assertTrue(all(artifact.key.source == "ghcr" for artifact in expected))

    def test_other_version_cannot_inherit_the_current_rc_matrix(self):
        with patch.object(install_matrix, "CURRENT_CANDIDATE_VERSION", "2.16.0"):
            with self.assertRaisesRegex(ValueError, "for 2.16.0, not 2.16.1"):
                ghcr_docker_expectations("2.16.1")

    def test_release_channel_uses_the_production_package(self):
        rows = [
            {
                "docker": "ghcr.io/pytorch/pytorch:2.16.0-cuda13.5-cudnn9-devel",
                "platform": "linux/amd64",
            },
            {
                "docker": "ghcr.io/pytorch/pytorch:2.16.0-runtime",
                "platform": "linux/arm64",
            },
        ]
        with patch.object(install_matrix, "CURRENT_STABLE_VERSION", "2.16.0"), patch(
            "analytics.artifact_expectations.subprocess.check_output",
            return_value=json.dumps({"include": rows}),
        ) as matrix:
            expected = ghcr_docker_expectations("2.16.1", "release")
        self.assertEqual(matrix.call_args.args[0][-2:], ["--channel", "release"])
        # The GA images keep the CPU one, which only Docker Hub skips.
        self.assertEqual(
            {
                (artifact.key.accelerator, artifact.key.variant, artifact.key.arch)
                for artifact in expected
            },
            {("cu135", "cudnn9-devel", "x86_64"), ("cpu", "runtime", "aarch64")},
        )
        self.assertEqual(
            {artifact.url for artifact in expected},
            {"https://github.com/orgs/pytorch/packages/container/package/pytorch"},
        )

    def test_release_channel_is_for_the_current_stable_line(self):
        with patch.object(install_matrix, "CURRENT_STABLE_VERSION", "2.15.0"):
            with self.assertRaisesRegex(ValueError, "for 2.15.0, not 2.16.0"):
                ghcr_docker_expectations("2.16.0", "release")
