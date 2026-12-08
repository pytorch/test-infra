import contextlib
import io
import json
import shutil
import tempfile
from pathlib import Path
from unittest import main, TestCase

from torchci.capacity_map import (
    build_map,
    derive,
    main as capacity_main,
    osdc_runners,
    read_labels,
    render,
    reserved_instance_types,
    Sources,
)


# A tiny ci-infra tree (OSDC runners and nodepools) and test-infra .github
# (scale configs): see the files under fixtures/capacity_map.
FIXTURES = Path(__file__).parent / "fixtures" / "capacity_map"
CI_INFRA = FIXTURES / "ci-infra"
TEST_INFRA = FIXTURES / "test-infra"


def bucket_and_source(label, src):
    entry = derive(label, src)
    return entry["bucket"], entry["source"]


class TestSources(TestCase):
    def test_reserved_instance_types(self):
        # A nodepool's own capacity_type, or a fleet instance's.
        self.assertEqual(
            reserved_instance_types(CI_INFRA), {"p5.48xlarge", "p6-b200.48xlarge"}
        )

    def test_first_module_defining_a_runner_wins(self):
        runners = osdc_runners(CI_INFRA)
        self.assertEqual(sorted(runners), ["l-b200-2", "l-cpu-8", "l-gpu-1", "l-h100"])
        self.assertEqual(runners["l-cpu-8"].module, "arc-runners")
        self.assertEqual(runners["l-cpu-8"].gpu, 0)


class TestDerive(TestCase):
    def setUp(self):
        self.src = Sources.read(CI_INFRA, TEST_INFRA)

    def test_osdc_labels(self):
        cases = {
            "mt-l-cpu-8": ("elastic_cpu", "osdc"),
            "lf-l-cpu-8": ("elastic_cpu", "osdc"),
            "c-mt-l-gpu-1": ("elastic_gpu", "osdc"),
            "d-mt-l-gpu-1": ("elastic_gpu", "osdc"),
            "mt-l-h100": ("fixed", "osdc_reserved"),
            "lf-l-b200-2": ("fixed", "osdc_reserved"),
            # Only the four prefixes name an OSDC runner.
            "other-l-cpu-8": ("fixed", "default"),
            "l-cpu-8": ("fixed", "default"),
            "mt-l-unknown": ("fixed", "default"),
        }
        for label, want in cases.items():
            with self.subTest(label=label):
                self.assertEqual(bucket_and_source(label, self.src), want)

    def test_scale_config_labels(self):
        cases = {
            "linux.2xlarge": ("elastic_cpu", "scale_config"),
            "lf.linux.2xlarge": ("elastic_cpu", "scale_config"),
            "lf.c.linux.g5.4xlarge.nvidia.gpu": ("elastic_gpu", "scale_config"),
            "c.linux.p3.8xlarge.nvidia.gpu": ("elastic_gpu", "scale_config"),
            "windows.g4dn.xlarge": ("elastic_gpu", "scale_config"),
            "linux.rocm.gpu.mi300.1": ("fixed", "default"),
            "macos-m1-stable": ("fixed", "default"),
        }
        for label, want in cases.items():
            with self.subTest(label=label):
                self.assertEqual(bucket_and_source(label, self.src), want)

    def test_reasons_name_the_source(self):
        self.assertEqual(
            derive("mt-l-gpu-1", self.src)["reason"],
            "OSDC arc-runners: g5.4xlarge, 1 GPU",
        )
        self.assertEqual(
            derive("mt-l-h100", self.src)["reason"],
            "OSDC arc-runners-h100: p5.48xlarge, reserved capacity",
        )
        self.assertEqual(
            derive("lf.linux.2xlarge", self.src)["reason"],
            "lf-scale-config.yml: c5.2xlarge",
        )
        self.assertEqual(
            derive("linux.s390x", self.src)["reason"],
            "not in an OSDC or scale-config runner definition",
        )


class TestMap(TestCase):
    def setUp(self):
        self.src = Sources.read(CI_INFRA, TEST_INFRA)

    def test_lists_known_and_extra_labels(self):
        cmap = build_map(self.src, ["linux.s390x"], "abc12345")
        labels = list(cmap["labels"])
        self.assertEqual(labels, sorted(labels))
        # 5 scale-config runner types, 4 OSDC runners x 4 prefixes, 1 extra.
        self.assertEqual(len(labels), 5 + 16 + 1)
        for label in ("lf.linux.2xlarge", "d-mt-l-h100", "linux.s390x"):
            self.assertIn(label, labels)
        self.assertEqual(cmap["source"], {"ci_infra_sha": "abc12345"})

    def test_render_round_trips_one_label_per_line(self):
        cmap = build_map(self.src, [], "abc12345")
        text = render(cmap)
        self.assertEqual(json.loads(text), cmap)
        self.assertTrue(text.endswith("}\n") and not text.endswith("\n\n"))
        self.assertEqual(text.count("\n"), len(cmap["labels"]) + 6)

    def test_read_labels(self):
        with tempfile.TemporaryDirectory() as tmp:
            trend = Path(tmp) / "trend.json"
            trend.write_text(json.dumps({"labels": ["a", "b"], "cells": []}))
            listed = Path(tmp) / "labels.json"
            listed.write_text(json.dumps(["c"]))
            lines = Path(tmp) / "labels.txt"
            lines.write_text("d\n\n e \n")
            self.assertEqual(read_labels(trend), ["a", "b"])
            self.assertEqual(read_labels(listed), ["c"])
            self.assertEqual(read_labels(lines), ["d", "e"])


class TestMain(TestCase):
    def run_main(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = capacity_main(list(args))
        return code, out.getvalue()

    def test_write_then_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            ci_infra = Path(tmp) / "ci-infra"
            shutil.copytree(CI_INFRA, ci_infra)
            out = Path(tmp) / "capacityMap.json"
            extra = Path(tmp) / "labels.txt"
            extra.write_text("linux.s390x\n")
            common = ["--ci-infra", str(ci_infra), "--test-infra", str(TEST_INFRA)]
            common += ["--out", str(out)]

            code, _ = self.run_main(
                *common, "--ci-infra-sha", "1", "--labels", str(extra)
            )
            self.assertEqual(code, 0)
            written = json.loads(out.read_text())
            self.assertEqual(written["source"], {"ci_infra_sha": "1"})
            self.assertIn("linux.s390x", written["labels"])

            # A newer ci-infra commit with the same runners is not stale, and
            # labels already listed stay listed without --labels.
            code, _ = self.run_main(*common, "--ci-infra-sha", "2", "--check")
            self.assertEqual(code, 0)
            code, _ = self.run_main(*common, "--ci-infra-sha", "2")
            self.assertEqual(code, 0)
            self.assertIn("linux.s390x", json.loads(out.read_text())["labels"])

            # A runner that gains a GPU makes the map stale; --check writes nothing.
            before = out.read_text()
            runner = ci_infra / "osdc/modules/arc-runners/defs/l-cpu-8.yaml"
            runner.write_text(runner.read_text().replace("gpu: 0", "gpu: 1"))
            code, message = self.run_main(*common, "--check")
            self.assertEqual(code, 1)
            self.assertIn("mt-l-cpu-8", message)
            self.assertEqual(out.read_text(), before)

    def test_check_without_a_map_is_stale(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, _ = self.run_main(
                "--ci-infra",
                str(CI_INFRA),
                "--test-infra",
                str(TEST_INFRA),
                "--out",
                str(Path(tmp) / "missing.json"),
                "--check",
            )
            self.assertEqual(code, 1)


if __name__ == "__main__":
    main()
