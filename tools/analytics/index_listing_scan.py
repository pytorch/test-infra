#!/usr/bin/env python3
"""Compare planned release artifacts with public indexes; print rows unless --write-to-clickhouse is set."""

import argparse
import json
import os
import re
import subprocess
import sys
from collections import Counter
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import unquote, urlsplit


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from analytics.artifact_expectations import (  # noqa: E402
    built_libtorch_expectations,
    docker_expectations,
    libtorch_expectations,
    load_build_matrix,
    promotion_exclusions,
    pypi_expectations,
    pypi_publication_cuda,
    wheel_expectations,
)
from analytics.artifact_listing import (  # noqa: E402
    ArtifactKey,
    docker_key,
    ExpectedArtifact,
    libtorch_key,
    ListedArtifact,
    PublishedFile,
    pypi_files,
    reconcile,
    unrecognized_key,
    wheel_key,
)
from analytics.artifact_sources import (  # noqa: E402
    docker_files,
    download_libtorch,
    download_wheels,
    pypi_cuda,
    read_json,
    wheel_accelerator,
)
from dev_discuss_scan import github_get  # noqa: E402
from github_analyze import (  # noqa: E402
    insert_clickhouse_rows,
    workflow_run_info,
    write_step_summary,
)
from nightly_scan import latest_rc, rc_runs  # noqa: E402
from torchci.release_portal_config import load_resolved, RELEASES_DIR  # noqa: E402


VERSION = re.compile(r"\d+\.\d+\.\d+")
REPO = "pytorch/pytorch"


def release_target(release: str) -> Optional[Dict[str, str]]:
    ref = github_get(f"repos/{REPO}/git/ref/tags/v{release}", allow_404=True)
    if ref:
        obj = ref["object"]
        while obj["type"] == "tag":
            obj = github_get(f"repos/{REPO}/git/tags/{obj['sha']}")["object"]
        return {"release": release, "ref": f"v{release}", "sha": obj["sha"], "rc": ""}
    candidate = latest_rc(REPO, release)
    if candidate is None:
        return None
    rc, tag, sha = candidate
    return {"release": release, "ref": tag, "sha": sha, "rc": rc}


def scan_targets() -> List[Dict[str, str]]:
    """Configured open milestones, including GA releases still finishing publication."""
    milestones = github_get(f"repos/{REPO}/milestones?state=open&per_page=100")
    releases = {milestone["title"] for milestone in milestones}
    targets = []
    for path in sorted(RELEASES_DIR.glob("*.yml")):
        if path.stem in releases:
            target = release_target(path.stem)
            if target:
                targets.append(target)
    return targets


def previous_release(release: str) -> Optional[str]:
    before = tuple(map(int, release.split(".")))
    versions = []
    for item in github_get(f"repos/{REPO}/releases?per_page=100"):
        version = item["tag_name"].removeprefix("v")
        if (
            not item.get("draft")
            and not item.get("prerelease")
            and VERSION.fullmatch(version)
        ):
            if tuple(map(int, version.split("."))) < before:
                versions.append(version)
    if not versions:
        return None
    return max(versions, key=lambda version: tuple(map(int, version.split("."))))


def timestamp(value: str) -> datetime:
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError(f"timestamp has no timezone: {value}")
    return result


def rc_started_at(target: Dict[str, str]) -> Optional[datetime]:
    runs = rc_runs(REPO, target["ref"], target["sha"])
    if not runs or any(run.get("conclusion") != "success" for run in runs):
        return None
    return min(timestamp(run["created_at"]) for run in runs)


def observed_wheels(
    files: List[PublishedFile], release: str, source: str, cuda: str = "cpu"
) -> List[ListedArtifact]:
    observed = []
    for file in files:
        if not file.filename.endswith(".whl"):
            continue
        key = wheel_key(
            file.filename, wheel_accelerator(file, cuda), release
        ) or unrecognized_key(file, "wheel", "torch", source)
        observed.append(
            ListedArtifact(
                replace(key, source=source),
                file.url,
                file.size_bytes,
                file.uploaded_at,
                200,
            )
        )
    return observed


