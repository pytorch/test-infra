#!/usr/bin/env python3
"""Build validation jobs from the requested PyTorch release's promoted binaries."""

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from analytics.artifact_expectations import (  # noqa: E402
    libtorch_download_url,
    load_build_matrix,
    promotion_exclusions,
    wheel_builds,
    wheel_index_url,
)
from analytics.nightly_scan import release_target  # noqa: E402
from scripts.generate_binary_build_matrix import (  # noqa: E402
    CPU,
    MACOS_ARM64,
    MACOS_PYTHON_POINT_VERSIONS,
    validation_runner,
)


PLATFORMS = {
    "linux": "Linux x86_64",
    "linux-aarch64": "Linux aarch64",
    "windows": "Windows x86_64",
    MACOS_ARM64: "macOS arm64",
}


def validation_row(
    build: Dict[str, str], platform: str, release: str, installation: str
) -> Dict[str, str]:
    libtorch = build["package_type"] == "libtorch"
    row = {
        **{
            key: build[key]
            for key in (
                "build_name",
                "desired_cuda",
                "gpu_arch_type",
                "gpu_arch_version",
            )
        },
        # aarch64 builds use manywheel but the aarch64 validator uses wheel.
        "package_type": "wheel"
        if platform == "linux-aarch64" and not libtorch
        else build["package_type"],
        "channel": "release",
        "stable_version": release,
        "installation": installation,
        "validation_runner": validation_runner(
            CPU if libtorch else build["gpu_arch_type"], platform
        ),
    }
    if not libtorch:
        python = build["python_version"]
        row["python_version"] = (
            MACOS_PYTHON_POINT_VERSIONS.get(python, python)
            if platform == MACOS_ARM64
            else python
        )
        image = build["container_image"]
        if "/" not in image:
            image = f"pytorch/{image}"
        row["container_image"] = f"{image}:{build['container_image_tag_prefix']}"
    return row


def promotion_matrix(
    matrix: Any, release: str, platform: str, packages: str
) -> Dict[str, List[Dict[str, str]]]:
    excluded = set(promotion_exclusions(release))
    wheels = [
        build
        for build in wheel_builds(matrix, platform, "release")
        if build.get("upload_subfolder", build["desired_cuda"]) not in excluded
    ]
    rows = []
    for package in packages.split(","):
        if package == "wheel":
            jobs = [
                validation_row(
                    build,
                    platform,
                    release,
                    f"pip3 install torch --index-url {wheel_index_url(build, 'release')}",
                )
                for build in wheels
            ]
        elif package == "libtorch":
            jobs = [
                validation_row(
                    build,
                    platform,
                    release,
                    libtorch_download_url(build, platform, release, "release"),
                )
                for build in matrix.generate_libtorch_extraction_configs(
                    platform, wheels
                )
                if build["desired_cuda"] not in excluded
            ]
        else:
            raise ValueError(f"unsupported promotion package {package}")
        if not jobs:
            raise ValueError(
                f"no promoted {package} builds for PyTorch {release} on {platform}"
            )
        rows.extend(jobs)
    return {"include": rows}


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", required=True)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--resolve-target", action="store_true")
    source.add_argument("--pytorch-path", type=Path)
    parser.add_argument("--platform", choices=PLATFORMS)
    parser.add_argument("--packages")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", args.release):
        parser.error("PyTorch version must be X.Y.Z")
    if args.resolve_target:
        target = release_target(args.release)
        if target is None:
            parser.error(f"no PyTorch GA or RC tag for {args.release}")
        print(target["sha"])
    else:
        if not args.platform or not args.packages:
            parser.error("--platform and --packages are required to generate a matrix")
        matrix = load_build_matrix(args.pytorch_path)
        print(
            json.dumps(
                promotion_matrix(matrix, args.release, args.platform, args.packages)
            )
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
