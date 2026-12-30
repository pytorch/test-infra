"""ci_cost/runner-label-buckets.json: runner label -> capacity bucket.

The cost page's Growth tab and ci_cost's baselines group push:main
runner-hours into three capacity buckets: elastic CPU and elastic GPU
(autoscaled runners) and fixed (everything else).
A label's bucket comes from the runner definitions:

- OSDC runners (ci-infra osdc/modules/arc-runners*/defs/*.yaml) are labelled
  <prefix><name> with a prefix in OSDC_PREFIXES. A runner whose instance type
  is in a nodepool with capacity_type "reserved" is fixed; otherwise gpu > 0 is
  elastic GPU, and the rest elastic CPU.
- Autoscaled runners (the scale configs, Meta's and LF's and their canaries,
  that test-infra's .github/scripts/validate_scale_config.py lists), matched as
  written or without one of those configs' prefixes (c., lf., lf.c.): elastic
  GPU on GPU instance types, otherwise elastic CPU.
- Any other label (no OSDC or scale-config runner definition) is fixed.

A label is read as the page reads a job's runner labels: without self-hosted,
and only when one label remains.

The map lists every scale-config runner type, every OSDC runner name under each
prefix, the labels already in the map (so reviewed fixed labels, ROCm or macOS
say, stay listed) and the labels of any --labels file (a /api/tests/cost/trend
answer, a JSON list, or one label per line). It records the prefixes too: the
page reads a scale-config alias the map lacks as its runner type. The page
reads a label missing from the map as fixed and flags it.

Runner definitions that don't say one bucket stop update (exit 2): a
runner defined twice differently, an instance type reserved in one nodepool
and not another (unless RESERVED_OVERRIDES says), an instance family that is
neither CPU nor GPU, an OSDC runner whose gpu doesn't match its instance type,
one whose instance type no nodepool lists, or a nodepool, fleet or instance
field other than capacity_type that names capacity or a reservation (a renamed
capacity_type would read as on-demand).

A label already in the map that would change bucket stops update too (exit
2, each move listed), unless --accept-bucket-changes says the moves are meant.

Run from tools/:

    python3 -m torchci.ci_cost buckets update --ci-infra /path/to/ci-infra   # rewrite the map
    python3 -m torchci.ci_cost buckets update --ci-infra /path/to/ci-infra --labels trend.json
    python3 -m torchci.ci_cost buckets check                                 # valid and canonical
    python3 -m torchci.ci_cost buckets check --ci-infra /path/to/ci-infra    # and not stale
    python3 -m torchci.ci_cost buckets diff [--ref REV]                      # label changes since REV

update records the ci-infra checkout's full HEAD commit (or --ci-infra-sha).
check --ci-infra compares the labels and their buckets, sources and reasons,
not the recorded commit.
"""

from __future__ import annotations

import ast
import hashlib
import json
import re
import subprocess
import warnings
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

import yaml
from torchci.ci_cost import config, settings


# test-infra's list of scale configs: X_SCALE_CONFIG_PATH and PREFIX_X pairs.
SCALE_REGISTRY = ".github/scripts/validate_scale_config.py"
VERSION = 2

# OSDC runner labels: one of these prefixes and the runner's name.
OSDC_PREFIXES = ("c-mt-", "d-mt-", "lf-", "mt-")
# An instance type in both reserved and non-reserved nodepools: whether it is
# reserved.
RESERVED_OVERRIDES: Dict[str, bool] = {}
# EC2 instance families (before the "."). Any other family (gr6, inf2, trn1)
# stops the script until it is added to one of these.
_GPU_FAMILY = re.compile(r"^[gp]\d+[a-z]*(-[a-z0-9]+)?$")
_CPU_FAMILY = re.compile(r"^[cmrt]\d+[a-z]*(-flex)?$")
_CAPACITY_TYPES = ("on-demand", "spot", "reserved")
# A field that names capacity or a reservation: only capacity_type is read.
_CAPACITY_FIELD = re.compile(r"capacity|reserv", re.IGNORECASE)


