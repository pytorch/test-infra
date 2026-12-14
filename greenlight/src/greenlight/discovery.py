"""Which repos the planner scans: every public, live repo of the App's installation that GreenLight serves.

``discover_configured_repos`` serves the stored list while it is younger than its TTL, with no GitHub
call. Otherwise it lists the installation's repositories and probes each public, unarchived, enabled one's
``.github/greenlight/config.yml`` by an ETag-conditional read (``repo_config.read_settings_cached``), the
ETags and bytes kept in the record between refreshes. A repo is kept when its settings carry an entry or
a file that parses (an invalid file is kept so its worker fails loudly every tick), and an unreadable or
failed probe keeps a repo the previous list held. A rate limit aborts the refresh; another transient
failure serves the previous list while it is younger than ``STALE_TTLS`` TTLs.
"""

from __future__ import annotations

import base64
import binascii
import gzip
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any

from greenlight import github_client
from greenlight.repo_config import read_settings_cached
from greenlight.scan_store import DiscoveryRecord
from greenlight.snapshot_cache import is_transient

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from github import Github

    from greenlight.quota import QuotaGuard
    from greenlight.scan_store import ScanStore

logger = logging.getLogger(__name__)

STALE_TTLS = 3
PROBE_FORMAT_VERSION = 1
# The fingerprint fan-out's cap (review_finish): 4 clients 0.5 s apart stay under GitHub's
# secondary (burst-rate) limit, which 8 clients 0.25 s apart tripped.
_PROBE_WORKERS = 4
_PROBE_SECONDS_BETWEEN_REQUESTS = 0.5
_PER_PAGE = 100

_Probes = dict[str, tuple[str, bytes]]


def encode_probes(probes: _Probes) -> bytes:
    """``probes`` (repo -> config ETag and raw bytes) as versioned gzip-compressed JSON."""
    form = {
        "version": PROBE_FORMAT_VERSION,
        "probes": {
            repo: {"etag": etag, "raw": base64.b64encode(raw).decode("ascii")}
            for repo, (etag, raw) in sorted(probes.items())
        },
    }
    return gzip.compress(json.dumps(form, separators=(",", ":")).encode(), mtime=0)


def decode_probes(data: bytes) -> _Probes:
    """The probes ``encode_probes`` encoded; none, with a warning, for any blob it cannot read."""
    try:
        form = json.loads(gzip.decompress(data))
        if not isinstance(form, dict) or form.get("version") != PROBE_FORMAT_VERSION:
            raise ValueError("unknown probe cache version")
        probes: _Probes = {}
        for repo, entry in form["probes"].items():
            etag, raw = entry["etag"], entry["raw"]
            if not isinstance(etag, str) or not isinstance(raw, str):
                raise ValueError(f"malformed probe for {repo!r}")
            probes[repo] = (etag, base64.b64decode(raw, validate=True))
    except (OSError, EOFError, ValueError, KeyError, TypeError, AttributeError, binascii.Error):
        logger.warning("Ignoring the stored discovery probe cache: unreadable", exc_info=True)
        return {}
    return probes


def _shape_error(what: str) -> ValueError:
    return ValueError(f"GET /installation/repositories returned an unexpected {what}")


def _public_live(repo: Any) -> str | None:
    if not isinstance(repo, dict) or not isinstance(name := repo.get("full_name"), str):
        raise _shape_error("repository")
    return None if repo.get("private") or repo.get("archived") or repo.get("disabled") else name


def list_installation_repos(client: Github) -> list[str]:
    """Every public, unarchived, enabled repo the installation token reaches, once each, in GitHub's order."""
    names: list[str] = []
    seen = 0
    page = 1
    while True:
        _headers, data = client.requester.requestJsonAndCheck(
            "GET", "/installation/repositories", parameters={"per_page": _PER_PAGE, "page": page}
        )
        if not isinstance(data, dict):
            raise _shape_error("page")
        repos, total = data.get("repositories"), data.get("total_count")
        if not isinstance(repos, list) or not isinstance(total, int):
            raise _shape_error("page")
        names.extend(name for name in map(_public_live, repos) if name is not None)
        seen += len(repos)
        if len(repos) < _PER_PAGE or seen >= total:
            return list(dict.fromkeys(names))
        page += 1


