import contextlib
import io
import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Iterator, Tuple
from unittest import main, mock, TestCase

from torchci import capacity_map

from torchci.capacity_map import (
    build_map,
    derive,
    main as capacity_main,
    nodepool_capacity,
    OSDC_PREFIXES,
    osdc_runners,
    read_labels,
    render,
    REPO_ROOT,
    runner_label,
    scale_config_types,
    scale_registry,
    SourceError,
    Sources,
)


# A tiny ci-infra tree (OSDC runners and nodepools) and test-infra .github
# (scale configs and their registry): see the files under fixtures/capacity_map.
FIXTURES = Path(__file__).parent / "fixtures" / "capacity_map"
CI_INFRA = FIXTURES / "ci-infra"
TEST_INFRA = FIXTURES / "test-infra"

# The generated map and what labels read as through it, for capacity.test.ts to
# read with the page's reader. CAPACITY_MAP_WRITE_FIXTURE=1 rewrites it.
READER_CASES = FIXTURES / "reader_cases.json"
# Labels as jobs report them, given to the generator...
READER_LABELS = [
    "mt-l-gpu-1,self-hosted",
    "self-hosted,linux.s390x",
    "lf.c.linux.16xlarge.nvidia.gpu,self-hosted",
    "mt-l-gpu-1,mt-l-cpu-8",
    "self-hosted",
]
# ...and scale-config aliases it doesn't list.
READER_ALIASES = [
    "c.linux.p3.8xlarge.nvidia.gpu",
    "self-hosted,lf.c.linux.g5.4xlarge.nvidia.gpu",
]


def bucket_and_source(label, src):
    entry = derive(label, src)
    return entry["bucket"], entry["source"]


def reader_cases():
    src = Sources.read(CI_INFRA, TEST_INFRA)
    expect = {}
    for label in READER_LABELS + READER_ALIASES:
        key = runner_label(label)
        expect[label] = (
            derive(key, src) if key else {"bucket": "fixed", "source": "unmapped"}
        )
    return {"map": build_map(src, READER_LABELS, "fixture"), "expect": expect}


@contextlib.contextmanager
def sources_copy() -> Iterator[Tuple[Path, Path]]:
    """A writable copy of the fixture ci-infra and test-infra trees."""
    with tempfile.TemporaryDirectory() as tmp:
        ci_infra, test_infra = Path(tmp) / "ci-infra", Path(tmp) / "test-infra"
        shutil.copytree(CI_INFRA, ci_infra)
        shutil.copytree(TEST_INFRA, test_infra)
        yield ci_infra, test_infra


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


class TestSources(TestCase):
    def test_nodepool_capacity(self):
        # A nodepool's own capacity_type, or a fleet instance's; fleets' release
        # instances and multi-fleet files count.
        self.assertEqual(
            nodepool_capacity(CI_INFRA),
            {
                "g5.4xlarge": False,
                "g5.12xlarge": False,
                "g6.4xlarge": False,
                "g6.48xlarge": False,
                "p5.48xlarge": True,
                "p6-b200.48xlarge": True,
                "r7a.2xlarge": False,
                "r7a.4xlarge": False,
            },
        )

    def test_a_runner_defined_alike_twice_keeps_the_first_module(self):
        runners = osdc_runners(CI_INFRA)
        self.assertEqual(sorted(runners), ["l-b200-2", "l-cpu-8", "l-gpu-1", "l-h100"])
        self.assertEqual(runners["l-cpu-8"].module, "arc-runners")
        self.assertEqual(runners["l-cpu-8"].gpu, 0)

    def test_scale_registry(self):
        # This repo's registry, and the fixture's copy of it.
        want = [
            (".github/canary-scale-config.yml", "c."),
            (".github/lf-canary-scale-config.yml", "lf.c."),
            (".github/lf-scale-config.yml", "lf."),
            (".github/scale-config.yml", ""),
        ]
        self.assertEqual(scale_registry(REPO_ROOT), want)
        self.assertEqual(scale_registry(TEST_INFRA), want)

    def test_scale_configs_include_the_canary_fleets(self):
        types = scale_config_types(TEST_INFRA, scale_registry(TEST_INFRA))
        self.assertEqual(
            types["c.linux.2xlarge"], ("c5.2xlarge", "canary-scale-config.yml")
        )
        self.assertEqual(
            types["lf.c.linux.16xlarge.nvidia.gpu"],
            ("g3.16xlarge", "lf-canary-scale-config.yml"),
        )


