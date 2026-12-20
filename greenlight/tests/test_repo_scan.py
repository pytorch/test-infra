from __future__ import annotations

import base64
import dataclasses
import hashlib
import json
import logging
import re
import time
from datetime import datetime
from typing import TYPE_CHECKING, Any, NoReturn
from unittest.mock import Mock

import pytest
from github import GithubException, RateLimitExceededException, UnknownObjectException
from github.Requester import Requester

from greenlight import drain, github_client, merge_authz, repo_config, repo_scan, writers
from greenlight.approval_backing import BackingReport
from greenlight.constants import REPO_CONFIG_PATH, TARGET_REPO
from greenlight.gate_rules import GateRules
from greenlight.guards import IterationTimeout, ScanDeadline
from greenlight.repo_config import BUILTIN_PYTORCH, RepoEntry
from greenlight.repo_scan import RepoIdentity
from greenlight.scan_memory import ScanMemory
from greenlight.stack_lookup import NativeStackResolver

if TYPE_CHECKING:
    from collections.abc import Callable

_VISION = RepoEntry("pytorch/vision", "greenlight", "gate", "merge_rules", "shadow")
_SNAPSHOT = merge_authz.MergeRulesSnapshot(authorized=frozenset({"alice"}), rules=())
_TOKEN = "t"
_CONFIG_URL = f"/repos/pytorch/vision/contents/{REPO_CONFIG_PATH}"


def _identity(repo: str, *, private: bool = False, branch: str = "main") -> RepoIdentity:
    return RepoIdentity(repo, private, branch)


class _Content:
    def __init__(self, text: str) -> None:
        self.decoded_content = text.encode()
        self.size = len(self.decoded_content)
        self.etag = f'"{hashlib.sha256(self.decoded_content).hexdigest()[:16]}"'


class _ContentsRepo:
    def __init__(self, contents: object) -> None:
        self.contents = contents
        self.paths: list[str] = []

    def get_contents(self, path: str) -> object:
        self.paths.append(path)
        if isinstance(self.contents, BaseException):
            raise self.contents
        return self.contents


class _ContentsRequester:
    """``Github.requester`` answering the conditional contents read from ``repo.contents``, as GitHub would."""

    createException = Requester.createException

    def __init__(self, repo: _ContentsRepo) -> None:
        self.repo = repo
        self.calls: list[tuple[str, str | None]] = []

    def requestJson(
        self,
        verb: str,
        url: str,
        parameters: dict[str, Any] | None = None,
        headers: dict[str, Any] | None = None,
        *,
        follow_302_redirect: bool = False,
    ) -> tuple[int, dict[str, Any], str]:
        condition = None if headers is None else headers.get("If-None-Match")
        self.calls.append((url, condition))
        contents = self.repo.contents
        if isinstance(contents, BaseException):
            raise contents
        assert isinstance(contents, _Content)
        if condition == contents.etag:
            return 304, {"etag": contents.etag}, ""
        entry = {
            "type": "file",
            "encoding": "base64",
            "size": contents.size,
            "content": base64.b64encode(contents.decoded_content).decode(),
        }
        return 200, {"etag": contents.etag}, json.dumps(entry)


class _Client:
    def __init__(self, contents: object = None) -> None:
        self.closed = 0
        self.repo = _ContentsRepo(contents)
        self.requester = _ContentsRequester(self.repo)
        self.names: list[str] = []

    def get_repo(self, full_name_or_id: str) -> _ContentsRepo:
        self.names.append(full_name_or_id)
        return self.repo

    def close(self) -> None:
        self.closed += 1


class _Requester:
    def __init__(self, data: dict[str, object]) -> None:
        self.data = data
        self.calls: list[tuple[str, str]] = []

    def requestJsonAndCheck(self, verb: str, url: str) -> tuple[dict[str, str], dict[str, object]]:
        self.calls.append((verb, url))
        return {}, self.data


class _RequesterClient:
    def __init__(self, data: dict[str, object]) -> None:
        self.requester = _Requester(data)


def test_fetch_identity_reads_what_github_reports():
    client = _RequesterClient({"full_name": "pytorch/Vision", "private": False, "default_branch": "main"})

    identity = repo_scan.fetch_identity(client, "pytorch/vision")

    assert identity == RepoIdentity("pytorch/Vision", False, "main")
    assert client.requester.calls == [("GET", "/repos/pytorch/vision")]


def test_fetch_identity_refuses_an_unexpected_shape():
    with pytest.raises(ValueError, match="unexpected shape"):
        repo_scan.fetch_identity(_RequesterClient({"full_name": "x"}), "pytorch/x")
    with pytest.raises(ValueError, match="unexpected shape"):
        repo_scan.fetch_identity(_RequesterClient(["not", "a", "dict"]), "pytorch/x")  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("identity", "problem"),
    [
        pytest.param(_identity("pytorch/vision"), None, id="passes"),
        pytest.param(_identity("pytorch/Vision"), "GitHub names it 'pytorch/Vision'", id="case"),
        pytest.param(_identity("pytorch/vision", private=True), "it is private", id="private"),
        pytest.param(_identity("pytorch/vision", branch="master"), "its default branch is 'master'", id="branch"),
    ],
)
def test_identity_problem(identity, problem):
    found = repo_scan.identity_problem(_VISION, identity)

    if problem is None:
        assert found is None
    else:
        assert found is not None
        assert problem in found


