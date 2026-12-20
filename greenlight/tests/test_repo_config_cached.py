from __future__ import annotations

import base64
import dataclasses
import http.server
import json
import logging
import threading
from typing import TYPE_CHECKING, Any

import pytest
from github import GithubException, RateLimitExceededException
from github.Requester import Requester

from greenlight import repo_config
from greenlight.constants import CONFIG_MAX_BYTES, REPO_CONFIG_PATH, TARGET_REPO
from greenlight.guards import IterationTimeout
from greenlight.repo_config import BUILTIN_PYTORCH, CachedSettings, RepoEntry, Settings

if TYPE_CHECKING:
    from collections.abc import Iterator

    from github import Github

_VISION = "pytorch/vision"
_URL = f"/repos/{_VISION}/contents/{REPO_CONFIG_PATH}"
_ETAG = 'W/"0123abcd"'
_VISION_FILE = "status_comment: greenlight\nsafety: gate\neligibility: merge_rules\nmode: shadow\n"
_PYTORCH_FILE = "status_comment: drci\nsafety: pytorchbot\neligibility: merge_rules\nmode: off\n"
_VISION_SETTINGS = Settings(
    _VISION, "valid", RepoEntry(_VISION, "greenlight", "gate", "merge_rules", "shadow"), served=True
)

_Answer = tuple[int, dict[str, Any], str]


def _entry(text: str | bytes, **fields: object) -> dict[str, object]:
    data = text.encode() if isinstance(text, str) else text
    entry: dict[str, object] = {
        "type": "file",
        "encoding": "base64",
        "size": len(data),
        "name": "config.yml",
        "path": REPO_CONFIG_PATH,
        "content": base64.encodebytes(data).decode(),
    }
    entry.update(fields)
    return entry


def _ok(text: str | bytes, *, etag: str | None = _ETAG, **fields: object) -> _Answer:
    return 200, ({} if etag is None else {"etag": etag}), json.dumps(_entry(text, **fields))


def _error(status: int, message: str, **headers: str) -> _Answer:
    return status, headers, json.dumps({"message": message})


_NOT_MODIFIED: _Answer = (304, {"etag": _ETAG}, "")


class _Requester:
    """``Github.requester`` answering ``requestJson`` from a script, with PyGithub's own ``createException``."""

    createException = Requester.createException

    def __init__(self, answer: _Answer | BaseException) -> None:
        self.answer = answer
        self.calls: list[tuple[str, str, dict[str, Any] | None, bool]] = []

    def requestJson(
        self,
        verb: str,
        url: str,
        parameters: dict[str, Any] | None = None,
        headers: dict[str, Any] | None = None,
        *,
        follow_302_redirect: bool = False,
    ) -> _Answer:
        self.calls.append((verb, url, headers, follow_302_redirect))
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer


class _Client:
    def __init__(self, answer: _Answer | BaseException) -> None:
        self.requester = _Requester(answer)


def _cached(answer: _Answer | BaseException, repo: str = _VISION, **kwargs: Any) -> CachedSettings:
    return repo_config.read_settings_cached(_Client(answer), repo, **kwargs)


def test_a_cold_read_asks_without_a_condition_and_captures_the_etag_and_bytes():
    client = _Client(_ok(_VISION_FILE))

    outcome = repo_config.read_settings_cached(client, _VISION)

    assert outcome == CachedSettings(_VISION_SETTINGS, _ETAG, _VISION_FILE.encode())
    assert client.requester.calls == [("GET", _URL, None, True)]


@pytest.mark.parametrize(
    ("cached_etag", "cached_raw"),
    [(_ETAG, None), (None, b"mode: off\n"), (None, None)],
    ids=["etag-only", "raw-only", "neither"],
)
def test_if_none_match_needs_both_cached_values(cached_etag, cached_raw):
    client = _Client(_ok(_VISION_FILE))

    repo_config.read_settings_cached(client, _VISION, cached_etag=cached_etag, cached_raw=cached_raw)

    assert client.requester.calls == [("GET", _URL, None, True)]


def test_a_304_re_parses_the_cached_bytes_and_keeps_the_cache():
    client = _Client(_NOT_MODIFIED)
    raw = _VISION_FILE.replace("mode: shadow", "mode: off").encode()

    outcome = repo_config.read_settings_cached(client, _VISION, cached_etag=_ETAG, cached_raw=raw)

    assert client.requester.calls == [("GET", _URL, {"If-None-Match": _ETAG}, True)]
    assert outcome.settings == repo_config.parse_settings(_VISION, raw)
    assert outcome.settings.entry is not None
    assert outcome.settings.entry.mode == "off"
    assert (outcome.etag, outcome.raw) == (_ETAG, raw)


def test_a_304_re_parse_applies_the_current_validation():
    stale = b"status_comment: greenlight\nsafety: gate\neligibility: merge_rules\nmode: active\n"

    outcome = _cached(_NOT_MODIFIED, cached_etag=_ETAG, cached_raw=stale)

    assert outcome.settings.kind == "invalid"
    assert outcome.settings.problem is not None
    assert "safety: gate with mode: active is only for" in outcome.settings.problem
    assert (outcome.etag, outcome.raw) == (_ETAG, stale)