class TestSourceDrift(TestCase):
    def assertRaisesSource(self, ci_infra, test_infra, *needles):
        with self.assertRaises(SourceError) as ctx:
            Sources.read(ci_infra, test_infra)
        for needle in needles:
            self.assertIn(needle, str(ctx.exception))

    def test_a_runner_defined_twice_differently(self):
        with sources_copy() as (ci, ti):
            write(
                ci / "osdc/modules/arc-runners-dev/defs/l-cpu-8.yaml",
                "runner: {name: l-cpu-8, instance_type: g5.4xlarge, gpu: 1}\n",
            )
            self.assertRaisesSource(ci, ti, "l-cpu-8", "arc-runners-dev")

    def test_an_instance_type_reserved_in_one_nodepool_only(self):
        with sources_copy() as (ci, ti):
            write(
                ci / "osdc/modules/nodepools/defs/p5-od.yaml",
                "nodepool: {name: p5-od, instance_type: p5.48xlarge}\n",
            )
            self.assertRaisesSource(ci, ti, "p5.48xlarge", "RESERVED_OVERRIDES")
            with mock.patch.dict(
                capacity_map.RESERVED_OVERRIDES, {"p5.48xlarge": True}
            ):
                src = Sources.read(ci, ti)
            self.assertEqual(
                bucket_and_source("mt-l-h100", src), ("fixed", "osdc_reserved")
            )

    def test_an_unknown_capacity_type(self):
        with sources_copy() as (ci, ti):
            write(
                ci / "osdc/modules/nodepools/defs/r7a.yaml",
                "fleet: {name: r7a, instances: [{type: r7a.2xlarge, capacity_type: block}]}\n",
            )
            self.assertRaisesSource(ci, ti, "'block'")

    def test_a_renamed_capacity_field(self):
        # Unread, any of these would leave a reserved pool on-demand.
        h100 = "osdc/modules/nodepools-h100/defs/p5.yaml"
        b200 = "osdc/modules/nodepools-b200/defs/p6-large.yaml"
        cases = [
            (h100, "capacity_type:", "capacityType:", "capacityType"),
            (h100, "capacity_type: reserved", "reserved: true", "reserved"),
            (
                b200,
                "  instances:",
                "  Capacity_Type: reserved\n  instances:",
                "Capacity_Type",
            ),
            (
                b200,
                "capacity_type:",
                "capacity-type:",
                "fleet p6-large: p6-b200.48xlarge",
            ),
        ]
        for rel, old, new, needle in cases:
            with self.subTest(new=new), sources_copy() as (ci, ti):
                path = ci / rel
                path.write_text(path.read_text().replace(old, new))
                self.assertRaisesSource(ci, ti, needle)

    def test_an_unknown_instance_family(self):
        with sources_copy() as (ci, ti):
            write(
                ci / "osdc/modules/arc-runners/defs/l-gpu-1.yaml",
                "runner: {name: l-gpu-1, instance_type: gr6.4xlarge, gpu: 1}\n",
            )
            self.assertRaisesSource(ci, ti, "'gr6'")
        with sources_copy() as (ci, ti):
            write(
                ti / ".github/scale-config.yml",
                "runner_types: {linux.gr6: {instance_type: gr6.4xlarge}}\n",
            )
            self.assertRaisesSource(ci, ti, "linux.gr6", "'gr6'")

    def test_a_gpu_count_that_disagrees_with_the_instance_type(self):
        cases = {
            "instance_type: g5.4xlarge": "gpu is None",
            "instance_type: g5.4xlarge, gpu: 0": "0 GPU on g5.4xlarge",
            "instance_type: g5.4xlarge, gpu: true": "gpu is True",
            "instance_type: r7a.2xlarge, gpu: 1": "1 GPU on r7a.2xlarge",
        }
        for fields, needle in cases.items():
            with self.subTest(fields=fields), sources_copy() as (ci, ti):
                write(
                    ci / "osdc/modules/arc-runners/defs/l-gpu-1.yaml",
                    f"runner: {{name: l-gpu-1, {fields}}}\n",
                )
                self.assertRaisesSource(ci, ti, needle)

    def test_a_lost_nodepool_layout(self):
        # Without its nodepool, the reserved H100 runner would read as elastic GPU.
        with sources_copy() as (ci, ti):
            shutil.rmtree(ci / "osdc/modules/nodepools-h100")
            self.assertRaisesSource(ci, ti, "arc-runners-h100/l-h100 (p5.48xlarge)")
        with sources_copy() as (ci, ti):
            for pools in ci.glob("osdc/modules/nodepools*"):
                shutil.rmtree(pools)
            self.assertRaisesSource(ci, ti, "no nodepool definitions")
        with sources_copy() as (ci, ti):
            write(ci / "osdc/modules/nodepools/defs/g5.yaml", "pool: {}\n")
            self.assertRaisesSource(ci, ti, "no nodepool, fleet or fleets")

    def test_a_scale_registry_that_drifts(self):
        with sources_copy() as (ci, ti):
            registry = ti / ".github/scripts/validate_scale_config.py"
            registry.write_text(
                registry.read_text().replace("PREFIX_LF_CANARY", "LF_C")
            )
            self.assertRaisesSource(ci, ti, "PREFIX_X")
        with sources_copy() as (ci, ti):
            write(
                ti / ".github/lf-canary-scale-config.yml",
                "runner_types: {lf.linux.2xlarge: {instance_type: c5.2xlarge}}\n",
            )
            self.assertRaisesSource(ci, ti, "lf.linux.2xlarge", "'lf.c.'")
        with sources_copy() as (ci, ti):
            (ti / ".github/canary-scale-config.yml").write_text("runner_types: {}\n")
            self.assertRaisesSource(ci, ti, "no runner_types")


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
            "c.linux.2xlarge": ("elastic_cpu", "scale_config"),
            "lf.c.linux.16xlarge.nvidia.gpu": ("elastic_gpu", "scale_config"),
            # Not in its fleet's config: read as the base runner type.
            "lf.c.linux.g5.4xlarge.nvidia.gpu": ("elastic_gpu", "scale_config"),
            "c.linux.p3.8xlarge.nvidia.gpu": ("elastic_gpu", "scale_config"),
            "windows.g4dn.xlarge": ("elastic_gpu", "scale_config"),
            "linux.rocm.gpu.mi300.1": ("fixed", "default"),
            "macos-m1-stable": ("fixed", "default"),
        }
        for label, want in cases.items():
            with self.subTest(label=label):
                self.assertEqual(bucket_and_source(label, self.src), want)

    def test_every_registered_prefix_is_read(self):
        prefixes = self.src.prefixes()
        self.assertEqual(prefixes["osdc"], sorted(OSDC_PREFIXES))
        self.assertEqual(prefixes["scale_config"], ["c.", "lf.", "lf.c."])
        for p in prefixes["osdc"]:
            self.assertEqual(bucket_and_source(p + "l-gpu-1", self.src)[1], "osdc")
        for p in prefixes["scale_config"]:
            self.assertEqual(
                bucket_and_source(p + "linux.p3.8xlarge.nvidia.gpu", self.src),
                ("elastic_gpu", "scale_config"),
            )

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
            derive("lf.c.linux.16xlarge.nvidia.gpu", self.src)["reason"],
            "lf-canary-scale-config.yml: g3.16xlarge",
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
        # 8 scale-config runner types (4 Meta, 1 LF, 1 canary, 2 LF canary),
        # 4 OSDC runners x 4 prefixes, 1 extra.
        self.assertEqual(len(labels), 8 + 16 + 1)
        for label in (
            "lf.linux.2xlarge",
            "c.linux.2xlarge",
            "lf.c.linux.16xlarge.nvidia.gpu",
            "d-mt-l-h100",
            "linux.s390x",
        ):
            self.assertIn(label, labels)
        self.assertEqual(cmap["source"], {"ci_infra_sha": "abc12345"})
        self.assertEqual(cmap["prefixes"], self.src.prefixes())

    def test_labels_are_read_without_self_hosted(self):
        cmap = build_map(
            self.src,
            [
                "mt-l-gpu-1,self-hosted",
                "self-hosted,linux.s390x",
                "mt-l-gpu-1,mt-l-cpu-8",
                "self-hosted",
                "",
            ],
            "abc12345",
        )
        labels = cmap["labels"]
        # No exact entry can shadow the GPU runner, and two runner labels have
        # no one bucket: neither is listed, so the page reads it as unmapped.
        self.assertEqual([k for k in labels if "," in k or "self-hosted" in k], [])
        self.assertEqual(labels["mt-l-gpu-1"]["bucket"], "elastic_gpu")
        self.assertEqual(labels["linux.s390x"]["source"], "default")
        self.assertNotIn("", labels)
        self.assertEqual(runner_label("self-hosted,mt-l-gpu-1"), "mt-l-gpu-1")
        self.assertIsNone(runner_label("mt-l-gpu-1,mt-l-cpu-8"))

    def test_render_round_trips_one_label_per_line(self):
        cmap = build_map(self.src, [], "abc12345")
        text = render(cmap)
        self.assertEqual(json.loads(text), cmap)
        self.assertTrue(text.endswith("}\n") and not text.endswith("\n\n"))
        self.assertEqual(text.count("\n"), len(cmap["labels"]) + 7)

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


