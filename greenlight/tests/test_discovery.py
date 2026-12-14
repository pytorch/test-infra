from __future__ import annotations

import base64
import gzip
import json
import logging
import threading
import urllib.parse
from typing import Any

import pytest
from github import GithubException

from greenlight import discovery, github_client
from greenlight.constants import REPO_CONFIG_PATH
from greenlight.quota import QuotaGuard
from greenlight.repo_config import CachedSettings, Settings
from greenlight.scan_store import DiscoveryRecord, MemoryScanStore

NOW = 1_000_000.0
TTL = 600.0
_TOKEN = "ghs_discovery"
_ETAG = 'W/"etag-1"'
_VALID = "status_comment: greenlight\nsafety: gate\neligibility: merge_rules\nmode: shadow\n"
_LIST = "/installation/repositories"

_Answer = tuple[int, dict[str, Any], str]


def _config_url(repo: str) -> str:
    return f"/repos/{repo}/contents/{urllib.parse.quote(REPO_CONFIG_PATH)}"


def _file(text: str, etag: str = _ETAG) -> _Answer:
    data = text.encode()
    body = {
        "type": "file",
        "encoding": "base64",
        "size": len(data),
        "name": "config.yml",
        "path": REPO_CONFIG_PATH,
        "content": base64.encodebytes(data).decode(),
    }
    return 200, {"etag": etag}, json.dumps(body)


def _status(status: int, **headers: str) -> _Answer:
    return status, dict(headers), json.dumps({"message": f"status {status}"})


def _repo(name: str, **flags: bool) -> dict[str, object]:
    return {"full_name": name, "private": False, "archived": False, "disabled": False, **flags}


class _Server:
    """Answers each request by URL; config URLs default to 404, the listing to the repos given."""

    def __init__(self, repos: list[dict[str, object]]) -> None:
        self.repos = repos
        self.answers: dict[str, _Answer] = {}
        self.raises: dict[str, Exception] = {}
        self.calls: list[tuple[str, dict[str, Any] | None, dict[str, Any] | None]] = []
        self._lock = threading.Lock()

    def answer(self, url: str, parameters: dict[str, Any] | None, headers: dict[str, Any] | None) -> _Answer:
        with self._lock:
            self.calls.append((url, parameters, headers))
        if url in self.raises:
            raise self.raises[url]
        if url == _LIST and url not in self.answers:
            assert parameters is not None
            page, per_page = parameters["page"], parameters["per_page"]
            chunk = self.repos[(page - 1) * per_page : page * per_page]
            return 200, {}, json.dumps({"total_count": len(self.repos), "repositories": chunk})
        if url in self.answers:
            status, answer_headers, body = self.answers[url]
            if headers and headers.get("If-None-Match") == answer_headers.get("etag"):
                return 304, answer_headers, ""
            return status, answer_headers, body
        return _status(404)

    def config_calls(self) -> list[str]:
        return [url for url, _params, _headers in self.calls if url != _LIST]


class _Requester:
    def __init__(self, server: _Server) -> None:
        self.server = server

    def requestJson(self, verb: str, url: str, parameters: Any = None, headers: Any = None, **_kw: Any) -> _Answer:
        return self.server.answer(url, parameters, headers)

    def requestJsonAndCheck(self, verb: str, url: str, parameters: Any = None, **_kw: Any) -> tuple[Any, Any]:
        status, headers, body = self.requestJson(verb, url, parameters)
        if status >= 400:
            raise GithubException(status, json.loads(body), headers)
        return headers, json.loads(body)

    def createException(self, status: int, headers: dict[str, Any], output: Any) -> Exception:
        return GithubException(status, output, headers)


class _Client:
    def __init__(self, server: _Server) -> None:
        self.requester = _Requester(server)
        self.closed = False

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def clients(monkeypatch):
    built: list[_Client] = []

    def install(server: _Server) -> list[_Client]:
        def build(token: str, **_kw: Any) -> _Client:
            assert token == _TOKEN
            client = _Client(server)
            built.append(client)
            return client

        monkeypatch.setattr(github_client, "build_client", build)
        return built

    return install


class _Minter:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> str:
        self.calls += 1
        return _TOKEN


def _discover(store: MemoryScanStore, *, now: float = NOW, minter: _Minter | None = None) -> tuple[str, ...]:
    return discovery.discover_configured_repos(
        store, mint_token=minter or _Minter(), guard=QuotaGuard(store), now=now, ttl_seconds=TTL
    )


