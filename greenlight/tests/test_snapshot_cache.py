import gzip
import json
import logging
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest
import requests
from github import GithubException, RateLimitExceededException
from urllib3.exceptions import ProtocolError

from greenlight import merge_authz, writers
from greenlight.guards import IterationTimeout
from greenlight.snapshot_cache import SnapshotCache, deserialize_merge_rules, is_transient, serialize_merge_rules


def _snapshot(*logins: str) -> merge_authz.MergeRulesSnapshot:
    return merge_authz.MergeRulesSnapshot(authorized=frozenset(logins), rules=())


class _Clock:
    def __init__(self, start: float = 0.0) -> None:
        self.t = start

    def __call__(self) -> float:
        return self.t


class _Client:
    def __init__(self, *, close_error: bool = False) -> None:
        self.closed = 0
        self._close_error = close_error

    def close(self) -> None:
        self.closed += 1
        if self._close_error:
            raise RuntimeError("close boom")


def _cache(
    fetch: Callable[[Any], merge_authz.MergeRulesSnapshot],
    *,
    clock: Callable[[], float] | None = None,
    ttl: float = 600.0,
    max_stale: float = 1800.0,
) -> SnapshotCache[Any, merge_authz.MergeRulesSnapshot]:
    return SnapshotCache(fetch, ttl_seconds=ttl, max_stale_seconds=max_stale, clock=clock or (lambda: 0.0))


def _good_then(error: BaseException) -> Callable[[Any], merge_authz.MergeRulesSnapshot]:
    calls = {"n": 0}

    def fetch(_client: Any) -> merge_authz.MergeRulesSnapshot:
        calls["n"] += 1
        if calls["n"] == 1:
            return _snapshot("good")
        raise error

    return fetch


def test_cache_is_lazy_no_fetch_before_snapshot():
    calls: list[int] = []

    def fetch(_client):
        calls.append(1)
        return _snapshot("alice")

    _cache(fetch)

    assert calls == []


def test_cache_first_snapshot_builds_client_and_passes_it_to_fetch():
    client = _Client()
    fetched: list[object] = []

    def fetch(passed):
        fetched.append(passed)
        return _snapshot("alice")

    cache = _cache(fetch)

    assert cache.snapshot(lambda: client).authorized == frozenset({"alice"})
    assert fetched == [client]


def test_cache_serves_cached_within_ttl_and_refetches_at_the_boundary():
    fetch_calls: list[int] = []

    def fetch(_client):
        fetch_calls.append(1)
        return _snapshot(f"fetch{len(fetch_calls)}")

    clock = _Clock(0.0)
    cache = _cache(fetch, clock=clock)

    assert cache.snapshot(_Client).authorized == frozenset({"fetch1"})
    clock.t = 599.0
    assert cache.snapshot(_Client).authorized == frozenset({"fetch1"})
    clock.t = 600.0
    assert cache.snapshot(_Client).authorized == frozenset({"fetch2"})
    assert len(fetch_calls) == 2


def test_cache_with_zero_ttl_fetches_every_time():
    fetch_calls: list[int] = []

    def fetch(_client):
        fetch_calls.append(1)
        return _snapshot("a")

    cache = _cache(fetch, ttl=0)
    cache.snapshot(_Client)
    cache.snapshot(_Client)

    assert len(fetch_calls) == 2


def test_cache_refetches_when_the_clock_steps_back():
    fetch_calls: list[int] = []

    def fetch(_client):
        fetch_calls.append(1)
        return _snapshot("a")

    clock = _Clock(1000.0)
    cache = _cache(fetch, clock=clock)
    cache.snapshot(_Client)
    clock.t = 10.0
    cache.snapshot(_Client)

    assert len(fetch_calls) == 2


def test_cache_cold_failure_raises():
    def fetch(_client):
        raise RuntimeError("merge_rules down")

    with pytest.raises(RuntimeError, match="merge_rules down"):
        _cache(fetch).snapshot(_Client)


