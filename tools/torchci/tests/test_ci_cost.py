"""ci_cost: numbers against the cost page's Growth SQL on real data, the owner
growth file's format, and every command end to end against a fake ClickHouse
and a temporary file.

fixtures/ci_cost/optimizer_dataloader.json holds the CLI's real query answers
for dataloader and optimizer over 2026-11-10..2026-11-23 (two of optimizer's
files are co-owned) and, separately, the Growth SQL's baselines for both
attributions. The fake serves those answers. TestLiveSql runs the real SQL,
read-only, only when asked (CI_COST_LIVE=1 with ClickHouse credentials).
"""

import contextlib
import dataclasses
import datetime as dt
import hashlib
import io
import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest import main, mock, skipUnless, TestCase

from torchci.ci_cost import compute, config, settings, sources
from torchci.ci_cost.buckets import parse_map, read_map, UNMAPPED
from torchci.ci_cost.cli import main as cli, parser
from torchci.ci_cost.config import (
    ConfigError,
    OwnerEntry,
    OwnerGrowth,
    parse_growth_pct,
)


FIXTURES = Path(__file__).parent / "fixtures"
REAL = json.loads((FIXTURES / "ci_cost" / "optimizer_dataloader.json").read_text())
READER_CASES = json.loads((FIXTURES / "capacity_map" / "reader_cases.json").read_text())
NOW = dt.datetime(2026, 12, 27, 20, 0, tzinfo=dt.timezone.utc)
BUCKETS = settings.BUCKETS
H = 3_600_000  # ms per hour
WINDOW = ("--from", "2026-11-10", "--to", "2026-11-23")
OLD_MAP = "1" * 64

# PLAN's example entry, byte for byte: the canonical layout.
EXAMPLE = """{
  "version": 1,
  "repo": "pytorch/pytorch",
  "alerts": {"attribution": "test_ratio"},
  "owners": {
    "inductor": {
      "window": ["2026-11-10", "2026-11-23"],
      "days": 14,
      "excluded_days": [],
      "main_pushes": 765,
      "runner_label_buckets": "bb162f1b3d7af2531414348c28625d7e651f856d9fb2700fabb0860cedbbbd2f",
      "growth_pct": {"elastic_cpu": 25, "elastic_gpu": 25, "fixed": null},
      "baseline": {
        "occupancy":  {"elastic_cpu": 32.4057, "elastic_gpu": 12.6350, "fixed": 16.4680},
        "test_ratio": {"elastic_cpu": 34.0194, "elastic_gpu": 13.2469, "fixed": 16.6896}
      },
      "note": ""
    }
  }
}
"""


def entry(**kw: Any) -> OwnerEntry:
    values: Dict[str, Any] = dict(
        window=("2026-11-10", "2026-11-23"),
        days=14,
        excluded_days=[],
        main_pushes=765,
        runner_label_buckets=OLD_MAP,
        growth_pct=dict(settings.NEW_OWNER_GROWTH),
        baseline={
            "occupancy": {"elastic_cpu": 1.5, "elastic_gpu": 0.25, "fixed": 0.0},
            "test_ratio": {"elastic_cpu": 1.25, "elastic_gpu": 0.5, "fixed": 0.125},
        },
        note="",
    )
    values.update(kw)
    return OwnerEntry(**values)


