"""Read public release indexes and artifact metadata without downloading binaries."""

import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.error import HTTPError, URLError
from urllib.parse import quote, unquote, urlencode, urljoin, urlsplit
from urllib.request import Request, urlopen

from analytics.artifact_listing import (
    ExpectedArtifact,
    libtorch_key,
    list_docker_tags,
    parse_simple_index,
    PublishedFile,
)


HttpResult = Tuple[int, Dict[str, str], bytes]


def read_url(
    url: str,
    method: str = "GET",
    opener: Callable[..., Any] = urlopen,
    pause: Callable[[float], None] = time.sleep,
    headers: Optional[Dict[str, str]] = None,
) -> HttpResult:
    """404 is conclusive absence; access errors and exhausted retries are errors."""
    request_headers = {"User-Agent": "pytorch-test-infra-release-portal"}
    if headers:
        request_headers.update(headers)
    request = Request(
        url,
        method=method,
        headers=request_headers,
    )
    for attempt in range(4):
        try:
            with opener(request, timeout=30) as response:
                return (
                    response.status,
                    {key.lower(): value for key, value in response.headers.items()},
                    response.read() if method != "HEAD" else b"",
                )
        except HTTPError as error:
            error.close()
            if error.code == 404:
                return 404, {}, b""
            if (error.code < 500 and error.code != 429) or attempt == 3:
                raise
        except (URLError, TimeoutError, OSError):
            if attempt == 3:
                raise
        pause(2**attempt)
    raise RuntimeError(f"request did not complete: {url}")


def read_json(url: str) -> Dict[str, Any]:
    status, _, body = read_url(url)
    if status == 404:
        return {}
    if status != 200:
        raise ValueError(f"inconclusive HTTP {status} for {url}")
    return json.loads(body)


def file_metadata(
    file: PublishedFile, read: Callable[..., HttpResult] = read_url
) -> Optional[PublishedFile]:
    """HEAD supplies size and upload time; a stale index entry can answer 404."""
    status, headers, _ = read(file.url, "HEAD")
    if status == 404:
        return None
    if status != 200:
        raise ValueError(f"inconclusive HTTP {status} for {file.url}")
    uploaded_at = file.uploaded_at
    if uploaded_at is None and headers.get("last-modified"):
        uploaded_at = parsedate_to_datetime(headers["last-modified"]).isoformat()
    length = headers.get("content-length")
    return replace(
        file,
        size_bytes=int(length) if length is not None else None,
        uploaded_at=uploaded_at,
    )


def head_files(
    files: List[PublishedFile], read: Callable[..., HttpResult] = read_url
) -> List[PublishedFile]:
    with ThreadPoolExecutor(max_workers=8) as pool:
        return [
            file
            for file in pool.map(lambda file: file_metadata(file, read), files)
            if file is not None
        ]


def download_wheels(
    release: str,
    channel: str,
    read: Callable[..., HttpResult] = read_url,
) -> Tuple[List[PublishedFile], List[str]]:
    """Return accepted release wheels and warnings about misplaced index links."""
    index = "https://download.pytorch.org/whl"
    if channel != "release":
        index += f"/{channel}"
    index += "/torch/"
    status, _, body = read(index)
    if status == 404:
        return [], []
    if status != 200:
        raise ValueError(f"inconclusive HTTP {status} for {index}")
    links = parse_simple_index(body.decode("utf-8"), index)
    base_path = urlsplit(index).path.removesuffix("torch/")
    files = {}
    warnings = []
    for link in links:
        if (
            not link.filename.startswith("torch-")
            or not link.filename.endswith(".whl")
            or link.filename.split("-")[1].split("+", 1)[0] != release
        ):
            continue
        file = PublishedFile(
            link.filename, link.url, None, link.uploaded_at, sha256=link.sha256
        )
        parsed = urlsplit(file.url)
        directory = f"{base_path}{wheel_accelerator(file)}/"
        # A filename alone cannot establish publication to this channel/folder.
        if (
            parsed.scheme != "https"
            or unquote(parsed.path) != f"{directory}{file.filename}"
        ):
            warnings.append(
                f"{index}: rejected wheel link {file.url}; expected HTTPS in {directory} for channel {channel}"
            )
            continue
        files[file.filename] = file
    return head_files(list(files.values()), read), warnings


def pypi_cuda(payload: Dict[str, Any]) -> Optional[str]:
    """PyPI removes wheel local versions; pinned runtime dependencies identify CUDA."""
    versions = set()
    for requirement in (payload.get("info") or {}).get("requires_dist") or []:
        match = re.match(
            r"(?:cuda-toolkit(?:\[[^]]+\])?|nvidia-cuda-runtime-cu\d+)\s*==\s*(\d+)\.(\d+)",
            requirement,
        )
        if match:
            versions.add("cu" + match.group(1) + match.group(2))
    return next(iter(versions)) if len(versions) == 1 else None


