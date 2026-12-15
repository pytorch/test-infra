"""Pure parsing and comparison helpers for release artifact listings.

The expected set is supplied by a release-specific source. An empty or incomplete
expected set must never be inferred from the observed listing.
"""

import re
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from urllib.parse import unquote, urldefrag, urljoin, urlsplit


SIZE_THRESHOLD_PCT = 35
PYPI_WARNING_SIZE_BYTES = 850_000_000
DOWNLOAD_HOSTS = {"download.pytorch.org", "download-r2.pytorch.org"}
# PEP 503 hash fragment of a simple-index link
SHA256_FRAGMENT = re.compile(r"sha256=([0-9a-f]{64})")


@dataclass(frozen=True)
class ArtifactKey:
    package_type: str
    project: str
    accelerator: str
    python: str
    os: str
    arch: str
    source: str = "download.pytorch.org"
    variant: str = ""


@dataclass(frozen=True)
class ExpectedArtifact:
    key: ArtifactKey
    url: str
    max_size_bytes: Optional[int] = None

    def exceeds_size_limit(self, size: Optional[int]) -> bool:
        return (
            self.max_size_bytes is not None
            and size is not None
            and size > self.max_size_bytes
        )


@dataclass(frozen=True)
class ListedArtifact:
    key: ArtifactKey
    url: str
    size_bytes: Optional[int] = None
    uploaded_at: Optional[str] = None
    http_status: Optional[int] = None
    sha256: Optional[str] = None


@dataclass(frozen=True)
class SimpleLink:
    url: str
    filename: str
    uploaded_at: Optional[str]
    sha256: Optional[str] = None


@dataclass(frozen=True)
class PublishedFile:
    filename: str
    url: str
    size_bytes: Optional[int]
    uploaded_at: Optional[str]
    os: str = ""
    arch: str = ""
    sha256: Optional[str] = None


def unrecognized_key(
    file: PublishedFile, package_type: str, project: str, source: str
) -> ArtifactKey:
    """Keep unfamiliar names distinct without matching planned coordinates."""
    return ArtifactKey(
        package_type,
        project,
        "unknown",
        "",
        file.os or "unknown",
        file.arch or "unknown",
        source,
        file.filename,
    )


class _SimpleIndex(HTMLParser):
    def __init__(self, base_url: str) -> None:
        super().__init__()
        self.base_url = base_url
        self.links: List[SimpleLink] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        if tag != "a":
            return
        attributes = dict(attrs)
        href = attributes.get("href")
        if not href:
            return
        url, fragment = urldefrag(urljoin(self.base_url, href))
        # Public simple indexes can contain absolute links. Keep only the
        # download host that was requested; an index is not a general URL list.
        host = urlsplit(url).netloc
        base_host = urlsplit(self.base_url).netloc
        if host != base_host and not {host, base_host} <= DOWNLOAD_HOSTS:
            return
        filename = unquote(urlsplit(url).path.rsplit("/", 1)[-1])
        sha256 = SHA256_FRAGMENT.fullmatch(fragment)
        self.links.append(
            SimpleLink(
                url,
                filename,
                attributes.get("data-upload-time"),
                sha256[1] if sha256 else None,
            )
        )


def parse_simple_index(html: str, base_url: str) -> List[SimpleLink]:
    parser = _SimpleIndex(base_url)
    parser.feed(html)
    return parser.links


def pypi_files(payload: Dict[str, Any]) -> List[PublishedFile]:
    """Files in PyPI's /pypi/<project>/<version>/json response."""
    return [
        PublishedFile(
            filename=file["filename"],
            url=file["url"],
            size_bytes=file["size"],
            uploaded_at=file.get("upload_time_iso_8601"),
        )
        for file in payload["urls"]
    ]


def docker_tags(payload: Dict[str, Any]) -> List[PublishedFile]:
    """The tags on one page of the Docker Hub repository API."""
    return [
        PublishedFile(
            filename=tag["name"],
            url=f"https://hub.docker.com/r/pytorch/pytorch/tags?name={tag['name']}",
            size_bytes=image.get("size", tag.get("full_size")),
            uploaded_at=tag.get("last_updated"),
            os=image.get("os", "linux"),
            arch={"amd64": "x86_64", "arm64": "aarch64"}.get(
                image.get("architecture", "amd64"), image.get("architecture", "")
            ),
        )
        for tag in payload["results"]
        for image in tag.get("images") or [{}]
    ]


def list_docker_tags(
    version: str, get_json: Callable[[str], Dict[str, Any]]
) -> List[PublishedFile]:
    """Read every Docker Hub tags page for one exact release version."""
    url: Optional[str] = (
        "https://hub.docker.com/v2/repositories/pytorch/pytorch/tags"
        f"?page_size=100&name={version}"
    )
    visited = set()
    files: List[PublishedFile] = []
    while url:
        parsed = urlsplit(url)
        if (
            parsed.scheme != "https"
            or parsed.netloc != "hub.docker.com"
            or parsed.path != "/v2/repositories/pytorch/pytorch/tags"
            or url in visited
        ):
            raise ValueError("invalid Docker Hub pagination URL")
        visited.add(url)
        payload = get_json(url)
        files.extend(
            file
            for file in docker_tags(payload)
            if file.filename.startswith(f"{version}-")
        )
        url = payload.get("next")
    return files