class SourceError(ValueError):
    """The runner definitions don't say a runner's bucket."""


class OsdcRunner:
    def __init__(self, name: str, instance_type: str, gpu: int, module: str):
        self.name = name
        self.instance_type = instance_type
        self.gpu = gpu
        self.module = module


def _yaml(path: Path) -> Dict[str, Any]:
    data = yaml.safe_load(path.read_text())
    return data if isinstance(data, dict) else {}


def _text(spec: Any, key: str, where: Any) -> str:
    value = spec.get(key) if isinstance(spec, dict) else None
    if not isinstance(value, str) or not value:
        raise SourceError(f"{where}: {key} is missing")
    return value


def _defs(ci_infra: Path, kind: str) -> List[Path]:
    # Modules in name order, so "arc-runners" comes before "arc-runners-dev".
    modules = sorted(
        (ci_infra / "osdc" / "modules").glob(f"{kind}*/defs"),
        key=lambda p: p.parts,
    )
    return [f for d in modules for f in sorted(d.glob("*.yaml"))]


def is_gpu_instance(instance_type: str, where: Any) -> bool:
    family = instance_type.split(".")[0]
    if _GPU_FAMILY.match(family):
        return True
    if _CPU_FAMILY.match(family):
        return False
    raise SourceError(
        f"{where}: {instance_type}: unknown instance family {family!r};"
        " add it to _GPU_FAMILY or _CPU_FAMILY"
    )


def _capacity_type(spec: Dict[Any, Any], default: Any, where: Any) -> Any:
    """spec's capacity_type, or default. Any other capacity or reservation field
    (a renamed capacity_type, say) stops the script rather than read as default."""
    odd = sorted(
        str(k) for k in spec if k != "capacity_type" and _CAPACITY_FIELD.search(str(k))
    )
    if odd:
        raise SourceError(
            f"{where}: {', '.join(odd)}: not capacity_type, the field that says"
            " whether a pool is reserved"
        )
    return spec.get("capacity_type", default)


def _pool_instances(path: Path) -> List[Tuple[str, Any]]:
    """(instance type, capacity type) of each instance a nodepool def lists."""
    data = _yaml(path)
    if "nodepool" in data:
        pool = data["nodepool"]
        instance_type = _text(pool, "instance_type", path)
        return [(instance_type, _capacity_type(pool, "on-demand", path))]
    fleets = [data["fleet"]] if "fleet" in data else data.get("fleets")
    if not isinstance(fleets, list) or not fleets:
        raise SourceError(f"{path}: no nodepool, fleet or fleets")
    out: List[Tuple[str, Any]] = []
    for fleet in fleets:
        if not isinstance(fleet, dict):
            raise SourceError(f"{path}: a fleet is not a mapping")
        where = f"{path}: fleet {fleet.get('name')}"
        instances = (fleet.get("instances") or []) + (fleet.get("release") or [])
        if not instances:
            raise SourceError(f"{where} has no instances")
        capacity = _capacity_type(fleet, "on-demand", where)
        for inst in instances:
            if not isinstance(inst, dict):
                raise SourceError(f"{path}: a fleet instance is not a mapping")
            instance_type = _text(inst, "type", path)
            own = _capacity_type(inst, capacity, f"{where}: {instance_type}")
            out.append((instance_type, own))
    return out


