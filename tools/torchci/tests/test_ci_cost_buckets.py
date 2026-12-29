import contextlib
import hashlib
import io
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, Iterator, Tuple
from unittest import main, mock, TestCase

from torchci.ci_cost import buckets, settings
from torchci.ci_cost.buckets import (
    build_map,
    derive,
    nodepool_capacity,
    OSDC_PREFIXES,
    osdc_runners,
    read_labels,
    render,
    runner_label,
    scale_config_types,
    scale_registry,
    SourceError,
    Sources,
)
from torchci.ci_cost.cli import main as cli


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
        self.assertEqual(scale_registry(settings.REPO_ROOT), want)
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
            with mock.patch.dict(buckets.RESERVED_OVERRIDES, {"p5.48xlarge": True}):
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


# Full ci-infra commits, as update records them.
SHA = "0123456789abcdef0123456789abcdef01234567"
SHA2 = "89abcdef0123456789abcdef0123456789abcdef"


GIT = (
    "git -c user.name=t -c user.email=t@example.com"
    " -c commit.gpgsign=false -c core.hooksPath=/dev/null"
).split()
ENTRY = {"bucket": "fixed", "source": "default", "reason": "x"}


def git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        [*GIT, "-C", str(repo), *args], capture_output=True, text=True
    )
    done.check_returncode()
    return done.stdout.strip()


class NoClickHouse:
    def query(self, sql: str, params: Dict[str, Any]) -> Any:
        raise AssertionError("the buckets commands read no ClickHouse")


class Run(TestCase):
    """Runs python3 -m torchci.ci_cost buckets against a temporary map and
    writable copies of the fixture ci-infra and test-infra trees."""

    def setUp(self):
        self.ci_infra, self.test_infra = self.enterContext(sources_copy())
        self.dir = self.ci_infra.parent
        self.file = self.dir / "runner-label-buckets.json"

    def run_cli(self, *args: str) -> Tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stderr(err):
            try:
                code = cli(
                    ["buckets", *args, "--file", str(self.file)],
                    client=NoClickHouse(),
                    out=out,
                )
            except SystemExit as e:  # argparse rejected the arguments
                code = int(e.code or 0)
        return code, out.getvalue(), err.getvalue()

    def ok(self, *args: str) -> str:
        code, out, err = self.run_cli(*args)
        self.assertEqual(code, 0, err)
        return out

    def fails(self, *args: str, want: str, code: int = 1) -> str:
        before = self.file.exists() and self.file.read_bytes()
        got, _, err = self.run_cli(*args)
        self.assertEqual(got, code, err)
        self.assertIn(want, err)
        after = self.file.exists() and self.file.read_bytes()
        self.assertEqual(after, before, "a refusal writes nothing")
        return err

    def sources(self) -> Tuple[str, ...]:
        return ("--ci-infra", str(self.ci_infra), "--test-infra", str(self.test_infra))

    def update(self, *extra: str) -> str:
        return self.ok("update", *self.sources(), *extra)

    def updating(self, *extra: str) -> Tuple[str, ...]:
        """update's arguments, with a full ci-infra commit."""
        return ("update", *self.sources(), "--ci-infra-sha", SHA, *extra)

    def labels(self) -> Dict[str, Any]:
        return json.loads(self.file.read_text())["labels"]


