#!/usr/bin/env python3
"""Mirror the NVIDIA wheel variants that the torch wheel variants need.

The CUDA variants of torch require NVIDIA packages (cuda-toolkit, nvidia-cudnn, ...) that
are published as wheel variants on the NVIDIA variant index. This copies them into the
torch variant index so that it serves every NVIDIA package the CUDA variants install.

It reads the requirements of the torch variants from torch_variant_config.toml, keeps the
ones the NVIDIA index has, and resolves them with their NVIDIA dependencies: a version
pinned with `==` (including `==X.*`) is taken as is, and any other requirement adds the
newest matching version unless a pinned one already satisfies it. Every file of each
selected version (the wheels of all platforms, their <wheel>.metadata, and
<name>-<version>-variants.json) is copied to the output bucket. Files already in the bucket
are skipped.

Usage:
    python release/pypi/mirror_nvidia_variants.py \
        --variant-config release/variant_configs/torch-2.16/torch_variant_config.toml \
        [--index https://pypi.nvidia.com/nvidia-variants/0.2.0.0/] \
        [--output s3://pytorch/whl/test/variant/] [--dry-run]
"""

import argparse
import hashlib
import html
import io
import re
import subprocess
import sys
import tempfile
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections import defaultdict
from pathlib import Path

from packaging.markers import UndefinedEnvironmentName
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version


DEFAULT_INDEX = "https://pypi.nvidia.com/nvidia-variants/0.2.0.0/"
DEFAULT_OUTPUT = "s3://pytorch/whl/test/variant/"

# Platforms the torch CUDA variants are built for, to evaluate requirement markers
ENVIRONMENTS = [
    {"sys_platform": "linux", "platform_system": "Linux", "platform_machine": m}
    for m in ("x86_64", "aarch64")
] + [
    {"sys_platform": "win32", "platform_system": "Windows", "platform_machine": "AMD64"}
]
PYTHON_VERSIONS = ["3.10", "3.11", "3.12", "3.13", "3.14", "3.15"]

LINK_RE = re.compile(r'<a\s[^>]*href="([^"]+)"[^>]*>([^<]+)</a>', re.IGNORECASE)


def fetch(url: str, headers: dict | None = None) -> bytes:
    for attempt in range(5):
        try:
            req = urllib.request.Request(url, headers=headers or {})
            with urllib.request.urlopen(req, timeout=120) as resp:
                return resp.read()
        except OSError as err:
            if attempt == 4:
                raise
            print(f"Retrying {url}: {err}", file=sys.stderr)
            time.sleep(2**attempt)
    raise AssertionError("unreachable")


class RangeFile(io.RawIOBase):
    """A remote file read with HTTP Range requests, to read a wheel's METADATA
    without downloading the whole wheel."""

    def __init__(self, url: str) -> None:
        self.url = url
        self.pos = 0
        req = urllib.request.Request(url, method="HEAD")
        with urllib.request.urlopen(req, timeout=120) as resp:
            self.size = int(resp.headers["Content-Length"])

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self.pos

    def seek(self, offset: int, whence: int = 0) -> int:
        self.pos = {0: offset, 1: self.pos + offset, 2: self.size + offset}[whence]
        return self.pos

    def readinto(self, buf) -> int:
        if self.pos >= self.size or len(buf) == 0:
            return 0
        end = min(self.pos + len(buf), self.size) - 1
        data = fetch(self.url, {"Range": f"bytes={self.pos}-{end}"})
        buf[: len(data)] = data
        self.pos += len(data)
        return len(data)


class IndexFile:
    def __init__(self, name: str, url: str) -> None:
        self.name = name
        self.url, _, fragment = url.partition("#")
        self.sha256 = (
            fragment[len("sha256=") :] if fragment.startswith("sha256=") else ""
        )
        # <name>-<version>-... for wheels, <name>-<version>-variants.json for the JSON
        self.version = name.split("-")[1]


