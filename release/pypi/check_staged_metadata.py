#!/usr/bin/env python3

"""
Check that the torch wheels staged for PyPI declare the same metadata, and compare
them with the previous minor release on PyPI.

upload_pypi_to_staging.sh records each wheel it stages with --record: the wheel's
METADATA and its size go to a directory. The check then:

- fails unless every wheel declares the same Version, Requires-Python, Python
  classifiers and Requires-Dist (uv, Poetry and PDM apply one wheel's metadata to
  every wheel of a version). A requirement declared twice is compared once.
- writes that metadata and the wheel sizes to the job summary
- compares the number and names of the staged files with the previous minor
  release's on PyPI
- compares the wheels of one Python (3.11 by default) with the same Python's wheels
  of the newest release of the previous minor version on PyPI: Requires-Dist
  changes and size.
The comparisons with the previous release are for review and do not fail.

Usage:
$ python check_staged_metadata.py --record <wheel> --dir <dir>
$ python check_staged_metadata.py --dir <dir> --version 2.16.0
"""

import argparse
import json
import os
import re
import sys
import urllib.request
import zipfile
from typing import Dict, List, Optional, Tuple

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version


PYPI_JSON = "https://pypi.org/pypi/{package}/{version}json"
SIZES = "sizes.txt"


def record(wheel: str, directory: str) -> None:
    os.makedirs(directory, exist_ok=True)
    name = os.path.basename(wheel)
    with zipfile.ZipFile(wheel) as zf:
        (metadata,) = [
            n
            for n in zf.namelist()
            if n.count("/") == 1 and n.endswith(".dist-info/METADATA")
        ]
        with open(os.path.join(directory, f"{name}.METADATA"), "wb") as f:
            f.write(zf.read(metadata))
    with open(os.path.join(directory, SIZES), "a", encoding="utf-8") as f:
        f.write(f"{name} {os.path.getsize(wheel)}\n")


def parse_metadata(text: str) -> Dict:
    """The compared fields, from the headers (the description follows the first
    blank line). Requires-Dist is normalized, so one requirement written two ways
    compares equal."""
    fields: Dict = {"version": None, "requires_python": None}
    fields["classifiers"], fields["requires_dist"] = [], []
    for line in text.partition("\n\n")[0].splitlines():
        key, _, value = line.partition(":")
        value = value.strip()
        if key == "Version":
            fields["version"] = value
        elif key == "Requires-Python":
            fields["requires_python"] = value
        elif key == "Classifier" and value.startswith(
            "Programming Language :: Python ::"
        ):
            fields["classifiers"].append(value)
        elif key == "Requires-Dist":
            fields["requires_dist"].append(str(Requirement(value)))
    return fields


def comparable(fields: Dict) -> Tuple:
    return (
        fields["version"],
        fields["requires_python"],
        tuple(sorted(set(fields["classifiers"]))),
        tuple(sorted(set(fields["requires_dist"]))),
    )


def platform_of(wheel: str) -> str:
    """manylinux_2_28_x86_64 -> manylinux_x86_64, macosx_14_0_arm64 -> macosx_arm64"""
    tag = wheel[: -len(".whl")].split("-")[-1]
    return re.sub(r"_\d+_\d+", "", tag)


def python_tag(python: str) -> str:
    """cp311-cp311 for 3.11, cp314-cp314t for 3.14t"""
    minor = python.removeprefix("3.").removesuffix("t")
    return f"cp3{minor}-cp3{minor}{'t' if python.endswith('t') else ''}"


def previous_minor_release(releases: Dict[str, list], version: str) -> Optional[str]:
    """The newest final release, with files, of the minor version before version"""
    current = Version(version)
    candidates = []
    for release, files in releases.items():
        try:
            parsed = Version(release)
        except ValueError:
            continue
        if (
            files
            and not parsed.is_prerelease
            and not parsed.is_devrelease
            and parsed.release[:2] == (current.major, current.minor - 1)
        ):
            candidates.append(parsed)
    return str(max(candidates)) if candidates else None


def _by_name(requires_dist: List[str]) -> Dict[str, List[str]]:
    by_name: Dict[str, List[str]] = {}
    for requirement in sorted(set(requires_dist)):
        by_name.setdefault(canonicalize_name(Requirement(requirement).name), []).append(
            requirement
        )
    return by_name


def diff_requires_dist(previous: List[str], staged: List[str]) -> List[str]:
    old, new = _by_name(previous), _by_name(staged)
    lines = []
    for name in sorted(old.keys() | new.keys()):
        if name not in new:
            lines.append(f"- {' | '.join(old[name])}")
        elif name not in old:
            lines.append(f"+ {' | '.join(new[name])}")
        elif old[name] != new[name]:
            lines.append(f"~ {' | '.join(old[name])}  ->  {' | '.join(new[name])}")
    return lines


def compare_file_names(
    staged: List[str], previous_files: List[str], version: str, previous: str
) -> List[str]:
    """The staged file names against the previous release's on PyPI, with the
    previous version replaced by the staged one, so only real differences show"""
    renamed = {f.replace(f"-{previous}-", f"-{version}-"): f for f in previous_files}
    only_staged = sorted(set(staged) - renamed.keys())
    only_previous = sorted(renamed[f] for f in renamed.keys() - set(staged))
    lines = [
        f"### Files compared with {previous} on PyPI",
        "",
        f"{len(staged)} files staged, {len(previous_files)} in {previous}",
        "",
    ]
    if not only_staged and not only_previous:
        lines.append("Same file names, apart from the version")
    if only_staged:
        lines += [f"Only staged for {version}:", "```", *only_staged, "```"]
    if only_previous:
        lines += [f"Only in {previous}:", "```", *only_previous, "```"]
    return lines


