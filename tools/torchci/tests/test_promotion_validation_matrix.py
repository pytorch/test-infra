import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch


sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from analytics.nightly_scan import release_target  # noqa: E402
from analytics.promotion_validation_matrix import promotion_matrix  # noqa: E402


def wheel(accelerator, python, gpu, gpu_version, folder=None):
    build = {
        "build_name": f"manywheel-{python}-{accelerator}",
        "desired_cuda": accelerator,
        "gpu_arch_type": gpu,
        "gpu_arch_version": gpu_version,
        "package_type": "manywheel",
        "python_version": python,
        "container_image": "manylinux2_28-builder",
        "container_image_tag_prefix": f"{gpu}{gpu_version}",
    }
    if folder:
        build["upload_subfolder"] = folder
    return build


class TestPromotionMatrix(TestCase):
    @patch(
        "analytics.promotion_validation_matrix.promotion_exclusions",
        return_value=["cu130"],
    )
    def test_patch_release_validates_only_the_rows_built_and_promoted_for_it(
        self, exclusions
    ):
        cuda = wheel("cu135", "3.12", "cuda", "13.5")
        rocm = wheel("rocm10.2", "3.13", "rocm", "10.2")
        extract = Mock(
            return_value=[
                {
                    **cuda,
                    "package_type": "libtorch",
                    "libtorch_variant": "shared-with-deps",
                    "build_name": "libtorch-cu135",
                },
            ]
        )
        matrix = SimpleNamespace(
            generate_wheels_matrix=Mock(
                return_value=[
                    cuda,
                    rocm,
                    wheel("cu130", "3.11", "cuda", "13.0"),
                    wheel("rocm-preview", "3.12", "rocm", "preview", "rocm-preview"),
                ]
            ),
            generate_libtorch_extraction_configs=extract,
        )
        rows = promotion_matrix(matrix, "2.16.1", "linux", "wheel,libtorch")["include"]
        exclusions.assert_called_once_with("2.16.1")
        matrix.generate_wheels_matrix.assert_called_once_with("linux")
        extract.assert_called_once_with("linux", [cuda, rocm])
        self.assertEqual(
            [
                (row["package_type"], row.get("python_version"), row["desired_cuda"])
                for row in rows
            ],
            [
                ("manywheel", "3.12", "cu135"),
                ("manywheel", "3.13", "rocm10.2"),
                ("libtorch", None, "cu135"),
            ],
        )
        self.assertEqual(
            rows[0]["container_image"], "pytorch/manylinux2_28-builder:cuda13.5"
        )
        self.assertEqual(
            rows[0]["installation"],
            "pip3 install torch --index-url https://download.pytorch.org/whl/cu135",
        )
        self.assertEqual(
            rows[-1]["installation"],
            "https://download.pytorch.org/libtorch/cu135/libtorch-shared-with-deps-2.16.1%2Bcu135.zip",
        )
        self.assertEqual({row["stable_version"] for row in rows}, {"2.16.1"})

    @patch(
        "analytics.promotion_validation_matrix.promotion_exclusions", return_value=[]
    )
    def test_an_empty_platform_cannot_qualify_as_validated(self, _exclusions):
        matrix = SimpleNamespace(generate_wheels_matrix=lambda platform: [])
        with self.assertRaisesRegex(ValueError, "no promoted wheel builds"):
            promotion_matrix(matrix, "2.16.1", "linux-aarch64", "wheel")


class TestPromotionTarget(TestCase):
    def test_ga_takes_priority_over_rc_and_the_annotated_tag_is_dereferenced(self):
        with patch(
            "analytics.nightly_scan.github_get",
            side_effect=[
                {"object": {"type": "tag", "sha": "tag-sha"}},
                {"object": {"type": "commit", "sha": "ga-sha"}},
            ],
        ) as get:
            self.assertEqual(
                release_target("2.16.1"),
                {
                    "release": "2.16.1",
                    "ref": "v2.16.1",
                    "sha": "ga-sha",
                    "rc": "",
                },
            )
        self.assertEqual(
            get.call_args_list[0].args[0], "repos/pytorch/pytorch/git/ref/tags/v2.16.1"
        )

    def test_rc_is_selected_for_the_exact_patch_version(self):
        def tag(name, sha):
            return {
                "ref": f"refs/tags/{name}",
                "object": {"type": "commit", "sha": sha},
            }

        with patch(
            "analytics.nightly_scan.github_get",
            side_effect=[
                None,
                [
                    tag("v2.16.0-rc9", "old-release"),
                    tag("v2.16.1-rc2", "rc2"),
                    tag("v2.16.1-rc10", "rc10"),
                ],
            ],
        ):
            self.assertEqual(
                release_target("2.16.1"),
                {
                    "release": "2.16.1",
                    "ref": "v2.16.1-rc10",
                    "sha": "rc10",
                    "rc": "rc10",
                },
            )