class TestUpdate(Run):
    def test_write_then_check(self):
        extra = self.dir / "labels.txt"
        extra.write_text("linux.s390x\n")
        text = self.update("--ci-infra-sha", SHA, "--labels", str(extra))
        self.assertIn(f"25 labels from ci-infra {SHA}, 25 changed:", text)
        self.assertIn(f"Wrote {self.file}.", text)
        written = json.loads(self.file.read_text())
        self.assertEqual(written["source"], {"ci_infra_sha": SHA})
        self.assertIn("linux.s390x", written["labels"])
        self.assertIn(f"{self.file}: valid and canonical, 25 labels.", self.ok("check"))

        # A newer ci-infra commit with the same runners is not stale, and
        # labels already listed stay listed without --labels.
        self.assertIn("up to date", self.ok("check", *self.sources()))
        self.update("--ci-infra-sha", SHA2)
        self.assertIn("linux.s390x", self.labels())

        # A runner that changes instance type but not bucket makes the map
        # stale; check writes nothing.
        write(
            self.ci_infra / "osdc/modules/arc-runners/defs/l-gpu-1.yaml",
            "runner: {name: l-gpu-1, instance_type: g6.4xlarge, gpu: 1}\n",
        )
        err = self.fails("check", *self.sources(), want="is stale against")
        self.assertIn("mt-l-gpu-1", err)
        self.assertNotIn("--accept-bucket-changes", err)

        # Neither that nor a new runner needs --accept-bucket-changes.
        write(
            self.ci_infra / "osdc/modules/arc-runners/defs/l-gpu-4.yaml",
            "runner: {name: l-gpu-4, instance_type: g5.12xlarge, gpu: 4}\n",
        )
        text = self.update("--ci-infra-sha", SHA2)
        self.assertIn('+    "mt-l-gpu-4": {"bucket": "elastic_gpu"', text)
        self.assertEqual(self.labels()["mt-l-gpu-4"]["bucket"], "elastic_gpu")
        self.assertIn("g6.4xlarge", self.labels()["mt-l-gpu-1"]["reason"])
        self.assertIn("no change.", self.update("--ci-infra-sha", SHA2))

    def test_records_the_full_head_commit(self):
        git(self.ci_infra, "init", "-q")
        git(self.ci_infra, "add", ".")
        git(self.ci_infra, "commit", "-q", "--no-verify", "-m", "runners")
        head = git(self.ci_infra, "rev-parse", "HEAD")
        self.assertEqual(len(head), 40)
        self.update()
        self.assertEqual(
            json.loads(self.file.read_text())["source"], {"ci_infra_sha": head}
        )

    def test_ci_infra_sha_must_be_the_checkouts_commit(self):
        git(self.ci_infra, "init", "-q")
        git(self.ci_infra, "add", ".")
        git(self.ci_infra, "commit", "-q", "--no-verify", "-m", "runners")
        head = git(self.ci_infra, "rev-parse", "HEAD")
        self.fails(
            "update",
            *self.sources(),
            "--ci-infra-sha",
            SHA,
            want=f"--ci-infra-sha {SHA} isn't the commit {self.ci_infra} is at ({head})",
        )
        self.update("--ci-infra-sha", head.upper())
        self.assertEqual(
            json.loads(self.file.read_text())["source"], {"ci_infra_sha": head}
        )

    def test_an_older_checkout_is_named(self):
        git(self.ci_infra, "init", "-q")
        git(self.ci_infra, "add", ".")
        git(self.ci_infra, "commit", "-q", "--no-verify", "-m", "runners")
        old = git(self.ci_infra, "rev-parse", "HEAD")
        write(
            self.ci_infra / "osdc/modules/arc-runners/defs/l-gpu-4.yaml",
            "runner: {name: l-gpu-4, instance_type: g5.12xlarge, gpu: 4}\n",
        )
        git(self.ci_infra, "add", ".")
        git(self.ci_infra, "commit", "-q", "--no-verify", "-m", "a new runner")
        new = git(self.ci_infra, "rev-parse", "HEAD")
        self.update()
        self.assertEqual(self.labels()["mt-l-gpu-4"]["bucket"], "elastic_gpu")
        # The map is current: no hint.
        self.assertIn("up to date", self.ok("check", *self.sources()))

        git(self.ci_infra, "checkout", "-q", old)
        hint = (
            f"The map records ci-infra {new[:8]}; {self.ci_infra} is at {old[:8]}."
            " If that checkout is older, update it (git pull) instead."
        )
        err = self.fails("update", *self.sources(), want=hint, code=2)
        self.assertIn("mt-l-gpu-4: elastic_gpu (osdc) -> fixed (default)", err)
        self.fails("check", *self.sources(), want=hint)

    def test_refuses_definitions_outside_the_commit(self):
        git(self.ci_infra, "init", "-q")
        git(self.ci_infra, "add", ".")
        git(self.ci_infra, "commit", "-q", "--no-verify", "-m", "runners")
        head = git(self.ci_infra, "rev-parse", "HEAD")
        new = self.ci_infra / "osdc/modules/arc-runners/defs/l-gpu-4.yaml"
        changed = next((self.ci_infra / "osdc/modules/arc-runners/defs").glob("*.yaml"))
        want = f"runner definitions that aren't in its commit {head[:8]}"
        # git quotes names with spaces or non-ASCII unless asked for -z.
        names = {"spaced": "cold copy.yaml", "non-ascii": "l-gpu-\u00fc.yaml"}
        for case in ("untracked", "staged", "changed", "spaced", "non-ascii"):
            with self.subTest(case=case):
                if case == "changed":
                    changed.write_text(changed.read_text() + "# edited\n")
                else:
                    path = new.parent / names.get(case, new.name)
                    write(
                        path,
                        "runner: {name: l-gpu-4, instance_type: g5.12xlarge, gpu: 4}\n",
                    )
                    if case == "staged":
                        git(self.ci_infra, "add", str(path))
                err = self.fails("update", *self.sources(), want=want)
                self.assertIn("Commit or stash them first.", err)
                if case in names:
                    self.assertIn(path.name, err)
                git(self.ci_infra, "reset", "-q", "--hard")
                git(self.ci_infra, "clean", "-qfdx")
        # Other uncommitted or ignored files don't matter.
        write(self.ci_infra / "notes.txt", "x\n")
        write(self.ci_infra / ".gitignore", "__pycache__/\ngenerated/\n")
        git(self.ci_infra, "add", ".gitignore")
        git(self.ci_infra, "commit", "-q", "--no-verify", "-m", "ignore")
        head = git(self.ci_infra, "rev-parse", "HEAD")
        for d in ("osdc/modules/arc-runners/__pycache__", "osdc/modules/x/generated"):
            write(self.ci_infra / d / "a.pyc", "x\n")
        self.update()
        self.assertEqual(
            json.loads(self.file.read_text())["source"], {"ci_infra_sha": head}
        )

    def test_refuses_a_short_or_missing_commit(self):
        args = ("update", *self.sources(), "--ci-infra-sha")
        for sha in ("9a00914b", SHA[:-1], SHA + "0", "g" * 40):
            with self.subTest(sha=sha):
                self.fails(*args, sha, want="expected a full 40-hex commit", code=2)
        # Not a git checkout, and no --ci-infra-sha.
        self.fails(
            "update",
            *self.sources(),
            want="isn't a git checkout: pass --ci-infra-sha",
        )
        self.assertFalse(self.file.exists())
        # Upper case is read as the commit it names.
        self.update("--ci-infra-sha", SHA.upper())
        self.assertEqual(
            json.loads(self.file.read_text())["source"]["ci_infra_sha"], SHA
        )

    def test_a_bucket_change_needs_accepting(self):
        self.update("--ci-infra-sha", SHA)
        # The H100 pool goes on-demand: its four labels turn elastic GPU.
        write(
            self.ci_infra / "osdc/modules/nodepools-h100/defs/p5.yaml",
            "nodepool: {name: p5-48xlarge, instance_type: p5.48xlarge}\n",
        )
        err = self.fails(*self.updating(), want="4 labels", code=2)
        for p in OSDC_PREFIXES:
            self.assertIn(
                f"{p}l-h100: fixed (osdc_reserved) -> elastic_gpu (osdc)", err
            )
        self.assertIn("--accept-bucket-changes", err)
        # check reports the moves as staleness.
        err = self.fails("check", *self.sources(), want="is stale against")
        self.assertIn("changed bucket: mt-l-h100: fixed (osdc_reserved)", err)
        self.assertIn("Run buckets update --accept-bucket-changes.", err)

        text = self.update("--ci-infra-sha", SHA, "--accept-bucket-changes")
        self.assertIn("changed bucket: mt-l-h100", text)
        self.assertEqual(self.labels()["mt-l-h100"]["bucket"], "elastic_gpu")
        self.assertIn("up to date", self.ok("check", *self.sources()))

    def test_a_renamed_capacity_field_stops_update(self):
        # Read as on-demand, the H100 pool would move its labels to elastic GPU.
        self.update("--ci-infra-sha", SHA)
        pool = self.ci_infra / "osdc/modules/nodepools-h100/defs/p5.yaml"
        pool.write_text(pool.read_text().replace("capacity_type:", "capacityType:"))
        want = "p5.yaml: capacityType: not capacity_type"
        for extra in ([], ["--accept-bucket-changes"]):
            with self.subTest(extra=extra):
                self.fails(*self.updating(*extra), want=want, code=2)
        self.fails("check", *self.sources(), want=want, code=2)

    def test_committed_labels_are_read_without_self_hosted(self):
        # A map an older generator wrote from --labels.
        old = ["mt-l-gpu-1,self-hosted", "mt-l-gpu-1,mt-l-cpu-8"]
        labels = dict.fromkeys(old, {"bucket": "fixed"})
        self.file.write_text(json.dumps({"version": 1, "labels": labels}))
        text = self.update("--ci-infra-sha", SHA)
        labels = self.labels()
        self.assertNotIn("mt-l-gpu-1,self-hosted", labels)
        self.assertNotIn("mt-l-gpu-1,mt-l-cpu-8", labels)
        self.assertEqual(labels["mt-l-gpu-1"]["bucket"], "elastic_gpu")
        self.assertIn("left out, not one runner label: mt-l-gpu-1,mt-l-cpu-8", text)

    def test_drifted_sources_stop_update(self):
        shutil.rmtree(self.ci_infra / "osdc/modules/nodepools-h100")
        self.fails(*self.updating(), want="no nodepool lists", code=2)
        self.assertFalse(self.file.exists())


