import argparse
import contextlib
import importlib.util
import io
import json
import os
import sys
from unittest import main, TestCase

from tools.scripts.generate_binary_build_matrix import (
    generate_build_matrix,
    main as generate_matrix_main,
    OSDC_RUNNERS,
    parse_version,
    PYPI_UNPUBLISHED_PYTHON_ARCHES,
    ROCM_ARCHES_DICT,
    ROCM_PREVIEW_DESIRED_CUDA,
    ROCM_PREVIEW_PYTHON_ARCHES,
    ROCM_PREVIEW_VERSION,
    STABLE_CUDA_VERSIONS,
    TORCH_ONLY_DESIRED_CUDA,
    validation_runner,
)


ASSETS_DIR = "tools/tests/assets"


class GenerateBuildMatrixTest(TestCase):
    update_reference_files = False

    def matrix_compare_helper(
        self,
        package_type: str,
        operating_system: str,
        cuda: bool,
        rocm: bool,
        cpu: bool,
        xpu: bool,
        reference_output_file: str,
        build_python_only: bool = False,
    ) -> None:
        out = generate_build_matrix(
            package_type,
            operating_system,
            "nightly",
            "enable" if cuda else "disable",
            "enable" if rocm else "disable",
            "enable" if cpu else "disable",
            "enable" if xpu else "disable",
            "false",
            "false",
            "enable" if build_python_only else "disable",
        )

        expected_json_filename = os.path.join(ASSETS_DIR, reference_output_file)

        if self.update_reference_files:
            with open(expected_json_filename, "w") as f:
                json.dump(out, f, indent=2)

        with open(expected_json_filename) as f:
            expected = json.load(f)

        self.maxDiff = None
        self.assertEqual(out, expected)

    def test_linux_wheel_cuda(self):
        self.matrix_compare_helper(
            package_type="wheel",
            operating_system="linux",
            cuda=True,
            rocm=True,
            cpu=True,
            xpu=False,
            reference_output_file="build_matrix_linux_wheel_cuda.json",
        )

    def test_macos_wheel(self):
        self.matrix_compare_helper(
            package_type="wheel",
            operating_system="macos",
            cuda=False,
            rocm=False,
            cpu=True,
            xpu=False,
            reference_output_file="build_matrix_macos_wheel.json",
        )

    def test_windows_wheel_cuda(self):
        self.matrix_compare_helper(
            package_type="wheel",
            operating_system="windows",
            cuda=True,
            rocm=True,
            cpu=True,
            xpu=True,
            reference_output_file="build_matrix_windows_wheel_cuda.json",
        )

    def test_windows_wheel_xpu(self):
        self.matrix_compare_helper(
            package_type="wheel",
            operating_system="windows",
            cuda=False,
            rocm=False,
            cpu=True,
            xpu=True,
            reference_output_file="build_matrix_windows_wheel_xpu.json",
        )

    def test_linux_wheel_cuda_norocm(self):
        self.matrix_compare_helper(
            package_type="wheel",
            operating_system="linux",
            cuda=True,
            rocm=False,
            cpu=True,
            xpu=False,
            reference_output_file="build_matrix_linux_wheel_cuda_norocm.json",
        )

    def test_linux_wheel_cuda_rocm_nocpu(self):
        self.matrix_compare_helper(
            package_type="wheel",
            operating_system="linux",
            cuda=True,
            rocm=True,
            cpu=False,
            xpu=False,
            reference_output_file="build_matrix_linux_wheel_nocpu.json",
        )

    def test_linux_wheel_cuda_xpu_nocpu(self):
        self.matrix_compare_helper(
            package_type="wheel",
            operating_system="linux",
            cuda=True,
            rocm=False,
            cpu=False,
            xpu=True,
            reference_output_file="build_matrix_linux_wheel_xpu.json",
        )

    def _test_channel_python_versions(
        self,
        operating_system: str,
        channel: str = "test",
        python_abi3: bool = False,
        getting_started: bool = False,
    ) -> set:
        out = generate_build_matrix(
            "wheel",
            operating_system,
            channel,
            "enable",
            "enable" if operating_system in ("linux",) else "disable",
            "enable",
            "enable" if operating_system in ("linux", "windows") else "disable",
            "false",
            "false",
            "disable",
            "true" if getting_started else "false",
            None,
            "enable" if python_abi3 else "disable",
        )
        return {entry["python_version"] for entry in out["include"]}

    @staticmethod
    def _py315(operating_system: str) -> str:
        # macOS pins a point version, see MACOS_PYTHON_POINT_VERSIONS.
        return "3.15.2" if operating_system == "macos-arm64" else "3.15"

    def test_python_3_15_enabled_by_default(self):
        # 3.15 / 3.15t are in the default matrix for the nightly and test
        # channels, on every operating system.
        for channel in ("nightly", "test"):
            for operating_system in (
                "linux",
                "linux-aarch64",
                "windows",
                "macos-arm64",
            ):
                versions = self._test_channel_python_versions(
                    operating_system, channel=channel
                )
                self.assertIn(self._py315(operating_system), versions)
                self.assertIn("3.15t", versions)

    def test_python_3_15_enabled_on_release_channel(self):
        # 2.15 ships 3.15 / 3.15t wheels, so they belong in the release matrix.
        for operating_system in ("linux", "linux-aarch64", "windows", "macos-arm64"):
            versions = self._test_channel_python_versions(
                operating_system, channel="release"
            )
            self.assertIn(self._py315(operating_system), versions)
            self.assertIn("3.15t", versions)

    def test_python_3_15_offered_on_getting_started(self):
        # PYTHON_ARCHES_NO_GETTING_STARTED is empty: 2.15 ships 3.15 / 3.15t
        # wheels, so they are offered on the getting-started page on every channel.
        for channel in ("nightly", "test", "release"):
            for operating_system in (
                "linux",
                "linux-aarch64",
                "windows",
                "macos-arm64",
            ):
                versions = self._test_channel_python_versions(
                    operating_system, channel=channel, getting_started=True
                )
                self.assertIn(self._py315(operating_system), versions)
                self.assertIn("3.15t", versions)

    def _install_commands(self, channel: str, getting_started: bool) -> set:
        commands = set()
        for operating_system in ("linux", "linux-aarch64", "windows", "macos-arm64"):
            out = generate_build_matrix(
                "wheel",
                operating_system,
                channel,
                "enable",
                "enable" if operating_system in ("linux",) else "disable",
                "enable",
                "enable" if operating_system in ("linux", "windows") else "disable",
                "false",
                "false",
                "disable",
                "true" if getting_started else "false",
                None,
                "disable",
            )
            commands |= {
                (entry["desired_cuda"], entry["installation"])
                for entry in out["include"]
            }
        return commands

    def test_getting_started_nightly_installs_torch_only(self):
        commands = self._install_commands("nightly", getting_started=True)
        self.assertTrue(commands)
        for _, command in commands:
            self.assertIn("pip3 install --pre torch --index-url", command)
            self.assertNotIn("torchvision", command)

    def test_getting_started_test_and_release_install_torch_only(self):
        for channel in ("test", "release"):
            commands = self._install_commands(channel, getting_started=True)
            self.assertTrue(commands)
            for _, command in commands:
                self.assertTrue(command.startswith("pip3 install torch"), command)
                self.assertNotIn("torchvision", command)

    def test_nightly_validation_matrix_still_installs_torchvision(self):
        for _, command in self._install_commands("nightly", getting_started=False):
            self.assertIn("torch torchvision", command)

    def test_release_aarch64_uses_pypi_only_for_stable_cuda(self):
        # PyPI has one linux-aarch64 torch, the stable-CUDA build. As on x86, CPU
        # (+cpu) and the other CUDA versions need download.pytorch.org.
        out = generate_build_matrix(
            "wheel",
            "linux-aarch64",
            "release",
            "enable",
            "disable",
            "enable",
            "disable",
            "false",
            "false",
            "disable",
        )
        stable = f"{STABLE_CUDA_VERSIONS['release']}-aarch64"
        seen = set()
        for entry in out["include"]:
            if entry["python_version"] in PYPI_UNPUBLISHED_PYTHON_ARCHES:
                continue
            if entry["gpu_arch_version"] == stable:
                seen.add("stable")
                self.assertNotIn("--index-url", entry["installation"], entry)
            else:
                seen.add(entry["gpu_arch_type"])
                self.assertIn(
                    f"--index-url https://download.pytorch.org/whl/{entry['desired_cuda']}",
                    entry["installation"],
                )
        self.assertEqual(seen, {"stable", "cpu-aarch64", "cuda-aarch64"})

    def test_python_3_15_excluded_on_windows_arm64(self):
        # windows-arm64 pins its own short version list.
        versions = self._test_channel_python_versions("windows-arm64")
        self.assertNotIn("3.15", versions)
        self.assertNotIn("3.15t", versions)

    def test_python_abi3_keeps_oldest_and_free_threaded(self):
        # A single abi3 wheel covers every later CPython, but free-threaded
        # interpreters reject abi3 wheels and still need one wheel each.
        # 3.10 is gone from every channel, so the abi3 wheel is built against
        # 3.11 on nightly, test and release alike.
        for operating_system in ("linux", "linux-aarch64", "windows"):
            self.assertEqual(
                self._test_channel_python_versions(
                    operating_system, channel="nightly", python_abi3=True
                ),
                {"3.11", "3.14t", "3.15t"},
            )
            self.assertEqual(
                self._test_channel_python_versions(
                    operating_system, channel="release", python_abi3=True
                ),
                {"3.11", "3.14t", "3.15t"},
            )

        # macOS pins .0 point versions, see MACOS_PYTHON_POINT_VERSIONS.
        self.assertEqual(
            self._test_channel_python_versions(
                "macos-arm64", channel="nightly", python_abi3=True
            ),
            {"3.11.14", "3.14t", "3.15t"},
        )
        self.assertEqual(
            self._test_channel_python_versions(
                "macos-arm64", channel="release", python_abi3=True
            ),
            {"3.11.14", "3.14t", "3.15t"},
        )

    def test_python_abi3_disabled_by_default(self):
        self.assertEqual(
            self._test_channel_python_versions("linux", channel="nightly"),
            {"3.11", "3.12", "3.13", "3.14", "3.14t", "3.15", "3.15t"},
        )

    def test_python_310_dropped_from_every_channel(self):
        # 2.15 does not build 3.10, so nightly, test and release all drop it.
        for channel in ("nightly", "test", "release"):
            self.assertNotIn(
                "3.10", self._test_channel_python_versions("linux", channel=channel)
            )

    def test_python_315_installs_torchvision_like_every_other_version(self):
        # torchvision publishes 3.15 / 3.15t wheels now, so they are validated with
        # torchvision too.
        for channel in ("nightly", "test", "release"):
            out = generate_build_matrix(
                "wheel",
                "linux",
                channel,
                "enable",
                "enable",
                "enable",
                "enable",
                "false",
                "false",
                "disable",
                "false",
                None,
            )
            versions = {entry["python_version"] for entry in out["include"]}
            self.assertTrue({"3.15", "3.15t"} <= versions)
            for entry in out["include"]:
                if entry["desired_cuda"] in TORCH_ONLY_DESIRED_CUDA[channel]:
                    continue
                self.assertIn("torch torchvision", entry["installation"])

    def test_release_accelerators_without_torchvision_install_torch_alone(self):
        # torchvision 0.29.2, the 2.16 torchvision, has no CUDA 13.5 or ROCm 10.1 /
        # 10.2 wheels, so release validation installs torch alone for them. Every
        # other accelerator keeps torchvision.
        self.assertEqual(
            TORCH_ONLY_DESIRED_CUDA["release"], ["cu135", "rocm10.1", "rocm10.2"]
        )
        for operating_system in ("linux", "windows", "linux-aarch64"):
            out = generate_build_matrix(
                "wheel",
                operating_system,
                "release",
                "enable",
                "enable" if operating_system == "linux" else "disable",
                "enable",
                "disable",
                "false",
                "false",
                "disable",
                "false",
                None,
            )
            seen = set()
            for entry in out["include"]:
                seen.add(entry["desired_cuda"])
                command = entry["installation"]
                if entry["desired_cuda"] in TORCH_ONLY_DESIRED_CUDA["release"]:
                    self.assertNotIn("torchvision", command)
                else:
                    self.assertIn("torch torchvision", command)
            self.assertIn("cu135", seen, operating_system)
            if operating_system == "linux":
                self.assertIn("rocm10.1", seen)
                self.assertIn("rocm10.2", seen)

    def _rocm_versions(self, channel: str, getting_started: str) -> set:
        out = generate_build_matrix(
            "wheel",
            "linux",
            channel,
            "enable",
            "enable",
            "enable",
            "enable",
            "false",
            "false",
            "disable",
            getting_started,
            None,
        )
        return {
            entry["gpu_arch_version"]
            for entry in out["include"]
            if entry["gpu_arch_type"] == "rocm"
            and entry["desired_cuda"] != ROCM_PREVIEW_DESIRED_CUDA
        }

    def _cuda_versions(
        self,
        package_type: str,
        operating_system: str,
        channel: str,
        getting_started: str,
    ) -> set:
        out = generate_build_matrix(
            package_type,
            operating_system,
            channel,
            "enable",
            "enable",
            "enable",
            "enable",
            "false",
            "false",
            "disable",
            getting_started,
            None,
        )
        return {entry["desired_cuda"] for entry in out["include"]}

    def test_getting_started_offers_cuda_13_2_13_4_and_13_5(self):
        # Covers linux-aarch64 too: CUDA_AARCH64_ARCHES is derived from
        # CUDA_ARCHES, so it must match on every channel.
        for operating_system in ("linux", "linux-aarch64"):
            for channel in ("nightly", "test"):
                self.assertEqual(
                    {"cu132", "cu134", "cu135"},
                    {
                        v
                        for v in self._cuda_versions(
                            "wheel", operating_system, channel, "true"
                        )
                        if v.startswith("cu")
                    },
                    f"{operating_system}/{channel}",
                )

    def test_windows_gets_every_cuda_version(self):
        # Windows builds the same CUDA versions as Linux on every channel.
        for package_type in ("wheel", "libtorch"):
            for channel in ("nightly", "test", "release"):
                for getting_started in ("true", "false"):
                    self.assertEqual(
                        {
                            v
                            for v in self._cuda_versions(
                                package_type, "linux", channel, getting_started
                            )
                            if v.startswith("cu")
                        },
                        {
                            v
                            for v in self._cuda_versions(
                                package_type, "windows", channel, getting_started
                            )
                            if v.startswith("cu")
                        },
                        f"{package_type}/{channel}/{getting_started}",
                    )

    def test_no_cuda_13_0(self):
        # 13.0 was removed (pytorch/pytorch#190385): 13.2.2 fixes a
        # silent-miscompilation compiler bug that 13.0 still has.
        for package_type in ("wheel", "libtorch"):
            for operating_system in ("linux", "linux-aarch64", "windows"):
                for channel in ("nightly", "test", "release"):
                    for getting_started in ("true", "false"):
                        self.assertNotIn(
                            "cu130",
                            self._cuda_versions(
                                package_type, operating_system, channel, getting_started
                            ),
                            f"{package_type}/{operating_system}/{channel}",
                        )

    def test_cuda_13_4_still_built_on_nightly_and_test(self):
        for operating_system in ("linux", "linux-aarch64"):
            for channel in ("nightly", "test"):
                self.assertIn(
                    "cu134",
                    self._cuda_versions("wheel", operating_system, channel, "false"),
                    f"{operating_system}/{channel}",
                )

    def test_cuda_13_5_on_all_channels(self):
        # 13.5 is built and advertised on every channel (pytorch/pytorch#204391).
        for operating_system in ("linux", "linux-aarch64", "windows"):
            for channel in ("nightly", "test", "release"):
                for getting_started in ("true", "false"):
                    self.assertIn(
                        "cu135",
                        self._cuda_versions(
                            "wheel", operating_system, channel, getting_started
                        ),
                        f"{operating_system}/{channel}/{getting_started}",
                    )
        for channel in ("nightly", "test", "release"):
            self.assertIn(
                "cu135", self._cuda_versions("libtorch", "windows", channel, "true")
            )

    def test_release_channel_cuda_arches(self):
        # 2.16 ships cu132, cu134 and cu135 on download.pytorch.org prod.
        for operating_system in ("linux", "linux-aarch64"):
            self.assertEqual(
                {"cu132", "cu134", "cu135"},
                {
                    v
                    for v in self._cuda_versions(
                        "wheel", operating_system, "release", "false"
                    )
                    if v.startswith("cu")
                },
                operating_system,
            )

    def test_parse_version_orders_double_digit_minors(self):
        self.assertGreater(parse_version("7.14"), parse_version("7.2"))
        self.assertEqual(
            max(["7.2", "7.14"], key=parse_version),
            "7.14",
        )

    def test_getting_started_ships_newest_rocm_per_channel(self):
        for channel in ("nightly", "test", "release"):
            versions = self._rocm_versions(channel, "true")
            self.assertEqual(
                versions,
                {max(ROCM_ARCHES_DICT[channel], key=parse_version)},
                channel,
            )

    def test_builds_keep_every_rocm(self):
        for channel in ("nightly", "test", "release"):
            versions = self._rocm_versions(channel, "false")
            self.assertEqual(versions, set(ROCM_ARCHES_DICT[channel]), channel)
            self.assertGreater(len(versions), 1, channel)

    def _rocm_preview_entries(
        self, operating_system: str, channel: str, getting_started: str
    ) -> list:
        out = generate_build_matrix(
            "wheel",
            operating_system,
            channel,
            "enable",
            "enable",
            "enable",
            "disable",
            "false",
            "false",
            "disable",
            getting_started,
            None,
        )
        return [
            entry
            for entry in out["include"]
            if entry["desired_cuda"] == ROCM_PREVIEW_DESIRED_CUDA
        ]

    def test_rocm_preview_only_on_nightly_getting_started_linux(self):
        preview = self._rocm_preview_entries("linux", "nightly", "true")
        self.assertEqual(
            [entry["python_version"] for entry in preview], ROCM_PREVIEW_PYTHON_ARCHES
        )
        for entry in preview:
            self.assertEqual(entry["gpu_arch_version"], ROCM_PREVIEW_VERSION)
            self.assertEqual(
                entry["installation"],
                "pip3 install --pre torch --index-url "
                "https://download.pytorch.org/whl/nightly/rocm-preview",
            )
        for args in (
            ("linux", "nightly", "false"),
            ("linux", "release", "true"),
            ("windows", "nightly", "true"),
        ):
            self.assertEqual(self._rocm_preview_entries(*args), [], args)

    def test_quick_start_keeps_preview_out_of_the_rocm_box(self):
        # A wrong version leaves the old command in place, so QUICKSTART's
        # regenerate-and-diff check can't catch it; check the map directly.
        spec = importlib.util.spec_from_file_location(
            "quick_start_linter", "tools/linter/adapters/quick_start_linter.py"
        )
        linter = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(linter)
        preview = self._rocm_preview_entries("linux", "nightly", "true")
        linter.extract_arch_ver_map(
            {chan: {"linux": preview} for chan in ("nightly", "release")}
        )
        self.assertNotIn("rocm5.x", linter.acc_arch_ver_map["nightly"])
        self.assertEqual(
            linter.acc_arch_ver_map["nightly"]["rocm.preview"],
            ("rocm", ROCM_PREVIEW_VERSION, "preview"),
        )


