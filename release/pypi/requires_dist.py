#!/usr/bin/env python3

"""
Give the torch wheels staged for PyPI the same Requires-Dist.

uv, Poetry and PDM apply one wheel's dependencies to every wheel of a version, so
the wheels of one PyPI release must declare the same requirements. The builds don't
do that on their own:

- Linux CUDA wheels declare the "linux" and the "windows" lists of
  PYTORCH_EXTRA_INSTALL_REQUIREMENTS, but the Windows wheel on PyPI is a CPU build,
  so the Windows CUDA packages must not be declared there.
- The Windows CPU wheel declares no platform requirements at all.
- The macOS wheels declare the "linux" list. Up to release/2.16 they repeat the
  triton requirement a different number of times in each wheel
  (pytorch/pytorch#208654). Once every build declares only the requirements of its
  own variant, they will declare none, like Windows.

The platform requirements every wheel gets are the "linux" list of
PYTORCH_EXTRA_INSTALL_REQUIREMENTS[CUDA_STABLE] plus the triton requirement that
.ci/pytorch/binary_populate_env.sh appends, read from the pytorch release branch.
Their markers keep them to Linux, so they install nothing on Windows or macOS.

Usage, printing the platform requirements of a release branch one per line:
$ python requires_dist.py --branch release/2.16
"""

import argparse
import ast
import re
import sys
import urllib.request

from packaging.requirements import Requirement


RAW_URL = "https://raw.githubusercontent.com/pytorch/pytorch/{branch}/{path}"
MATRIX_PATH = ".github/scripts/generate_binary_build_matrix.py"
TRITON_VERSION_PATH = ".ci/docker/triton_version.txt"
POPULATE_ENV_PATH = ".ci/pytorch/binary_populate_env.sh"


def split_requirements(requirements: str) -> list[str]:
    """PYTORCH_EXTRA_INSTALL_REQUIREMENTS separates requirements with |"""
    return [r.strip() for r in requirements.split("|") if r.strip()]


def _top_level_value(module: ast.Module, name: str) -> ast.expr:
    for node in module.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == name for t in node.targets
        ):
            return node.value
    raise ValueError(f"{name} is not assigned at the top level of {MATRIX_PATH}")


def _dict_entry(node: ast.expr, key: str):
    """The literal value of one entry; other entries (ROCm, XPU) need not be literals"""
    if isinstance(node, ast.Dict):
        for k, v in zip(node.keys, node.values):
            if isinstance(k, ast.Constant) and k.value == key:
                return ast.literal_eval(v)
    raise ValueError(f"PYTORCH_EXTRA_INSTALL_REQUIREMENTS has no {key!r} entry")


def platform_requirements(
    matrix_source: str, triton_version: str, populate_env_source: str
) -> list[str]:
    """The "linux" list of PYTORCH_EXTRA_INSTALL_REQUIREMENTS[CUDA_STABLE], then the
    triton requirement. Parsed, not executed."""
    module = ast.parse(matrix_source)
    cuda_stable = ast.literal_eval(_top_level_value(module, "CUDA_STABLE"))
    table = _top_level_value(module, "PYTORCH_EXTRA_INSTALL_REQUIREMENTS")
    requirements = split_requirements(_dict_entry(table, cuda_stable)["linux"])

    match = re.search(r'^TRITON_CONSTRAINT="([^"]+)"', populate_env_source, re.M)
    if not match:
        raise ValueError(f"TRITON_CONSTRAINT is not set in {POPULATE_ENV_PATH}")
    requirements.append(f"triton~={triton_version.strip()}; {match.group(1)}")
    return requirements


def _fetch(branch: str, path: str) -> str:
    url = RAW_URL.format(branch=branch, path=path)
    with urllib.request.urlopen(url, timeout=60) as response:
        return response.read().decode()


def fetch_platform_requirements(branch: str) -> list[str]:
    return platform_requirements(
        _fetch(branch, MATRIX_PATH),
        _fetch(branch, TRITON_VERSION_PATH),
        _fetch(branch, POPULATE_ENV_PATH),
    )


def _is_platform_requirement(requirement: Requirement) -> bool:
    """Has a marker, and the marker is not an extra"""
    return requirement.marker is not None and "extra" not in str(requirement.marker)


def _is_windows_requirement(requirement: Requirement) -> bool:
    return 'platform_system == "Windows"' in str(requirement.marker)


def uniform_requires_dist(metadata: str, platform_reqs: list[str]) -> str:
    """Replace the platform requirements of a wheel's METADATA with platform_reqs.

    Requirements with no marker and the extras are kept. A wheel that already
    declares Linux platform requirements (a Linux CUDA wheel, or a macOS wheel built
    with that list) must declare exactly platform_reqs, apart from the Windows CUDA
    ones and from repeats, so a version mismatch between the build and the release
    branch fails here instead of being papered over.
    """
    wanted = [str(Requirement(r)) for r in platform_reqs]
    header, sep, body = metadata.partition("\n\n")

    kept: list[str] = []
    insert_at = None
    found: list[str] = []
    for line in header.split("\n"):
        if line.startswith("Requires-Dist:"):
            requirement = Requirement(line.split(":", 1)[1].strip())
            if _is_platform_requirement(requirement):
                if not _is_windows_requirement(requirement):
                    found.append(str(requirement))
                continue
            if requirement.marker is None:
                insert_at = len(kept) + 1
        kept.append(line)

    if found and set(found) != set(wanted):
        raise ValueError(
            "The wheel's Linux requirements differ from the release branch's:\n"
            f"  wheel:  {sorted(set(found))}\n"
            f"  branch: {sorted(set(wanted))}"
        )
    if insert_at is None:
        raise ValueError("No Requires-Dist without a marker to place the others after")

    lines = (
        kept[:insert_at] + [f"Requires-Dist: {r}" for r in wanted] + kept[insert_at:]
    )
    return "\n".join(lines) + sep + body


def requires_dist(metadata: str) -> list[str]:
    """The Requires-Dist values of a METADATA, in order"""
    header = metadata.partition("\n\n")[0]
    return [
        line.split(":", 1)[1].strip()
        for line in header.split("\n")
        if line.startswith("Requires-Dist:")
    ]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--branch", required=True, help="pytorch release branch, e.g. release/2.16"
    )
    args = parser.parse_args()
    for requirement in fetch_platform_requirements(args.branch):
        print(requirement)


if __name__ == "__main__":
    sys.exit(main())
