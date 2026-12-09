#!/usr/bin/env python3

"""
Check that the torch wheels staged for PyPI declare the same metadata, and compare
them with the previous minor release on PyPI.

uv, Poetry and PDM apply one wheel's metadata to every wheel of a version, so every
staged wheel must declare the same Version, Requires-Python, Python classifiers and
Requires-Dist. Requirement names are canonicalized, and a requirement declared twice
is compared once.

upload_pypi_to_staging.sh records each wheel with --record before uploading it: the
wheel's METADATA and size go to a directory, and the record fails if the wheel's
Version is not --version, its metadata differs from the first wheel recorded, or it
is over --max-mb (PyPI's limit for torch is 1 GB; 850 MB leaves a margin), so the
wheel is not uploaded. The check, run once every platform is staged, then:

- fails if the recorded wheels do not all agree, one is over --max-mb, or a
  --platform has no wheel
- writes the metadata and the wheel sizes to the job summary, and with --result
  the outcome as JSON for the release portal (release_pipeline_report.py)
- compares the number and names of the staged files with the previous minor
  release's on PyPI
- compares the wheels of one Python (3.11 by default) with the same Python's wheels
  of the newest release of the previous minor version on PyPI: Requires-Dist
  changes and size.
The comparisons with the previous release are for review and do not fail.

Usage:
$ python check_staged_metadata.py --record <wheel> --dir <dir> --version 2.16.0
$ python check_staged_metadata.py --dir <dir> --version 2.16.0 --platform win_amd64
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


sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from requires_dist import requires_dist  # noqa: E402


PYPI_JSON = "https://pypi.org/pypi/{package}/{version}json"
SIZES = "sizes.txt"
MAX_MB = 850


def record(wheel: str, directory: str, version: str, max_mb: float) -> int:
    """Keep the wheel's METADATA and size; non-zero if its Version is not version, its
    metadata differs from the first wheel recorded or it is over max_mb"""
    os.makedirs(directory, exist_ok=True)
    name = os.path.basename(wheel)
    sizes_file = os.path.join(directory, SIZES)
    first = None
    if os.path.exists(sizes_file):
        with open(sizes_file, encoding="utf-8") as f:
            first = f.readline().split()[0]
    with zipfile.ZipFile(wheel) as zf:
        (metadata_name,) = [
            n
            for n in zf.namelist()
            if n.count("/") == 1 and n.endswith(".dist-info/METADATA")
        ]
        metadata = zf.read(metadata_name)
    with open(os.path.join(directory, f"{name}.METADATA"), "wb") as f:
        f.write(metadata)
    with open(sizes_file, "a", encoding="utf-8") as f:
        f.write(f"{name} {os.path.getsize(wheel)}\n")

    fields = parse_metadata(metadata.decode())
    errors = []
    if fields["version"] != version:
        errors.append(f"{name} declares Version {fields['version']}, not {version}")
    size = os.path.getsize(wheel)
    if size > max_mb * MB:
        errors.append(f"{name} is {_mb(size)} MB, over the {max_mb:g} MB limit")
    if first is not None:
        with open(os.path.join(directory, f"{first}.METADATA"), encoding="utf-8") as f:
            reference = parse_metadata(f.read())
        differences = describe_differences(reference, fields)
        if differences:
            errors.append(
                f"{name} does not declare the same metadata as {first}:\n  "
                + "\n  ".join(differences)
            )
    for error in errors:
        print(f"Error: {error}")
    return 1 if errors else 0


def normalize(requirement: str) -> str:
    """nvidia_nccl_cu12>=2 and nvidia-nccl-cu12 >= 2 are the same requirement"""
    parsed = Requirement(requirement)
    parsed.name = canonicalize_name(parsed.name)
    return str(parsed)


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
    fields["requires_dist"] = [normalize(r) for r in requires_dist(text)]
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


def describe_differences(reference: Dict, fields: Dict) -> List[str]:
    """The compared fields of fields that differ from reference's, Version aside"""
    lines = []
    if fields["requires_python"] != reference["requires_python"]:
        lines.append(
            f"Requires-Python: {reference['requires_python']} -> {fields['requires_python']}"
        )
    old, new = set(reference["classifiers"]), set(fields["classifiers"])
    lines += [f"Classifier + {c}" for c in sorted(new - old)]
    lines += [f"Classifier - {c}" for c in sorted(old - new)]
    lines += [
        f"Requires-Dist {line}"
        for line in diff_requires_dist(
            reference["requires_dist"], fields["requires_dist"]
        )
    ]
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