def test_the_merge_rules_resolver_reads_the_entrys_own_repo(monkeypatch):
    calls: list[str] = []

    def resolve(_client, repo):
        calls.append(repo)
        return _SNAPSHOT

    monkeypatch.setattr(merge_authz, "resolve_merge_rules", resolve)

    assert repo_scan.eligibility_resolver(_VISION)(object()) is _SNAPSHOT  # type: ignore[arg-type]
    assert calls == ["pytorch/vision"]


@pytest.mark.parametrize("minimum_role", ["write", "maintain"])
def test_the_write_permission_resolver_reads_the_entrys_own_writers_at_its_minimum_role(monkeypatch, minimum_role):
    calls: list[tuple[str, str]] = []

    def resolve(_client, repo, *, minimum_role):
        calls.append((repo, minimum_role))
        return _SNAPSHOT

    monkeypatch.setattr(writers, "resolve_writers", resolve)
    monkeypatch.setattr(merge_authz, "resolve_merge_rules", _unexpected_merge_rules_read)

    entry = dataclasses.replace(_VISION, eligibility="write_permission", minimum_role=minimum_role)
    resolver = repo_scan.eligibility_resolver(entry)

    assert resolver(object()) is _SNAPSHOT  # type: ignore[arg-type]
    assert calls == [("pytorch/vision", minimum_role)]
    assert resolver.__name__ == f"{minimum_role}-role writers of pytorch/vision"


def _unexpected_merge_rules_read(_client: object, repo: str) -> NoReturn:
    raise AssertionError(f"a write_permission entry read the merge rules of {repo}")


@pytest.mark.parametrize("eligibility", ["write", "Merge_Rules", ""])
def test_eligibility_resolver_fails_closed_on_an_unknown_eligibility(eligibility):
    entry = dataclasses.replace(_VISION, eligibility=eligibility)

    with pytest.raises(AssertionError, match="Expected code to be unreachable"):
        repo_scan.eligibility_resolver(entry)


def test_the_primary_reads_its_eligibility_patiently_and_others_fail_fast(monkeypatch):
    built: list[tuple[str, str]] = []
    monkeypatch.setattr(github_client, "build_authz_client", lambda token: built.append(("patient", token)))
    monkeypatch.setattr(github_client, "build_client", lambda token: built.append(("fast", token)))

    repo_scan.eligibility_client(BUILTIN_PYTORCH, "t1")()
    repo_scan.eligibility_client(_VISION, "t2")()

    assert built == [("patient", "t1"), ("fast", "t2")]


def test_eligibility_caches_are_made_once_per_repo_eligibility_and_minimum_role_with_their_policy():
    caches: repo_scan.EligibilityCaches = {}
    writers_entry = dataclasses.replace(_VISION, eligibility="write_permission")

    first = repo_scan.eligibility_cache(caches, _VISION, 600.0)
    again = repo_scan.eligibility_cache(caches, _VISION, 5.0)
    other = repo_scan.eligibility_cache(caches, writers_entry, 600.0)
    maintainers = repo_scan.eligibility_cache(
        caches, dataclasses.replace(writers_entry, minimum_role="maintain"), 600.0
    )

    assert first is again
    assert len({id(first), id(other), id(maintainers)}) == 3
    assert set(caches) == {
        ("pytorch/vision", "merge_rules", "write"),
        ("pytorch/vision", "write_permission", "write"),
        ("pytorch/vision", "write_permission", "maintain"),
    }
    assert (first._ttl_seconds, first._max_stale_seconds) == (600.0, 1800.0)


def _file(**fields: str) -> _Content:
    values = {"status_comment": "greenlight", "safety": "gate", "eligibility": "merge_rules", "mode": "shadow"}
    values.update(fields)
    return _Content("".join(f"{key}: {value}\n" for key, value in values.items()))


_MISSING = UnknownObjectException(404)


_ENFORCED = GateRules(enforced=True)


def _backing_report(rules: GateRules | None = _ENFORCED, errors: tuple[str, ...] = ()) -> BackingReport:
    return BackingReport(rules, 0, 0, 0, 0, 0, 0, 0, 0, (), errors)


class _Scan:
    def __init__(self, contents: object, *, identity: RepoIdentity | None = None, failed: tuple[int, ...] = ()):
        self.contents = contents
        self.caches: repo_scan.EligibilityCaches = {}
        self.memories: dict[str, ScanMemory] = {}
        self.review = Mock()
        self.drain = Mock(return_value=drain.DrainReport(1, 0, 0, False, "x", failed))
        self.backing = Mock(return_value=_backing_report())
        self.identity = identity
        self.clients: list[_Client] = []
        self.tokens: list[str] = []

    def _build(self, token: str, **_kwargs: object) -> Any:
        client = _Client(self.contents)
        self.clients.append(client)
        self.tokens.append(token)
        return client

    def run(
        self, make_config: Any, repo: str, *, pr: int | None = None, token: str | None = _TOKEN, **kwargs: Any
    ) -> None:
        repo_scan.scan_repo(
            make_config(github_token=token),
            repo=repo,
            eligibility_caches=self.caches,
            memories=None if pr is not None else self.memories,
            pr=pr,
            bot_login="bot[bot]",
            build_github=self._build,
            get_identity=lambda _client, name: self.identity or _identity(name),
            run_review=self.review,
            run_drain=self.drain,
            run_backing=self.backing,
            ref="main",
            **kwargs,
        )