def nodepool_capacity(ci_infra: Path) -> Dict[str, bool]:
    """Instance type -> whether its nodepools (or fleet instances) are reserved."""
    paths = _defs(ci_infra, "nodepools")
    if not paths:
        raise SourceError(f"no nodepool definitions under {ci_infra}/osdc/modules")
    seen: Dict[str, Dict[bool, List[str]]] = {}
    for path in paths:
        for instance_type, capacity in _pool_instances(path):
            if capacity not in _CAPACITY_TYPES:
                raise SourceError(
                    f"{path}: {instance_type}: unknown capacity_type {capacity!r}"
                )
            where = f"{path.parts[-3]}/{path.name}"
            seen.setdefault(instance_type, {}).setdefault(
                capacity == "reserved", []
            ).append(where)
    out: Dict[str, bool] = {}
    for instance_type, by_reserved in seen.items():
        if len(by_reserved) == 1:
            out[instance_type] = next(iter(by_reserved))
        elif instance_type in RESERVED_OVERRIDES:
            out[instance_type] = RESERVED_OVERRIDES[instance_type]
        else:
            raise SourceError(
                f"{instance_type} is reserved in {', '.join(by_reserved[True])}"
                f" and not in {', '.join(by_reserved[False])};"
                " say which in RESERVED_OVERRIDES"
            )
    return out


def osdc_runners(ci_infra: Path) -> Dict[str, OsdcRunner]:
    """OSDC runner definitions by name; a name defined twice must agree."""
    runners: Dict[str, OsdcRunner] = {}
    for path in _defs(ci_infra, "arc-runners"):
        runner = _yaml(path).get("runner") or {}
        name = _text(runner, "name", path)
        instance_type = _text(runner, "instance_type", path)
        gpu = runner.get("gpu")
        if type(gpu) is not int or gpu < 0:
            raise SourceError(f"{path}: gpu is {gpu!r}, not a GPU count")
        if is_gpu_instance(instance_type, path) != (gpu > 0):
            raise SourceError(f"{path}: {gpu} GPU on {instance_type}")
        r = OsdcRunner(name, instance_type, gpu, path.parts[-3])
        first = runners.setdefault(name, r)
        if (first.instance_type, first.gpu) != (r.instance_type, r.gpu):
            raise SourceError(
                f"runner {name}: {first.module} has {first.instance_type}"
                f" with {first.gpu} GPU, {r.module} {r.instance_type} with {r.gpu}"
            )
    return runners


def scale_registry(test_infra: Path) -> List[Tuple[str, str]]:
    """(scale config path, its runner-type prefix) from SCALE_REGISTRY's constants."""
    path = test_infra / SCALE_REGISTRY
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)  # its regex strings
        tree = ast.parse(path.read_text())
    consts: Dict[str, str] = {}
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ):
            consts[node.targets[0].id] = node.value.value
    suffix = "_SCALE_CONFIG_PATH"
    paths = {k[: -len(suffix)]: v for k, v in consts.items() if k.endswith(suffix)}
    prefixes = {
        k[len("PREFIX_") :]: v for k, v in consts.items() if k.startswith("PREFIX_")
    }
    if not paths or set(paths) != set(prefixes):
        raise SourceError(
            f"{path}: expected X{suffix} and PREFIX_X pairs,"
            f" got {sorted(paths)} and {sorted(prefixes)}"
        )
    return sorted((paths[k], prefixes[k]) for k in paths)


def scale_config_types(
    test_infra: Path, registry: Iterable[Tuple[str, str]]
) -> Dict[str, Tuple[str, str]]:
    """Runner type -> (instance type, config file name). Only instance_type is read."""
    types: Dict[str, Tuple[str, str]] = {}
    for rel, prefix in registry:
        path = test_infra / rel
        runner_types = _yaml(path).get("runner_types")
        if not isinstance(runner_types, dict) or not runner_types:
            raise SourceError(f"{path}: no runner_types")
        for name, spec in runner_types.items():
            if not name.startswith(prefix):
                raise SourceError(f"{path}: {name} lacks the prefix {prefix!r}")
            instance_type = _text(spec, "instance_type", f"{path}: {name}")
            is_gpu_instance(instance_type, f"{path}: {name}")
            first = types.setdefault(name, (instance_type, path.name))
            if first[0] != instance_type:
                raise SourceError(
                    f"{name}: {first[1]} has {first[0]}, {path.name} {instance_type}"
                )
    return types