def _record(repos: tuple[str, ...], fetched_at: float, probes: bytes | None = None) -> DiscoveryRecord:
    return DiscoveryRecord(repos, fetched_at, discovery.encode_probes({}) if probes is None else probes)


def test_fresh_record_is_served_with_no_github_call(clients):
    server = _Server([_repo("pytorch/vision")])
    built = clients(server)
    store = MemoryScanStore()
    store.save_discovery(_record(("pytorch/a",), NOW - TTL + 1))
    minter = _Minter()

    assert _discover(store, minter=minter) == ("pytorch/a",)

    assert minter.calls == 0
    assert built == []
    assert server.calls == []


@pytest.mark.parametrize("fetched_at", [NOW - TTL, NOW + 5], ids=["expired", "future"])
def test_expired_or_future_record_refreshes(clients, fetched_at):
    server = _Server([_repo("pytorch/vision")])
    server.answers[_config_url("pytorch/vision")] = _file(_VALID)
    clients(server)
    store = MemoryScanStore()
    store.save_discovery(_record(("pytorch/a",), fetched_at))

    assert _discover(store) == ("pytorch/vision",)


def test_refresh_filters_private_archived_disabled_and_applies_keep_rules(clients):
    server = _Server(
        [
            _repo("pytorch/pytorch"),
            _repo("pytorch/absent"),
            _repo("pytorch/valid"),
            _repo("pytorch/invalid"),
            _repo("pytorch/flaky-known"),
            _repo("pytorch/flaky-new"),
            _repo("pytorch/private", private=True),
            _repo("pytorch/archived", archived=True),
            _repo("pytorch/disabled", disabled=True),
        ]
    )
    server.answers[_config_url("pytorch/valid")] = _file(_VALID)
    server.answers[_config_url("pytorch/invalid")] = _file("mode: [unclosed\n")
    server.answers[_config_url("pytorch/flaky-known")] = _status(500)
    server.answers[_config_url("pytorch/flaky-new")] = _status(500)
    for name in ("private", "archived", "disabled"):
        server.answers[_config_url(f"pytorch/{name}")] = _file(_VALID)
    built = clients(server)
    store = MemoryScanStore()
    store.save_discovery(_record(("pytorch/flaky-known", "pytorch/gone"), NOW - 2 * TTL))
    minter = _Minter()

    repos = _discover(store, minter=minter)

    assert repos == ("pytorch/flaky-known", "pytorch/invalid", "pytorch/pytorch", "pytorch/valid")
    assert minter.calls == 1
    assert {url.split("/")[3] for url in server.config_calls()} == {
        "pytorch",
        "absent",
        "valid",
        "invalid",
        "flaky-known",
        "flaky-new",
    }
    assert all(client.closed for client in built)
    saved = store.load_discovery()
    assert saved is not None
    assert saved.repos == repos
    assert saved.fetched_at == NOW
    assert set(discovery.decode_probes(saved.probes)) == {"pytorch/valid", "pytorch/invalid"}


def test_listing_is_paginated(clients):
    names = [f"pytorch/r{index:03d}" for index in range(101)]
    server = _Server([_repo(name) for name in names])
    server.answers[_config_url("pytorch/r100")] = _file(_VALID)
    clients(server)

    assert _discover(MemoryScanStore()) == ("pytorch/r100",)

    pages = [params["page"] for url, params, _headers in server.calls if url == _LIST and params is not None]
    assert pages == [1, 2]


def test_listing_names_each_repo_once_when_pages_overlap(clients):
    names = [f"pytorch/r{index:03d}" for index in range(100)]
    server = _Server([_repo(name) for name in names])
    server.answers[_config_url("pytorch/r099")] = _file(_VALID)

    def page_answer(url, parameters, headers):
        if url == _LIST and parameters is not None and parameters["page"] == 2:
            server.calls.append((url, parameters, headers))
            body = {"total_count": 101, "repositories": [_repo("pytorch/r099")]}
            return 200, {}, json.dumps(body)
        return _Server.answer(server, url, parameters, headers)

    server.answer = page_answer  # type: ignore[method-assign]
    clients(server)

    assert _discover(MemoryScanStore()) == ("pytorch/r099",)
    assert server.config_calls().count(_config_url("pytorch/r099")) == 1