# PyPI's file size limit is in decimal units (1 GB = 10**9 bytes)
MB = 10**6


def _mb(size: int) -> str:
    return f"{size / MB:.1f}"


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
    if len(diffs) > 1 and len({tuple(d) for d in diffs.values()}) == 1:
        diffs = {", ".join(diffs): next(iter(diffs.values()))}
    for platform, diff in diffs.items():
        lines += [f"{platform}:", "```", *(diff or ["no change"]), "```"]
    return lines


def check(
    directory: str,
    package: str,
    version: str,
    python: str,
    platforms: List[str],
    max_mb: float,
    result: Optional[str] = None,
) -> int:
    sizes: Dict[str, int] = {}
    sizes_file = os.path.join(directory, SIZES)
    if os.path.exists(sizes_file):
        with open(sizes_file, encoding="utf-8") as f:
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
    problems = []
    if not staged:
        problems.append(f"No wheels were recorded in {directory}")
    if len(groups) > 1:
        problems.append("The wheels do not all declare the same metadata")
    versions = sorted({key[0] for key in groups if key[0] != version})
    if versions:
        problems.append(f"Version {', '.join(versions)} declared instead of {version}")
    staged_platforms = {platform_of(wheel) for wheel in staged}
    missing = [p for p in platforms if p not in staged_platforms]
    if missing:
        problems.append(f"No wheel staged for {', '.join(missing)}")
    oversized = sorted(w for w, size in sizes.items() if size > max_mb * MB)
    if oversized:
        problems.append(
            f"Over the {max_mb:g} MB limit: "
            + ", ".join(f"{w} ({_mb(sizes[w])} MB)" for w in oversized)
        )
    valid = not problems
    largest = max(sizes, key=lambda w: sizes[w]) if sizes else None
    headline = f"{len(staged)} wheels, " + (
        f"metadata consistent, largest {_mb(sizes[largest])} MB (limit {max_mb:g} MB)"
        if valid
        else "; ".join(problems)
    )
    if result:
        with open(result, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "valid": valid,
                    "summary": headline,
                    "wheels": len(staged),
                    "problems": problems,
                    "largest": largest,
                    "largest_mb": float(_mb(sizes[largest])) if largest else None,
                    "max_mb": max_mb,
                },
                f,
            )

    summary = [
        f"## {package} {version} staged for PyPI",
        "",
        f"{len(staged)} wheels: "
        + (
            f"valid :white_check_mark: (metadata consistent, every wheel under "
            f"{max_mb:g} MB)"
            if valid
            else "**NOT valid** :x:"
        ),
        "",
        *(f"- {problem}" for problem in problems),
        *([""] if problems else []),
    ]
    for (
        wheel_version,
        requires_python,
        classifiers,
        declared,
    ), wheels in groups.items():
        if len(groups) > 1:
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
            *declared,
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
        if staged:
            summary += compare_with_previous(package, version, staged, sizes, python)
    except Exception as e:  # PyPI being unreachable must not fail staging
        summary.append(f"Could not compare with the previous release: {e}")

    text = "\n".join(summary) + "\n"
    print(text)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(text)
    return 0 if valid else 1


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--dir", required=True, help="Directory of the recorded wheels")
    parser.add_argument(
        "--record", help="Record this wheel before it is uploaded, and exit"
    )
    parser.add_argument("--package", default="torch")
    parser.add_argument("--version", required=True, help="Version staged, e.g. 2.16.0")
    parser.add_argument(
        "--platform",
        action="append",
        default=[],
        help="Platform that must have a wheel, without the glibc or macOS version, "
        "e.g. manylinux_x86_64 or macosx_arm64. Repeat for each platform.",
    )
    parser.add_argument(
        "--max-mb",
        type=float,
        default=MAX_MB,
        help="Largest wheel allowed, in MB (10**6 bytes)",
    )
    parser.add_argument(
        "--result", help="Write the outcome of the check as JSON to this file"
    )
    parser.add_argument(
        "--compare-python",
        default="3.11",
        help="Python whose wheels are compared with the previous minor release",
    )
    args = parser.parse_args()
    if args.record:
        sys.exit(record(args.record, args.dir, args.version, args.max_mb))
    sys.exit(
        check(
            args.dir,
            args.package,
            args.version,
            args.compare_python,
            args.platform,
            args.max_mb,
            args.result,
        )
    )


if __name__ == "__main__":
    main()