def strip_prefix(label: str, prefixes: Iterable[str]) -> Optional[str]:
    """label without its longest prefix in prefixes; None if it has none."""
    for p in sorted(prefixes, key=len, reverse=True):
        if p and label.startswith(p):
            return label[len(p) :]
    return None


def runner_label(label: str) -> Optional[str]:
    """A job's comma-separated runner labels as the page reads them (rates.ts'
    priceKey): without self-hosted, if one label remains."""
    labels = [x for x in label.split(",") if x != "self-hosted"]
    return labels[0] if len(labels) == 1 and labels[0] else None


# Reading the written map, as the page reads it (capacity.ts): for Python
# callers such as ci_cost, tested against the page's reader cases.
BUCKETS = ("elastic_cpu", "elastic_gpu", "fixed")
READ_SOURCES = ("osdc", "osdc_reserved", "scale_config", "default")
# (bucket, source) of a label the map lacks: capacity.ts UNMAPPED.
UNMAPPED = ("fixed", "unmapped")


class CapacityMap:
    """A written map: label -> (bucket, source), and the scale-config prefixes."""

    def __init__(
        self,
        labels: Dict[str, Tuple[str, str]],
        scale_config_prefixes: Iterable[str],
        ci_infra_sha: str,
        sha256: str = "",
    ):
        self.labels = labels
        # Longest first, as capacityLookup tries them.
        self.scale_config_prefixes = sorted(
            (p for p in scale_config_prefixes if p), key=len, reverse=True
        )
        self.ci_infra_sha = ci_infra_sha
        self.sha256 = sha256

    def lookup(self, label: str) -> Tuple[str, str]:
        """(bucket, source) of a job's comma-separated runner labels, as
        capacity.ts capacityLookup reads them: the one label without
        self-hosted; a scale-config alias the map lacks as its runner type
        (without its longest prefix); anything else (fixed, unmapped)."""
        key = runner_label(label)
        if key is None:
            return UNMAPPED
        entry = self.labels.get(key)
        if entry:
            return entry
        prefix = next(
            (p for p in self.scale_config_prefixes if key.startswith(p)), None
        )
        base = None if prefix is None else self.labels.get(key[len(prefix) :])
        return base if base and base[1] == "scale_config" else UNMAPPED


def parse_map(data: Dict[str, Any], sha256: str = "") -> CapacityMap:
    """A map from its JSON; an entry the page can't read counts as unmapped
    (capacity.ts parseCapacityMap). Refuses a version this reader doesn't know."""
    if not isinstance(data, dict) or data.get("version") != VERSION:
        raise ValueError(
            f"runner-label buckets version {data.get('version') if isinstance(data, dict) else None!r}"
            f" is not {VERSION}, the version this reader knows"
        )
    labels = {
        label: (e["bucket"], e["source"])
        for label, e in data["labels"].items()
        if e.get("bucket") in BUCKETS and e.get("source") in READ_SOURCES
    }
    return CapacityMap(
        labels,
        data["prefixes"]["scale_config"],
        data["source"]["ci_infra_sha"],
        sha256,
    )


def read_map(path: Path = settings.RUNNER_LABEL_BUCKETS) -> CapacityMap:
    """The map at path (the committed one by default), with its file's sha256."""
    raw = path.read_bytes()
    return parse_map(json.loads(raw), hashlib.sha256(raw).hexdigest())