def _probe(
    client: Github, repo: str, cached: tuple[str, bytes] | None, known: bool
) -> tuple[bool, tuple[str, bytes] | None]:
    """Whether to keep ``repo``, and the ETag and bytes to keep for its next probe."""
    try:
        read = read_settings_cached(
            client,
            repo,
            cached_etag=None if cached is None else cached[0],
            cached_raw=None if cached is None else cached[1],
        )
    except Exception as exc:
        if github_client.is_rate_limit_error(exc):
            raise
        logger.error(
            "Probing the GreenLight config of %s failed; %s it", repo, "keeping" if known else "skipping", exc_info=True
        )
        return known, cached
    settings = read.settings
    keep = (
        settings.kind in ("valid", "invalid") or settings.entry is not None or (settings.kind == "unreadable" and known)
    )
    probe = (read.etag, read.raw) if read.etag is not None and read.raw is not None else None
    return keep, probe


def _probe_all(
    guard: QuotaGuard, token: str, repos: Sequence[str], cached: _Probes, previous: frozenset[str]
) -> tuple[list[str], _Probes]:
    chunks = [repos[start::_PROBE_WORKERS] for start in range(min(_PROBE_WORKERS, len(repos)))]

    def probe_chunk(chunk: Sequence[str]) -> list[tuple[str, bool, tuple[str, bytes] | None]]:
        client = guard.build_client(token, seconds_between_requests=_PROBE_SECONDS_BETWEEN_REQUESTS)
        try:
            return [(repo, *_probe(client, repo, cached.get(repo), repo in previous)) for repo in chunk]
        finally:
            github_client.close_client(client)

    kept: list[str] = []
    probes: _Probes = {}
    with ThreadPoolExecutor(max_workers=max(1, len(chunks))) as pool:
        for results in pool.map(probe_chunk, chunks):
            for repo, keep, probe in results:
                if keep:
                    kept.append(repo)
                if probe is not None:
                    probes[repo] = probe
    return kept, probes


def _refresh(
    record: DiscoveryRecord | None, *, mint_token: Callable[[], str], guard: QuotaGuard, now: float
) -> DiscoveryRecord:
    token = mint_token()
    client = guard.build_client(token)
    try:
        candidates = list_installation_repos(client)
    finally:
        github_client.close_client(client)
    previous = frozenset(() if record is None else record.repos)
    cached = {} if record is None else decode_probes(record.probes)
    kept, probes = _probe_all(guard, token, candidates, cached, previous)
    fresh = DiscoveryRecord(tuple(sorted(kept)), now, encode_probes(probes))
    logger.info(
        "Discovered %d configured repo(s) of %d candidate(s): %s", len(kept), len(candidates), list(fresh.repos)
    )
    return fresh


def discover_configured_repos(
    store: ScanStore, *, mint_token: Callable[[], str], guard: QuotaGuard, now: float, ttl_seconds: float
) -> tuple[str, ...]:
    """The repos the planner scans this tick, sorted; refreshed from GitHub once the stored list is ``ttl_seconds`` old.

    ``mint_token`` is called only on a refresh. A rate limit re-raises; so does any other failure, except a
    transient one while the stored list is younger than ``STALE_TTLS * ttl_seconds``, which serves it.
    """
    record = store.load_discovery()
    if record is not None and 0 <= now - record.fetched_at < ttl_seconds:
        return record.repos
    try:
        fresh = _refresh(record, mint_token=mint_token, guard=guard, now=now)
    except Exception as exc:
        if github_client.is_rate_limit_error(exc) or not is_transient(exc) or record is None:
            raise
        age = now - record.fetched_at
        if not 0 <= age < STALE_TTLS * ttl_seconds:
            raise
        logger.warning(
            "Refreshing the configured repos failed (transient); serving the list from %.0fs ago", age, exc_info=True
        )
        return record.repos
    store.save_discovery(fresh)
    return fresh.repos
