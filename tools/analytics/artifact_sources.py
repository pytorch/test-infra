"""Read public release indexes and artifact metadata without downloading binaries."""

import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urlsplit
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
) -> HttpResult:
    """404 is conclusive absence; access errors and exhausted retries are errors."""
    request = Request(
        url,
        method=method,
        headers={"User-Agent": "pytorch-test-infra-release-portal"},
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
    return PublishedFile(
        file.filename,
        file.url,
        int(length) if length is not None else None,
        uploaded_at,
        file.os,
        file.arch,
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
        file = PublishedFile(link.filename, link.url, None, link.uploaded_at)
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