class Sources:
    def __init__(
        self,
        osdc: Dict[str, OsdcRunner],
        reserved: Set[str],
        scale: Dict[str, Tuple[str, str]],
        scale_prefixes: Iterable[str],
    ):
        self.osdc = osdc
        self.reserved = reserved
        self.scale = scale
        self.scale_prefixes = sorted(p for p in scale_prefixes if p)

    @classmethod
    def read(cls, ci_infra: Path, test_infra: Path) -> "Sources":
        pools = nodepool_capacity(ci_infra)
        osdc = osdc_runners(ci_infra)
        if not osdc:
            raise SourceError(f"no OSDC runner definitions under {ci_infra}")
        # Unlisted, a reserved runner would read as elastic.
        unpooled = [
            f"{r.module}/{r.name} ({r.instance_type})"
            for r in osdc.values()
            if r.instance_type not in pools
        ]
        if unpooled:
            raise SourceError(f"no nodepool lists {', '.join(unpooled)}")
        registry = scale_registry(test_infra)
        return cls(
            osdc,
            {t for t, reserved in pools.items() if reserved},
            scale_config_types(test_infra, registry),
            [prefix for _, prefix in registry],
        )

    def known_labels(self) -> Set[str]:
        labels = set(self.scale)
        labels.update(p + name for name in self.osdc for p in OSDC_PREFIXES)
        return labels

    def prefixes(self) -> Dict[str, List[str]]:
        return {"osdc": sorted(OSDC_PREFIXES), "scale_config": self.scale_prefixes}


def derive(label: str, src: Sources) -> Dict[str, str]:
    """A label's {bucket, source, reason}."""
    name = strip_prefix(label, OSDC_PREFIXES)
    if name in src.osdc:
        r = src.osdc[name]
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
    for name in (label, strip_prefix(label, src.scale_prefixes)):
        if name in src.scale:
            instance_type, config = src.scale[name]
            gpu = is_gpu_instance(instance_type, config)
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
    """The map; a label without exactly one runner label is left out (unmapped)."""
    every = src.known_labels() | {k for k in map(runner_label, labels) if k}
    return {
        "version": VERSION,
        "source": {"ci_infra_sha": ci_infra_sha},
        "prefixes": src.prefixes(),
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
        f'  "prefixes": {json.dumps(cmap["prefixes"])},\n'
        '  "labels": {\n' + ",\n".join(entries) + "\n  }\n}\n"
    )


LABEL_KEYS = ("bucket", "source", "reason")


def canonical(data: Dict[str, Any]) -> Dict[str, Any]:
    """A valid map as build_map writes it: labels and prefixes sorted, keys
    in a fixed order."""
    return {
        "version": data["version"],
        "source": {"ci_infra_sha": data["source"]["ci_infra_sha"]},
        "prefixes": {k: sorted(data["prefixes"][k]) for k in ("osdc", "scale_config")},
        "labels": {
            label: {k: e[k] for k in LABEL_KEYS}
            for label, e in sorted(data["labels"].items())
        },
    }


def schema_problems(data: Any) -> List[str]:
    """Why parsed JSON isn't a valid map; empty when it is."""
    if not isinstance(data, dict) or set(data) != {
        "version",
        "source",
        "prefixes",
        "labels",
    }:
        return ["must be an object with exactly version, source, prefixes and labels"]
    if data["version"] != VERSION:
        return [
            f"version {data['version']!r} is not {VERSION}, the version this CLI knows"
        ]
    found = []
    src = data["source"]
    if not (
        isinstance(src, dict)
        and set(src) == {"ci_infra_sha"}
        and isinstance(src["ci_infra_sha"], str)
        and src["ci_infra_sha"]
    ):
        found.append(
            f'source must be {{"ci_infra_sha": a ci-infra commit}}, not {src!r}'
        )
    pre = data["prefixes"]
    if not (
        isinstance(pre, dict)
        and set(pre) == {"osdc", "scale_config"}
        and all(
            isinstance(v, list) and all(isinstance(p, str) and p for p in v)
            for v in pre.values()
        )
    ):
        found.append(
            "prefixes must be lists of non-empty strings under osdc and scale_config,"
            f" not {pre!r}"
        )
    labels = data["labels"]
    if not isinstance(labels, dict) or not labels:
        return found + ["labels must be a non-empty object"]
    for label, e in labels.items():
        where = f"labels.{label}"
        if runner_label(label) != label:
            found.append(f"{where}: not one runner label")
        elif not isinstance(e, dict) or set(e) != set(LABEL_KEYS):
            found.append(f"{where}: must have exactly {', '.join(LABEL_KEYS)}")
        elif e["bucket"] not in BUCKETS:
            found.append(
                f"{where}: bucket must be one of {', '.join(BUCKETS)}, not {e['bucket']!r}"
            )
        elif e["source"] not in READ_SOURCES:
            found.append(
                f"{where}: source must be one of {', '.join(READ_SOURCES)}, not {e['source']!r}"
            )
        elif not isinstance(e["reason"], str) or not e["reason"]:
            found.append(f"{where}: reason must be a non-empty string")
    return found