class TestUpdateRewritesCrlf(Run):
    def test_update_rewrites_a_crlf_map(self):
        self.update("--ci-infra-sha", SHA)
        text = self.file.read_text()
        self.file.write_bytes(text.replace("\n", "\r\n").encode())
        self.fails("check", want="not in canonical form")
        self.assertIn(f"Wrote {self.file}.", self.update("--ci-infra-sha", SHA))
        self.assertEqual(self.file.read_bytes(), text.encode())


class TestCheck(Run):
    """check: the map's schema and canonical bytes, offline."""

    def setUp(self):
        super().setUp()
        self.map = build_map(Sources.read(CI_INFRA, TEST_INFRA), [], SHA)
        self.file.write_text(render(self.map))

    def test_valid(self):
        self.assertEqual(
            self.ok("check"), f"{self.file}: valid and canonical, 24 labels.\n"
        )
        self.assertEqual(buckets.problems(self.file.read_bytes()), [])

    def test_other_layouts_are_not_canonical(self):
        text = render(self.map)
        data = json.loads(text)
        first = next(iter(data["labels"]))
        reordered = json.loads(text)
        reordered["labels"][first] = dict(reversed(data["labels"][first].items()))
        variants = {
            "crlf": text.replace("\n", "\r\n"),
            "no trailing newline": text.rstrip("\n"),
            "pretty printed": json.dumps(data, indent=2) + "\n",
            "labels unsorted": render(
                {**data, "labels": dict(reversed(list(data["labels"].items())))}
            ),
            "prefixes unsorted": render(
                {**data, "prefixes": {k: v[::-1] for k, v in data["prefixes"].items()}}
            ),
            "entry keys reordered": render(reordered),
        }
        for name, variant in variants.items():
            with self.subTest(variant=name):
                self.file.write_text(variant, newline="")
                err = self.fails("check", want="not in canonical form")
                self.assertIn("buckets update", err)
                fixed = render(buckets.canonical(json.loads(variant)))
                self.assertEqual(fixed, text)

    def test_invalid_maps(self):
        def map_with(**kw):
            return render({**self.map, **kw})

        def label(**kw):
            return map_with(labels={**self.map["labels"], "z": {**ENTRY, **kw}})

        for text, want in [
            ("{", "not UTF-8 JSON"),
            ("[]\n", "must be an object with exactly version"),
            (map_with(version=3), "version 3 is not 2"),
            (map_with(source={"ci_infra_sha": ""}), "source must be"),
            (map_with(prefixes={"osdc": "mt-", "scale_config": []}), "prefixes must"),
            (map_with(labels={}), "labels must be a non-empty object"),
            (map_with(labels={"a,b": ENTRY}), "labels.a,b: not one runner label"),
            (label(bucket="elastic_tpu"), "labels.z: bucket must be one of"),
            (label(source="guess"), "labels.z: source must be one of"),
            (label(reason=""), "labels.z: reason must be a non-empty string"),
            (label(note="x"), "labels.z: must have exactly bucket, source, reason"),
        ]:
            with self.subTest(want=want):
                self.file.write_text(text)
                self.fails("check", want=want)
        self.file.write_bytes(b"\xff")
        self.fails("check", want="not UTF-8 JSON")
        self.file.unlink()
        self.fails("check", want="doesn't exist")


