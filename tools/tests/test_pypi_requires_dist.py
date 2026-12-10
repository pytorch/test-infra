import os
import sys
import unittest


sys.path.insert(
    0, os.path.join(os.path.dirname(__file__), "..", "..", "release", "pypi")
)

from requires_dist import (  # noqa: E402
    platform_requirements,
    requires_dist,
    uniform_requires_dist,
)


MATRIX = """
CUDA_STABLE = "13.2"
PYTORCH_EXTRA_INSTALL_REQUIREMENTS = {
    "13.2": {
        "linux": (
            "nvidia-cublas==13.4.3.11; platform_system == 'Linux' | "
            "cuda-bindings>=13.0.3,<14; platform_system == 'Linux' and python_version < '3.15'"
        ),
        "windows": (
            "cuda-pathfinder>=1.8.5; platform_system == 'Windows' and platform_machine == 'AMD64'"
        ),
    },
    "13.4": {"linux": "nvidia-cublas==13.6.0.1; platform_system == 'Linux'", "windows": ""},
    ROCM_PREVIEW.arch: "rocm[" + ",".join(DEVICES) + "]",
}
"""
POPULATE_ENV = """
TRITON_VERSION=$(cat $PYTORCH_ROOT/.ci/docker/triton_version.txt)
TRITON_CONSTRAINT="platform_system == 'Linux' and python_version < '3.16'"
"""
PLATFORM_REQS = platform_requirements(MATRIX, "3.9.0\n", POPULATE_ENV)

HEAD = """Metadata-Version: 2.4
Name: torch
Version: 2.16.0
Requires-Python: >=3.11
Requires-Dist: filelock
Requires-Dist: fsspec>=0.8.5
"""
EXTRAS = """Provides-Extra: optree
Requires-Dist: optree>=0.13.0; extra == "optree"
Description-Content-Type: text/markdown

# PyTorch
Requires-Dist: in the description is left alone
"""
LINUX = (
    'Requires-Dist: nvidia-cublas==13.4.3.11; platform_system == "Linux"\n'
    'Requires-Dist: cuda-bindings<14,>=13.0.3; platform_system == "Linux" and python_version < "3.15"\n'
)
WINDOWS = 'Requires-Dist: cuda-pathfinder>=1.8.5; platform_system == "Windows" and platform_machine == "AMD64"\n'
TRITON = 'Requires-Dist: triton~=3.9.0; platform_system == "Linux" and python_version < "3.16"\n'

EXPECTED = HEAD + LINUX + TRITON + EXTRAS


class TestPlatformRequirements(unittest.TestCase):
    def test_the_linux_list_of_the_stable_cuda_then_triton(self):
        self.assertEqual(
            PLATFORM_REQS,
            [
                "nvidia-cublas==13.4.3.11; platform_system == 'Linux'",
                "cuda-bindings>=13.0.3,<14; platform_system == 'Linux' and python_version < '3.15'",
                "triton~=3.9.0; platform_system == 'Linux' and python_version < '3.16'",
            ],
        )

    def test_fails_without_a_triton_constraint(self):
        with self.assertRaises(ValueError):
            platform_requirements(MATRIX, "3.9.0", "")


class TestUniformRequiresDist(unittest.TestCase):
    def test_linux_drops_the_windows_requirements(self):
        metadata = HEAD + LINUX + WINDOWS + TRITON + EXTRAS
        self.assertEqual(uniform_requires_dist(metadata, PLATFORM_REQS), EXPECTED)

    def test_windows_gets_the_linux_requirements(self):
        self.assertEqual(uniform_requires_dist(HEAD + EXTRAS, PLATFORM_REQS), EXPECTED)

    def test_macos_with_the_linux_requirements_keeps_them(self):
        metadata = HEAD + LINUX + TRITON + EXTRAS
        self.assertEqual(metadata, EXPECTED)
        self.assertEqual(uniform_requires_dist(metadata, PLATFORM_REQS), EXPECTED)

    def test_macos_drops_the_repeats_of_triton(self):
        # The 2.16.0 macOS wheels repeat it up to seven times (pytorch/pytorch#208654)
        metadata = HEAD + LINUX + TRITON * 3 + EXTRAS
        self.assertEqual(uniform_requires_dist(metadata, PLATFORM_REQS), EXPECTED)

    def test_macos_without_platform_requirements_gets_the_linux_ones(self):
        # A wheel that declares only its own variant's requirements; same as Windows
        self.assertEqual(uniform_requires_dist(HEAD + EXTRAS, PLATFORM_REQS), EXPECTED)

    def test_all_platforms_end_with_the_same_requires_dist(self):
        wheels = [
            HEAD + LINUX + WINDOWS + TRITON + EXTRAS,
            HEAD + EXTRAS,
            HEAD + LINUX + TRITON + EXTRAS,
            HEAD + LINUX + TRITON * 3 + EXTRAS,
        ]
        results = {
            tuple(requires_dist(uniform_requires_dist(m, PLATFORM_REQS)))
            for m in wheels
        }
        self.assertEqual(len(results), 1)

    def test_a_linux_requirement_the_branch_does_not_declare_fails(self):
        metadata = HEAD + LINUX.replace("13.4.3.11", "13.4.3.10") + TRITON + EXTRAS
        with self.assertRaises(ValueError):
            uniform_requires_dist(metadata, PLATFORM_REQS)

    def test_a_missing_linux_requirement_fails(self):
        metadata = HEAD + TRITON + EXTRAS
        with self.assertRaises(ValueError):
            uniform_requires_dist(metadata, PLATFORM_REQS)


if __name__ == "__main__":
    unittest.main()