def test_a_served_repo_runs_the_whole_review_with_its_entry_memory_and_eligibility_cache(make_config, monkeypatch):
    scan = _Scan(_file())
    memory = scan.memories["pytorch/vision"] = ScanMemory()
    memory.off_since(datetime(2026, 1, 1))

    scan.run(make_config, "pytorch/vision")

    kwargs = scan.review.call_args.kwargs
    assert kwargs["entry"] == _VISION
    assert kwargs["optional"] is True
    assert kwargs["memory"] is memory
    assert kwargs["pr"] is None
    assert kwargs["bot_login"] == "bot[bot]"
    assert kwargs["ref"] == "main"
    assert memory.off_since(datetime(2026, 2, 2)) == datetime(2026, 2, 2)
    monkeypatch.setattr(github_client, "build_client", lambda _token: _Client())
    monkeypatch.setattr(merge_authz, "resolve_merge_rules", lambda _client, _repo: _SNAPSHOT)
    assert kwargs["resolve_merge_rules"]() is _SNAPSHOT
    cache = scan.caches[("pytorch/vision", "merge_rules", "write")]
    assert cache._ttl_seconds == make_config().merge_rules_ttl_seconds
    assert all(client.closed == 1 for client in scan.clients)
    scan.drain.assert_not_called()


def test_the_config_is_read_fresh_every_scan_from_the_scanned_repo_with_the_scan_token(make_config):
    scan = _Scan(_file())

    scan.run(make_config, "pytorch/vision")
    scan.contents = _file(mode="off")
    scan.run(make_config, "pytorch/vision")

    assert scan.review.call_count == 1
    assert scan.drain.call_count == 1
    assert scan.tokens[:1] == [_TOKEN]
    reads = [client for client in scan.clients if client.requester.calls]
    assert [[url for url, _condition in client.requester.calls] for client in reads] == [[_CONFIG_URL]] * 2


@pytest.mark.parametrize(
    ("fields", "minimum_role"),
    [
        pytest.param({}, "write", id="default-role"),
        pytest.param({"minimum_role": "maintain"}, "maintain", id="maintain-role"),
    ],
)
def test_a_write_permission_repo_reviews_with_its_writers_through_its_own_cache(
    make_config, monkeypatch, fields, minimum_role
):
    writer_entry = dataclasses.replace(_VISION, eligibility="write_permission", minimum_role=minimum_role)
    scan = _Scan(_file(eligibility="write_permission", **fields))

    scan.run(make_config, "pytorch/vision")

    roles: list[str] = []

    def resolve(_client: object, _repo: str, *, minimum_role: str) -> merge_authz.MergeRulesSnapshot:
        roles.append(minimum_role)
        return _SNAPSHOT

    monkeypatch.setattr(github_client, "build_client", lambda _token: _Client())
    monkeypatch.setattr(writers, "resolve_writers", resolve)
    monkeypatch.setattr(merge_authz, "resolve_merge_rules", _unexpected_merge_rules_read)
    assert scan.review.call_args.kwargs["entry"] == writer_entry
    assert scan.review.call_args.kwargs["resolve_merge_rules"]() is _SNAPSHOT
    assert roles == [minimum_role]
    assert set(scan.caches) == {("pytorch/vision", "write_permission", minimum_role)}


def test_a_pr_recheck_gets_no_memory(make_config):
    scan = _Scan(_MISSING)

    scan.run(make_config, TARGET_REPO, pr=5)

    assert scan.review.call_args.kwargs["memory"] is None
    assert scan.review.call_args.kwargs["pr"] == 5
    assert scan.memories == {}


def test_the_primary_with_no_file_is_served_under_the_builtin_with_no_problem(make_config):
    scan = _Scan(_MISSING)

    scan.run(make_config, TARGET_REPO)

    assert scan.review.call_args.kwargs["entry"] == BUILTIN_PYTORCH
    assert scan.review.call_args.kwargs["optional"] is True


def test_an_invalid_primary_file_runs_only_its_safety_work_then_fails(make_config):
    scan = _Scan(_Content("mode: paused\n"))

    with pytest.raises(RuntimeError, match=r"pytorch/pytorch: invalid config, safety-only under the built-in entry"):
        scan.run(make_config, TARGET_REPO)

    assert scan.review.call_args.kwargs["optional"] is False
    assert scan.review.call_args.kwargs["entry"] == BUILTIN_PYTORCH


def test_a_file_with_an_unknown_key_runs_only_the_safety_work_then_fails(make_config):
    scan = _Scan(_file(extra="1"))

    with pytest.raises(RuntimeError, match=r"pytorch/vision: safety-only: unknown key\(s\) \['extra'\]"):
        scan.run(make_config, "pytorch/vision")

    assert scan.review.call_args.kwargs["optional"] is False
    assert scan.review.call_args.kwargs["entry"] == _VISION


def test_a_refused_repo_gets_no_work_and_fails_with_its_reason(make_config):
    scan = _Scan(_file(mode="<bad>"))

    with pytest.raises(RuntimeError, match="pytorch/vision: invalid config, refused: mode '<bad>' is not one of"):
        scan.run(make_config, "pytorch/vision")

    scan.review.assert_not_called()
    assert all(client.closed == 1 for client in scan.clients)


def test_a_repo_with_no_file_gets_no_work_and_fails(make_config):
    scan = _Scan(_MISSING)

    with pytest.raises(RuntimeError, match=f"pytorch/vision has no GreenLight config at {REPO_CONFIG_PATH}"):
        scan.run(make_config, "pytorch/vision")

    scan.review.assert_not_called()