def project_names(index: str) -> set[str]:
    page = fetch(index).decode()
    return {canonicalize_name(text.strip()) for _, text in LINK_RE.findall(page)}


def project_files(index: str, project: str) -> dict[Version, list[IndexFile]]:
    page_url = urllib.parse.urljoin(index, f"{project}/")
    page = fetch(page_url).decode()
    by_version: dict[Version, list[IndexFile]] = defaultdict(list)
    for href, text in LINK_RE.findall(page):
        name = text.strip()
        if not (name.endswith(".whl") or name.endswith("-variants.json")):
            continue
        f = IndexFile(name, urllib.parse.urljoin(page_url, html.unescape(href)))
        try:
            by_version[Version(f.version)].append(f)
        except InvalidVersion:
            print(f"WARNING: skipping {name}: invalid version", file=sys.stderr)
    return by_version


def marker_applies(req: Requirement, extras: set[str]) -> bool:
    if req.marker is None:
        return True
    for env in ENVIRONMENTS:
        for python_version in PYTHON_VERSIONS:
            for extra in extras | {""}:
                full_env = {**env, "python_version": python_version, "extra": extra}
                try:
                    if req.marker.evaluate(full_env):
                        return True
                except UndefinedEnvironmentName:
                    return True
    return False


def wheel_requirements(f: IndexFile) -> list[Requirement]:
    with zipfile.ZipFile(io.BufferedReader(RangeFile(f.url), 1 << 16)) as zf:
        metadata_name = next(
            n
            for n in zf.namelist()
            if n.endswith(".dist-info/METADATA") and n.count("/") == 1
        )
        metadata = zf.read(metadata_name).decode()
    return [
        Requirement(line.split(":", 1)[1].strip())
        for line in metadata.splitlines()
        if line.startswith("Requires-Dist:")
    ]


def torch_requirements(variant_config: Path, available: set[str]) -> list[Requirement]:
    """The requirements of the torch variants that the NVIDIA index serves. Their markers
    use variant_label, which packaging can't evaluate, so they are dropped."""
    config = tomllib.loads(variant_config.read_text())
    reqs = []
    for entry in config["metadata_configs"]["torch"]["deps_add_list"]:
        req = Requirement(entry.split(";", 1)[0].strip())
        if canonicalize_name(req.name) in available:
            reqs.append(req)
    return reqs


def is_pin(req: Requirement) -> bool:
    return any(spec.operator in ("==", "===") for spec in req.specifier)


def resolve(
    index: str, roots: list[Requirement], available: set[str]
) -> dict[str, dict[Version, list[IndexFile]]]:
    files: dict[str, dict[Version, list[IndexFile]]] = {}
    reqs: dict[str, list[Requirement]] = defaultdict(list)
    extras: dict[str, set[str]] = defaultdict(set)
    selected: dict[str, set[Version]] = defaultdict(set)
    read: dict[tuple[str, Version], set[str]] = {}

    def add(req: Requirement) -> None:
        name = canonicalize_name(req.name)
        if name not in available:
            return
        reqs[name].append(req)
        extras[name] |= set(req.extras)
        if name not in files:
            files[name] = project_files(index, name)

    for req in roots:
        add(req)

    changed = True
    while changed:
        changed = False
        for name in list(reqs):
            versions = sorted(files[name])
            pinned = {
                v
                for req in reqs[name]
                if is_pin(req)
                for v in versions
                if req.specifier.contains(v, prereleases=True)
            }
            for req in reqs[name]:
                if is_pin(req):
                    continue
                if any(
                    req.specifier.contains(v, prereleases=True)
                    for v in pinned | selected[name]
                ):
                    continue
                matching = [
                    v for v in versions if req.specifier.contains(v, prereleases=True)
                ]
                if matching:
                    pinned.add(matching[-1])
            for req in reqs[name]:
                if not any(
                    req.specifier.contains(v, prereleases=True) for v in versions
                ):
                    raise RuntimeError(f"No version of {name} on {index} matches {req}")
            for version in pinned - selected[name]:
                selected[name].add(version)
                changed = True
            for version in selected[name]:
                if read.get((name, version)) == extras[name]:
                    continue
                read[(name, version)] = set(extras[name])
                wheels = [f for f in files[name][version] if f.name.endswith(".whl")]
                # Requirements are the same on every platform (they use markers), so one
                # wheel is enough; prefer a Linux x86_64 one
                wheel = next((f for f in wheels if "x86_64" in f.name), wheels[0])
                for dep in wheel_requirements(wheel):
                    if marker_applies(dep, extras[name]):
                        before = len(reqs[canonicalize_name(dep.name)])
                        add(dep)
                        changed |= len(reqs[canonicalize_name(dep.name)]) != before
    return {
        name: {v: files[name][v] for v in sorted(selected[name])}
        for name in sorted(selected)
    }