def _mb(size: int) -> str:
    return f"{size / 2**20:.1f}"


def _fetch(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=60) as response:
        return response.read()


def compare_with_previous(
    package: str,
    version: str,
    staged: Dict[str, Dict],
    sizes: Dict[str, int],
    python: str,
) -> List[str]:
    releases = json.loads(_fetch(PYPI_JSON.format(package=package, version="")))[
        "releases"
    ]
    previous = previous_minor_release(releases, version)
    if previous is None:
        return [f"No previous minor release of {package} {version} on PyPI"]
    files = {
        f["filename"]: f
        for f in json.loads(
            _fetch(PYPI_JSON.format(package=package, version=f"{previous}/"))
        )["urls"]
    }
    lines = compare_file_names(sorted(sizes), sorted(files), version, previous)
    tag = python_tag(python)
    lines += [
        "",
        f"### Compared with {package} {previous} on PyPI (Python {python})",
        "",
        f"| platform | {previous} MB | {version} MB | change |",
        "| --- | --- | --- | --- |",
    ]
    diffs = {}
    for wheel in sorted(w for w in staged if f"-{tag}-" in w):
        platform = platform_of(wheel)
        old = [f for f in files if f"-{tag}-" in f and platform_of(f) == platform]
        if not old:
            lines.append(f"| {platform} | none | {_mb(sizes[wheel])} | |")
            continue
        old_file = files[old[0]]
        change = (sizes[wheel] - old_file["size"]) / old_file["size"] * 100
        lines.append(
            f"| {platform} | {_mb(old_file['size'])} | {_mb(sizes[wheel])} | {change:+.1f}% |"
        )
        old_metadata = parse_metadata(_fetch(old_file["url"] + ".metadata").decode())
        diffs[platform] = diff_requires_dist(
            old_metadata["requires_dist"], staged[wheel]["requires_dist"]
        )
    lines += ["", "Requires-Dist changes (`+` added, `-` removed, `~` changed):", ""]
    if diffs and len({tuple(d) for d in diffs.values()}) == 1:
        diffs = {"all platforms": next(iter(diffs.values()))}
    for platform, diff in diffs.items():
        lines += [f"{platform}:", "```", *(diff or ["no change"]), "```"]
    return lines


def check(directory: str, package: str, version: str, python: str) -> int:
    sizes = {}
    with open(os.path.join(directory, SIZES), encoding="utf-8") as f:
        for line in f:
            name, size = line.split()
            sizes[name] = int(size)
    staged = {}
    for wheel in sorted(sizes):
        with open(os.path.join(directory, f"{wheel}.METADATA"), encoding="utf-8") as f:
            staged[wheel] = parse_metadata(f.read())

    groups: Dict[Tuple, List[str]] = {}
    for wheel, fields in staged.items():
        groups.setdefault(comparable(fields), []).append(wheel)
    consistent = len(groups) == 1 and next(iter(groups))[0] == version

    summary = [
        f"## {package} {version} staged for PyPI",
        "",
        f"{len(staged)} wheels, metadata "
        + ("consistent :white_check_mark:" if consistent else "**NOT consistent** :x:"),
        "",
    ]
    for (
        wheel_version,
        requires_python,
        classifiers,
        requires_dist,
    ), wheels in groups.items():
        if not consistent:
            summary += ["", f"Declared by: {', '.join(wheels)}", ""]
        summary += [
            f"Version: {wheel_version}",
            f"Requires-Python: {requires_python}",
            "Classifiers: "
            + ", ".join(
                c.removeprefix("Programming Language :: Python :: ")
                for c in classifiers
            ),
            "Requires-Dist:",
            "```",
            *requires_dist,
            "```",
        ]
    for wheel, fields in staged.items():
        repeated = sorted(
            {r for r in fields["requires_dist"] if fields["requires_dist"].count(r) > 1}
        )
        if repeated:
            summary.append(
                f"Note: {wheel} declares more than once: {', '.join(repeated)}"
            )

    summary += ["", "| wheel | MB |", "| --- | --- |"]
    summary += [f"| {wheel} | {_mb(size)} |" for wheel, size in sorted(sizes.items())]
    summary.append("")
    try:
        summary += compare_with_previous(package, version, staged, sizes, python)
    except Exception as e:  # PyPI being unreachable must not fail staging
        summary.append(f"Could not compare with the previous release: {e}")

    text = "\n".join(summary) + "\n"
    print(text)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(text)
    return 0 if consistent else 1


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--dir", required=True, help="Directory of the recorded wheels")
    parser.add_argument("--record", help="Record this staged wheel and exit")
    parser.add_argument("--package", default="torch")
    parser.add_argument("--version", help="Version staged, e.g. 2.16.0")
    parser.add_argument(
        "--compare-python",
        default="3.11",
        help="Python whose wheels are compared with the previous minor release",
    )
    args = parser.parse_args()
    if args.record:
        record(args.record, args.dir)
        return
    if not args.version:
        parser.error("--version is required to check")
    sys.exit(check(args.dir, args.package, args.version, args.compare_python))


if __name__ == "__main__":
    main()