def observed_libtorch(files: List[PublishedFile], release: str) -> List[ListedArtifact]:
    observed = []
    for file in files:
        path = unquote(urlsplit(file.url).path).split("/")
        index = path.index("libtorch") + 1
        accelerator = path[index + 1] if path[index] == "test" else path[index]
        key = libtorch_key(file.filename, accelerator, release)
        if key is None:
            raise ValueError(f"unsupported libtorch filename: {file.filename}")
        observed.append(
            ListedArtifact(key, file.url, file.size_bytes, file.uploaded_at, 200)
        )
    return observed


def observed_docker(files: List[PublishedFile], release: str) -> List[ListedArtifact]:
    observed = []
    for file in files:
        key = docker_key(file, release) or unrecognized_key(
            file, "docker", "pytorch", "dockerhub"
        )
        observed.append(
            ListedArtifact(key, file.url, file.size_bytes, file.uploaded_at, 200)
        )
    return observed


def collect_step(
    release: str,
    step: Dict[str, Any],
    matrix: Any,
    published: Dict[str, Any],
) -> Tuple[List[ExpectedArtifact], List[ListedArtifact], List[str]]:
    check = step["check"]
    channel, source = check["channel"], check["index"]
    warnings: List[str] = []
    excluded = promotion_exclusions(release) if channel == "release" else []
    libraries = []
    all_libraries = []
    if source == "dockerhub" or "libtorch" in check["package_types"]:
        built = {
            artifact.key: artifact
            for artifact in built_libtorch_expectations(matrix, release, channel)
        }
        advertised = {
            artifact.key: artifact
            for artifact in libtorch_expectations(published, release, channel)
        }
        if channel == "test" and advertised.keys() - built.keys():
            raise ValueError(
                "installation-selector inputs include artifacts absent from this RC's build matrix; leaving prior observations unchanged"
            )
        built.update(advertised)
        all_libraries = list(built.values())
        libraries = [
            artifact
            for artifact in all_libraries
            if artifact.key.accelerator not in excluded
        ]
    if source == "dockerhub":
        expected = docker_expectations(matrix, libraries, release)
        return expected, observed_docker(docker_files(release), release), warnings

    expected = []
    observed = []
    if "wheel" in check["package_types"]:
        wheels = [
            artifact
            for artifact in wheel_expectations(matrix, channel)
            if artifact.key.accelerator not in excluded
        ]
        linux_cuda = {
            artifact.key.accelerator
            for artifact in wheels
            if artifact.key.os == "linux"
            and artifact.key.arch == "x86_64"
            and artifact.key.accelerator.startswith("cu")
        }
        windows_cuda = {
            artifact.key.accelerator
            for artifact in wheels
            if artifact.key.os == "windows"
            and artifact.key.accelerator.startswith("cu")
        }
        if linux_cuda != windows_cuda:
            warnings.append(
                f"Linux/Windows CUDA matrix mismatch: {sorted(linux_cuda)} / {sorted(windows_cuda)}"
            )
        if source == "pypi":
            cuda = pypi_publication_cuda(published, release)
            expected += pypi_expectations(wheels, release, cuda)
            payload = read_json(f"https://pypi.org/pypi/torch/{release}/json")
            actual_cuda = pypi_cuda(payload)
            files = pypi_files(payload) if payload else []
            if any("linux" in file.filename for file in files) and actual_cuda is None:
                raise ValueError(
                    "PyPI metadata does not identify the published Linux CUDA variant"
                )
            observed += observed_wheels(files, release, source, actual_cuda or "cpu")
        else:
            expected += wheels
            files, listing_warnings = download_wheels(release, channel)
            observed += observed_wheels(files, release, source)
            warnings += listing_warnings
    if "libtorch" in check["package_types"]:
        directories = {
            artifact.url.rsplit("/", 1)[0] + "/": artifact.key.accelerator
            for artifact in all_libraries
        }
        files, listing_warnings = download_libtorch(
            release, libraries, directories=directories
        )
        expected += libraries
        observed += observed_libtorch(files, release)
        warnings += listing_warnings
    return expected, observed, warnings