def test_a_repo_failing_a_live_check_gets_no_work_and_fails(make_config):
    scan = _Scan(_file(), identity=_identity("pytorch/vision", private=True))

    with pytest.raises(RuntimeError, match="refused for this scan: it is private"):
        scan.run(make_config, "pytorch/vision")

    scan.review.assert_not_called()
    assert all(client.closed == 1 for client in scan.clients)


def test_a_live_check_failure_also_reports_the_settings_problem(make_config):
    scan = _Scan(_file(extra="1"), identity=_identity("pytorch/vision", private=True))

    with pytest.raises(RuntimeError, match=r"safety-only: unknown key.*; refused for this scan: it is private"):
        scan.run(make_config, "pytorch/vision")

    scan.review.assert_not_called()


def test_an_off_repo_drains_with_its_memory_instead_of_reviewing(make_config):
    scan = _Scan(_file(mode="off"))

    scan.run(make_config, "pytorch/vision")

    scan.review.assert_not_called()
    kwargs = scan.drain.call_args.kwargs
    assert kwargs["repo"] == "pytorch/vision"
    assert kwargs["memory"] is scan.memories["pytorch/vision"]
    assert kwargs["bot_login"] == "bot[bot]"


def test_a_drain_that_failed_on_a_pr_fails_the_scan(make_config):
    scan = _Scan(_file(mode="off"), failed=(4,))

    with pytest.raises(RuntimeError, match=r"the drain failed on 1 PR\(s\): \[4\]"):
        scan.run(make_config, "pytorch/vision")


def test_a_recheck_of_an_off_repo_does_nothing(make_config, caplog):
    scan = _Scan(_file(mode="off"))

    with caplog.at_level(logging.WARNING, logger="greenlight"):
        scan.run(make_config, "pytorch/vision", pr=3)

    scan.review.assert_not_called()
    scan.drain.assert_not_called()
    assert "pytorch/vision is off: --pr reviews nothing" in caplog.text


@pytest.mark.parametrize("pr", [None, 5], ids=["cold", "recheck"])
def test_a_cold_unreadable_primary_file_serves_the_builtin_entry_and_fails_after_the_work(make_config, pr):
    scan = _Scan(GithubException(502))

    with pytest.raises(RuntimeError, match="config unreadable, serving the built-in entry: GithubException"):
        scan.run(make_config, TARGET_REPO, pr=pr)

    assert scan.review.call_args.kwargs["entry"] == BUILTIN_PYTORCH
    assert scan.review.call_args.kwargs["optional"] is True


@pytest.mark.parametrize("mode", ["off", "shadow"])
def test_a_warm_off_or_shadow_primary_stays_so_on_an_unreadable_read(make_config, mode):
    scan = _Scan(_Content(f"mode: {mode}\n"))
    scan.run(make_config, TARGET_REPO)
    scan.contents = GithubException(502)

    with pytest.raises(RuntimeError, match="config unreadable, serving the last settings read: GithubException"):
        scan.run(make_config, TARGET_REPO)

    if mode == "off":
        assert scan.drain.call_count == 2
        scan.review.assert_not_called()
    else:
        assert scan.review.call_count == 2
        assert scan.review.call_args.kwargs["entry"].mode == "shadow"
        assert scan.review.call_args.kwargs["optional"] is True


def test_a_warm_active_primary_keeps_its_optional_work_on_an_unreadable_read(make_config):
    scan = _Scan(_MISSING)
    scan.run(make_config, TARGET_REPO)
    scan.contents = GithubException(502)

    with pytest.raises(RuntimeError, match="serving the last settings read"):
        scan.run(make_config, TARGET_REPO)

    assert scan.review.call_args.kwargs["entry"] == BUILTIN_PYTORCH
    assert scan.review.call_args.kwargs["optional"] is True


def test_a_warm_invalid_primary_stays_safety_only_on_an_unreadable_read(make_config):
    scan = _Scan(_Content("mode: paused\n"))
    with pytest.raises(RuntimeError, match="invalid config"):
        scan.run(make_config, TARGET_REPO)
    scan.contents = GithubException(502)

    with pytest.raises(RuntimeError, match="serving the last settings read"):
        scan.run(make_config, TARGET_REPO)

    assert scan.review.call_args.kwargs["optional"] is False


def test_a_warm_other_repo_keeps_its_settings_on_an_unreadable_read(make_config):
    scan = _Scan(_file())
    scan.run(make_config, "pytorch/vision")
    scan.contents = GithubException(502)

    with pytest.raises(RuntimeError, match="pytorch/vision: config unreadable, serving the last settings read"):
        scan.run(make_config, "pytorch/vision")

    assert scan.review.call_count == 2
    assert scan.review.call_args.kwargs["entry"] == _VISION
    assert scan.memories["pytorch/vision"].last_settings is not None
    assert scan.memories["pytorch/vision"].last_settings.kind == "valid"


def test_an_unreadable_file_elsewhere_gives_no_work(make_config):
    scan = _Scan(GithubException(403, {"message": "forbidden"}))

    with pytest.raises(RuntimeError, match="pytorch/vision: config unreadable, no work"):
        scan.run(make_config, "pytorch/vision")

    scan.review.assert_not_called()


