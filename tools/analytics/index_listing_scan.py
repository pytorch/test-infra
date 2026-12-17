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
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import unquote, urlsplit


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from analytics.artifact_expectations import (  # noqa: E402
    built_libtorch_expectations,
    docker_expectations,
    ghcr_docker_expectations,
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
    PYPI_WARNING_SIZE_BYTES,
    reconcile,
    unrecognized_key,
    wheel_key,
)
from analytics.artifact_sources import (  # noqa: E402
    docker_files,
    download_libtorch,
    download_wheels,
    ghcr_docker_files,
    pypi_cuda,
    read_json,
    wheel_accelerator,
)
from dev_discuss_scan import github_get  # noqa: E402
from github_analyze import (  # noqa: E402
    insert_clickhouse_rows,
    release_outcome,
    release_step_events,
    workflow_run_info,
    write_step_summary,
)
from nightly_scan import (  # noqa: E402
    BINARY_WORKFLOW,
    latest_rc,
    rc_runs,
    run_started_at,
)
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


def open_release_milestones() -> Set[str]:
    releases: Set[str] = set()
    page = 1
    while True:
        milestones = github_get(
            f"repos/{REPO}/milestones?state=open&per_page=100&page={page}"
        )
        releases.update(milestone["title"] for milestone in milestones)
        if len(milestones) < 100:
            return releases
        page += 1


def index_steps(config: Dict[str, Any], rc: str) -> List[Dict[str, Any]]:
    channel = "test" if rc else "release"
    return [
        step
        for step in config["steps"]
        if not step.get("informational")
        and step["check"]["type"] == "index_listing"
        and step["check"]["channel"] == channel
        and (rc or step.get("window", {}).get("closes") != "ga")
    ]


def listing_is_complete(step: Dict[str, Any], event: Dict[str, Any]) -> bool:
    if event.get("status") != "done":
        return False
    if not step["check"].get("require_sha256"):
        return True
    details = json.loads(event.get("details") or "{}")
    return isinstance(details, dict) and details.get("missing_artifacts") == 0


def collection_stop_reason(
    target: Dict[str, str], milestones: Set[str]
) -> Optional[str]:
    release = target["release"]
    if release not in milestones:
        return "release milestone is closed or missing"
    # PR/local discovery can run without database credentials. A writing run
    # requires credentials and rechecks this guard before collecting anything.
    if not os.environ.get("CLICKHOUSE_ENDPOINT"):
        return None
    config = load_resolved(release)
    events = release_step_events(release)
    states = {key: event["status"] for key, event in events.items()}
    if release_outcome(config, states) == "Cancelled":
        return "release is cancelled"
    final_steps = index_steps(config, "")
    # The portal's Released status alone is insufficient: publication is after GA.
    if (
        not target["rc"]
        and final_steps
        and all(
            listing_is_complete(step, events.get((step["id"], ""), {}))
            for step in final_steps
        )
    ):
        return "final artifact publication is complete"
    return None


def scan_targets() -> List[Dict[str, str]]:
    """Open configured releases whose artifact publication is not complete."""
    releases = open_release_milestones()
    targets = []
    for path in sorted(RELEASES_DIR.glob("*.yml")):
        if path.stem in releases:
            target = release_target(path.stem)
            if target:
                reason = collection_stop_reason(target, releases)
                if reason:
                    print(f"{path.stem}: {reason}; not scanned", file=sys.stderr)
                else:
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


def rc_workflow_evidence(
    target: Dict[str, str], pytorch_path: Path
) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    """Return successful RC provenance or linked reasons attribution is unsafe."""
    required = {
        path.relative_to(pytorch_path).as_posix()
        for path in (pytorch_path / ".github/workflows").glob("*.yml")
        if BINARY_WORKFLOW.fullmatch(path.relative_to(pytorch_path).as_posix())
    }
    if not required:
        raise ValueError(
            "pinned checkout does not define the required RC binary workflows"
        )
    runs = rc_runs(REPO, target["ref"], target["sha"])
    latest = {
        run["path"]: run
        for run in sorted(runs, key=lambda run: (run_started_at(run), run["id"]))
    }
    problems = []
    for path in sorted(required):
        run = latest.get(path)
        if run is None:
            problems.append(f"{path}: no run found for {target['ref']}")
        elif run.get("status") != "completed" or run.get("conclusion") != "success":
            problems.append(
                f"[{path}]({run['html_url']}): {run.get('status') or 'unknown'} / {run.get('conclusion') or 'no conclusion'} (attempt {run.get('run_attempt', 1)})"
            )
    # Test-channel filenames are reused between RCs. Completion alone cannot
    # establish that an earlier RC's files were replaced by this RC's uploads.
    if problems:
        return None, problems
    return {
        "method": "successful_rc_binary_workflows",
        "ref": target["ref"],
        "sha": target["sha"],
        "runs": [
            {
                "workflow": path,
                "id": latest[path]["id"],
                "url": latest[path]["html_url"],
                "conclusion": latest[path].get("conclusion"),
                "attempt": latest[path].get("run_attempt", 1),
            }
            for path in sorted(required)
        ],
    }, []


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
                file.sha256,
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