class TestReaderCases(TestCase):
    def test_fixture_is_current(self):
        cases = reader_cases()
        if os.environ.get("CAPACITY_MAP_WRITE_FIXTURE"):
            READER_CASES.write_text(json.dumps(cases, indent=2) + "\n")
        self.assertEqual(json.loads(READER_CASES.read_text()), cases)

    def test_aliases_need_the_prefixes(self):
        # The aliases aren't in the map, so the page must strip a prefix.
        cases = reader_cases()
        for alias in READER_ALIASES:
            with self.subTest(alias=alias):
                self.assertNotIn(runner_label(alias), cases["map"]["labels"])
                self.assertEqual(cases["expect"][alias]["source"], "scale_config")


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

            # A runner that changes instance type but not bucket makes the map
            # stale; --check writes nothing.
            before = out.read_text()
            runner = ci_infra / "osdc/modules/arc-runners/defs/l-gpu-1.yaml"
            write(
                runner, "runner: {name: l-gpu-1, instance_type: g6.4xlarge, gpu: 1}\n"
            )
            code, message = self.run_main(*common, "--check")
            self.assertEqual(code, 1)
            self.assertIn("mt-l-gpu-1", message)
            self.assertEqual(out.read_text(), before)

            # Neither that nor a new runner needs --accept-bucket-changes.
            write(
                ci_infra / "osdc/modules/arc-runners/defs/l-gpu-4.yaml",
                "runner: {name: l-gpu-4, instance_type: g5.12xlarge, gpu: 4}\n",
            )
            code, _ = self.run_main(*common)
            self.assertEqual(code, 0)
            labels = json.loads(out.read_text())["labels"]
            self.assertEqual(labels["mt-l-gpu-4"]["bucket"], "elastic_gpu")
            self.assertIn("g6.4xlarge", labels["mt-l-gpu-1"]["reason"])

    def test_a_bucket_change_needs_accepting(self):
        with sources_copy() as (ci, ti), tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "capacityMap.json"
            args = ["--ci-infra", str(ci), "--test-infra", str(ti), "--out", str(out)]
            self.assertEqual(self.run_main(*args)[0], 0)
            before = out.read_text()

            # The H100 pool goes on-demand: its four labels turn elastic GPU.
            write(
                ci / "osdc/modules/nodepools-h100/defs/p5.yaml",
                "nodepool: {name: p5-48xlarge, instance_type: p5.48xlarge}\n",
            )
            for extra in ([], ["--check"]):
                code, message = self.run_main(*args, *extra)
                self.assertEqual(code, 2)
                self.assertIn("4 labels", message)
                for p in OSDC_PREFIXES:
                    self.assertIn(
                        f"{p}l-h100: fixed (osdc_reserved) -> elastic_gpu (osdc)",
                        message,
                    )
                self.assertIn("--accept-bucket-changes", message)
                self.assertEqual(out.read_text(), before)

            code, _ = self.run_main(*args, "--check", "--accept-bucket-changes")
            self.assertEqual(code, 1)
            code, message = self.run_main(*args, "--accept-bucket-changes")
            self.assertEqual(code, 0)
            self.assertIn("changed bucket: mt-l-h100", message)
            labels = json.loads(out.read_text())["labels"]
            self.assertEqual(labels["mt-l-h100"]["bucket"], "elastic_gpu")
            self.assertEqual(self.run_main(*args, "--check")[0], 0)

    def test_a_renamed_capacity_field_stops_the_script(self):
        # Read as on-demand, the H100 pool would move its labels to elastic GPU.
        with sources_copy() as (ci, ti), tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "capacityMap.json"
            args = ["--ci-infra", str(ci), "--test-infra", str(ti), "--out", str(out)]
            self.assertEqual(self.run_main(*args)[0], 0)
            before = out.read_text()

            pool = ci / "osdc/modules/nodepools-h100/defs/p5.yaml"
            pool.write_text(pool.read_text().replace("capacity_type:", "capacityType:"))
            for extra in ([], ["--check"], ["--accept-bucket-changes"]):
                code, message = self.run_main(*args, *extra)
                self.assertEqual(code, 2)
                self.assertIn("p5.yaml: capacityType: not capacity_type", message)
            self.assertEqual(out.read_text(), before)

    def test_committed_labels_are_read_without_self_hosted(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "capacityMap.json"
            # A map an older generator wrote from --labels.
            out.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "labels": {
                            "mt-l-gpu-1,self-hosted": {"bucket": "fixed"},
                            "mt-l-gpu-1,mt-l-cpu-8": {"bucket": "fixed"},
                        },
                    }
                )
            )
            args = ["--ci-infra", str(CI_INFRA), "--test-infra", str(TEST_INFRA)]
            code, message = self.run_main(*args, "--out", str(out))
            self.assertEqual(code, 0)
            labels = json.loads(out.read_text())["labels"]
            self.assertNotIn("mt-l-gpu-1,self-hosted", labels)
            self.assertNotIn("mt-l-gpu-1,mt-l-cpu-8", labels)
            self.assertEqual(labels["mt-l-gpu-1"]["bucket"], "elastic_gpu")
            self.assertIn(
                "left out, not one runner label: mt-l-gpu-1,mt-l-cpu-8", message
            )

    def test_drifted_sources_stop_the_script(self):
        with sources_copy() as (ci, ti), tempfile.TemporaryDirectory() as tmp:
            shutil.rmtree(ci / "osdc/modules/nodepools-h100")
            out = Path(tmp) / "capacityMap.json"
            args = ["--ci-infra", str(ci), "--test-infra", str(ti), "--out", str(out)]
            for extra in ([], ["--check"]):
                code, message = self.run_main(*args, *extra)
                self.assertEqual(code, 2)
                self.assertIn("no nodepool lists", message)
            self.assertFalse(out.exists())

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