def problems(raw: bytes) -> List[str]:
    """Why the bytes aren't a valid map in canonical form; empty when they are."""
    try:
        text = raw.decode("utf-8")
        data = json.loads(text)
    except ValueError as e:  # UnicodeDecodeError is one too
        return [f"not UTF-8 JSON ({e})"]
    found = schema_problems(data)
    if found:
        return found
    want = render(canonical(data))
    if want == text:
        return []
    diff = config.unified_diff(text, want, "file", "canonical")
    shown = "".join(diff[:40]) + ("...\n" if len(diff) > 40 else "")
    return [
        "not in canonical form (labels sorted, one per line, fixed key order, LF,"
        " one trailing newline). Rewrite it with buckets update, or apply:\n" + shown
    ]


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


# The runner definitions Sources.read globs, as a git pathspec.
DEFINITIONS = ":(glob)osdc/modules/*/defs/*.yaml"
DEFINITION_FILE = re.compile(r"osdc/modules/[^/]+/defs/[^/]+\.yaml")


def uncommitted_definitions(repo: Path) -> List[str]:
    """Runner definitions in a ci-infra checkout that aren't its HEAD's:
    changed, staged, untracked or ignored. update reads the files but records
    HEAD, so these would land in the map under a commit that lacks them."""
    found = subprocess.run(
        ["git", "-C", str(repo), "status", "--porcelain", "-z", "--no-renames"]
        + ["--untracked-files=all", "--ignored=traditional", "--", DEFINITIONS],
        capture_output=True,
    )
    if found.returncode:
        raise SourceError(
            f"git status failed in {repo}: {found.stderr.decode(errors='replace').strip()}"
        )
    # NUL-separated "XY path" entries, so names aren't quoted (spaces,
    # non-ASCII); files only, as git can also name a directory.
    entries = found.stdout.decode("utf-8", errors="surrogateescape").split("\0")
    paths = (entry[3:] for entry in entries if entry)
    return sorted(p for p in paths if DEFINITION_FILE.fullmatch(p))


def git_sha(repo: Path) -> Optional[str]:
    """The checkout's HEAD commit, all 40 hex digits; None when repo isn't a
    git checkout (with a commit)."""
    if not (repo / ".git").exists():
        return None
    found = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--verify", "HEAD^{commit}"],
        capture_output=True,
        text=True,
    )
    return found.stdout.strip() if found.returncode == 0 else None


def stale_labels(old: Optional[Dict[str, Any]], new: Dict[str, Any]) -> List[str]:
    if old is None or any(old.get(k) != new[k] for k in ("version", "prefixes")):
        return sorted(new["labels"])
    before = old.get("labels") or {}
    after = new["labels"]
    return sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))


def bucket_moves(old: Optional[Dict[str, Any]], new: Dict[str, Any]) -> List[str]:
    """Labels in both maps whose bucket changes, as "label: old -> new"."""
    before = (old or {}).get("labels") or {}
    moves = []
    for label, entry in new["labels"].items():
        was = before.get(label)
        if isinstance(was, dict) and was.get("bucket") != entry["bucket"]:
            moves.append(
                f"{label}: {was.get('bucket')} ({was.get('source')})"
                f" -> {entry['bucket']} ({entry['source']})"
            )
    return moves