@pytest.mark.parametrize("error", [RateLimitExceededException(403), IterationTimeout("late")])
def test_a_rate_limit_or_timeout_reading_the_config_stops_the_scan(make_config, error):
    scan = _Scan(error)

    with pytest.raises(type(error)):
        scan.run(make_config, TARGET_REPO)
    scan.review.assert_not_called()
    assert all(client.closed == 1 for client in scan.clients)


def test_a_scan_needs_a_token(make_config):
    with pytest.raises(ValueError, match="PYTORCH_GREENLIGHT_GITHUB_TOKEN"):
        _Scan(_MISSING).run(make_config, TARGET_REPO, token=None)


def test_scan_repo_rejects_invalid_repo_slug_before_touching_github(make_config):
    scan = _Scan(_MISSING)

    with pytest.raises(ValueError, match="invalid repository"):
        scan.run(make_config, "../escape")

    assert scan.clients == []
    assert scan.memories == {}
    scan.review.assert_not_called()


def test_the_config_is_read_on_the_etag_and_bytes_of_the_last_read_which_are_stored_back(make_config):
    contents = _file()
    scan = _Scan(contents)

    scan.run(make_config, "pytorch/vision")
    memory = scan.memories["pytorch/vision"]
    assert (memory.last_settings_etag, memory.last_settings_raw) == (contents.etag, contents.decoded_content)
    scan.run(make_config, "pytorch/vision")

    conditions = [call[1] for client in scan.clients for call in client.requester.calls]
    assert conditions == [None, contents.etag]
    assert [call.kwargs["entry"] for call in scan.review.call_args_list] == [_VISION, _VISION]
    assert memory.last_settings is not None
    assert memory.last_settings.entry == _VISION
    assert all(client.repo.paths == [] for client in scan.clients)


def test_a_changed_file_is_read_whole_and_replaces_the_stored_etag_and_bytes(make_config):
    scan = _Scan(_file())
    scan.run(make_config, "pytorch/vision")
    scan.contents = changed = _file(mode="off")

    scan.run(make_config, "pytorch/vision")

    memory = scan.memories["pytorch/vision"]
    assert (memory.last_settings_etag, memory.last_settings_raw) == (changed.etag, changed.decoded_content)
    assert scan.drain.call_count == 1


def test_an_unreadable_read_keeps_the_stored_etag_bytes_and_settings(make_config):
    contents = _file()
    scan = _Scan(contents)
    scan.run(make_config, "pytorch/vision")
    memory = scan.memories["pytorch/vision"]
    settings = memory.last_settings
    scan.contents = GithubException(502)

    with pytest.raises(RuntimeError, match="serving the last settings read"):
        scan.run(make_config, "pytorch/vision")

    assert (memory.last_settings_etag, memory.last_settings_raw) == (contents.etag, contents.decoded_content)
    assert memory.last_settings is settings


def test_an_absent_file_drops_the_stored_etag_and_bytes(make_config):
    scan = _Scan(_Content("mode: shadow\n"))
    scan.run(make_config, TARGET_REPO)
    scan.contents = _MISSING

    scan.run(make_config, TARGET_REPO)

    memory = scan.memories[TARGET_REPO]
    assert (memory.last_settings_etag, memory.last_settings_raw) == (None, None)
    assert memory.last_settings is not None
    assert memory.last_settings.kind == "absent"


def test_a_pr_recheck_reads_the_config_unconditionally_with_no_cache(make_config):
    scan = _Scan(_file())

    scan.run(make_config, "pytorch/vision", pr=5)

    reads = [client for client in scan.clients if client.repo.paths]
    assert [client.repo.paths for client in reads] == [[REPO_CONFIG_PATH]]
    assert all(client.requester.calls == [] for client in scan.clients)
    assert scan.review.call_args.kwargs["entry"] == _VISION


def _resolve_through(scan: _Scan) -> Any:
    return scan.review.call_args.kwargs["resolve_merge_rules"]()


def _no_default_client(_token: str) -> NoReturn:
    raise AssertionError("the default eligibility client was built")


@pytest.mark.parametrize("repo", [TARGET_REPO, "pytorch/vision"])
def test_an_injected_eligibility_builder_builds_every_repos_refresh_client(make_config, monkeypatch, repo):
    scan = _Scan(_Content("mode: shadow\n") if repo == TARGET_REPO else _file())
    built: list[str] = []
    client = _Client()

    def build(token: str) -> Any:
        built.append(token)
        return client

    scan.run(make_config, repo, build_eligibility_github=build)

    monkeypatch.setattr(github_client, "build_authz_client", _no_default_client)
    monkeypatch.setattr(github_client, "build_client", _no_default_client)
    monkeypatch.setattr(merge_authz, "resolve_merge_rules", lambda used, _repo: _SNAPSHOT if used is client else None)
    assert _resolve_through(scan) is _SNAPSHOT
    assert built == [_TOKEN]
    assert client.closed == 1


@pytest.mark.parametrize(("repo", "kind"), [(TARGET_REPO, "patient"), ("pytorch/vision", "fast")])
def test_without_a_builder_the_primary_refreshes_patiently_and_others_fail_fast(make_config, monkeypatch, repo, kind):
    scan = _Scan(_Content("mode: shadow\n") if repo == TARGET_REPO else _file())
    built: list[tuple[str, str]] = []

    scan.run(make_config, repo)

    monkeypatch.setattr(github_client, "build_authz_client", lambda token: built.append(("patient", token)))
    monkeypatch.setattr(github_client, "build_client", lambda token: built.append(("fast", token)))
    monkeypatch.setattr(merge_authz, "resolve_merge_rules", lambda _client, _repo: _SNAPSHOT)
    assert _resolve_through(scan) is _SNAPSHOT
    assert built == [(kind, _TOKEN)]