class TestDiff(Run):
    """diff, with the map inside a temporary git repository as
    ci_cost/runner-label-buckets.json, standing in for the checkout."""

    def setUp(self):
        super().setUp()
        repo = (self.dir / "repo").resolve()
        (repo / "ci_cost").mkdir(parents=True)
        git(repo, "init", "-q")
        git(repo, "commit", "-q", "--no-verify", "--allow-empty", "-m", "empty")
        self.empty = git(repo, "rev-parse", "HEAD")
        self.repo = repo
        self.file = repo / "ci_cost" / "runner-label-buckets.json"
        for name, value in (("REPO_ROOT", repo), ("RUNNER_LABEL_BUCKETS", self.file)):
            patcher = mock.patch.object(settings, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.map = build_map(Sources.read(CI_INFRA, TEST_INFRA), ["linux.s390x"], SHA)
        self.base = self.commit(self.map)

    def commit(self, cmap: Dict[str, Any]) -> str:
        self.file.write_text(render(cmap))
        git(self.repo, "add", "ci_cost/runner-label-buckets.json")
        git(self.repo, "commit", "-q", "--no-verify", "-m", "map")
        return git(self.repo, "rev-parse", "HEAD")

    def edited(self) -> Dict[str, Any]:
        """The map with a label added, one removed, two moved and one whose
        reason alone changed."""
        labels = dict(self.map["labels"])
        labels["linux.new"] = ENTRY
        del labels["linux.s390x"]
        for label in ("mt-l-h100", "c-mt-l-h100"):
            labels[label] = {"bucket": "elastic_gpu", "source": "osdc", "reason": "x"}
        labels["mt-l-gpu-1"] = {**labels["mt-l-gpu-1"], "reason": "y"}
        return {**self.map, "labels": dict(sorted(labels.items()))}

    HEADER = "ci_cost/runner-label-buckets.json at {} -> {}:\n"
    CHANGES = (
        "added (1):\n"
        "  linux.new\n"
        "removed (1):\n"
        "  linux.s390x\n"
        "moved (2):\n"
        "  c-mt-l-h100: fixed (osdc_reserved) -> elastic_gpu (osdc)\n"
        "  mt-l-h100: fixed (osdc_reserved) -> elastic_gpu (osdc)\n"
        "source or reason only (1):\n"
        "  mt-l-gpu-1\n"
    )

    def test_no_label_changed(self):
        here = "ci_cost/runner-label-buckets.json"
        want = self.HEADER.format("HEAD", here) + "no label changed\n"
        self.assertEqual(self.ok("diff"), want)

    def test_added_removed_and_moved(self):
        self.file.write_text(render(self.edited()))
        here = "ci_cost/runner-label-buckets.json"
        want = self.HEADER.format("HEAD", here) + self.CHANGES
        self.assertEqual(self.ok("diff"), want)

    def test_ref(self):
        head = self.commit({**self.edited(), "source": {"ci_infra_sha": SHA2}})
        self.assertIn("no label changed", self.ok("diff"))
        text = self.ok("diff", "--ref", self.base)
        self.assertEqual(
            text,
            f"ci_cost/runner-label-buckets.json at {self.base} ->"
            f" ci_cost/runner-label-buckets.json (ci-infra {SHA} -> {SHA2}):\n"
            + self.CHANGES,
        )
        self.assertNotEqual(head, self.base)

    def test_a_copy_outside_the_checkout_compares_against_its_file(self):
        committed = self.file.read_bytes()
        self.file = self.dir / "copy.json"
        self.file.write_text(render(self.edited()))
        want = self.HEADER.format("HEAD", self.file) + self.CHANGES
        self.assertEqual(self.ok("diff"), want)
        self.assertEqual(
            self.repo.joinpath("ci_cost/runner-label-buckets.json").read_bytes(),
            committed,
        )

    def test_refusals(self):
        self.fails("diff", "--ref", self.empty, want="doesn't exist at")
        self.fails("diff", "--ref", "no-such-rev", want="is not a commit")
        self.file.write_text(render({**self.map, "version": 3}))
        self.fails("diff", want="version 3 is not 2")


class TestCommittedFile(TestCase):
    """The repository's ci_cost/runner-label-buckets.json, offline (CI runs
    buckets check on every PR)."""

    def test_check_passes(self):
        out = io.StringIO()
        self.assertEqual(cli(["buckets", "check"], client=NoClickHouse(), out=out), 0)
        self.assertRegex(
            out.getvalue(),
            r"^ci_cost/runner-label-buckets.json: valid and canonical, \d+ labels.\n$",
        )

    def test_the_rename_kept_its_bytes(self):
        # Owner entries name this hash. A regeneration records the full
        # ci-infra SHA and changes the bytes on purpose: only the moved map
        # (still recording 8 hex digits) is pinned.
        raw = settings.RUNNER_LABEL_BUCKETS.read_bytes()
        if json.loads(raw)["source"]["ci_infra_sha"] != "9a00914b":
            self.skipTest("regenerated since the move")
        self.assertEqual(
            hashlib.sha256(settings.RUNNER_LABEL_BUCKETS.read_bytes()).hexdigest(),
            "bb162f1b3d7af2531414348c28625d7e651f856d9fb2700fabb0860cedbbbd2f",
        )


if __name__ == "__main__":
    main()