def baseline_sizes(
    release: Optional[str],
    step: Dict[str, Any],
    expected: List[ExpectedArtifact],
) -> Dict[ArtifactKey, int]:
    if release is None:
        return {}
    source = step["check"]["index"]
    observed = []
    if source == "dockerhub":
        observed = observed_docker(docker_files(release), release)
    elif source == "pypi":
        payload = read_json(f"https://pypi.org/pypi/torch/{release}/json")
        cuda = pypi_cuda(payload)
        files = pypi_files(payload) if payload else []
        # Linux cannot be matched to a CUDA coordinate without dependency evidence.
        if cuda is None:
            files = [file for file in files if "linux" not in file.filename]
        observed = observed_wheels(files, release, source, cuda or "cpu")
    else:
        if "wheel" in step["check"]["package_types"]:
            files, _ = download_wheels(release, "release")
            observed += observed_wheels(files, release, source)
        libraries = []
        for artifact in expected:
            if artifact.key.package_type == "libtorch":
                url = artifact.url.replace("/libtorch/test/", "/libtorch/")
                url = re.sub(r"-\d+\.\d+\.\d+(?=%2[Bb]|\+|\.zip)", "-" + release, url)
                libraries.append(ExpectedArtifact(artifact.key, url))
        if libraries:
            files, _ = download_libtorch(release, libraries)
            observed += observed_libtorch(files, release)
    return {
        artifact.key: artifact.size_bytes
        for artifact in observed
        if artifact.size_bytes is not None
    }