def wheel_key(
    filename: str, accelerator: str, project_version: Optional[str] = None
) -> Optional[ArtifactKey]:
    """Coordinates from a wheel filename, optionally scoped to its project version."""
    if not filename.endswith(".whl"):
        return None
    parts = filename[:-4].split("-")
    if len(parts) not in (5, 6):
        return None
    project, version = parts[:2]
    python_tag, _abi, platform = parts[-3:]
    if project_version is not None and version.split("+", 1)[0] != project_version:
        return None
    if not python_tag.startswith("cp"):
        return None
    digits = python_tag[2:].rstrip("t")
    if not digits.isdigit() or len(digits) < 2:
        return None
    python = f"{digits[0]}.{digits[1:]}" + (
        "t" if python_tag.endswith("t") or _abi.endswith("t") else ""
    )
    if platform.startswith(("manylinux", "musllinux", "linux")):
        os = "linux"
        arch = next(
            (a for a in ("x86_64", "aarch64", "s390x") if platform.endswith(a)), ""
        )
    elif platform.startswith("win"):
        os = "windows"
        arch = (
            "x86_64"
            if platform.endswith("amd64")
            else "arm64"
            if platform.endswith("arm64")
            else ""
        )
    elif platform.startswith("macosx"):
        os = "macos"
        arch = (
            "arm64"
            if platform.endswith("arm64")
            else "x86_64"
            if platform.endswith("x86_64")
            else ""
        )
    else:
        return None
    if not arch:
        return None
    return ArtifactKey(
        "wheel",
        project.replace("_", "-"),
        accelerator,
        python,
        os,
        arch,
        variant=parts[2] if len(parts) == 6 else "",
    )


def reconcile(
    expected: Sequence[ExpectedArtifact],
    observed: Sequence[ListedArtifact],
    previous_sizes: Dict[ArtifactKey, int],
    size_threshold_pct: float = SIZE_THRESHOLD_PCT,
) -> List[Dict[str, object]]:
    """Compare complete expected/observed sets without silently dropping variants."""
    if not expected:
        raise ValueError("expected artifact set is empty")
    expected_by_key = {artifact.key: artifact for artifact in expected}
    observed_by_key = {artifact.key: artifact for artifact in observed}
    if len(expected_by_key) != len(expected) or len(observed_by_key) != len(observed):
        raise ValueError("artifact coordinates are not unique")
    rows: List[Dict[str, object]] = []
    for key in sorted(set(expected_by_key) | set(observed_by_key), key=repr):
        want = expected_by_key.get(key)
        seen = observed_by_key.get(key)
        previous_size = previous_sizes.get(key)
        size = seen.size_bytes if seen else None
        change = (
            100 * (size - previous_size) / previous_size
            if size is not None and previous_size is not None and previous_size > 0
            else None
        )
        if want is None:
            verdict = "unexpected"
        elif seen is None:
            verdict = "missing"
        elif (
            change is not None and abs(change) > size_threshold_pct
        ) or want.exceeds_size_limit(size):
            verdict = "size_anomalous"
        else:
            verdict = "present"
        rows.append(
            {
                "package_type": key.package_type,
                "project": key.project,
                "accelerator": key.accelerator,
                "python": key.python,
                "os": key.os,
                "arch": key.arch,
                "source": key.source,
                "variant": key.variant,
                "verdict": verdict,
                "expected_url": want.url if want else "",
                "observed_url": seen.url if seen else "",
                "http_status": seen.http_status if seen else None,
                "size_bytes": size,
                "previous_size_bytes": previous_size,
                "vs_previous_pct": round(change, 2) if change is not None else None,
            }
        )
    return rows


def libtorch_key(
    filename: str, accelerator: str, release: str
) -> Optional[ArtifactKey]:
    match = re.search(r"-(\d+\.\d+\.\d+)(?:\+[^/]+)?\.zip$", filename)
    if match is None or match.group(1) != release:
        return None
    stem = filename[: match.start()]
    for prefix, os_name, arch in (
        ("libtorch-macos-arm64", "macos", "arm64"),
        ("libtorch-macos-x86_64", "macos", "x86_64"),
        ("libtorch-win-arm64-", "windows", "arm64"),
        ("libtorch-win-", "windows", "x86_64"),
        ("libtorch-", "linux", "x86_64"),
    ):
        if stem.startswith(prefix):
            return ArtifactKey(
                "libtorch",
                "libtorch",
                accelerator,
                "",
                os_name,
                arch,
                variant=stem[len(prefix) :],
            )
    return None


def docker_key(
    file: PublishedFile, release: str, source: str = "dockerhub"
) -> Optional[ArtifactKey]:
    match = re.fullmatch(
        rf"{re.escape(release)}-cuda(\d+\.\d+)-(cudnn\d+-(?:runtime|devel))",
        file.filename,
    )
    if match:
        return ArtifactKey(
            "docker",
            "pytorch",
            "cu" + match.group(1).replace(".", ""),
            "",
            file.os or "linux",
            file.arch or "x86_64",
            source,
            match.group(2),
        )
    if file.filename in (f"{release}-runtime", f"{release}-devel"):
        return ArtifactKey(
            "docker",
            "pytorch",
            "cpu",
            "",
            file.os or "linux",
            file.arch or "aarch64",
            source,
            file.filename.removeprefix(f"{release}-"),
        )
    return None
