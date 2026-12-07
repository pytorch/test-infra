#!/usr/bin/env python3
"""Write the backpressure simulator's capacity map: runner label -> capacity bucket.

The simulator page groups push:main runner-hours into three capacity buckets:
elastic CPU and elastic GPU (autoscaled runners) and fixed (everything else).
A label's bucket comes from the runner definitions:

- OSDC runners (ci-infra osdc/modules/arc-runners*/defs/*.yaml) are labelled
  <prefix><name> with a prefix in PREFIXES. A runner whose instance type is in a
  nodepool with capacity_type "reserved" is fixed; otherwise gpu > 0 is elastic
  GPU, and the rest elastic CPU.
- Autoscaled runners (test-infra .github/scale-config.yml and
  .github/lf-scale-config.yml), matched as written or without an lf., lf.c. or
  c. prefix: elastic GPU on g*/p* instance types, otherwise elastic CPU.
- Any other label (no OSDC or scale-config runner definition) is fixed.

The map lists every scale-config runner type, every OSDC runner name under each
prefix, the labels already in the map (so reviewed fixed labels, ROCm or macOS
say, stay listed) and the labels of any --labels file (a /api/tests/cost/trend
answer, a JSON list, or one label per line). The page reads a label missing
from the map as fixed and flags it.

Run from tools/:

    python3 -m torchci.capacity_map --ci-infra /path/to/ci-infra            # rewrite the map
    python3 -m torchci.capacity_map --ci-infra /path/to/ci-infra --check    # exit 1 if stale
    python3 -m torchci.capacity_map --ci-infra /path/to/ci-infra --labels trend.json

--check compares the labels and their buckets, sources and reasons, not the
recorded ci-infra commit.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

import yaml


REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUT = (
    REPO_ROOT
    / "torchci"
    / "lib"
    / "tests"
    / "cost"
    / "backpressure"
    / "capacityMap.json"
)
SCALE_CONFIGS = (".github/scale-config.yml", ".github/lf-scale-config.yml")
VERSION = 1

# OSDC runner labels: a prefix and the runner's name.
PREFIXES = ("mt-", "lf-", "c-mt-", "d-mt-")
_OSDC_LABEL = re.compile(r"^(c-mt|d-mt|mt|lf)-(.+)$")
# Scale-config runner types, as written or behind one of these prefixes.
_SCALE_PREFIX = re.compile(r"^(lf\.c\.|lf\.|c\.)")
# GPU instance families.
_GPU_INSTANCE = re.compile(r"^(g\d|p\d)")


class OsdcRunner:
    def __init__(self, name: str, instance_type: str, gpu: int, module: str):
        self.name = name
        self.instance_type = instance_type
        self.gpu = gpu
        self.module = module


def _yaml(path: Path) -> Dict[str, Any]:
    data = yaml.safe_load(path.read_text())
    return data if isinstance(data, dict) else {}


def _defs(ci_infra: Path, kind: str) -> List[Path]:
    # Modules in name order, so "arc-runners" comes before "arc-runners-dev".
    modules = sorted(
        (ci_infra / "osdc" / "modules").glob(f"{kind}*/defs"),
        key=lambda p: p.parts,
    )
    return [f for d in modules for f in sorted(d.glob("*.yaml"))]


def reserved_instance_types(ci_infra: Path) -> Set[str]:
    """Instance types of the nodepools (or fleet instances) with reserved capacity."""
    reserved: Set[str] = set()
    for path in _defs(ci_infra, "nodepools"):
        data = _yaml(path)
        pool = data.get("nodepool") or data.get("fleet") or {}
        if not isinstance(pool, dict):
            continue
        instances = [pool] if "instance_type" in pool else pool.get("instances") or []
        for inst in instances:
            if not isinstance(inst, dict):
                continue
            capacity = inst.get("capacity_type", pool.get("capacity_type", "on-demand"))
            instance_type = inst.get("instance_type") or inst.get("type")
            if capacity == "reserved" and instance_type:
                reserved.add(str(instance_type))
    return reserved


def osdc_runners(ci_infra: Path) -> Dict[str, OsdcRunner]:
    """OSDC runner definitions by name; the first module defining a name wins."""
    runners: Dict[str, OsdcRunner] = {}
    for path in _defs(ci_infra, "arc-runners"):
        runner = _yaml(path).get("runner") or {}
        name = runner.get("name")
        if not name:
            raise ValueError(f"{path}: runner.name is missing")
        if name in runners:
            continue
        runners[name] = OsdcRunner(
            name=name,
            instance_type=str(runner.get("instance_type") or ""),
            gpu=int(runner.get("gpu") or 0),
            module=path.parts[-3],
        )
    return runners


def scale_config_types(test_infra: Path) -> Dict[str, Tuple[str, str]]:
    """Runner type -> (instance type, config file name). Only instance_type is read."""
    types: Dict[str, Tuple[str, str]] = {}
    for rel in SCALE_CONFIGS:
        path = test_infra / rel
        for name, spec in (_yaml(path).get("runner_types") or {}).items():
            if isinstance(spec, dict):
                types[name] = (str(spec.get("instance_type") or ""), path.name)
    return types


class Sources:
    def __init__(
        self,
        osdc: Dict[str, OsdcRunner],
        reserved: Set[str],
        scale: Dict[str, Tuple[str, str]],
    ):
        self.osdc = osdc
        self.reserved = reserved
        self.scale = scale

    @classmethod
    def read(cls, ci_infra: Path, test_infra: Path) -> "Sources":
        return cls(
            osdc_runners(ci_infra),
            reserved_instance_types(ci_infra),
            scale_config_types(test_infra),
        )

    def known_labels(self) -> Set[str]:
        labels = set(self.scale)
        labels.update(p + name for name in self.osdc for p in PREFIXES)
        return labels


def derive(label: str, src: Sources) -> Dict[str, str]:
    """A label's {bucket, source, reason}."""
    m = _OSDC_LABEL.match(label)
    if m and m.group(2) in src.osdc:
        r = src.osdc[m.group(2)]
        if r.instance_type in src.reserved:
            return {
                "bucket": "fixed",
                "source": "osdc_reserved",
                "reason": f"OSDC {r.module}: {r.instance_type}, reserved capacity",
            }
        gpus = f"{r.gpu} GPU" if r.gpu else "no GPU"
        return {
            "bucket": "elastic_gpu" if r.gpu > 0 else "elastic_cpu",
            "source": "osdc",
            "reason": f"OSDC {r.module}: {r.instance_type}, {gpus}",
        }
    for name in (label, _SCALE_PREFIX.sub("", label)):
        if name in src.scale:
            instance_type, config = src.scale[name]
            gpu = bool(_GPU_INSTANCE.match(instance_type))
            return {
                "bucket": "elastic_gpu" if gpu else "elastic_cpu",
                "source": "scale_config",
                "reason": f"{config}: {instance_type}",
            }
    return {
        "bucket": "fixed",
        "source": "default",
        "reason": "not in an OSDC or scale-config runner definition",
    }