def parse_args():
    parser = argparse.ArgumentParser(description="Test generate build matrix")
    parser.add_argument(
        "--update-reference-files",
        action="store_true",
        help="Update reference files with the generated output",
    )
    return parser.parse_known_args()


class TestMainStampsTheMatrix(TestCase):
    """The call in main() is the whole feature, so it needs its own test.

    Removing it, or the environment default that carries the day in from the
    matrix job, leaves every other test in this file green while the matrix the
    build workflows actually read loses its day.
    """

    def setUp(self) -> None:
        os.environ.pop("NIGHTLY_DATE", None)

    def tearDown(self) -> None:
        os.environ.pop("NIGHTLY_DATE", None)

    def run_main(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            generate_matrix_main(["--operating-system", "linux", *args])
        return json.loads(out.getvalue())["include"]

    def test_every_emitted_row_carries_the_day(self) -> None:
        os.environ["NIGHTLY_DATE"] = "20261008"
        rows = self.run_main("--channel", "all")
        self.assertTrue(rows)
        for row in rows:
            self.assertEqual(row["nightly_date"], "20261008")

    def test_getting_started_rows_stay_clean_through_main(self) -> None:
        os.environ["NIGHTLY_DATE"] = "20261008"
        rows = self.run_main("--channel", "nightly", "--getting-started", "true")
        self.assertTrue(rows)
        for row in rows:
            self.assertNotIn("nightly_date", row)

    def test_no_day_emits_the_rows_unchanged(self) -> None:
        rows = self.run_main("--channel", "nightly")
        self.assertTrue(rows)
        for row in rows:
            self.assertNotIn("nightly_date", row)


class TestRunnerFleet(TestCase):
    def tearDown(self) -> None:
        os.environ.pop("RUNNER_FLEET", None)
        os.environ.pop("GITHUB_REF", None)
        os.environ.pop("GITHUB_REPOSITORY_OWNER", None)

    def test_ec2_is_the_default(self) -> None:
        self.assertEqual(validation_runner("cpu", "linux"), "linux.2xlarge")
        self.assertEqual(
            validation_runner("cuda", "linux"),
            "linux.g5.4xlarge.nvidia.gpu",
        )

    def test_osdc_off_a_release_ref(self) -> None:
        os.environ["RUNNER_FLEET"] = "osdc"
        os.environ["GITHUB_REF"] = "refs/pull/1/merge"
        self.assertEqual(
            validation_runner("cpu", "linux"),
            "mt-l-x86iavx512-8-64",
        )
        self.assertEqual(
            validation_runner("cuda", "linux"),
            "mt-l-x86aavx2-11-41-a10g",
        )

    def test_osdc_on_a_release_ref(self) -> None:
        os.environ["RUNNER_FLEET"] = "osdc"
        os.environ["GITHUB_REF"] = "refs/tags/v0.29.0-rc1"
        self.assertEqual(
            validation_runner("cpu", "linux"),
            "mt-rel-l-x86iavx512-44-340",
        )
        self.assertEqual(
            validation_runner("cuda", "linux"),
            "mt-rel-l-x86aavx2-11-41-a10g",
        )

    def test_other_orgs_stay_on_regular_runners_on_a_release_ref(self) -> None:
        # meta-pytorch cannot allow-list pytorch/test-infra's reusables on its
        # release runner groups, so its release-ref builds use regular runners.
        os.environ["RUNNER_FLEET"] = "osdc"
        os.environ["GITHUB_REF"] = "refs/heads/main"
        os.environ["GITHUB_REPOSITORY_OWNER"] = "meta-pytorch"
        self.assertEqual(validation_runner("cpu", "linux"), "mt-l-x86iavx512-8-64")
        self.assertEqual(validation_runner("cuda", "linux"), "mt-l-x86aavx2-11-41-a10g")
        self.assertEqual(
            validation_runner("cpu", "linux-aarch64"), "mt-l-arm64g3-16-62"
        )

    def test_pytorch_keeps_release_runners(self) -> None:
        os.environ["RUNNER_FLEET"] = "osdc"
        os.environ["GITHUB_REF"] = "refs/heads/main"
        os.environ["GITHUB_REPOSITORY_OWNER"] = "pytorch"
        self.assertEqual(
            validation_runner("cpu", "linux"), "mt-rel-l-x86iavx512-44-340"
        )

    def test_aarch64_has_no_gpu_runner(self) -> None:
        os.environ["RUNNER_FLEET"] = "osdc"
        os.environ["GITHUB_REF"] = "refs/heads/nightly"
        for arch in ("cpu", "cuda-aarch64"):
            self.assertEqual(
                validation_runner(arch, "linux-aarch64"),
                "mt-rel-l-arm64g3-44-340",
            )

    def test_windows_and_macos_are_unchanged(self) -> None:
        os.environ["RUNNER_FLEET"] = "osdc"
        os.environ["GITHUB_REF"] = "refs/heads/nightly"
        self.assertEqual(
            validation_runner("cuda", "windows"),
            "windows.g4dn.xlarge",
        )
        self.assertEqual(
            validation_runner("cpu", "macos-arm64"),
            "macos-m1-stable",
        )


if __name__ == "__main__":
    args, unittest_args = parse_args()
    GenerateBuildMatrixTest.update_reference_files = args.update_reference_files
    main(argv=[sys.argv[0]] + unittest_args)


class TestOSDCRunnerPairs(TestCase):
    """A release runner must match its non-release counterpart's architecture."""

    @staticmethod
    def _arch(label: str) -> tuple:
        # mt-[rel-]l-<arch><vendor><features>-<vcpu>-<memory>[-<gpu>[-<count>]]
        parts = label.split("-")
        assert parts[0] == "mt", label
        parts = parts[1:]
        if parts[0] == "rel":
            parts = parts[1:]
        assert parts[0] == "l", label
        arch = parts[1]
        gpu = tuple(parts[4:])  # vcpu and memory are allowed to differ
        return (arch, gpu)

    def test_osdc_release_runners_match_their_arch(self) -> None:
        for key, (regular, release) in OSDC_RUNNERS.items():
            with self.subTest(key=key):
                self.assertEqual(
                    self._arch(regular),
                    self._arch(release),
                    f"{regular} and {release} build the same rows but differ in "
                    "architecture, so a pull request cannot validate what the "
                    "published build actually runs on",
                )
