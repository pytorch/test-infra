"""Expected torch artifacts from the release build matrix and publishing inputs."""

import importlib.util
import json
import re
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import unquote, urlsplit

from analytics.artifact_listing import (
    ArtifactKey,
    docker_key,
    ExpectedArtifact,
    libtorch_key,
    PublishedFile,
    PYPI_WARNING_SIZE_BYTES,
)
from scripts import generate_binary_build_matrix as install_matrix


PLATFORMS = {
    "linux": ("linux", "x86_64"),
    "linux-aarch64": ("linux", "aarch64"),
    "linux-s390x": ("linux", "s390x"),
    "windows": ("windows", "x86_64"),
    "windows-arm64": ("windows", "arm64"),
    "macos-arm64": ("macos", "arm64"),
}


def load_build_matrix(pytorch_path: Path) -> Any:
    """Load the existing generator in a checkout at the release/RC commit.

    Its consistency checks read other files in that checkout, so a standalone
    copy of the generator is insufficient.
    """
    path = pytorch_path / ".github/scripts/generate_binary_build_matrix.py"
    spec = importlib.util.spec_from_file_location("release_artifact_matrix", path)
    if spec is None or spec.loader is None:
        raise ValueError(f"cannot load build matrix at {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def wheel_expectations(matrix: Any, channel: str) -> List[ExpectedArtifact]:
    """The complete planned torch wheel set, including builds that failed."""
    base = "https://download.pytorch.org/whl"
    if channel != "release":
        base += f"/{channel}"
    expected = []
    for platform, (os_name, arch) in PLATFORMS.items():
        for build in matrix.generate_wheels_matrix(platform):
            # linux_binary_build_workflow.yml.j2 disables the preview lane on tags.
            if channel != "nightly" and build.get("gpu_arch_version") == "preview":
                continue
            accelerator = build["desired_cuda"]
            folder = build.get("upload_subfolder", accelerator)
            expected.append(
                ExpectedArtifact(
                    ArtifactKey(
                        "wheel",
                        "torch",
                        accelerator,
                        build["python_version"],
                        os_name,
                        arch,
                    ),
                    f"{base}/{folder}/torch/",
                )
            )
    return expected


def pypi_expectations(
    wheels: List[ExpectedArtifact], release: str, cuda: str
) -> List[ExpectedArtifact]:
    """Apply release-stage-pypi.yml's torch platform/accelerator selection."""
    expected = [
        ExpectedArtifact(
            replace(artifact.key, source="pypi"),
            f"https://pypi.org/pypi/torch/{release}/json",
            PYPI_WARNING_SIZE_BYTES,
        )
        for artifact in wheels
        if (
            artifact.key.os == "linux"
            and artifact.key.arch in ("x86_64", "aarch64")
            and artifact.key.accelerator == cuda
        )
        or (
            artifact.key.os == "windows"
            and artifact.key.arch == "x86_64"
            and artifact.key.accelerator == "cpu"
        )
        or (artifact.key.os == "macos" and artifact.key.accelerator == "cpu")
    ]
    linux_arches = {
        artifact.key.arch
        for artifact in wheels
        if artifact.key.os == "linux" and artifact.key.arch in ("x86_64", "aarch64")
    }
    if linux_arches != {
        artifact.key.arch for artifact in expected if artifact.key.os == "linux"
    }:
        raise ValueError(
            f"PyPI CUDA selection {cuda} is absent from part of the release matrix"
        )
    return expected


def selector_entry(published: Dict[str, Any], release: str) -> Optional[Dict[str, Any]]:
    return published["versions"].get(release) or published["versions"].get(
        release.rsplit(".", 1)[0] + ".0"
    )


def pypi_publication_cuda(published: Dict[str, Any], release: str) -> str:
    """Keep archived releases tied to their advertised default PyPI wheel."""
    entry = selector_entry(published, release)
    if entry is not None:
        linux = entry["linux"]
        accelerators = set()
        for option, value in linux["pip"].items():
            command = value.get("command", "")
            if not option.startswith("cuda") or not command or "https://" in command:
                continue
            for url in linux["libtorch"][option]["versions"].values():
                match = re.search(r"/libtorch/(cu\d+)/", url)
                if match:
                    accelerators.add(match.group(1))
        if len(accelerators) != 1:
            raise ValueError(f"no unique archived PyPI CUDA selection for {release}")
        return accelerators.pop()
    if release == install_matrix.CURRENT_CANDIDATE_VERSION:
        channel = "test"
    elif release == install_matrix.CURRENT_STABLE_VERSION:
        channel = "release"
    else:
        raise ValueError(f"no PyPI publication inputs for {release}")
    return "cu" + install_matrix.STABLE_CUDA_VERSIONS[channel].replace(".", "")


def libtorch_expectations(
    published: Dict[str, Any], release: str, channel: str
) -> List[ExpectedArtifact]:
    """Check the libtorch options advertised by the installation selector.

    Published releases use their archived selector entry. A candidate uses the
    same generator as the selector, with its explicit test-channel inputs.
    """
    entry = selector_entry(published, release)
    expected: Dict[ArtifactKey, ExpectedArtifact] = {}
    if entry is not None:
        for packages in entry.values():
            for option in packages.get("libtorch", {}).values():
                for url in (option.get("versions") or {}).values():
                    path = unquote(urlsplit(url).path)
                    filename = path.rsplit("/", 1)[-1]
                    match = re.search(r"-(\d+\.\d+\.\d+)(?:\+[^/]+)?\.zip$", filename)
                    if match is None:
                        raise ValueError(f"unrecognized selector libtorch URL: {url}")
                    url = url.replace(match.group(1), release)
                    if channel == "test":
                        url = url.replace("/libtorch/", "/libtorch/test/", 1)
                    accelerator = path.split("/")[2]
                    key = libtorch_key(
                        filename.replace(match.group(1), release), accelerator, release
                    )
                    if key is None:
                        raise ValueError(f"unrecognized selector libtorch URL: {url}")
                    if key in expected and expected[key].url != url:
                        raise ValueError(
                            f"ambiguous installation-selector artifact: {key}"
                        )
                    expected[key] = ExpectedArtifact(key, url)
        return list(expected.values())

    if release == install_matrix.CURRENT_CANDIDATE_VERSION:
        input_channel = "test"
    elif release == install_matrix.CURRENT_STABLE_VERSION:
        input_channel = "release"
    else:
        raise ValueError(
            f"no installation-selector inputs for libtorch {release} {channel}"
        )
    for platform in ("linux", "windows", "macos-arm64"):
        builds = install_matrix.generate_build_matrix(
            "libtorch",
            platform,
            input_channel,
            "enable",
            "enable",
            "enable",
            "disable",
            "false",
            "false",
            "disable",
            getting_started="true",
        )["include"]
        for build in builds:
            url = build["installation"]
            if input_channel == "test" and channel == "release":
                url = url.replace("/libtorch/test/", "/libtorch/", 1)
            elif input_channel == "release" and channel == "test":
                url = url.replace("/libtorch/", "/libtorch/test/", 1)
            key = libtorch_key(
                unquote(urlsplit(url).path.rsplit("/", 1)[-1]),
                build["desired_cuda"],
                release,
            )
            if key is None:
                raise ValueError(f"unrecognized generated libtorch URL: {url}")
            expected[key] = ExpectedArtifact(key, url)
    return list(expected.values())


def docker_expectations(release: str) -> List[ExpectedArtifact]:
    """Use the Docker Hub promotion matrix, which skips its CPU image."""
    promoted = install_matrix.CURRENT_STABLE_VERSION
    if release.rsplit(".", 1)[0] != promoted.rsplit(".", 1)[0]:
        raise ValueError(
            f"Docker Hub promotion matrix is for {promoted}, not {release}"
        )
    script = (
        Path(__file__).resolve().parents[1]
        / "scripts/generate_docker_release_matrix.py"
    )
    rows = json.loads(
        subprocess.check_output(
            [
                sys.executable,
                str(script),
                "--channel",
                "release",
                "--generate_dockerhub_images",
                "true",
            ],
            text=True,
        )
    )["include"]
    expected = []
    prefix = f"pytorch/pytorch:{promoted}-"
    architectures = {"amd64": "x86_64", "arm64": "aarch64"}
    for row in rows:
        # release-docker.yml skips CPU rows before pulling or pushing to Docker Hub.
        if row["cuda"] == "cpu":
            continue
        if not row["docker"].startswith(prefix):
            raise ValueError(f"unexpected Docker Hub promotion tag: {row['docker']}")
        os_name, architecture = row["platform"].split("/", 1)
        if os_name != "linux" or architecture not in architectures:
            raise ValueError(f"unsupported Docker Hub platform: {row['platform']}")
        name = f"{release}-{row['docker'][len(prefix) :]}"
        url = f"https://hub.docker.com/r/pytorch/pytorch/tags?name={name}"
        key = docker_key(
            PublishedFile(name, url, None, None, os_name, architectures[architecture]),
            release,
        )
        if key is None:
            raise ValueError(f"unrecognized Docker tag {name}")
        expected.append(ExpectedArtifact(key, url))
    return expected


def ghcr_docker_expectations(
    release: str, channel: str = "test"
) -> List[ExpectedArtifact]:
    """Use test-infra's Docker matrix for a public GHCR package.

    The test channel is the RC images in pytorch-test, which docker-release.yml
    pushes on each RC tag. The release channel is the GA images in pytorch,
    which it pushes on the GA tag and release-docker.yml copies to Docker Hub.
    """
    if channel == "test":
        version = install_matrix.CURRENT_CANDIDATE_VERSION
        if release != version:
            raise ValueError(f"GHCR RC Docker matrix is for {version}, not {release}")
        package = "pytorch-test"
    elif channel == "release":
        version = install_matrix.CURRENT_STABLE_VERSION
        if release.rsplit(".", 1)[0] != version.rsplit(".", 1)[0]:
            raise ValueError(
                f"GHCR release Docker matrix is for {version}, not {release}"
            )
        package = "pytorch"
    else:
        raise ValueError(f"no GHCR Docker matrix for channel {channel}")
    script = (
        Path(__file__).resolve().parents[1]
        / "scripts/generate_docker_release_matrix.py"
    )
    rows = json.loads(
        subprocess.check_output(
            [sys.executable, str(script), "--channel", channel], text=True
        )
    )["include"]
    expected = []
    prefix = f"ghcr.io/pytorch/{package}:{version}-"
    architectures = {"amd64": "x86_64", "arm64": "aarch64"}
    package_url = (
        f"https://github.com/orgs/pytorch/packages/container/package/{package}"
    )
    for row in rows:
        if not row["docker"].startswith(prefix):
            raise ValueError(f"unexpected GHCR {channel} Docker tag: {row['docker']}")
        os_name, architecture = row["platform"].split("/", 1)
        if os_name != "linux" or architecture not in architectures:
            raise ValueError(f"unsupported GHCR platform: {row['platform']}")
        name = f"{release}-{row['docker'][len(prefix) :]}"
        key = docker_key(
            PublishedFile(
                name,
                package_url,
                None,
                None,
                os_name,
                architectures[architecture],
            ),
            release,
            source="ghcr",
        )
        if key is None:
            raise ValueError(f"unrecognized GHCR Docker tag {name}")
        expected.append(ExpectedArtifact(key, package_url))
    return expected


def promotion_exclusions(release: str) -> List[str]:
    """Use the same release_package_vars function as the promotion workflow."""
    script = Path(__file__).resolve().parents[2] / "release/release_versions.sh"
    result = subprocess.check_output(
        [
            "bash",
            "-c",
            'source "$1"; release_package_vars torch; printf "%s\\n%s\\n" "${!version}" "${skip_targets}"',
            "release-artifact-policy",
            str(script),
        ],
        text=True,
    ).splitlines()
    version, excluded = result[0], result[1] if len(result) > 1 else ""
    return (
        excluded.split(",")
        if version.rsplit(".", 1)[0] == release.rsplit(".", 1)[0] and excluded
        else []
    )


def built_libtorch_expectations(
    matrix: Any, release: str, channel: str
) -> List[ExpectedArtifact]:
    """Recognize planned extraction builds in addition to advertised selector links."""
    expected = []
    base = "https://download.pytorch.org/libtorch" + (
        "/test" if channel == "test" else ""
    )
    for platform in ("linux", "windows", "windows-arm64", "macos-arm64"):
        wheels = matrix.generate_wheels_matrix(platform)
        for build in matrix.generate_libtorch_extraction_configs(platform, wheels):
            if build.get("gpu_arch_version") == "preview":
                continue
            accelerator = build["desired_cuda"]
            variant = build["libtorch_variant"]
            if platform == "macos-arm64":
                filename = f"libtorch-macos-arm64-{release}.zip"
            else:
                prefix = (
                    "libtorch-win-arm64"
                    if platform == "windows-arm64"
                    else "libtorch-win"
                    if platform == "windows"
                    else "libtorch"
                )
                filename = f"{prefix}-{variant}-{release}%2B{accelerator}.zip"
            key = libtorch_key(unquote(filename), accelerator, release)
            if key is None:
                raise ValueError(f"unsupported libtorch build: {build}")
            expected.append(ExpectedArtifact(key, f"{base}/{accelerator}/{filename}"))
    return expected