def test_a_changed_file_replaces_the_cache():
    outcome = _cached(_ok(_VISION_FILE, etag='W/"new"'), cached_etag=_ETAG, cached_raw=_STALE)

    assert outcome == CachedSettings(_VISION_SETTINGS, 'W/"new"', _VISION_FILE.encode())


def test_an_answer_without_an_etag_caches_no_etag():
    assert _cached(_ok(_VISION_FILE, etag=None)) == CachedSettings(_VISION_SETTINGS, None, _VISION_FILE.encode())


def test_an_absent_file_drops_the_cache():
    outcome = _cached(_error(404, "Not Found"), cached_etag=_ETAG, cached_raw=_STALE)

    assert outcome == CachedSettings(Settings(_VISION, "absent", None, served=False), None, None)


_STALE = b"mode: off\n"


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        pytest.param((200, {"etag": _ETAG}, json.dumps([_entry("x")])), "it is a directory, not a file", id="dir"),
        pytest.param(_ok(_VISION_FILE, type="symlink"), "it is a symlink, not a file", id="symlink"),
        pytest.param(_ok(_VISION_FILE, type="submodule"), "it is a submodule, not a file", id="submodule"),
        pytest.param(_ok(_VISION_FILE, size=CONFIG_MAX_BYTES + 1), "byte limit", id="api-size-over-cap"),
        pytest.param(_ok("", encoding="none"), "unsupported encoding 'none', not base64", id="encoding-none"),
        pytest.param(_ok(_VISION_FILE, encoding=None), "unsupported encoding None, not base64", id="encoding-null"),
        pytest.param(_ok(_VISION_FILE, content="abc"), "its content is not valid base64", id="bad-base64"),
        pytest.param(_ok(_VISION_FILE, content=None), "its content is a NoneType, not base64 text", id="no-content"),
    ],
)
def test_a_structurally_invalid_answer_is_invalid_and_drops_the_cache(answer, reason):
    vision = _cached(answer, cached_etag=_ETAG, cached_raw=_STALE)
    primary = _cached(answer, TARGET_REPO)

    assert vision == CachedSettings(vision.settings, None, None)
    assert (vision.settings.kind, vision.settings.entry, vision.settings.served) == ("invalid", None, False)
    assert primary == CachedSettings(primary.settings, None, None)
    assert (primary.settings.kind, primary.settings.entry) == ("invalid", BUILTIN_PYTORCH)
    assert primary.settings.served is False
    assert vision.settings.problem is not None
    assert reason in vision.settings.problem


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        pytest.param("mode: [", "not valid YAML", id="bad-yaml"),
        pytest.param("#" * (CONFIG_MAX_BYTES + 1), "byte limit", id="decoded-over-cap"),
    ],
)
def test_an_invalid_file_body_is_cached_so_a_304_re_parses_it(text, reason):
    outcome = _cached(_ok(text, size=0), cached_etag='W/"old"', cached_raw=_STALE)

    assert outcome == CachedSettings(repo_config.parse_settings(_VISION, text.encode()), _ETAG, text.encode())
    assert outcome.settings.kind == "invalid"
    assert outcome.settings.problem is not None
    assert reason in outcome.settings.problem


def test_a_304_nobody_asked_for_is_unreadable():
    outcome = _cached((304, {}, ""))

    assert (outcome.settings.kind, outcome.etag, outcome.raw) == ("unreadable", None, None)


_LAST = Settings(TARGET_REPO, "valid", dataclasses.replace(BUILTIN_PYTORCH, mode="off"), True)


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param(_error(502, "Bad Gateway"), id="5xx"),
        pytest.param(_error(403, "Resource not accessible by integration"), id="403"),
        pytest.param(ConnectionError("reset"), id="network"),
        pytest.param((200, {}, "[not json"), id="malformed-json"),
        pytest.param((200, {}, '"a string"'), id="json-string"),
        pytest.param((200, {}, ""), id="empty-body"),
        pytest.param((502, {}, "upstream down"), id="text-body"),
    ],
)
def test_an_unreadable_file_keeps_the_callers_cache_and_serves_last(answer, caplog):
    with caplog.at_level(logging.ERROR, logger="greenlight"):
        cold = _cached(answer, TARGET_REPO)
        warm = _cached(answer, TARGET_REPO, last=_LAST, cached_etag=_ETAG, cached_raw=_STALE)
        etag_only = _cached(answer, TARGET_REPO, cached_etag=_ETAG)

    assert (cold.settings.kind, cold.settings.entry, cold.settings.served) == ("unreadable", BUILTIN_PYTORCH, True)
    assert (cold.etag, cold.raw) == (None, None)
    assert (warm.settings.kind, warm.settings.entry, warm.settings.served) == ("unreadable", _LAST.entry, True)
    assert warm.settings.problem is not None
    assert warm.settings.problem.startswith("config unreadable, serving the last settings read: ")
    assert (warm.etag, warm.raw) == (_ETAG, b"mode: off\n")
    assert (etag_only.etag, etag_only.raw) == (_ETAG, None)
    assert any(record.exc_info is not None for record in caplog.records)


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        pytest.param(_error(403, "API rate limit exceeded for user"), RateLimitExceededException, id="403-primary"),
        pytest.param(_error(403, "forbidden", **{"x-ratelimit-remaining": "0"}), GithubException, id="403-headers"),
        pytest.param(_error(403, "forbidden", **{"retry-after": "60"}), GithubException, id="403-retry-after"),
        pytest.param(_error(429, "secondary rate limit"), GithubException, id="429"),
        pytest.param(IterationTimeout("late"), IterationTimeout, id="timeout"),
    ],
)
def test_a_rate_limit_or_timeout_is_re_raised(answer, error):
    with pytest.raises(error) as raised:
        _cached(answer, TARGET_REPO, last=_LAST, cached_etag=_ETAG, cached_raw=_STALE)

    if isinstance(answer, tuple):
        assert getattr(raised.value, "status", None) == answer[0]