def observation_rows(
    release: str,
    rc: str,
    step: Dict[str, Any],
    expected: List[ExpectedArtifact],
    observed: List[ListedArtifact],
    previous_sizes: Dict[ArtifactKey, int],
    details: Dict[str, Any],
    started_at: Optional[datetime] = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    if rc:
        if started_at is None or any(
            artifact.uploaded_at is None or timestamp(artifact.uploaded_at) < started_at
            for artifact in observed
        ):
            raise ValueError(
                "some test artifacts cannot be attributed to the current RC by upload time; leaving prior observations unchanged"
            )
    artifacts = reconcile(expected, observed, previous_sizes)
    counts = Counter(str(artifact["verdict"]) for artifact in artifacts)
    unavailable = sum(
        artifact["size_bytes"] is not None and artifact["vs_previous_pct"] is None
        for artifact in artifacts
    )
    details = {
        **details,
        "counts": dict(counts),
        "size_comparison_unavailable": unavailable,
    }
    if started_at is not None:
        details["rc_evidence"] = {
            "method": "successful_builds_and_upload_time",
            "started_at": started_at.isoformat(),
        }
    run_id, run_url = workflow_run_info()
    observed_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    common = {
        "release": release,
        "rc": rc,
        "run_id": run_id,
        "run_url": run_url,
        "observed_at": observed_at,
    }
    rows = [
        {**artifact, **common, "channel": step["check"]["channel"]}
        for artifact in artifacts
    ]
    for row in rows:
        if row["package_type"] == "libtorch" and row["verdict"] == "missing":
            row["http_status"] = 404
    evidence = f"{len(expected) - counts['missing']}/{len(expected)} expected present; {counts['missing']} missing; {counts['size_anomalous']} size anomalies; {counts['unexpected']} unexpected; {unavailable} size comparisons unavailable"
    event = {
        **common,
        "step_id": step["id"],
        "status": "todo" if counts["missing"] else "done",
        "blocking": 0,
        "evidence_text": evidence,
        "evidence_url": f"https://hud.pytorch.org/release/{release}/artifacts?channel={step['check']['channel']}"
        + (f"&rc={rc}" if rc else ""),
        "check_type": "index_listing",
        "source": "collector",
        "config_sha": os.environ.get("GITHUB_SHA", "0" * 40),
        "details": json.dumps(details),
    }
    return rows, event


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--list-targets",
        action="store_true",
        help="print daily workflow targets as JSON",
    )
    parser.add_argument(
        "--release", help="release X.Y.Z; may be a shipped release for a dry run"
    )
    parser.add_argument(
        "--pytorch-path", type=Path, help="PyTorch checkout at the release/RC tag"
    )
    parser.add_argument("--write-to-clickhouse", action="store_true")
    args = parser.parse_args(argv)
    if args.list_targets:
        print(json.dumps(scan_targets()))
        return 0
    if not args.release or not VERSION.fullmatch(args.release) or not args.pytorch_path:
        parser.error("--release X.Y.Z and --pytorch-path are required")
    target = release_target(args.release)
    if target is None:
        print(f"{args.release}: no RC or GA tag; no publication checks yet")
        return 0
    sha = subprocess.check_output(
        ["git", "-C", str(args.pytorch_path), "rev-parse", "HEAD"], text=True
    ).strip()
    if sha != target["sha"]:
        raise ValueError(
            f"PyTorch checkout must be at {target['ref']} ({target['sha']}), found {sha}"
        )
    config = load_resolved(args.release)
    matrix = load_build_matrix(args.pytorch_path)
    published = json.loads(
        (
            Path(__file__).resolve().parents[1] / "quick_start/published_versions.json"
        ).read_text()
    )
    previous = previous_release(args.release)
    events = []
    ok = True
    for step in config["steps"]:
        check = step["check"]
        if check["type"] != "index_listing" or step.get("informational"):
            continue
        if (check["channel"] == "test") != bool(target["rc"]):
            continue
        try:
            started = rc_started_at(target) if target["rc"] else None
            if target["rc"] and started is None:
                print(
                    f"::warning::{args.release}: current RC binary workflows have not all succeeded; leaving prior observations unchanged"
                )
                continue
            expected, observed, warnings = collect_step(
                args.release, step, matrix, published
            )
            for warning in warnings:
                print(f"::warning::{warning}")
            if started is not None and any(
                artifact.uploaded_at is None
                or timestamp(artifact.uploaded_at) < started
                for artifact in observed
            ):
                print(
                    f"::warning::{args.release}: upload times cannot establish the current RC; leaving prior observations unchanged"
                )
                continue
            try:
                sizes = baseline_sizes(previous, step, expected)
            except Exception as error:
                sizes = {}
                warning = f"previous-release size comparison unavailable: {error}"
                warnings.append(warning)
                print(f"::warning::{warning}")
            rows, event = observation_rows(
                args.release,
                target["rc"],
                step,
                expected,
                observed,
                sizes,
                {"matrix_sha": sha, "previous_release": previous, "warnings": warnings},
                started,
            )
            if any(row["verdict"] in ("unexpected", "size_anomalous") for row in rows):
                print(
                    f"::warning::{args.release} step {step['id']}: {event['evidence_text']}"
                )
            print(
                json.dumps({"table": "misc.release_artifact_observation", "rows": rows})
            )
            print(json.dumps({"table": "misc.release_event", "rows": [event]}))
            if args.write_to_clickhouse:
                if rows:
                    insert_clickhouse_rows("misc.release_artifact_observation", rows)
                insert_clickhouse_rows("misc.release_event", [event])
            events.append(event)
        except Exception as error:
            print(f"::warning::{args.release} step {step['id']}: {error}")
            ok = False
    write_step_summary("Artifact index checks", events, args.write_to_clickhouse)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