def s3_exists(bucket: str, key: str) -> bool:
    result = subprocess.run(
        ["aws", "s3api", "head-object", "--bucket", bucket, "--key", key],
        capture_output=True,
    )
    return result.returncode == 0


def copy_file(url: str, expected_sha256: str, bucket: str, key: str) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        local = Path(tmp) / key.rsplit("/", 1)[1]
        subprocess.run(
            ["curl", "-fsSL", "--retry", "5", "-o", str(local), url], check=True
        )
        sha256 = hashlib.sha256(local.read_bytes()).hexdigest()
        if expected_sha256 and sha256 != expected_sha256:
            raise RuntimeError(
                f"sha256 mismatch for {url}: {sha256} != {expected_sha256}"
            )
        subprocess.run(
            [
                "aws",
                "s3",
                "cp",
                str(local),
                f"s3://{bucket}/{key}",
                "--acl",
                "public-read",
            ]
            + ["--metadata", f"checksum-sha256={sha256}"],
            check=True,
        )


def url_exists(url: str) -> bool:
    try:
        with urllib.request.urlopen(
            urllib.request.Request(url, method="HEAD"), timeout=60
        ):
            return True
    except urllib.error.HTTPError as err:
        if err.code == 404:
            return False
        raise


def mirror(
    selection: dict[str, dict[Version, list[IndexFile]]], output: str, dry_run: bool
) -> None:
    """Copy every file of each selected version, and the <wheel>.metadata (PEP 658) of
    the wheels that have one, so that the index pages can advertise it."""
    parsed = urllib.parse.urlparse(output)
    bucket, key_prefix = parsed.netloc, parsed.path.lstrip("/")
    for name, versions in selection.items():
        for version, index_files in versions.items():
            print(f"{name}=={version}: {len(index_files)} files")
            for f in index_files:
                copies = [(f.url, f.sha256, f"{key_prefix}{f.name}")]
                if f.name.endswith(".whl") and url_exists(f"{f.url}.metadata"):
                    copies.append(
                        (f"{f.url}.metadata", "", f"{key_prefix}{f.name}.metadata")
                    )
                for url, sha256, key in copies:
                    if dry_run:
                        print(f"  (dryrun) {url} -> s3://{bucket}/{key}")
                    elif s3_exists(bucket, key):
                        print(f"  exists: s3://{bucket}/{key}")
                    else:
                        copy_file(url, sha256, bucket, key)


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--variant-config", type=Path, required=True)
    parser.add_argument("--index", default=DEFAULT_INDEX)
    parser.add_argument("--output", default=DEFAULT_OUTPUT)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--packages-out",
        type=Path,
        help="Write the mirrored package names to this file",
    )
    args = parser.parse_args()

    available = project_names(args.index)
    roots = torch_requirements(args.variant_config, available)
    print("NVIDIA requirements of the torch variants:")
    for req in roots:
        print(f"  {req}")
    selection = resolve(args.index, roots, available)
    mirror(selection, args.output, args.dry_run)
    if args.packages_out:
        args.packages_out.write_text("\n".join(selection) + "\n")


if __name__ == "__main__":
    main()