def test_leaving_a_drain_checkpoints_the_cleared_memory_before_the_review(make_config):
    scan = _Scan(_file())
    memory = scan.memories["pytorch/vision"] = ScanMemory()
    memory.off_since(datetime(2026, 1, 1))
    events: list[tuple[str, bool]] = []
    scan.review.side_effect = lambda *_args, **_kwargs: events.append(("review", memory.has_drain()))

    def checkpoint(saved: ScanMemory) -> None:
        assert saved is memory
        events.append(("checkpoint", saved.has_drain()))

    scan.run(make_config, "pytorch/vision", on_memory_checkpoint=checkpoint)

    # The second checkpoint follows the gate entry's approval-backing check.
    assert events == [("checkpoint", False), ("checkpoint", False), ("review", False)]


def test_no_checkpoint_without_a_drain_to_clear_while_off_or_on_a_recheck(make_config):
    checkpoint = Mock()
    scan = _Scan(_Content("mode: shadow\n"))
    scan.run(make_config, TARGET_REPO, on_memory_checkpoint=checkpoint)
    scan.run(make_config, TARGET_REPO, pr=3, on_memory_checkpoint=checkpoint)
    scan.contents = _Content("mode: off\n")
    scan.run(make_config, TARGET_REPO, on_memory_checkpoint=checkpoint)

    checkpoint.assert_not_called()
    assert scan.review.call_count == 2
    assert scan.drain.call_count == 1


def test_a_failed_checkpoint_stops_the_scan_before_the_review(make_config):
    scan = _Scan(_file())
    scan.memories["pytorch/vision"] = memory = ScanMemory()
    memory.start_drain_pass(None)

    def checkpoint(_memory: ScanMemory) -> NoReturn:
        raise OSError("table unavailable")

    with pytest.raises(OSError, match="table unavailable"):
        scan.run(make_config, "pytorch/vision", on_memory_checkpoint=checkpoint)

    scan.review.assert_not_called()
    assert not memory.has_drain()


@pytest.mark.parametrize("mode", ["shadow", "off"])
def test_the_deadline_reaches_the_review_and_the_drain(make_config, mode):
    deadline = ScanDeadline.from_remaining(600.0, start=0.0)
    scan = _Scan(_file(mode=mode))

    scan.run(make_config, "pytorch/vision", deadline=deadline)

    called = scan.drain if mode == "off" else scan.review
    assert called.call_args.kwargs["deadline"] is deadline


@pytest.mark.parametrize("mode", ["shadow", "off"])
def test_without_a_deadline_the_review_and_the_drain_get_none(make_config, mode):
    scan = _Scan(_file(mode=mode))

    scan.run(make_config, "pytorch/vision")

    called = scan.drain if mode == "off" else scan.review
    assert called.call_args.kwargs["deadline"] is None


def test_the_eligibility_checkpoint_runs_right_after_the_snapshot_resolves(make_config, monkeypatch):
    events: list[str] = []
    scan = _Scan(_file())

    scan.run(make_config, "pytorch/vision", on_eligibility_checkpoint=lambda: events.append("checkpoint"))

    assert events == []
    monkeypatch.setattr(github_client, "build_client", lambda _token: _Client())

    def resolve(_client: object, _repo: str) -> merge_authz.MergeRulesSnapshot:
        events.append("resolve")
        return _SNAPSHOT

    monkeypatch.setattr(merge_authz, "resolve_merge_rules", resolve)
    assert _resolve_through(scan) is _SNAPSHOT
    assert events == ["resolve", "checkpoint"]


def test_no_eligibility_checkpoint_when_the_snapshot_fails_to_resolve(make_config, monkeypatch):
    checkpoint = Mock()
    scan = _Scan(_file())

    scan.run(make_config, "pytorch/vision", on_eligibility_checkpoint=checkpoint)

    monkeypatch.setattr(github_client, "build_client", lambda _token: _Client())

    def unreadable(_client: object, _repo: str) -> NoReturn:
        raise OSError("merge rules unreadable")

    monkeypatch.setattr(merge_authz, "resolve_merge_rules", unreadable)
    with pytest.raises(OSError, match="merge rules unreadable"):
        _resolve_through(scan)
    checkpoint.assert_not_called()


_SEEDED = merge_authz.MergeRulesSnapshot(authorized=frozenset({"seeded"}), rules=())


def _seed(caches: repo_scan.EligibilityCaches, fetched_at: float, **fields: Any) -> None:
    values: dict[str, Any] = {"repo": "pytorch/vision", "eligibility": "merge_rules", "minimum_role": "write"}
    values.update(fields)
    repo_scan.seed_eligibility(caches, snapshot=_SEEDED, fetched_at=fetched_at, ttl_seconds=600.0, **values)


def test_a_seeded_snapshot_serves_the_matching_entry_without_a_fetch(make_config, monkeypatch):
    scan = _Scan(_file())
    _seed(scan.caches, time.time())

    scan.run(make_config, "pytorch/vision")

    monkeypatch.setattr(github_client, "build_client", _no_default_client)
    monkeypatch.setattr(merge_authz, "resolve_merge_rules", _unexpected_merge_rules_read)
    assert _resolve_through(scan) is _SEEDED
    cache = scan.caches[("pytorch/vision", "merge_rules", "write")]
    assert (cache._ttl_seconds, cache._max_stale_seconds) == (600.0, 1800.0)