def observed_docker(
    files: List[PublishedFile], release: str, source: str = "dockerhub"
) -> List[ListedArtifact]:
    observed = []
    for file in files:
        key = docker_key(file, release, source) or unrecognized_key(
            file, "docker", "pytorch", source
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
    if source == "dockerhub":
        expected = docker_expectations(release)
        return expected, observed_docker(docker_files(release), release), warnings
    if source == "ghcr":
        expected = ghcr_docker_expectations(release, channel)
        package = "pytorch-test" if channel == "test" else "pytorch"
        return (
            expected,
            observed_docker(
                ghcr_docker_files(release, package=package), release, source
            ),
            warnings,
        )
    excluded = promotion_exclusions(release) if channel == "release" else []
    libraries = []
    all_libraries = []
    if "libtorch" in check["package_types"]:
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
        pypi = pypi_expectations(
            wheels, release, pypi_publication_cuda(published, release)
        )
        if source == "pypi":
            expected += pypi
            payload = read_json(f"https://pypi.org/pypi/torch/{release}/json")
            actual_cuda = pypi_cuda(payload)
            files = pypi_files(payload) if payload else []
            if any("linux" in file.filename for file in files) and actual_cuda is None:
                raise ValueError(
                    "PyPI metadata does not identify the published Linux CUDA variant"
                )
            observed += observed_wheels(files, release, source, actual_cuda or "cpu")
        else:
            limits = {
                replace(artifact.key, source=source): artifact.max_size_bytes
                for artifact in pypi
            }
            expected += [
                replace(artifact, max_size_bytes=limits.get(artifact.key))
                for artifact in wheels
            ]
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
    if source == "ghcr":
        return {}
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


def needs_rc_evidence(step: Dict[str, Any]) -> bool:
    # docker-release.yml publishes the GHCR RC images on the RC tag push
    return step["check"]["index"] != "ghcr"


def observation_rows(
    release: str,
    rc: str,
    step: Dict[str, Any],
    expected: List[ExpectedArtifact],
    observed: List[ListedArtifact],
    previous_sizes: Dict[ArtifactKey, int],
    details: Dict[str, Any],
    rc_evidence: Optional[Dict[str, Any]] = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    if rc and rc_evidence is None and needs_rc_evidence(step):
        raise ValueError(
            "successful workflow evidence is required to attribute test artifacts to an RC"
        )
    artifacts = reconcile(expected, observed, previous_sizes)
    observed_by_key = {artifact.key: artifact for artifact in observed}
    size_warnings = [
        {
            "url": seen.url,
            "size_bytes": seen.size_bytes,
            "limit_bytes": artifact.max_size_bytes,
        }
        for artifact in expected
        if (seen := observed_by_key.get(artifact.key)) is not None
        and artifact.exceeds_size_limit(seen.size_bytes)
    ]
    counts = Counter(str(artifact["verdict"]) for artifact in artifacts)
    unavailable = sum(
        artifact["size_bytes"] is not None and artifact["vs_previous_pct"] is None
        for artifact in artifacts
    )
    details = {
        **details,
        "counts": dict(counts),
        "size_comparison_unavailable": unavailable,
        "size_warnings": size_warnings,
    }
    if rc:
        details["rc_evidence"] = rc_evidence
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
    if size_warnings:
        evidence += f"; {len(size_warnings)} exceed the {PYPI_WARNING_SIZE_BYTES // 1_000_000} MB PyPI warning size"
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


def checksum_event(
    release: str,
    step: Dict[str, Any],
    expected: List[ExpectedArtifact],
    observed: List[ListedArtifact],
) -> Dict[str, Any]:
    """The require_sha256 status: every expected wheel is listed with a SHA256."""
    observed_by_key = {artifact.key: artifact for artifact in observed}
    missing_artifacts = sum(
        artifact.key not in observed_by_key for artifact in expected
    )
    expected = [
        artifact for artifact in expected if artifact.key.package_type == "wheel"
    ]
    unlisted = [
        f"{a.key.accelerator} py{a.key.python} {a.key.os}-{a.key.arch}"
        for a in expected
        if a.key not in observed_by_key
    ]
    listed = [observed_by_key[a.key] for a in expected if a.key in observed_by_key]
    without = [artifact.url for artifact in listed if artifact.sha256 is None]
    run_id, run_url = workflow_run_info()
    observed_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    return {
        "release": release,
        "rc": "",
        "run_id": run_id,
        "run_url": run_url,
        "observed_at": observed_at,
        "step_id": step["id"],
        "status": "todo" if without or unlisted else "done",
        "blocking": 0,
        "evidence_text": f"{len(listed) - len(without)}/{len(expected)} expected wheels listed with a SHA256; {len(without)} without one; {len(unlisted)} not listed",
        "evidence_url": "https://download.pytorch.org/whl/torch/",
        "check_type": "index_listing",
        "source": "collector",
        "config_sha": os.environ.get("GITHUB_SHA", "0" * 40),
        "details": json.dumps(
            {
                "without_sha256": without,
                "not_listed": unlisted,
                "missing_artifacts": missing_artifacts,
            }
        ),
    }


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
    if args.write_to_clickhouse:
        try:
            if not os.environ.get("CLICKHOUSE_ENDPOINT"):
                raise ValueError(
                    "ClickHouse credentials are required to check release completion"
                )
            reason = collection_stop_reason(target, open_release_milestones())
        except Exception as error:
            print(
                f"::error::{args.release}: cannot verify collection is still active: {error}"
            )
            return 1
        if reason:
            print(f"{args.release}: {reason}; no data collected or written")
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
    rc_evidence, attribution_problems = (
        rc_workflow_evidence(target, args.pytorch_path) if target["rc"] else (None, [])
    )
    unattributed = bool(target["rc"]) and rc_evidence is None
    if unattributed:
        message = f"{args.release} {target['rc']}: download.pytorch.org artifact collection skipped because successful build/test/upload evidence is unavailable; no observations were written for those steps"
        print(f"::error::{message}")
        for problem in attribution_problems:
            print(f"::error::{problem}")
        summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary:
            with open(summary, "a") as output:
                output.write(f"\n### Artifact collection skipped\n\n{message}.\n")
                output.write(
                    "\n".join(f"- {problem}" for problem in attribution_problems) + "\n"
                )
    # Steps 4.1 and 4.12 list the same release artifacts; record them once per run so
    # the artifact page's newest snapshot does not count each file twice.
    recorded: Set[Tuple[str, str, Tuple[str, ...]]] = set()
    steps = [(step, target["rc"]) for step in index_steps(config, target["rc"])]
    # Promotion to download.pytorch.org and PyPI precedes the GA tag, which is cut
    # from the final RC, so until the tag exists the newest RC's matrix is the
    # expectation. The GHCR and Docker Hub images are built from the GA tag itself.
    if target["rc"]:
        steps += [
            (step, "")
            for step in index_steps(config, "")
            if step["check"]["index"] not in ("dockerhub", "ghcr")
        ]
    for step, rc in steps:
        check = step["check"]
        if unattributed and rc and needs_rc_evidence(step):
            continue
        try:
            expected, observed, warnings = collect_step(
                args.release, step, matrix, published
            )
            for warning in warnings:
                print(f"::warning::{warning}")
            try:
                sizes = baseline_sizes(previous, step, expected)
            except Exception as error:
                sizes = {}
                warning = f"previous-release size comparison unavailable: {error}"
                warnings.append(warning)
                print(f"::warning::{warning}")
            rows, event = observation_rows(
                args.release,
                rc,
                step,
                expected,
                observed,
                sizes,
                {"matrix_sha": sha, "previous_release": previous, "warnings": warnings},
                rc_evidence,
            )
            if any(row["verdict"] in ("unexpected", "size_anomalous") for row in rows):
                print(
                    f"::warning::{args.release} step {step['id']}: {event['evidence_text']}"
                )
            if check.get("require_sha256"):
                event = checksum_event(args.release, step, expected, observed)
            listing = (
                check["index"],
                check["channel"],
                tuple(sorted(check["package_types"])),
            )
            if listing in recorded:
                rows = []
            elif rows:
                recorded.add(listing)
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
    return 0 if ok and not unattributed else 1


if __name__ == "__main__":
    sys.exit(main())