def build_map(src: Sources, labels: Iterable[str], ci_infra_sha: str) -> Dict[str, Any]:
    every = src.known_labels() | set(labels)
    return {
        "version": VERSION,
        "source": {"ci_infra_sha": ci_infra_sha},
        "labels": {label: derive(label, src) for label in sorted(every)},
    }


def render(cmap: Dict[str, Any]) -> str:
    """One label per line, so a change to a runner is a one-line diff."""
    entries = [
        f"    {json.dumps(label)}: {json.dumps(entry)}"
        for label, entry in cmap["labels"].items()
    ]
    return (
        "{\n"
        f'  "version": {json.dumps(cmap["version"])},\n'
        f'  "source": {json.dumps(cmap["source"])},\n'
        '  "labels": {\n' + ",\n".join(entries) + "\n  }\n}\n"
    )


def read_labels(path: Path) -> List[str]:
    """Labels from a /trend or /cost answer ({"labels": [...]}), a JSON list, or lines."""
    text = path.read_text()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return [line.strip() for line in text.splitlines() if line.strip()]
    if isinstance(data, dict):
        data = data.get("labels") or []
    if not isinstance(data, list) or not all(isinstance(x, str) for x in data):
        raise ValueError(f"{path}: expected a list of labels")
    return data


def committed(out: Path) -> Optional[Dict[str, Any]]:
    if not out.exists():
        return None
    data = json.loads(out.read_text())
    return data if isinstance(data, dict) else None


def git_sha(repo: Path) -> str:
    if not (repo / ".git").exists():
        return "unknown"
    return subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--short=8", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def stale_labels(old: Optional[Dict[str, Any]], new: Dict[str, Any]) -> List[str]:
    if old is None or old.get("version") != new["version"]:
        return sorted(new["labels"])
    before = old.get("labels") or {}
    after = new["labels"]
    return sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--ci-infra", type=Path, required=True, help="a pytorch/ci-infra checkout"
    )
    parser.add_argument(
        "--ci-infra-sha",
        help="the ci-infra commit to record (default: the checkout's HEAD)",
    )
    parser.add_argument("--test-infra", type=Path, default=REPO_ROOT)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument(
        "--labels",
        type=Path,
        action="append",
        default=[],
        help="more labels to list (repeatable)",
    )
    parser.add_argument(
        "--check", action="store_true", help="exit 1 if --out is stale; write nothing"
    )
    args = parser.parse_args(argv)

    src = Sources.read(args.ci_infra, args.test_infra)
    if not src.osdc:
        parser.error(f"no OSDC runner definitions under {args.ci_infra}")
    old = committed(args.out)
    labels: Set[str] = set((old or {}).get("labels") or {})
    for path in args.labels:
        labels.update(read_labels(path))
    sha = args.ci_infra_sha or git_sha(args.ci_infra)
    new = build_map(src, labels, sha)
    changed = stale_labels(old, new)

    if args.check:
        if changed:
            print(
                f"{args.out} is stale: {len(changed)} labels differ "
                f"({', '.join(changed[:10])}{', ...' if len(changed) > 10 else ''}). "
                "Rerun python3 -m torchci.capacity_map without --check.",
                file=sys.stderr,
            )
            return 1
        print(f"{args.out} is up to date ({len(new['labels'])} labels)")
        return 0

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(render(new))
    counts: Dict[str, int] = {}
    for entry in new["labels"].values():
        key = f"{entry['bucket']}/{entry['source']}"
        counts[key] = counts.get(key, 0) + 1
    print(f"wrote {args.out}: {len(new['labels'])} labels, {len(changed)} changed")
    for key in sorted(counts):
        print(f"  {key}: {counts[key]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