@pytest.mark.parametrize(
    ("fields", "age"),
    [
        pytest.param({"eligibility": "write_permission"}, 0.0, id="other-eligibility"),
        pytest.param({"minimum_role": "maintain"}, 0.0, id="other-role"),
        pytest.param({}, 601.0, id="past-ttl"),
    ],
)
def test_a_seed_under_another_key_or_past_its_ttl_fetches_fresh(make_config, monkeypatch, fields, age):
    scan = _Scan(_file())
    _seed(scan.caches, time.time() - age, **fields)

    scan.run(make_config, "pytorch/vision", merge_rules_ttl_seconds=600.0)

    monkeypatch.setattr(github_client, "build_client", lambda _token: _Client())
    monkeypatch.setattr(merge_authz, "resolve_merge_rules", lambda _client, _repo: _SNAPSHOT)
    assert _resolve_through(scan) is _SNAPSHOT


def test_a_seed_keeps_a_snapshot_fetched_later_and_replaces_one_fetched_earlier():
    caches: repo_scan.EligibilityCaches = {}
    key: repo_scan.EligibilityKey = ("pytorch/vision", "merge_rules", "write")
    held = repo_scan.eligibility_cache(caches, _VISION, 600.0)
    held.seed(_SNAPSHOT, 100.0)

    _seed(caches, 50.0)
    assert caches[key].state() == (_SNAPSHOT, 100.0)
    _seed(caches, 100.0)
    assert caches[key].state() == (_SNAPSHOT, 100.0)
    _seed(caches, 150.0)
    assert caches[key].state() == (_SEEDED, 150.0)
    assert caches[key] is held


def test_a_seed_builds_the_resolver_of_its_fields(monkeypatch):
    caches: repo_scan.EligibilityCaches = {}
    calls: list[tuple[str, str]] = []

    def resolve(_client: object, repo: str, *, minimum_role: str) -> merge_authz.MergeRulesSnapshot:
        calls.append((repo, minimum_role))
        return _SNAPSHOT

    monkeypatch.setattr(writers, "resolve_writers", resolve)
    _seed(caches, 0.0, eligibility="write_permission", minimum_role="maintain")

    cache = caches[("pytorch/vision", "write_permission", "maintain")]
    assert cache.snapshot(lambda: _Client()) is _SNAPSHOT  # type: ignore[arg-type,return-value]
    assert calls == [("pytorch/vision", "maintain")]


_ACTIVE_GATE = dataclasses.replace(_VISION, mode="active")


def _active_gate_scan(monkeypatch: pytest.MonkeyPatch, report: Any) -> _Scan:
    monkeypatch.setattr(repo_config, "GATE_ACTIVE_REPOS", frozenset({"pytorch/vision"}))
    scan = _Scan(_file(mode="active"))
    if isinstance(report, BaseException):
        scan.backing.side_effect = report
    else:
        scan.backing.return_value = report
    return scan


def test_a_gate_repo_runs_its_backing_check_and_checkpoints_before_the_review(make_config):
    scan = _Scan(_file())
    memory = scan.memories["pytorch/vision"] = ScanMemory()
    events: list[str] = []

    def back(*_args: Any, **_kwargs: Any) -> BackingReport:
        events.append("backing")
        return _backing_report()

    scan.backing.side_effect = back
    scan.review.side_effect = lambda *_args, **_kwargs: events.append("review")

    scan.run(make_config, "pytorch/vision", on_memory_checkpoint=lambda saved: events.append("checkpoint"))

    assert events == ["backing", "checkpoint", "review"]
    kwargs = scan.backing.call_args.kwargs
    assert (kwargs["entry"], kwargs["memory"], kwargs["bot_login"]) == (_VISION, memory, "bot[bot]")
    assert kwargs["build_github"] == scan._build
    assert scan.review.call_args.kwargs["optional"] is True
    assert scan.review.call_args.kwargs["deadline"] is None


def _deadline_at(authority_at: float, clock: Callable[[], float]) -> ScanDeadline:
    return ScanDeadline(
        authority_at=authority_at,
        scan_at=authority_at + 10,
        dispatch_at=authority_at + 20,
        hard_at=authority_at + 40,
        poke_tail_reserve=5.0,
        monotonic=clock,
    )


@pytest.mark.parametrize(
    ("authority_at", "expected"),
    [
        pytest.param(1060.0, 1060.0, id="eligibility-cutoff-sooner"),
        pytest.param(5000.0, 1120.0, id="backing-sooner"),
    ],
)
def test_the_backing_check_stops_at_its_own_deadline_or_the_scans_eligibility_cutoff(
    make_config, authority_at, expected
):
    scan = _Scan(_file())
    clock = lambda: 1000.0  # noqa: E731
    deadline = _deadline_at(authority_at, clock)

    scan.run(make_config, "pytorch/vision", deadline=deadline)

    assert scan.backing.call_args.kwargs["deadline"] == expected
    assert scan.backing.call_args.kwargs["monotonic"] is clock
    assert scan.review.call_args.kwargs["deadline"] is deadline


def test_without_a_soft_deadline_the_backing_check_stops_at_its_own_on_the_process_clock(make_config, monkeypatch):
    scan = _Scan(_file())
    monkeypatch.setattr(time, "monotonic", lambda: 1000.0)

    scan.run(make_config, "pytorch/vision")

    assert scan.backing.call_args.kwargs["deadline"] == 1120.0
    assert scan.backing.call_args.kwargs["monotonic"] is time.monotonic