def test_probe_clients_are_paced_under_the_secondary_rate_limit(clients, monkeypatch):
    server = _Server([_repo(f"pytorch/r{index}") for index in range(10)])
    built = clients(server)
    pacing: list[float] = []
    build = github_client.build_client

    def paced(token: str, **kw: Any) -> Any:
        pacing.append(kw.get("seconds_between_requests", 0.25))
        return build(token, **kw)

    monkeypatch.setattr(github_client, "build_client", paced)

    _discover(MemoryScanStore())

    probe_pacing = pacing[1:]
    assert len(probe_pacing) == 4
    assert set(probe_pacing) == {0.5}
    assert len(built) == 5


def test_listing_stops_on_a_short_page_even_when_total_count_claims_more(clients):
    server = _Server([_repo("pytorch/valid")])
    server.answers[_LIST] = (200, {}, json.dumps({"total_count": 5, "repositories": [_repo("pytorch/valid")]}))
    server.answers[_config_url("pytorch/valid")] = _file(_VALID)
    clients(server)

    assert _discover(MemoryScanStore()) == ("pytorch/valid",)
    assert [url for url, _p, _h in server.calls].count(_LIST) == 1


def test_probe_etag_cache_is_carried_between_refreshes(clients):
    server = _Server([_repo("pytorch/valid")])
    server.answers[_config_url("pytorch/valid")] = _file(_VALID)
    clients(server)
    store = MemoryScanStore()

    assert _discover(store) == ("pytorch/valid",)
    assert _discover(store, now=NOW + TTL) == ("pytorch/valid",)

    config_headers = [headers for url, _p, headers in server.calls if url != _LIST]
    assert config_headers == [None, {"If-None-Match": _ETAG}]
    saved = store.load_discovery()
    assert saved is not None
    assert discovery.decode_probes(saved.probes) == {"pytorch/valid": (_ETAG, _VALID.encode())}


@pytest.mark.parametrize(("known", "kept"), [(True, ("pytorch/boom",)), (False, ())])
def test_probe_exception_is_isolated_per_repo(clients, monkeypatch, caplog, known, kept):
    server = _Server([_repo("pytorch/boom"), _repo("pytorch/valid")])
    clients(server)
    cached = (_ETAG, b"raw")

    def read(client: Any, repo: str, **kwargs: Any) -> CachedSettings:
        if repo == "pytorch/boom":
            raise RuntimeError("probe exploded")
        return CachedSettings(Settings(repo, "valid", None, served=False), None, None)

    monkeypatch.setattr(discovery, "read_settings_cached", read)
    store = MemoryScanStore()
    previous = ("pytorch/boom",) if known else ()
    store.save_discovery(_record(previous, NOW - TTL, discovery.encode_probes({"pytorch/boom": cached})))

    with caplog.at_level(logging.ERROR, logger="greenlight.discovery"):
        repos = _discover(store)

    assert repos == (*kept, "pytorch/valid")
    assert "probe exploded" in caplog.text
    saved = store.load_discovery()
    assert saved is not None
    assert discovery.decode_probes(saved.probes) == {"pytorch/boom": cached}


def test_rate_limit_in_a_probe_aborts_and_trips_the_latch(clients):
    server = _Server([_repo(f"pytorch/r{index}") for index in range(20)])
    server.answers[_config_url("pytorch/r3")] = _status(403, **{"x-ratelimit-remaining": "0"})
    clients(server)
    store = MemoryScanStore()
    store.save_discovery(_record(("pytorch/r1",), NOW - TTL))

    with pytest.raises(Exception) as exc_info:
        _discover(store)

    # A probe running after the trip is refused by the guard's latch instead of answered with a 403.
    assert github_client.is_rate_limit_error(exc_info.value)
    assert store.tripped_until() > NOW
    saved = store.load_discovery()
    assert saved is not None
    assert saved.repos == ("pytorch/r1",)


def test_rate_limit_on_the_listing_is_not_served_stale(clients):
    server = _Server([])
    server.answers[_LIST] = _status(429)
    clients(server)
    store = MemoryScanStore()
    store.save_discovery(_record(("pytorch/a",), NOW - TTL))

    with pytest.raises(GithubException):
        _discover(store)