class FakeClickHouse:
    """Inputs from a fixture, read-only: it has no insert."""

    def __init__(
        self, fixture: Dict[str, Any], recent: Optional[Dict[str, Any]] = None
    ):
        self.calendar = {d: (whole, pushes) for d, whole, pushes in fixture["calendar"]}
        if recent:
            self.calendar.update({d: (w, p) for d, w, p in recent["calendar"]})
        self.window_days = sorted(
            d for d, (w, _) in self.calendar.items() if w and d <= fixture["window"][1]
        )
        self.file_owners = fixture["file_owners"]
        self.usage = {
            "window": fixture["usage"],
            "recent": (recent or {}).get("usage", []),
        }
        self.recent_days = sorted(
            d for d, w, _ in (recent or {}).get("calendar", []) if w
        )
        self.queries: List[Any] = []

    def query(self, sql: str, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        name = sql.split("\n", 1)[0].split(":", 1)[1]
        self.queries.append((name, sql, params))
        return getattr(self, "_" + name)(sql, params)

    def _days(self, p):
        # Days with test_cost rows: a day missing from the calendar has none.
        return sorted(d for d in self.calendar if p["start"] <= d <= p["end"])

    def _computed(self, sql, p):
        return [
            {"day_text": d, "whole": int(self.calendar[d][0])} for d in self._days(p)
        ]

    def _pushes(self, sql, p):
        return [
            {"day_text": d, "pushes": str(self.calendar[d][1])} for d in self._days(p)
        ]

    def _owners(self, sql, p):
        return [{"file": f, "owners": o} for f, o in self.file_owners.items()]

    def _usage(self, sql, p):
        # The fixture's rows are summed over a window: serve them for exactly it.
        key = {
            tuple(self.window_days): "window",
            tuple(self.recent_days): "recent",
        }.get(tuple(p["days"]))
        if key is None:
            raise AssertionError(f"usage asked for days the fixture lacks: {p['days']}")
        rows = []
        for f, env, labels, trig, occ, tr in self.usage[key]:
            if "owners" in p and not set(self.file_owners.get(f, ())) & set(
                p["owners"]
            ):
                continue
            if trig not in p["triggers"]:
                continue
            rows.append(
                {
                    "file": f,
                    "environment": env,
                    "labels": labels,
                    "trigger_name": trig,
                    "occupancy_ms": str(occ),
                    "test_ratio_ms": str(tr),
                }
            )
        return rows

    def _environments(self, sql, p):
        return [
            {
                "id": i,
                "os": "linux",
                "cpu_architecture": "x86_64",
                "cpu_capability": "avx512",
                "python_version": "3.12",
                "cc_compiler": "clang",
                "accelerator": "cpu",
                "accelerator_version": "",
                "device_name": "",
                "device_count": 0,
            }
            for i in p["ids"]
        ]


class Run(TestCase):
    """Runs the CLI against a fake and a temporary owner growth file."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.map_path = self.dir / "runner-label-buckets.json"
        self.map_path.write_text(json.dumps(REAL["capacity_map"]))
        self.file = self.dir / "owner-growth.json"
        self.write(OwnerGrowth("test_ratio"))
        self.fake = FakeClickHouse(REAL)

    @property
    def map_sha(self) -> str:
        return hashlib.sha256(self.map_path.read_bytes()).hexdigest()

    def write(self, cfg: OwnerGrowth) -> None:
        self.file.write_text(config.render(cfg))

    def cfg(self) -> OwnerGrowth:
        return config.read(self.file)[1]

    def run_cli(
        self, *args: str, now: dt.datetime = NOW, fake: Optional[FakeClickHouse] = None
    ):
        extra = ["--file", str(self.file)]
        if args and args[0] in ("propose", "check"):
            extra += ["--buckets-file", str(self.map_path)]
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stderr(err):
            try:
                code = cli([*args, *extra], client=fake or self.fake, now=now, out=out)
            except SystemExit as e:  # argparse rejected the arguments
                code = int(e.code or 0)
        return code, out.getvalue(), err.getvalue()

    def ok(self, *args: str, **kw) -> str:
        code, text, err = self.run_cli(*args, **kw)
        self.assertEqual(code, 0, err)
        return text

    def fails(self, *args: str, want: str, code: int = 1) -> None:
        before = self.file.read_bytes()
        got, _, err = self.run_cli(*args)
        self.assertEqual(got, code, err)
        self.assertIn(want, err)
        self.assertEqual(self.file.read_bytes(), before, "a refusal writes nothing")


class TestCapacityMapReader(TestCase):
    def test_reads_labels_as_the_page_does(self):
        # The same cases capacity.test.ts checks the page's reader against.
        cmap = parse_map(READER_CASES["map"])
        for label, want in READER_CASES["expect"].items():
            with self.subTest(label=label):
                self.assertEqual(cmap.lookup(label), (want["bucket"], want["source"]))

    def test_an_alias_reads_only_a_scale_config_runner(self):
        labels = READER_CASES["map"]["labels"]
        cmap = parse_map(READER_CASES["map"])
        prefix = READER_CASES["map"]["prefixes"]["scale_config"][0]
        other = next(
            k
            for k, e in labels.items()
            if e["source"] != "scale_config" and prefix + k not in labels
        )
        self.assertEqual(cmap.lookup(prefix + other), UNMAPPED)
        self.assertEqual(cmap.lookup("no-such-runner"), UNMAPPED)
        self.assertEqual(cmap.lookup(""), UNMAPPED)

    def test_drops_entries_it_cannot_read(self):
        data = json.loads(json.dumps(READER_CASES["map"]))
        first, second = list(data["labels"])[:2]
        data["labels"][first]["bucket"] = "elastic_tpu"
        data["labels"][second]["source"] = "guess"
        cmap = parse_map(data)
        self.assertEqual(cmap.lookup(first), UNMAPPED)
        self.assertEqual(cmap.lookup(second), UNMAPPED)

    def test_refuses_a_version_it_does_not_know(self):
        with self.assertRaisesRegex(ValueError, "version 3"):
            parse_map({**READER_CASES["map"], "version": 3})

    def test_records_which_map_was_read(self):
        path = settings.RUNNER_LABEL_BUCKETS
        cmap = read_map(path)
        self.assertEqual(
            cmap.ci_infra_sha, json.loads(path.read_text())["source"]["ci_infra_sha"]
        )
        self.assertEqual(cmap.sha256, hashlib.sha256(path.read_bytes()).hexdigest())


class TestConfig(TestCase):
    """The file's schema and its one canonical text."""

    def test_the_example_is_canonical(self):
        cfg = config.parse(EXAMPLE)
        self.assertEqual(config.render(cfg), EXAMPLE)
        self.assertEqual(config.problems(EXAMPLE.encode()), [])
        self.assertEqual(cfg.alert_attribution, "test_ratio")
        self.assertEqual(
            cfg.owners["inductor"].growth_pct,
            {"elastic_cpu": 25, "elastic_gpu": 25, "fixed": None},
        )

    def test_write_read_write_is_byte_identical(self):
        cfg = OwnerGrowth(
            "occupancy",
            {
                # Out of order, with values that need rounding and a non-ASCII note.
                "zeta": entry(note='déjà "vu"\n'),
                "alpha": entry(
                    window=("2026-11-10", "2026-11-25"),
                    excluded_days=["2026-11-24", "2026-11-25"],
                    growth_pct={"elastic_cpu": 0, "elastic_gpu": None, "fixed": 300},
                    baseline={
                        a: {b: 1 / 3 for b in BUCKETS} for a in settings.ATTRIBUTIONS
                    },
                ),
            },
        )
        text = config.render(cfg)
        self.assertEqual(config.render(config.parse(text)), text)
        self.assertEqual(config.problems(text.encode()), [])
        self.assertLess(text.index('"alpha"'), text.index('"zeta"'))
        self.assertIn('"elastic_cpu": 0.3333', text)
        self.assertTrue(text.endswith("}\n") and not text.endswith("\n\n"))
        self.assertNotIn("\r", text)
        self.assertEqual(
            config.render(OwnerGrowth("test_ratio")),
            '{\n  "version": 1,\n  "repo": "pytorch/pytorch",\n'
            '  "alerts": {"attribution": "test_ratio"},\n  "owners": {}\n}\n',
        )

    def test_other_layouts_are_not_canonical(self):
        two = config.render(OwnerGrowth("test_ratio", {"a": entry(), "b": entry()}))
        data = json.loads(two)
        swapped = dict(reversed(list(data["owners"].items())))
        variants = {
            "crlf": two.replace("\n", "\r\n"),
            "no trailing newline": two.rstrip("\n"),
            "two trailing newlines": two + "\n",
            "owners unsorted": json.dumps({**data, "owners": swapped}, indent=2),
            "pretty printed": json.dumps(data, indent=2) + "\n",
            "fewer decimals": two.replace("1.2500", "1.25", 1),
            "trailing blank": two.replace('"note": ""', '"note": "" ', 1),
        }
        for name, text in variants.items():
            with self.subTest(variant=name):
                self.assertEqual(config.render(config.parse(text)), two)
                found = config.problems(text.encode())
                self.assertEqual(len(found), 1, found)
                self.assertIn("canonical form", found[0])

    def test_schema_errors(self):
        good = json.loads(config.render(OwnerGrowth("test_ratio", {"o": entry()})))

        def owner(**kw):
            return {**good, "owners": {"o": {**good["owners"]["o"], **kw}}}

        g = good["owners"]["o"]["growth_pct"]
        b = good["owners"]["o"]["baseline"]
        cases = [
            ({**good, "version": 2}, "version 2 is not 1"),
            ({**good, "repo": "pytorch/vision"}, "repo: must be pytorch/pytorch"),
            (
                {**good, "alerts": {"attribution": "both"}},
                "alerts.attribution: must be one of",
            ),
            ({**good, "extra": 1}, "unknown extra"),
            ({k: v for k, v in good.items() if k != "owners"}, "missing owners"),
            ({**good, "owners": []}, "owners: must be an object"),
            ({**good, "owners": {" o": good["owners"]["o"]}}, "is not an owner name"),
            (
                owner(growth_pct={**g, "elastic_cpu": 12.5}),
                "growth_pct.elastic_cpu: must be null or a whole percent",
            ),
            (
                owner(growth_pct={**g, "elastic_gpu": 301}),
                "growth_pct.elastic_gpu: must be null or a whole percent",
            ),
            (
                owner(growth_pct={**g, "fixed": -1}),
                "growth_pct.fixed: must be null or a whole percent",
            ),
            (
                owner(growth_pct={**g, "fixed": True}),
                "growth_pct.fixed: must be null or a whole percent",
            ),
            (
                owner(growth_pct={"elastic_cpu": 25, "elastic_gpu": 25}),
                "growth_pct: missing fixed",
            ),
            (
                owner(baseline={"occupancy": b["occupancy"]}),
                "baseline: missing test_ratio",
            ),
            (
                owner(baseline={**b, "test_ratio": {**b["test_ratio"], "fixed": -0.5}}),
                "baseline.test_ratio.fixed: must be h/commit >= 0",
            ),
            (
                owner(
                    baseline={**b, "occupancy": {**b["occupancy"], "elastic_cpu": "1"}}
                ),
                "baseline.occupancy.elastic_cpu: must be h/commit >= 0",
            ),
            (
                owner(window=["2026-11-23", "2026-11-10"]),
                "window must be [first, last]",
            ),
            (owner(window=["2026-11-10"]), "window must be [first, last]"),
            (
                owner(window=["2026-11-10", "11/23/2026"]),
                "window must be [first, last]",
            ),
            (owner(days=13), "must add up to the window's 14 days"),
            (owner(days=0), "days must be a whole number >= 1"),
            (
                owner(excluded_days=["2026-12-01"]),
                "excluded_days must be days of the window",
            ),
            (
                owner(excluded_days=["2026-11-12", "2026-11-11"], days=12),
                "excluded_days must be days of the window",
            ),
            (owner(main_pushes=0), "main_pushes must be a whole number >= 1"),
            (
                owner(runner_label_buckets="BB162F1B"),
                "runner_label_buckets must be a map file's sha256",
            ),
            (owner(note=None), "note must be a string"),
            (owner(comments=""), "unknown comments"),
        ]
        for data, want in cases:
            with self.subTest(want=want):
                with self.assertRaises(ConfigError) as caught:
                    config.parse(json.dumps(data))
                self.assertTrue(
                    any(want in p for p in caught.exception.problems),
                    caught.exception.problems,
                )
                self.assertTrue(config.problems(json.dumps(data).encode()))
        for raw, want in [
            (b"{", "not JSON"),
            (b"\xff", "not UTF-8"),
            (b'{"version": 1, "version": 1}', "duplicate key"),
            (b"[]", "must be an object"),
        ]:
            with self.subTest(raw=raw):
                found = config.problems(raw)
                self.assertTrue(any(want in p for p in found), found)

    def test_every_problem_is_listed(self):
        data = json.loads(config.render(OwnerGrowth("test_ratio", {"o": entry()})))
        data["repo"] = "x"
        data["owners"]["o"]["days"] = "14"
        data["owners"]["o"]["main_pushes"] = 0
        with self.assertRaises(ConfigError) as caught:
            config.parse(json.dumps(data))
        self.assertEqual(len(caught.exception.problems), 3, caught.exception.problems)

    def test_rebaselined(self):
        old = entry()
        self.assertTrue(config.rebaselined(None, old))
        self.assertFalse(
            config.rebaselined(
                old,
                entry(
                    note="x",
                    growth_pct={"elastic_cpu": 40, "elastic_gpu": None, "fixed": 10},
                ),
            )
        )
        for change in (
            dict(window=("2026-11-10", "2026-11-22"), days=13),
            dict(main_pushes=764),
            dict(runner_label_buckets="2" * 64),
            dict(
                baseline={
                    **old.baseline,
                    "occupancy": {**old.baseline["occupancy"], "fixed": 0.0001},
                }
            ),
        ):
            with self.subTest(change=list(change)):
                self.assertTrue(config.rebaselined(old, entry(**change)))
        # Below the file's 4 decimals is no change.
        tiny = {
            **old.baseline,
            "occupancy": {**old.baseline["occupancy"], "fixed": 0.00001},
        }
        self.assertFalse(config.rebaselined(old, entry(baseline=tiny)))

    def test_growth_is_a_whole_percent(self):
        self.assertEqual(
            [parse_growth_pct(t) for t in ("0", "25", "300", "25.0", "None", "none")],
            [0, 25, 300, 25, None, None],
        )
        for bad in ("301", "12.5", "-1", "lots", "nan", "inf"):
            with self.subTest(pct=bad), self.assertRaisesRegex(
                ValueError, "whole percent"
            ):
                parse_growth_pct(bad)


class TestRealData(Run):
    def propose_both(self, *extra: str) -> OwnerGrowth:
        self.ok("propose", "dataloader", "optimizer", *WINDOW, *extra)
        return self.cfg()

    def assert_expected(self, cfg: OwnerGrowth) -> None:
        self.assertEqual(sorted(cfg.owners), ["dataloader", "optimizer"])
        for owner, e in cfg.owners.items():
            for a in settings.ATTRIBUTIONS:
                for b in BUCKETS:
                    with self.subTest(owner=owner, attribution=a, bucket=b):
                        # Written to 4 decimals.
                        self.assertAlmostEqual(
                            e.baseline[a][b], REAL["expected"][owner][a][b], delta=5e-5
                        )

    def test_baselines_match_the_growth_sql(self):
        self.assert_expected(self.propose_both())
        cal = sources.calendar(
            self.fake, *(dt.date.fromisoformat(d) for d in REAL["window"])
        )
        win = compute.window(cal[0].day, cal[-1].day, cal)
        shares = compute.by_owner(
            sources.usage(self.fake, win.days), REAL["file_owners"]
        )
        cmap = parse_map(REAL["capacity_map"])
        for owner in REAL["owners"]:
            got = compute.baselines(shares[owner], cmap, win.pushes)
            for a in settings.ATTRIBUTIONS:
                for b in BUCKETS:
                    with self.subTest(owner=owner, attribution=a, bucket=b):
                        self.assertAlmostEqual(
                            got[a][b], REAL["expected"][owner][a][b], delta=1e-9
                        )

    def test_the_entry_records_its_window_and_map(self):
        for e in self.propose_both().owners.values():
            self.assertEqual(list(e.window), REAL["window"])
            self.assertEqual((e.days, e.excluded_days), (14, []))
            self.assertEqual(e.main_pushes, sum(p for _, w, p in REAL["calendar"] if w))
            self.assertEqual(e.runner_label_buckets, self.map_sha)

    def test_days_that_are_not_whole_are_left_out(self):
        # 11-24 was computed too early and never again; 11-25 has no test_cost
        # rows. Both are old, so they're left out as the Growth tab leaves them.
        self.fake.calendar["2026-11-24"] = (False, 80)
        text = self.ok(
            "propose",
            "dataloader",
            "optimizer",
            "--from",
            "2026-11-10",
            "--to",
            "2026-11-25",
        )
        self.assertIn(
            "Left out, still filling or without data: 2026-11-24, 2026-11-25", text
        )
        cfg = self.cfg()
        self.assert_expected(cfg)
        for e in cfg.owners.values():
            self.assertEqual(e.window, ("2026-11-10", "2026-11-25"))
            self.assertEqual(e.excluded_days, ["2026-11-24", "2026-11-25"])
            self.assertEqual(e.days, 14)

    def test_refuses_recent_days_still_filling(self):
        self.fake.calendar["2026-12-26"] = (False, 30)
        self.fails(
            "propose",
            "optimizer",
            "--from",
            "2026-12-20",
            "--to",
            "2026-12-26",
            want="still filling: 2026-12-25, 2026-12-26",
        )

    def test_co_owned_files_are_split_evenly(self):
        shared = [f for f, o in REAL["file_owners"].items() if len(o) == 2]
        usage = [
            compute.Usage(f, e, lab, t, {"occupancy": o, "test_ratio": r})
            for f, e, lab, t, o, r in REAL["usage"]
        ]
        shares = compute.by_owner(usage, REAL["file_owners"], ["optimizer"])[
            "optimizer"
        ]
        self.assertTrue(
            any(
                row.file in shared and row.trigger == settings.MAIN for row, _ in shares
            ),
            "the fixture should hold a co-owned file with push:main hours",
        )
        for row, share in shares:
            with self.subTest(file=row.file):
                self.assertEqual(share, 0.5 if row.file in shared else 1.0)

    def test_unmapped_labels_count_as_fixed_and_are_reported(self):
        data = json.loads(self.map_path.read_text())
        self.assertEqual(data["labels"].pop("macos-m1-stable")["bucket"], "fixed")
        self.map_path.write_text(json.dumps(data))
        text = self.ok("propose", "dataloader", "optimizer", *WINDOW)
        self.assert_expected(self.cfg())
        self.assertIn(f"Labels {self.map_path} lacks, counted as fixed", text)
        self.assertIn("macos-m1-stable", text)
        self.assertEqual(
            {e.runner_label_buckets for e in self.cfg().owners.values()}, {self.map_sha}
        )

    def test_environments_add_up_and_keep_their_ids(self):
        cfg = self.propose_both()
        usage = [
            compute.Usage(f, e, lab, t, {"occupancy": o, "test_ratio": r})
            for f, e, lab, t, o, r in REAL["usage"]
        ]
        shares = compute.by_owner(usage, REAL["file_owners"])
        for owner, e in cfg.owners.items():
            for a in settings.ATTRIBUTIONS:
                hours = compute.by_environment(shares[owner], a)
                self.assertTrue(
                    any(int(i) > 2**53 for i in hours),
                    "the fixture should hold ids past 2**53",
                )
                self.assertTrue(set(hours) <= {u[1] for u in REAL["usage"]})
                total = sum(h for labels in hours.values() for h in labels.values())
                with self.subTest(owner=owner, attribution=a):
                    self.assertAlmostEqual(
                        total / e.main_pushes,
                        sum(REAL["expected"][owner][a].values()),
                        delta=1e-9,
                    )
        text = self.ok("show", "optimizer", "--envs")
        big = next(
            u[1]
            for u in REAL["usage"]
            if int(u[1]) > 2**53 and u[3] == settings.MAIN and "optim" in u[0]
        )
        self.assertIn(big, text)

    def test_reads_only_the_owners_files(self):
        self.propose_both()
        ((sql, params),) = [
            (s, p) for name, s, p in self.fake.queries if name == "usage"
        ]
        self.assertEqual(params["owners"], ["dataloader", "optimizer"])
        self.assertEqual(params["triggers"], [settings.MAIN])
        self.assertIn("hasAny(owners, {owners:Array(String)})", sql)


class TestCommands(Run):
    def test_propose_writes_new_owners_with_the_defaults(self):
        text = self.ok("propose", "optimizer", *WINDOW)
        e = self.cfg().owners["optimizer"]
        self.assertEqual(
            e.growth_pct, {"elastic_cpu": 25, "elastic_gpu": 25, "fixed": None}
        )
        self.assertEqual(e.note, "")
        # The table shows the alerts attribution; the diff shows the file.
        self.assertIn("push:main h/commit (test_ratio; old -> new)", text)
        tr = REAL["expected"]["optimizer"]["test_ratio"]["elastic_cpu"]
        self.assertIn(f"- -> {tr:.4f}", text)
        self.assertIn('+    "optimizer": {', text)
        self.assertIn(f"--- {self.file}\n+++ {self.file}\n", text)
        self.assertIn("Wrote", text)
        self.assertEqual(config.problems(self.file.read_bytes()), [])

    def test_the_diff_names_a_file_in_the_repository_as_git_does(self):
        with mock.patch.object(settings, "REPO_ROOT", self.dir.resolve()):
            text = self.ok("propose", "optimizer", *WINDOW)
        self.assertIn("--- a/owner-growth.json\n+++ b/owner-growth.json\n", text)
        # The header names the runner-label buckets the same way.
        self.assertIn(f"sha256 {self.map_sha} (runner-label-buckets.json).", text)

    def test_propose_needs_credentials(self):
        with mock.patch.dict(os.environ):
            for name in sources.CREDENTIALS:
                os.environ.pop(name, None)
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                code = cli(
                    [
                        "propose",
                        "optimizer",
                        *WINDOW,
                        "--file",
                        str(self.file),
                        "--buckets-file",
                        str(self.map_path),
                    ],
                    now=NOW,
                    out=io.StringIO(),
                )
        self.assertEqual(code, 1)
        self.assertIn(
            "error: set CLICKHOUSE_ENDPOINT, CLICKHOUSE_USERNAME, CLICKHOUSE_PASSWORD",
            err.getvalue(),
        )

    def clickhouse_error(self, endpoint: str, factory: Any) -> str:
        """propose's stderr with the real client, a given endpoint and a fake
        clickhouse_connect.get_client."""
        env = {name: "not-a-real-secret" for name in sources.CREDENTIALS}
        env["CLICKHOUSE_ENDPOINT"] = endpoint
        err = io.StringIO()
        with mock.patch.dict(os.environ, env), mock.patch(
            "clickhouse_connect.get_client", factory
        ), contextlib.redirect_stderr(err):
            code = cli(
                ["propose", "optimizer", *WINDOW, "--file", str(self.file)]
                + ["--buckets-file", str(self.map_path)],
                client=sources.ClickHouse(),
                now=NOW,
                out=io.StringIO(),
            )
        self.assertEqual(code, 1)
        self.assertEqual(self.cfg().owners, {})
        return err.getvalue()

    def test_clickhouse_failures_are_one_line_without_the_drivers_text(self):
        from clickhouse_connect.driver.exceptions import DatabaseError, OperationalError

        class SSLError(Exception):
            pass

        class SSLCertVerificationError(Exception):
            reason = "CERTIFICATE_VERIFY_FAILED"

        class Lowercase(Exception):
            reason = "s3cret in https://ch.example"

        # As urllib3 wraps it: the reason code sits under the root cause.
        unverified = OperationalError("Error HTTPSConnectionPool(...): s3cret")
        unverified.__cause__ = SSLError(SSLCertVerificationError("s3cret"))
        unverified.__cause__.__context__ = Lowercase()  # skipped: not a token

        down = OperationalError("Error HTTPSConnectionPool(...): s3cret")
        down.__cause__ = SSLError("wrong version number")
        rejected = DatabaseError(
            "HTTPDriver for https://ch.example:8443 received ClickHouse error code"
            " 516\n Code: 516. DB::Exception: reader: password s3cret is wrong"
        )
        unavailable = DatabaseError(
            "HTTPDriver for https://ch.example:8443 returned response code 503\n s3cret"
        )
        client = mock.Mock()
        client.raw_query.side_effect = rejected
        cases = [
            (
                mock.Mock(side_effect=down),
                "couldn't connect to ClickHouse at ch.example:8443 (SSLError)",
            ),
            (
                mock.Mock(side_effect=unverified),
                "couldn't connect to ClickHouse at ch.example:8443"
                " (SSLError: CERTIFICATE_VERIFY_FAILED)",
            ),
            (
                mock.Mock(return_value=client),
                "ClickHouse at ch.example:8443 rejected the request (error code 516)",
            ),
            (
                mock.Mock(side_effect=unavailable),
                "ClickHouse at ch.example:8443 rejected the request (HTTP 503)",
            ),
            (
                mock.Mock(side_effect=DatabaseError("s3cret")),
                "ClickHouse at ch.example:8443 failed (DatabaseError)",
            ),
        ]
        for factory, want in cases:
            with self.subTest(want=want):
                err = self.clickhouse_error("https://ch.example:8443", factory)
                self.assertEqual(err, f"error: {want}\n")

    def test_endpoints_with_more_than_a_host_are_refused(self):
        factory = mock.Mock(side_effect=AssertionError("never connects"))
        for endpoint in (
            "https://reader:s3cret@ch.example:8443",
            "https://ch.example:8443?password=s3cret",
            "https://ch.example:8443/?user=reader&password=s3c@ret",
            "https://ch.example:8443/db",
            "https://ch.example:8443#s3cret",
            "http://ch.example:8443",
            "https://ch.example:s3cret",
            "ch.example s3cret",
        ):
            with self.subTest(endpoint=endpoint):
                err = self.clickhouse_error(endpoint, factory)
                self.assertIn(
                    "error: CLICKHOUSE_ENDPOINT must be just https://<host>[:port]", err
                )
                self.assertNotIn("s3cret", err)
        factory.assert_not_called()
        # A bare host, with or without a port or a trailing slash, is fine.
        for endpoint, host in (
            ("ch.example", "ch.example"),
            ("https://ch.example/", "ch.example"),
            ("https://CH.example:8443", "ch.example:8443"),
        ):
            with self.subTest(endpoint=endpoint):
                self.assertEqual(sources.endpoint_host(endpoint), host)

    def test_the_client_connects_to_the_endpoints_port(self):
        for endpoint, port in (
            ("https://ch.example:9440", 9440),
            ("ch.example:18443", 18443),
            ("https://ch.example", 8443),
            ("ch.example", 8443),
        ):
            with self.subTest(endpoint=endpoint):
                client = mock.Mock()
                client.raw_query.return_value = b""
                factory = mock.Mock(return_value=client)
                env = {
                    "CLICKHOUSE_ENDPOINT": endpoint,
                    "CLICKHOUSE_USERNAME": "reader",
                    "CLICKHOUSE_PASSWORD": "not-a-real-secret",
                }
                with mock.patch.dict(os.environ, env), mock.patch(
                    "clickhouse_connect.get_client", factory
                ):
                    self.assertEqual(sources.ClickHouse().query("SELECT 1", {}), [])
                factory.assert_called_once_with(
                    host="ch.example",
                    port=port,
                    username="reader",
                    password="not-a-real-secret",
                    secure=True,
                    interface="https",
                )

    def test_propose_keeps_growth_and_note_unless_given(self):
        self.ok(
            "propose",
            "optimizer",
            *WINDOW,
            "--growth",
            "40",
            "--growth-fixed",
            "10",
            "--note",
            "first",
        )
        self.assertEqual(
            self.cfg().owners["optimizer"].growth_pct,
            {"elastic_cpu": 40, "elastic_gpu": 40, "fixed": 10},
        )
        old = dataclasses.replace(
            self.cfg().owners["optimizer"], window=("2026-11-01", "2026-11-14")
        )
        self.write(OwnerGrowth("test_ratio", {"optimizer": old}))
        self.ok("propose", "optimizer", *WINDOW)
        kept = self.cfg().owners["optimizer"]
        self.assertEqual(kept.window, ("2026-11-10", "2026-11-23"))
        self.assertEqual(
            (kept.growth_pct, kept.note),
            ({"elastic_cpu": 40, "elastic_gpu": 40, "fixed": 10}, "first"),
        )
        self.ok(
            "propose", "optimizer", *WINDOW, "--growth-gpu", "none", "--note", "second"
        )
        changed = self.cfg().owners["optimizer"]
        self.assertEqual(
            (changed.growth_pct, changed.note),
            ({"elastic_cpu": 40, "elastic_gpu": None, "fixed": 10}, "second"),
        )

    def test_propose_leaves_other_owners_alone(self):
        self.write(OwnerGrowth("test_ratio", {"autograd": entry(note="kept")}))
        self.ok("propose", "optimizer", *WINDOW)
        self.assertEqual(self.cfg().owners["autograd"], entry(note="kept"))

    def test_proposing_again_changes_nothing(self):
        self.ok("propose", "dataloader", "optimizer", *WINDOW)
        before = self.file.read_bytes()
        text = self.ok("propose", "dataloader", "optimizer", *WINDOW)
        self.assertIn("no change", text)
        self.assertIn("unchanged", text)
        self.assertEqual(self.file.read_bytes(), before)

    def test_a_mutation_rewrites_crlf(self):
        self.ok("propose", "optimizer", *WINDOW)
        text = self.file.read_text()
        self.file.write_bytes(text.replace("\n", "\r\n").encode())
        self.fails("check", want="canonical form")
        self.ok("set", "optimizer", "--growth", "25")
        self.assertEqual(self.file.read_bytes(), text.encode())

    def test_set(self):
        self.ok("propose", "dataloader", "optimizer", *WINDOW)
        before = self.cfg()
        text = self.ok(
            "set",
            "optimizer",
            "--growth-cpu",
            "30",
            "--growth-gpu",
            "none",
            "--growth-fixed",
            "50",
            "--note",
            "gpu off",
        )
        self.assertIn(
            '-      "growth_pct": {"elastic_cpu": 25, "elastic_gpu": 25, "fixed": null},',
            text,
        )
        self.assertIn(
            '+      "growth_pct": {"elastic_cpu": 30, "elastic_gpu": null, "fixed": 50},',
            text,
        )
        after = self.cfg()
        e = after.owners["optimizer"]
        self.assertEqual(
            (e.growth_pct, e.note),
            ({"elastic_cpu": 30, "elastic_gpu": None, "fixed": 50}, "gpu off"),
        )
        self.assertEqual(e.baseline, before.owners["optimizer"].baseline)
        self.assertFalse(config.rebaselined(before.owners["optimizer"], e))
        self.assertEqual(after.owners["dataloader"], before.owners["dataloader"])

        # --growth sets elastic CPU and GPU, never fixed; a bucket's own flag wins.
        self.ok(
            "set", "dataloader", "optimizer", "--growth", "40", "--growth-gpu", "60"
        )
        for owner, fixed in (("dataloader", None), ("optimizer", 50)):
            self.assertEqual(
                self.cfg().owners[owner].growth_pct,
                {"elastic_cpu": 40, "elastic_gpu": 60, "fixed": fixed},
            )
        self.ok("set", "optimizer", "--growth-fixed", "none")
        self.assertIsNone(self.cfg().owners["optimizer"].growth_pct["fixed"])
        self.assertEqual(self.cfg().owners["optimizer"].note, "gpu off")
        self.assertEqual(config.problems(self.file.read_bytes()), [])

    def test_remove(self):
        self.ok("propose", "dataloader", "optimizer", *WINDOW)
        text = self.ok("remove", "optimizer")
        self.assertIn('-    "optimizer": {', text)
        self.assertEqual(sorted(self.cfg().owners), ["dataloader"])
        self.fails("remove", "optimizer", "dataloader", want="not in ")
        self.ok("remove", "dataloader")
        self.assertEqual(
            self.file.read_text(), config.render(OwnerGrowth("test_ratio"))
        )

    def test_offline_commands_read_no_clickhouse(self):
        self.ok("propose", "optimizer", *WINDOW)
        self.fake.queries.clear()
        self.ok("set", "optimizer", "--growth", "30")
        self.ok("show")
        self.ok("check")
        self.ok("remove", "optimizer")
        self.assertEqual(self.fake.queries, [])

    def test_never_writes_clickhouse(self):
        self.ok("propose", "dataloader", "optimizer", *WINDOW)
        self.ok("show", "--envs")
        self.assertTrue(self.fake.queries)
        for name, sql, _ in self.fake.queries:
            with self.subTest(query=name):
                self.assertTrue(sql.startswith(f"-- ci_cost:{name}\nSELECT"), sql)
                for word in ("INSERT", "ALTER", "CREATE", "DROP", "fortesting"):
                    self.assertNotIn(word, sql)

    def test_writes_are_atomic_and_keep_the_mode(self):
        os.chmod(self.file, 0o640)
        self.ok("propose", "optimizer", *WINDOW)
        self.ok("set", "optimizer", "--note", "x")
        self.assertEqual(os.stat(self.file).st_mode & 0o777, 0o640)
        self.assertEqual(
            sorted(p.name for p in self.dir.iterdir()),
            ["owner-growth.json", "runner-label-buckets.json"],
        )

    def test_show(self):
        self.ok("propose", "dataloader", "optimizer", *WINDOW)
        self.ok(
            "set",
            "optimizer",
            "--growth-cpu",
            "30",
            "--growth-gpu",
            "none",
            "--note",
            "gpu off",
        )
        self.ok("set", "dataloader", "--growth", "40")
        text = self.ok("show")
        rows = {
            line.split()[0]: line.split()
            for line in text.splitlines()
            if line.startswith(("optimizer", "dataloader"))
        }
        tr = REAL["expected"]["optimizer"]["test_ratio"]
        self.assertEqual(
            rows["optimizer"][1:],
            [
                "2026-11-10..2026-11-23",
                "14",
                str(self.cfg().owners["optimizer"].main_pushes),
                f"{tr['elastic_cpu']:.4f}",
                f"{tr['elastic_gpu']:.4f}",
                f"{tr['fixed']:.4f}",
                "30",
                "-",
                "-",
                "gpu",
                "off",
            ],
        )
        self.assertIn("(test_ratio, the attribution alerts compare)", text)
        links = {
            line.split(":", 1)[0].strip(): line
            for line in text.splitlines()
            if "hud.pytorch.org" in line
        }
        # CPU and GPU growth differ, so the link leaves the tab's one growth
        # alone; dataloader's agree (40, 40), so its link carries them. The tab
        # shows test_ratio when the link names none.
        self.assertNotIn("growth=", links["optimizer"])
        self.assertIn(
            "(CPU and GPU growth differ; the tab draws 25%)", links["optimizer"]
        )
        self.assertTrue(
            links["dataloader"].endswith(
                "owner=dataloader&from=2026-11-10&to=2026-11-23&growth=40"
            )
        )
        self.assertNotIn("attribution=", links["dataloader"])
        self.ok("set", "dataloader", "--growth", "none")
        self.assertIn("(not alerted; the tab draws 25%)", self.ok("show", "dataloader"))

        text = self.ok("show", "optimizer", "nosuch")
        self.assertIn(
            "Not in owner-growth.json",
            text.replace(str(self.file), "owner-growth.json"),
        )
        self.assertNotIn("dataloader", text)

    def test_show_follows_the_alerts_attribution(self):
        self.ok("propose", "optimizer", *WINDOW)
        cfg = self.cfg()
        self.write(dataclasses.replace(cfg, alert_attribution="occupancy"))
        text = self.ok("show")
        occ = REAL["expected"]["optimizer"]["occupancy"]["elastic_cpu"]
        self.assertIn(f"{occ:.4f}", text)
        self.assertIn("(occupancy, the attribution alerts compare)", text)
        self.assertIn("owner=optimizer&attribution=occupancy&from=", text)

    def test_show_envs(self):
        self.ok("propose", "optimizer", *WINDOW)
        text = self.ok("show", "--envs")
        self.assertIn(
            "optimizer: push:main hours by environment over 2026-11-10..2026-11-23 (test_ratio), recomputed now",
            text,
        )
        self.assertIn("linux x86_64 avx512 py3.12 clang cpu", text)

    def test_show_an_empty_file(self):
        self.assertIn("No owners in", self.ok("show"))

    def test_check(self):
        self.ok("propose", "optimizer", *WINDOW)
        self.assertIn("valid and canonical, 1 owner.", self.ok("check"))
        self.file.write_text(self.file.read_text().replace("\n", "\r\n"))
        code, _, err = self.run_cli("check")
        self.assertEqual(code, 1)
        self.assertIn("canonical form", err)
        data = json.loads(self.file.read_text())
        data["owners"]["optimizer"]["growth_pct"]["elastic_cpu"] = 12.5
        self.file.write_text(json.dumps(data))
        code, _, err = self.run_cli("check")
        self.assertEqual(code, 1)
        self.assertIn("growth_pct.elastic_cpu: must be null or a whole percent", err)

    def test_mutating_commands_refuse_an_invalid_file(self):
        data = json.loads(self.file.read_text())
        data["alerts"]["attribution"] = "both"
        self.file.write_text(json.dumps(data))
        self.fails(
            "propose", "optimizer", *WINDOW, want="alerts.attribution: must be one of"
        )
        self.fails("show", want="alerts.attribution: must be one of")
        self.file.unlink()
        code, _, err = self.run_cli("set", "o", "--growth", "1")
        self.assertEqual(code, 1)
        self.assertIn("doesn't exist", err)

    def test_bad_requests(self):
        self.ok("propose", "optimizer", *WINDOW)
        for args, want in [
            (("propose", "nosuch", *WINDOW), "not an owner in ci.owners"),
            (
                ("propose", "optimizer", "--from", "2026-11-10", "--to", "2026-12-27"),
                "before today",
            ),
            (
                ("propose", "optimizer", "--from", "2026-11-23", "--to", "2026-11-10"),
                "--from is after --to",
            ),
            (("propose", "optimizer", "--min-hours", "0.5", *WINDOW), "one of them"),
            (("propose", "optimizer", "--top", "3", *WINDOW), "one of them"),
            (("propose", "--top", "3", "--min-hours", "0.5", *WINDOW), "one of them"),
            (("propose", *WINDOW), "one of them"),
            (("set", "dataloader", "--growth", "30"), "(propose them first)"),
            (("set", "optimizer"), "nothing to change"),
            (("remove", "dataloader"), "not in"),
        ]:
            with self.subTest(args=args):
                self.fails(*args, want=want)
        for pct in ("500", "12.5", "-1", "lots"):
            for flag in ("--growth", "--growth-cpu", "--growth-gpu", "--growth-fixed"):
                with self.subTest(flag=flag, pct=pct):
                    self.fails(
                        "set",
                        "optimizer",
                        flag,
                        pct,
                        want="whole percent from 0 to 300",
                        code=2,
                    )
        for h in ("-1", "nan", "inf", "lots"):
            with self.subTest(min_hours=h):
                self.fails(
                    "propose",
                    "--min-hours",
                    h,
                    *WINDOW,
                    want="expected h/commit >= 0",
                    code=2,
                )
        for n in ("0", "-2", "1.5", "lots"):
            with self.subTest(top=n):
                self.fails(
                    "propose", "--top", n, *WINDOW, want="whole number >= 1", code=2
                )

    def test_the_buckets_file_flag(self):
        # propose and check take the runner-label buckets as --buckets-file.
        for args in (("propose", "o", *WINDOW), ("check",)):
            with self.subTest(command=args[0]):
                ns = parser().parse_args(list(args))
                self.assertEqual(ns.buckets_file, settings.RUNNER_LABEL_BUCKETS)
                ns = parser().parse_args([*args, "--buckets-file", "x.json"])
                self.assertEqual(ns.buckets_file, Path("x.json"))
        code, _, err = self.run_cli("check", "--capacity-map", "x.json")
        self.assertEqual(code, 2)
        self.assertIn("unrecognized arguments: --capacity-map", err)

    def test_flags_are_never_abbreviated(self):
        self.ok("propose", "optimizer", *WINDOW)
        for args in (
            ("set", "optimizer", "--grow", "30"),
            ("set", "optimizer", "--no", "x"),
            ("propose", "--min", "0.5", *WINDOW),
            ("propose", "optimizer", "--fro", "2026-11-01", *WINDOW),
            ("show", "--en"),
            ("check", "--ba", "HEAD"),
        ):
            with self.subTest(args=args):
                code, _, err = self.run_cli(*args)
                self.assertEqual(code, 2)
                self.assertIn("unrecognized arguments", err)


class TestRanking(Run):
    """--top and --min-hours on synthetic owners: elastic CPU + GPU h/commit
    under the file's alerts.attribution, over the window (and, for
    --min-hours, the last 5 whole days)."""

    def setUp(self):
        super().setUp()
        labels = REAL["capacity_map"]["labels"]
        self.cpu = next(k for k, e in labels.items() if e["bucket"] == "elastic_cpu")
        gpu = next(k for k, e in labels.items() if e["bucket"] == "elastic_gpu")
        fixed = next(k for k, e in labels.items() if e["bucket"] == "fixed")

        def use(file, label, hours, test_ratio_hours=None):
            tr = hours if test_ratio_hours is None else test_ratio_hours
            return [file, "1", label, "push:main", int(hours * H), int(tr * H)]

        window = {
            "window": ["2026-11-10", "2026-11-11"],
            "calendar": [["2026-11-10", True, 5], ["2026-11-11", True, 5]],
            "file_owners": {
                "a.py": ["big"],
                "b.py": ["grew"],
                "c.py": ["small"],
                "d.py": ["tracked"],
                "f.py": ["fixedonly"],
                "g.py": ["gpuonly"],
                "s.py": ["split"],
            },
            # Over the window's 10 pushes: big 0.8, gpuonly 0.6 (all elastic
            # GPU), split 0.4 under occupancy but 0.7 under test_ratio, grew
            # 0.2, small 0.2, tracked 0.1, fixedonly 0 (its hours are all fixed).
            "usage": [
                use("a.py", self.cpu, 8.0),
                use("b.py", self.cpu, 2.0),
                use("c.py", self.cpu, 2.0),
                use("d.py", self.cpu, 1.0),
                use("f.py", fixed, 50.0),
                use("g.py", gpu, 6.0),
                use("s.py", self.cpu, 4.0, test_ratio_hours=7.0),
            ],
        }
        recent = {
            "calendar": [
                [d, True, 10]
                for d in (
                    "2026-12-22",
                    "2026-12-23",
                    "2026-12-24",
                    "2026-12-25",
                    "2026-12-26",
                )
            ],
            # Over the last 5 days' 50 pushes: grew 0.12, small 0.02.
            "usage": [use("b.py", self.cpu, 6.0), use("c.py", self.cpu, 1.0)],
        }
        self.fake = FakeClickHouse(window, recent)
        self.write(OwnerGrowth("test_ratio", {"tracked": entry(note="kept")}))

    def attribute(self, attribution: str) -> None:
        self.write(dataclasses.replace(self.cfg(), alert_attribution=attribution))

    def picked(self, *args: str) -> set:
        before = self.cfg()
        text = self.ok("propose", *args, "--from", "2026-11-10", "--to", "2026-11-11")
        after = self.cfg()
        new = {o for o, e in after.owners.items() if before.owners.get(o) != e}
        self.write(before)
        self.last_text = text
        return new

    def test_top_ranks_under_the_alerts_attribution(self):
        self.assertEqual(self.picked("--top", "2"), {"big", "split"})
        self.assertIn(
            "The top 2 owners by elastic CPU + GPU h/commit (test_ratio) over the"
            " window: big (0.80), split (0.70)",
            self.last_text,
        )
        self.assertEqual(self.picked("--top", "3"), {"big", "split", "gpuonly"})
        self.attribute("occupancy")
        self.assertEqual(self.picked("--top", "2"), {"big", "gpuonly"})

    def test_top_takes_only_owners_with_elastic_hours(self):
        self.assertEqual(
            self.picked("--top", "100"),
            {"big", "gpuonly", "split", "grew", "small", "tracked"},
        )

    def test_top_ranks_over_the_window_only(self):
        # grew: 0.2 over the window, 20 h / 50 pushes = 0.4 over the last 5 days.
        self.fake.usage["recent"] = [
            ["b.py", "1", self.cpu, "push:main", 20 * H, 20 * H]
        ]
        self.assertEqual(self.picked("--top", "3"), {"big", "split", "gpuonly"})
        self.assertFalse(
            any(
                p["days"] == self.fake.recent_days
                for n, _, p in self.fake.queries
                if n == "usage"
            )
        )

    def test_min_hours_under_the_alerts_attribution(self):
        self.assertEqual(self.picked("--min-hours", "0.5"), {"big", "gpuonly", "split"})
        self.assertEqual(
            self.picked("--min-hours", "0.1"),
            {"big", "grew", "small", "tracked", "gpuonly", "split"},
        )
        self.attribute("occupancy")
        self.assertEqual(self.picked("--min-hours", "0.5"), {"big", "gpuonly"})

    def test_min_hours_takes_only_owners_with_elastic_hours(self):
        self.assertEqual(
            self.picked("--min-hours", "0"),
            {"big", "gpuonly", "split", "grew", "small", "tracked"},
        )

    def test_recent_days_count_for_min_hours(self):
        self.fake.usage["recent"] = [
            ["b.py", "1", self.cpu, "push:main", 20 * H, 20 * H]
        ]
        self.assertEqual(
            self.picked("--min-hours", "0.3"), {"big", "grew", "gpuonly", "split"}
        )

    def test_recent_days_need_to_be_whole(self):
        # One of the last 5 days isn't whole: only the window counts, and propose says so.
        self.fake.usage["recent"] = [
            ["b.py", "1", self.cpu, "push:main", 20 * H, 20 * H]
        ]
        self.fake.calendar["2026-12-24"] = (False, 10)
        self.fake.recent_days.remove("2026-12-24")
        self.assertEqual(self.picked("--min-hours", "0.3"), {"big", "gpuonly", "split"})
        self.assertIn("aren't all whole yet", self.last_text)

    def test_tracked_owners_not_picked_are_kept_and_reported(self):
        for args in (("--min-hours", "0.5"), ("--top", "2")):
            with self.subTest(args=args):
                self.ok("propose", *args, "--from", "2026-11-10", "--to", "2026-11-11")
                self.assertEqual(self.cfg().owners["tracked"], entry(note="kept"))
                code, text, _ = self.run_cli(
                    "propose", *args, "--from", "2026-11-10", "--to", "2026-11-11"
                )
                self.assertIn("Tracked owners not picked, kept as they are", text)
                self.assertIn("tracked (0.10)", text)

    def test_nobody_qualifies(self):
        self.fails(
            "propose",
            "--min-hours",
            "5",
            "--from",
            "2026-11-10",
            "--to",
            "2026-11-11",
            want="no owner at or above 5",
        )


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.com",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "core.hooksPath=/dev/null",
            *args,
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


class GitRun(Run):
    """The file inside a temporary git repository, as ci_cost/owner-growth.json,
    standing in for the checkout."""

    def setUp(self):
        super().setUp()
        repo = (self.dir / "repo").resolve()
        (repo / "ci_cost").mkdir(parents=True)
        git(repo, "init", "-q")
        (repo / "README").write_text("x\n")
        git(repo, "add", "README")
        git(repo, "commit", "-q", "--no-verify", "-m", "empty")
        self.empty = git(repo, "rev-parse", "HEAD")
        self.repo = repo
        self.file = repo / "ci_cost" / "owner-growth.json"
        for name, value in (("REPO_ROOT", repo), ("OWNER_GROWTH", self.file)):
            patcher = mock.patch.object(settings, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def copy(self) -> Path:
        """Work on a copy outside the checkout from now on."""
        self.file = self.dir / "copy.json"
        self.file.write_bytes(
            self.repo.joinpath("ci_cost/owner-growth.json").read_bytes()
        )
        return self.file

    def commit(self, cfg: OwnerGrowth) -> str:
        self.write(cfg)
        git(self.repo, "add", "ci_cost/owner-growth.json")
        git(self.repo, "commit", "-q", "--no-verify", "-m", "config")
        return git(self.repo, "rev-parse", "HEAD")


class TestShowRef(GitRun):
    def test_show_reads_a_revision(self):
        base = self.commit(OwnerGrowth("test_ratio", {"autograd": entry()}))
        self.ok("set", "autograd", "--growth", "40")
        now = self.ok("show")
        then = self.ok("show", "--ref", base)
        head = self.ok("show", "--ref", "HEAD")
        self.assertEqual(then.replace(base, "HEAD"), head)

        def growth(text: str) -> List[str]:
            row = next(x for x in text.splitlines() if x.startswith("autograd"))
            return row.split()[7:10]

        self.assertEqual(growth(then), ["25", "25", "-"])
        self.assertEqual(growth(now), ["40", "40", "-"])
        self.assertIn(
            f"ci_cost/owner-growth.json at {base}",
            then.replace(str(self.repo) + "/", ""),
        )

    def test_a_copy_outside_the_checkout_reads_the_checkouts_file(self):
        base = self.commit(OwnerGrowth("test_ratio", {"autograd": entry()}))
        self.copy()
        self.ok("set", "autograd", "--growth", "40")
        then = self.ok("show", "--ref", base)
        self.assertIn(f"ci_cost/owner-growth.json at {base}", then)
        row = next(x for x in then.splitlines() if x.startswith("autograd"))
        self.assertEqual(row.split()[7:10], ["25", "25", "-"])

    def test_show_refuses_a_revision_without_the_file_or_a_bad_one(self):
        self.commit(OwnerGrowth("test_ratio"))
        self.fails("show", "--ref", self.empty, want="doesn't exist at")
        self.fails("show", "--ref", "no-such-rev", want="is not a commit")


class TestCheckBase(GitRun):
    """check --base: an entry re-baselined since the base (or new there) must
    name the current map's sha256; untouched or set-only entries may keep an
    older one."""

    def setUp(self):
        super().setUp()
        self.base = self.commit(
            OwnerGrowth(
                "test_ratio",
                {"old": entry(), "current": entry(runner_label_buckets=self.map_sha)},
            )
        )

    def check(self) -> str:
        return self.ok("check", "--base", self.base)

    def edit(self, owner: str, **kw: Any) -> None:
        cfg = self.cfg()
        cfg.owners[owner] = dataclasses.replace(cfg.owners[owner], **kw)
        self.write(cfg)

    def test_untouched_entries_may_keep_an_older_map(self):
        self.assertIn("no owner changed", self.check())
        # Without --base there's no cross-reference.
        self.assertIn("valid and canonical, 2 owners.", self.ok("check"))

    def test_set_only_entries_may_keep_an_older_map(self):
        self.ok("set", "old", "--growth", "40", "--growth-fixed", "10", "--note", "x")
        self.assertIn("growth or note only old", self.check())

    def test_a_rebaselined_entry_with_an_older_map_fails(self):
        self.edit("old", main_pushes=700)
        self.fails(
            "check",
            "--base",
            self.base,
            want="owners.old: re-baselined, so runner_label_buckets must be the current map's sha256",
        )
        self.edit("old", runner_label_buckets=self.map_sha)
        self.assertIn("re-baselined old", self.check())

    def test_a_new_entry_must_name_the_current_map(self):
        cfg = self.cfg()
        cfg.owners["new"] = entry()
        self.write(cfg)
        self.fails("check", "--base", self.base, want="owners.new: re-baselined")
        self.edit("new", runner_label_buckets=self.map_sha)
        self.assertIn("new new", self.check())

    def test_an_attribution_switch_is_a_one_line_edit_and_reported(self):
        text = self.file.read_text()
        self.file.write_text(
            text.replace('"attribution": "test_ratio"', '"attribution": "occupancy"')
        )
        self.assertEqual(config.problems(self.file.read_bytes()), [])
        self.assertIn(
            "Since %s: alerts.attribution test_ratio -> occupancy; no owner changed."
            % self.base,
            self.check(),
        )

    def test_a_removed_entry_is_reported(self):
        self.ok("remove", "old")
        self.assertIn("removed old", self.check())

    def test_propose_names_the_current_map(self):
        self.base = self.commit(
            OwnerGrowth("test_ratio", {"dataloader": entry(), "optimizer": entry()})
        )
        self.ok("propose", "optimizer", *WINDOW)
        text = self.check()
        self.assertIn("re-baselined optimizer", text)
        self.assertEqual(self.cfg().owners["dataloader"].runner_label_buckets, OLD_MAP)

    def test_a_file_new_since_the_base_counts_every_owner(self):
        self.base = self.empty
        self.fails("check", "--base", self.base, want="owners.old: re-baselined")
        self.ok("remove", "old")
        self.assertIn("is new since", self.check())

    def test_a_copy_outside_the_checkout_compares_against_its_file(self):
        committed = self.repo.joinpath("ci_cost/owner-growth.json").read_bytes()
        self.copy()
        self.assertIn("no owner changed", self.check())
        self.ok("remove", "old")
        self.assertIn("removed old", self.check())
        self.edit("current", main_pushes=700)
        self.assertIn("re-baselined current", self.check())
        self.ok("propose", "optimizer", *WINDOW)
        self.assertIn("new optimizer", self.check())
        self.edit("optimizer", runner_label_buckets=OLD_MAP)
        self.fails("check", "--base", self.base, want="owners.optimizer: re-baselined")
        self.assertEqual(
            self.repo.joinpath("ci_cost/owner-growth.json").read_bytes(), committed
        )

    def test_a_bad_base(self):
        self.fails("check", "--base", "no-such-rev", want="is not a commit")

    def test_the_file_must_be_valid_first(self):
        self.file.write_text(self.file.read_text().rstrip("\n"))
        self.fails("check", "--base", self.base, want="canonical form")


class TestCommittedFile(TestCase):
    """The repository's ci_cost/owner-growth.json, offline (CI runs this on
    every PR; check --base adds the cross-reference against the PR's base)."""

    def test_is_valid_and_canonical(self):
        self.assertEqual(config.problems(settings.OWNER_GROWTH.read_bytes()), [])

    def test_check_passes(self):
        out = io.StringIO()
        self.assertEqual(cli(["check"], client=FakeClickHouse(REAL), out=out), 0)
        self.assertIn("valid and canonical", out.getvalue())


class TestLabels(TestCase):
    def test_labels_drop_self_hosted(self):
        self.assertEqual(
            compute.label_key("linux.2xlarge,self-hosted"), "linux.2xlarge"
        )
        self.assertEqual(compute.label_key("self-hosted,a,b"), "a,b")


@skipUnless(
    os.environ.get("CI_COST_LIVE") == "1",
    "reads production ClickHouse (read-only): set CI_COST_LIVE=1 and"
    " CLICKHOUSE_ENDPOINT, _USERNAME, _PASSWORD",
)
class TestLiveSql(TestCase):
    """The real SQL, read-only: the inputs reproduce the fixture."""

    def test_inputs_reproduce_the_fixture(self):
        client = sources.ClickHouse()
        first, last = (dt.date.fromisoformat(d) for d in REAL["window"])
        cal = sources.calendar(client, first, last)
        self.assertEqual(
            [[d.day.isoformat(), d.whole, d.pushes] for d in cal], REAL["calendar"]
        )
        win = compute.window(first, last, cal)
        usage = sources.usage(client, win.days, REAL["owners"])
        shares = compute.by_owner(usage, sources.file_owners(client), REAL["owners"])
        cmap = parse_map(REAL["capacity_map"])
        for owner in REAL["owners"]:
            got = compute.baselines(shares[owner], cmap, win.pushes)
            for a in settings.ATTRIBUTIONS:
                for b in BUCKETS:
                    with self.subTest(owner=owner, attribution=a, bucket=b):
                        # Days can be recomputed later: within 2%, or 0.01 h/commit.
                        want = REAL["expected"][owner][a][b]
                        self.assertAlmostEqual(
                            got[a][b], want, delta=max(0.02 * want, 0.01)
                        )


if __name__ == "__main__":
    main()