def test_the_backing_reports_errors_fail_the_scan_after_the_review(make_config):
    scan = _Scan(_file())
    scan.backing.return_value = _backing_report(errors=("the approval-backing check failed on 1 PR(s): [4]",))

    with pytest.raises(RuntimeError, match=r"pytorch/vision: the approval-backing check failed on 1 PR\(s\): \[4\]"):
        scan.run(make_config, "pytorch/vision")

    assert scan.review.call_args.kwargs["optional"] is True


@pytest.mark.parametrize(
    ("report", "refusal"),
    [
        pytest.param(_backing_report(rules=None), "GreenLight's gate rules could not be read", id="rules-unread"),
        pytest.param(
            _backing_report(rules=GateRules(enforced=False, problems=("a merge_queue rule applies",))),
            "GreenLight's gate is not enforced on pytorch/vision: a merge_queue rule applies",
            id="not-enforced",
        ),
        pytest.param(RuntimeError("listing down"), "GreenLight's gate rules could not be read", id="check-raised"),
    ],
)
def test_an_active_gate_repo_whose_gate_is_not_known_enforced_runs_only_its_safety_work(
    make_config, monkeypatch, report, refusal
):
    scan = _active_gate_scan(monkeypatch, report)

    with pytest.raises(RuntimeError, match=f"only the safety work runs this scan: {re.escape(refusal)}"):
        scan.run(make_config, "pytorch/vision")

    assert scan.review.call_args.kwargs["entry"] == _ACTIVE_GATE
    assert scan.review.call_args.kwargs["optional"] is False


def test_an_active_gate_repo_whose_gate_is_enforced_is_reviewed_whole(make_config, monkeypatch):
    scan = _active_gate_scan(monkeypatch, _backing_report())

    scan.run(make_config, "pytorch/vision")

    assert scan.review.call_args.kwargs["optional"] is True


def test_a_backing_check_that_raises_is_logged_and_an_error_and_a_shadow_repo_is_still_reviewed(make_config, caplog):
    scan = _Scan(_file())
    scan.backing.side_effect = ValueError("BOT_LOGIN must be pytorchgreenlight[bot]")
    checkpoint = Mock()

    with (
        caplog.at_level(logging.ERROR, logger="greenlight"),
        pytest.raises(RuntimeError, match="the approval-backing check failed: BOT_LOGIN must be"),
    ):
        scan.run(make_config, "pytorch/vision", on_memory_checkpoint=checkpoint)

    assert scan.review.call_args.kwargs["optional"] is True
    checkpoint.assert_called_once()
    assert any(record.exc_info for record in caplog.records if "approval-backing check failed" in record.message)


def test_an_iteration_timeout_in_the_backing_check_stops_the_scan(make_config):
    scan = _Scan(_file())
    scan.backing.side_effect = IterationTimeout("late")

    with pytest.raises(IterationTimeout):
        scan.run(make_config, "pytorch/vision")

    scan.review.assert_not_called()


@pytest.mark.parametrize(
    ("repo", "contents"),
    [
        pytest.param(TARGET_REPO, _Content("mode: shadow\n"), id="pytorchbot"),
        pytest.param("pytorch/vision", _file(mode="off"), id="off"),
    ],
)
def test_a_repo_that_does_not_back_approvals_forgets_the_backing_memory(make_config, repo, contents):
    scan = _Scan(contents)
    memory = scan.memories[repo] = ScanMemory()
    memory.backing.start_sweep(datetime(2026, 1, 1), recorded=frozenset())

    scan.run(make_config, repo)

    scan.backing.assert_not_called()
    assert memory.backing == ScanMemory().backing


def test_a_pr_recheck_of_a_gate_repo_runs_no_backing_check(make_config):
    scan = _Scan(_file())

    scan.run(make_config, "pytorch/vision", pr=5)

    scan.backing.assert_not_called()
    assert scan.review.call_args.kwargs["optional"] is True


def test_backs_approvals_is_every_gate_entry_that_is_not_off():
    assert repo_scan.backs_approvals(_VISION)
    assert repo_scan.backs_approvals(_ACTIVE_GATE)
    assert not repo_scan.backs_approvals(dataclasses.replace(_VISION, mode="off"))
    assert not repo_scan.backs_approvals(BUILTIN_PYTORCH)


def test_only_an_active_gate_entry_is_ever_refused():
    for entry in (_VISION, BUILTIN_PYTORCH):
        assert repo_scan.dispatch_refusal(entry, None) is None
    assert repo_scan.dispatch_refusal(_ACTIVE_GATE, _backing_report()) is None
    assert repo_scan.dispatch_refusal(_ACTIVE_GATE, None) == (
        "only the safety work runs this scan: GreenLight's gate rules could not be read"
    )


@pytest.mark.parametrize("given", [pytest.param(True, id="resolver"), pytest.param(False, id="none")])
def test_the_stack_resolver_goes_to_both_the_backing_check_and_the_review(make_config, given):
    scan = _Scan(_file())
    resolver = NativeStackResolver() if given else None

    scan.run(make_config, "pytorch/vision", stack_resolver=resolver)

    assert scan.backing.call_args.kwargs["stack_resolver"] is resolver
    assert scan.review.call_args.kwargs["stack_resolver"] is resolver