@pytest.mark.parametrize(
    "error",
    [
        GithubException(502),
        requests.exceptions.ConnectionError("reset"),
        requests.exceptions.Timeout("slow"),
        requests.exceptions.RetryError("too many 503 error responses"),
        ProtocolError("aborted"),
        OSError("network down"),
    ],
)
def test_cache_serves_stale_on_a_transient_failure_within_the_bound(caplog, error):
    clock = _Clock(0.0)
    cache = _cache(_good_then(error), clock=clock, max_stale=1800.0)

    cache.snapshot(_Client)
    clock.t = 700.0
    with caplog.at_level(logging.WARNING, logger="greenlight"):
        assert cache.snapshot(_Client).authorized == frozenset({"good"})

    assert "(transient); serving the snapshot fetched 700s ago" in caplog.text
    assert any(record.exc_info is not None for record in caplog.records)


def test_cache_raises_a_transient_failure_past_the_stale_bound():
    clock = _Clock(0.0)
    cache = _cache(_good_then(GithubException(503)), clock=clock, max_stale=1800.0)

    cache.snapshot(_Client)
    clock.t = 1800.0
    with pytest.raises(GithubException):
        cache.snapshot(_Client)


@pytest.mark.parametrize("error", [ValueError("broken yaml"), GithubException(404), GithubException(403)])
def test_cache_raises_a_broken_source_at_once(error):
    clock = _Clock(0.0)
    cache = _cache(_good_then(error), clock=clock)

    cache.snapshot(_Client)
    clock.t = 700.0
    with pytest.raises(type(error)):
        cache.snapshot(_Client)


@pytest.mark.parametrize(
    "error",
    [
        RateLimitExceededException(403),
        GithubException(429),
        GithubException(403, headers={"retry-after": "60"}),
    ],
)
def test_cache_never_serves_stale_on_a_rate_limit(error):
    clock = _Clock(0.0)
    cache = _cache(_good_then(error), clock=clock, ttl=0)

    cache.snapshot(_Client)
    with pytest.raises(type(error)):
        cache.snapshot(_Client)


def test_cache_warm_refetch_propagates_iteration_timeout():
    clock = _Clock(0.0)
    cache = _cache(_good_then(IterationTimeout("iteration exceeded")), clock=clock)

    cache.snapshot(_Client)
    clock.t = 700.0
    # A warm cache must NOT mask the soft timeout as a transient refresh error and serve stale.
    with pytest.raises(IterationTimeout):
        cache.snapshot(_Client)


def test_cache_closes_the_client_after_fetch():
    client = _Client()
    cache = _cache(lambda _c: _snapshot("alice"))

    assert cache.snapshot(lambda: client).authorized == frozenset({"alice"})
    assert client.closed == 1


def test_cache_closes_the_client_even_when_fetch_raises():
    client = _Client()

    def fetch(_client):
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        _cache(fetch).snapshot(lambda: client)
    assert client.closed == 1


def test_cache_swallows_client_close_error(caplog):
    client = _Client(close_error=True)
    cache = _cache(lambda _c: _snapshot("alice"))

    with caplog.at_level(logging.WARNING, logger="greenlight"):
        assert cache.snapshot(lambda: client).authorized == frozenset({"alice"})

    assert client.closed == 1
    assert "failed to close GitHub client" in caplog.text
    assert any(record.exc_info is not None for record in caplog.records)


def test_is_transient_classes():
    assert is_transient(GithubException(500)) is True
    assert is_transient(GithubException(404)) is False
    assert is_transient(GithubException(None)) is False  # type: ignore[arg-type]
    assert is_transient(ValueError("x")) is False
    assert is_transient(requests.exceptions.ConnectionError()) is True


def _counting(
    value: merge_authz.MergeRulesSnapshot,
) -> tuple[list[int], Callable[[Any], merge_authz.MergeRulesSnapshot]]:
    calls: list[int] = []

    def fetch(_client: Any) -> merge_authz.MergeRulesSnapshot:
        calls.append(1)
        return value

    return calls, fetch