def download_libtorch(
    release: str,
    expected: List[ExpectedArtifact],
    read: Callable[..., HttpResult] = read_url,
    directories: Optional[Dict[str, str]] = None,
) -> Tuple[List[PublishedFile], List[str]]:
    files = {
        unquote(urlsplit(artifact.url).path.rsplit("/", 1)[-1]): PublishedFile(
            unquote(urlsplit(artifact.url).path.rsplit("/", 1)[-1]),
            artifact.url,
            None,
            None,
        )
        for artifact in expected
    }
    if directories is None:
        directories = {
            artifact.url.rsplit("/", 1)[0] + "/": artifact.key.accelerator
            for artifact in expected
        }
    warnings = []
    for directory, accelerator in sorted(directories.items()):
        try:
            status, _, body = read(directory)
        except HTTPError as error:
            if error.code != 403:
                raise
            status, body = 403, b""
        if status == 403:
            warnings.append(
                f"{directory}: listing denied; unexpected-file coverage unavailable"
            )
            continue
        if status == 404:
            continue
        if status != 200:
            raise ValueError(f"inconclusive HTTP {status} for {directory}")
        for link in parse_simple_index(body.decode("utf-8"), directory):
            if libtorch_key(link.filename, accelerator, release) is not None:
                files.setdefault(
                    link.filename,
                    PublishedFile(link.filename, link.url, None, link.uploaded_at),
                )
    return head_files(list(files.values()), read), warnings


def docker_files(release: str) -> List[PublishedFile]:
    return list_docker_tags(release, read_json)


def _ghcr_next_page(link: Optional[str], current: str) -> Optional[str]:
    if not link:
        return None
    match = re.search(r'<([^>]+)>\s*;\s*rel="?next"?', link)
    if match is None:
        return None
    return urljoin(current, match.group(1))


def ghcr_docker_files(
    release: str,
    read: Callable[..., HttpResult] = read_url,
    package: str = "pytorch-test",
) -> List[PublishedFile]:
    """List exact-release tags from a public GHCR package: pytorch-test for the
    RC images, pytorch for the GA images."""
    repository = f"pytorch/{package}"
    token_url = "https://ghcr.io/token?" + urlencode(
        {"service": "ghcr.io", "scope": f"repository:{repository}:pull"}
    )
    status, _, body = read(token_url)
    if status != 200:
        raise ValueError(f"inconclusive HTTP {status} for GHCR token")
    payload = json.loads(body)
    token = payload.get("token") or payload.get("access_token")
    if not isinstance(token, str) or not token:
        raise ValueError("GHCR token response did not include a bearer token")

    path = f"/v2/{repository}/tags/list"
    url: Optional[str] = f"https://ghcr.io{path}?n=100"
    visited = set()
    files = []
    package_url = (
        f"https://github.com/orgs/pytorch/packages/container/package/{package}"
    )
    while url:
        parsed = urlsplit(url)
        if (
            parsed.scheme != "https"
            or parsed.netloc != "ghcr.io"
            or parsed.path != path
            or url in visited
        ):
            raise ValueError("invalid GHCR pagination URL")
        visited.add(url)
        auth = {"Authorization": f"Bearer {token}"}
        status, headers, body = read(url, headers=auth)
        if status == 404:
            return []
        if status != 200:
            raise ValueError(f"inconclusive HTTP {status} for {url}")
        payload = json.loads(body)
        tags = payload.get("tags")
        if not isinstance(tags, list) or not all(isinstance(tag, str) for tag in tags):
            raise ValueError("GHCR tags response did not include a tag list")
        for tag in tags:
            if not tag.startswith(f"{release}-"):
                continue
            manifest_url = f"https://ghcr.io/v2/{repository}/manifests/{quote(tag)}"
            status, _, manifest_body = read(
                manifest_url,
                headers={
                    **auth,
                    "Accept": "application/vnd.oci.image.index.v1+json, "
                    "application/vnd.docker.distribution.manifest.list.v2+json",
                },
            )
            if status != 200:
                raise ValueError(f"inconclusive HTTP {status} for {manifest_url}")
            manifest = json.loads(manifest_body)
            platforms = manifest.get("manifests")
            if not isinstance(platforms, list):
                raise ValueError(f"GHCR manifest list missing for {tag}")
            for item in platforms:
                platform = item.get("platform") if isinstance(item, dict) else None
                if not isinstance(platform, dict):
                    continue
                architecture = {"amd64": "x86_64", "arm64": "aarch64"}.get(
                    platform.get("architecture", "")
                )
                if platform.get("os") == "linux" and architecture:
                    files.append(
                        PublishedFile(
                            tag, package_url, None, None, "linux", architecture
                        )
                    )
        url = _ghcr_next_page(headers.get("link"), url)
    return files


def wheel_accelerator(file: PublishedFile, pypi_cuda: str = "cpu") -> str:
    """The download folder/local version; PyPI strips the local version suffix."""
    version = file.filename.split("-")[1]
    if "+" in version:
        return version.split("+", 1)[1]
    path = unquote(urlsplit(file.url).path)
    match = re.search(r"/whl/(?:test/|nightly/)?(cpu|cu\d+|rocm[^/]+|xpu)/", path)
    if match:
        return match.group(1)
    return pypi_cuda if "linux" in file.filename else "cpu"