def test_a_bad_slug_raises_before_any_request():
    client = _Client(_ok(_VISION_FILE))

    with pytest.raises(ValueError, match="invalid repository"):
        repo_config.read_settings_cached(client, "../escape")

    assert client.requester.calls == []


class _Served(http.server.BaseHTTPRequestHandler):
    """Answers every GET with the class's current ``answer`` and records the If-None-Match it got."""

    answer: _Answer
    conditions: list[str | None]

    def do_GET(self) -> None:
        type(self).conditions.append(self.headers.get("If-None-Match"))
        status, headers, body = type(self).answer
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: object) -> None: ...


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Github, type[_Served]]]:
    """A real PyGithub client against a local server whose answer each test sets."""
    import github as pygithub
    import requests

    handler = type("Handler", (_Served,), {"answer": _ok(_VISION_FILE), "conditions": []})
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    real_session = requests.Session

    def _local_session() -> requests.Session:
        session = real_session()
        session.trust_env = False
        return session

    monkeypatch.setattr(requests, "Session", _local_session)
    client = pygithub.Github(base_url=f"http://127.0.0.1:{server.server_address[1]}", lazy=True, retry=None)
    try:
        yield client, handler
    finally:
        client.close()
        server.shutdown()
        server.server_close()


def test_a_real_client_sends_the_condition_and_reads_a_304(github):
    client, served = github
    served.answer = _ok(_VISION_FILE)

    first = repo_config.read_settings_cached(client, _VISION)
    served.answer = (304, {"etag": _ETAG}, "")
    second = repo_config.read_settings_cached(client, _VISION, cached_etag=first.etag, cached_raw=first.raw)

    assert first == CachedSettings(_VISION_SETTINGS, _ETAG, _VISION_FILE.encode())
    assert second == first
    assert served.conditions == [None, _ETAG]


_EQUIVALENCE_CASES = [
    pytest.param(_error(404, "Not Found"), id="absent"),
    pytest.param(_ok(_VISION_FILE), id="valid"),
    pytest.param(_ok(_VISION_FILE + "gate_workflow: x\n"), id="valid-unknown-key"),
    pytest.param(_ok(_PYTORCH_FILE), id="primary-file"),
    pytest.param(_ok("mode: shadow\nsafety: gate\nextra: 1\n"), id="primary-ignored-fields"),
    pytest.param(_ok("mode: ["), id="invalid-yaml"),
    pytest.param(_ok("mode: active\n"), id="invalid-values"),
    pytest.param((200, {}, json.dumps([_entry("x"), _entry("y")])), id="directory"),
    pytest.param(_ok(_VISION_FILE, type="symlink"), id="symlink"),
    pytest.param(_ok(_VISION_FILE, size=CONFIG_MAX_BYTES + 1), id="too-big"),
    pytest.param(_ok("", encoding="none"), id="encoding-none"),
    pytest.param(_error(502, "Bad Gateway"), id="unreadable-5xx"),
    pytest.param(_error(403, "Resource not accessible by integration"), id="unreadable-403"),
    pytest.param((502, {}, "upstream down"), id="unreadable-text-body"),
]


def _logged(caplog: pytest.LogCaptureFixture) -> list[tuple[int, str]]:
    found = [(record.levelno, record.getMessage()) for record in caplog.records]
    caplog.clear()
    return found


@pytest.mark.parametrize("repo", [TARGET_REPO, _VISION])
@pytest.mark.parametrize("last", [None, _LAST], ids=["cold", "with-last"])
@pytest.mark.parametrize("answer", _EQUIVALENCE_CASES)
def test_the_outcome_and_logging_equal_read_settings(github, caplog, answer, last, repo):
    client, served = github
    served.answer = answer
    last = None if last is None else dataclasses.replace(last, repo=repo)

    with caplog.at_level(logging.DEBUG, logger="greenlight"):
        expected = repo_config.read_settings(client, repo, last=last)
        expected_logs = _logged(caplog)
        cached = repo_config.read_settings_cached(client, repo, last=last)
        cached_logs = _logged(caplog)

    assert cached.settings == expected
    assert cached_logs == expected_logs