def test_state_is_none_until_a_fetch_and_then_the_value_with_its_fetch_time():
    clock = _Clock(42.5)
    _calls, fetch = _counting(_snapshot("fresh"))
    cache = _cache(fetch, clock=clock)

    assert cache.state() is None
    cache.snapshot(_Client)

    assert cache.state() == (_snapshot("fresh"), 42.5)


def test_a_seeded_snapshot_is_served_without_a_fetch_until_its_ttl_runs_out():
    clock = _Clock(1000.0)
    calls, fetch = _counting(_snapshot("fresh"))
    cache = _cache(fetch, clock=clock, ttl=600.0)

    cache.seed(_snapshot("seeded"), 500.0)
    assert cache.state() == (_snapshot("seeded"), 500.0)

    def no_client() -> _Client:
        raise AssertionError("a seeded snapshot inside its TTL builds no client")

    clock.t = 1099.0
    assert cache.snapshot(no_client).authorized == frozenset({"seeded"})
    clock.t = 1100.0
    assert cache.snapshot(_Client).authorized == frozenset({"fresh"})
    assert calls == [1]
    assert cache.state() == (_snapshot("fresh"), 1100.0)


def test_a_seeded_snapshot_from_the_future_is_refetched():
    clock = _Clock(100.0)
    calls, fetch = _counting(_snapshot("fresh"))
    cache = _cache(fetch, clock=clock)

    cache.seed(_snapshot("seeded"), 200.0)

    assert cache.snapshot(_Client).authorized == frozenset({"fresh"})
    assert calls == [1]


def test_a_seeded_snapshot_is_served_stale_on_a_transient_failure_within_the_bound():
    clock = _Clock(1000.0)

    def fetch(_client: Any) -> merge_authz.MergeRulesSnapshot:
        raise GithubException(502)

    cache = _cache(fetch, clock=clock, ttl=600.0, max_stale=1800.0)
    cache.seed(_snapshot("seeded"), 0.0)

    assert cache.snapshot(_Client).authorized == frozenset({"seeded"})
    clock.t = 1800.0
    with pytest.raises(GithubException):
        cache.snapshot(_Client)


@pytest.mark.parametrize("error", [RateLimitExceededException(403), ValueError("broken yaml")])
def test_a_seeded_snapshot_is_never_served_on_a_rate_limit_or_a_broken_source(error):
    def fetch(_client: Any) -> merge_authz.MergeRulesSnapshot:
        raise error

    cache = _cache(fetch, clock=_Clock(700.0))
    cache.seed(_snapshot("seeded"), 0.0)

    with pytest.raises(type(error)):
        cache.snapshot(_Client)


_MERGE_RULES_YAML = """\
- name: Core
  patterns: ["torch/**", "-torch/secret/*"]
  approved_by: [Alice, acme/Reviewers]
- name: Everything
  patterns: ["**"]
  approved_by: [Zoë]
- name: Broken
  patterns: ["torch/{a,b}"]
  approved_by: [bob]
- name: No list
  patterns: "torch/*"
  approved_by: [carol]
- name: Missing patterns
  approved_by: [dave]
- name: Empty list
  patterns: []
  approved_by: [erin]
"""


def _merge_rules_client() -> SimpleNamespace:
    contents = SimpleNamespace(decoded_content=_MERGE_RULES_YAML.encode())
    team = SimpleNamespace(get_members=lambda: [SimpleNamespace(login="Frank"), SimpleNamespace(login="gina")])
    return SimpleNamespace(
        get_repo=lambda _name: SimpleNamespace(get_contents=lambda _path: contents),
        get_organization=lambda _login: SimpleNamespace(get_team_by_slug=lambda _slug: team),
    )


def test_a_merge_rules_snapshot_round_trips_equal_with_matchers_recompiled():
    original = merge_authz.resolve_merge_rules(_merge_rules_client(), "pytorch/pytorch")
    assert [rule.valid for rule in original.rules] == [True, True, False, False, False, True]

    decoded = deserialize_merge_rules(serialize_merge_rules(original))

    assert decoded == original
    assert [(r.valid, r.covers_all) for r in decoded.rules] == [(r.valid, r.covers_all) for r in original.rules]
    files = ["torch/a.py", "torch/secret/key", "docs/x.md"]
    for path in files:
        assert [r.covers([path]) for r in decoded.rules] == [r.covers([path]) for r in original.rules]