@pytest.mark.parametrize("age", [TTL, 3 * TTL - 1])
def test_transient_refresh_failure_serves_the_previous_list_within_three_ttls(clients, caplog, age):
    server = _Server([])
    server.answers[_LIST] = _status(502)
    clients(server)
    store = MemoryScanStore()
    store.save_discovery(_record(("pytorch/a",), NOW - age))

    with caplog.at_level(logging.WARNING, logger="greenlight.discovery"):
        assert _discover(store) == ("pytorch/a",)

    assert "transient" in caplog.text
    saved = store.load_discovery()
    assert saved is not None
    assert saved.fetched_at == NOW - age


def test_transient_refresh_failure_raises_past_three_ttls(clients):
    server = _Server([])
    server.answers[_LIST] = _status(502)
    clients(server)
    store = MemoryScanStore()
    store.save_discovery(_record(("pytorch/a",), NOW - 3 * TTL))

    with pytest.raises(GithubException):
        _discover(store)


def test_transient_refresh_failure_with_no_record_raises(clients):
    server = _Server([])
    server.raises[_LIST] = ConnectionError("reset")
    clients(server)

    with pytest.raises(ConnectionError):
        _discover(MemoryScanStore())


def test_non_transient_refresh_failure_raises_even_with_a_fresh_enough_record(clients):
    server = _Server([])
    server.answers[_LIST] = _status(403)
    clients(server)
    store = MemoryScanStore()
    store.save_discovery(_record(("pytorch/a",), NOW - TTL))

    with pytest.raises(GithubException):
        _discover(store)


def test_mint_failure_propagates():
    store = MemoryScanStore()

    def mint() -> str:
        raise ValueError("no secret")

    with pytest.raises(ValueError, match="no secret"):
        discovery.discover_configured_repos(store, mint_token=mint, guard=QuotaGuard(store), now=NOW, ttl_seconds=TTL)


@pytest.mark.parametrize(
    "page",
    [
        pytest.param([], id="not-an-object"),
        pytest.param({"total_count": 1}, id="no-repositories"),
        pytest.param({"total_count": "1", "repositories": []}, id="bad-total"),
        pytest.param({"total_count": 1, "repositories": [{"private": False}]}, id="no-full-name"),
        pytest.param({"total_count": 1, "repositories": ["pytorch/a"]}, id="repo-not-an-object"),
    ],
)
def test_malformed_listing_raises(clients, page):
    server = _Server([])
    server.answers[_LIST] = (200, {}, json.dumps(page))
    clients(server)

    with pytest.raises(ValueError, match="unexpected"):
        _discover(MemoryScanStore())


def test_probes_round_trip():
    probes = {"pytorch/a": ('"e"', b"\x00bytes"), "pytorch/b": ("W/1", b"")}

    assert discovery.decode_probes(discovery.encode_probes(probes)) == probes


@pytest.mark.parametrize(
    "blob",
    [
        pytest.param(b"not gzip", id="not-gzip"),
        pytest.param(gzip.compress(b"not json"), id="not-json"),
        pytest.param(gzip.compress(json.dumps({"version": 2, "probes": {}}).encode()), id="version"),
        pytest.param(gzip.compress(json.dumps(["list"]).encode()), id="not-an-object"),
        pytest.param(gzip.compress(json.dumps({"version": 1}).encode()), id="no-probes"),
        pytest.param(
            gzip.compress(json.dumps({"version": 1, "probes": {"a/b": {"etag": 1, "raw": ""}}}).encode()),
            id="etag-not-string",
        ),
        pytest.param(
            gzip.compress(json.dumps({"version": 1, "probes": {"a/b": {"etag": "e", "raw": "!!"}}}).encode()),
            id="bad-base64",
        ),
        pytest.param(gzip.compress(json.dumps({"version": 1, "probes": {"a/b": "x"}}).encode()), id="entry-shape"),
        pytest.param(gzip.compress(json.dumps({"version": 1, "probes": []}).encode()), id="probes-not-object"),
    ],
)
def test_corrupt_probes_decode_as_empty(caplog, blob):
    with caplog.at_level(logging.WARNING, logger="greenlight.discovery"):
        assert discovery.decode_probes(blob) == {}

    assert "unreadable" in caplog.text


def test_corrupt_stored_probes_refresh_without_conditional_reads(clients):
    server = _Server([_repo("pytorch/valid")])
    server.answers[_config_url("pytorch/valid")] = _file(_VALID)
    clients(server)
    store = MemoryScanStore()
    store.save_discovery(_record(("pytorch/valid",), NOW - TTL, b"garbage"))

    assert _discover(store) == ("pytorch/valid",)
    assert [headers for url, _p, headers in server.calls if url != _LIST] == [None]