def test_an_invalid_rule_stored_with_no_patterns_never_comes_back_as_a_catch_all():
    original = merge_authz.resolve_merge_rules(_merge_rules_client(), "pytorch/pytorch")
    no_list = original.rules[3]

    decoded = deserialize_merge_rules(serialize_merge_rules(original)).rules[3]

    assert no_list.patterns == ()
    assert not decoded.valid
    assert not decoded.covers(["anything.py"])


@pytest.mark.parametrize("minimum_role", ["write", "maintain"])
def test_a_writers_snapshot_round_trips_equal_as_one_valid_catch_all_rule(minimum_role):
    collaborators = [SimpleNamespace(login="Alice", type="User"), SimpleNamespace(login="Ünï", type="User")]
    client = SimpleNamespace(
        get_repo=lambda _name: SimpleNamespace(get_collaborators=lambda affiliation, permission: collaborators)
    )
    original = writers.resolve_writers(client, "pytorch/vision", minimum_role=minimum_role)

    decoded = deserialize_merge_rules(serialize_merge_rules(original))

    assert decoded == original
    (rule,) = decoded.rules
    assert (rule.name, rule.valid, rule.covers_all) == (writers.REPO_ROLE_RULE, True, True)


def test_serialize_merge_rules_is_deterministic():
    snapshot = merge_authz.resolve_merge_rules(_merge_rules_client(), "pytorch/pytorch")

    assert serialize_merge_rules(snapshot) == serialize_merge_rules(snapshot)


def _rules_blob(form: object) -> bytes:
    return gzip.compress(json.dumps(form).encode())


def _rules_form(**changes: object) -> bytes:
    form: dict[str, object] = {"version": 1, "authorized": ["alice"], "rules": [["r", ["**"], ["alice"], True]]}
    form.update(changes)
    return _rules_blob(form)


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(b"", id="empty"),
        pytest.param(b"not gzip", id="not-gzip"),
        pytest.param(gzip.compress(b"{not json"), id="not-json"),
        pytest.param(_rules_blob([1]), id="not-an-object"),
        pytest.param(_rules_form(version=2), id="unknown-version"),
        pytest.param(_rules_form(version=True), id="bool-version"),
        pytest.param(_rules_form(authorized="alice"), id="authorized-not-array"),
        pytest.param(_rules_form(authorized=[1]), id="authorized-not-strings"),
        pytest.param(_rules_form(authorized=[]), id="authorized-empty"),
        pytest.param(_rules_form(rules={}), id="rules-not-array"),
        pytest.param(_rules_form(rules=[["r", ["**"], ["alice"]]]), id="rule-too-short"),
        pytest.param(_rules_form(rules=[[1, ["**"], ["alice"], True]]), id="name-not-string"),
        pytest.param(_rules_form(rules=[["r", ["**"], ["alice"], 1]]), id="valid-not-bool"),
        pytest.param(_rules_form(rules=[["r", "**", ["alice"], True]]), id="patterns-not-array"),
        pytest.param(_rules_form(rules=[["r", ["**"], [None], True]]), id="approvers-not-strings"),
        pytest.param(_rules_form(rules=[["r", ["{x}"], ["alice"], True]]), id="valid-rule-no-longer-compiles"),
    ],
)
def test_deserialize_merge_rules_raises_value_error_on_corrupt_data(data):
    with pytest.raises(ValueError):
        deserialize_merge_rules(data)


def test_the_form_used_for_corruption_cases_decodes():
    assert deserialize_merge_rules(_rules_form()).rules[0].covers_all


def test_deserialize_merge_rules_lets_an_iteration_timeout_through(monkeypatch):
    def timeout(_data: bytes) -> bytes:
        raise IterationTimeout("iteration exceeded")

    monkeypatch.setattr(gzip, "decompress", timeout)

    with pytest.raises(IterationTimeout):
        deserialize_merge_rules(b"anything")
