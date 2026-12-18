from __future__ import annotations

import json
import logging
from types import SimpleNamespace
from typing import Any

import pytest
from github import GithubException

from greenlight import merge_authz
from greenlight.guards import IterationTimeout
from greenlight.quota import QuotaGuard, RateLimitActiveError
from greenlight.scan_store import MemoryScanStore, StackFallbackRecord
from greenlight.stack_lookup import STICKY_WINDOW_SECONDS, NativeStackResolver

NOW = 1_000_000.0
REPO = "pytorch/pytorch"
WINDOW = STICKY_WINDOW_SECONDS


class _Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> float:
        return self.now


def _graphql(trunk: str | None) -> dict[str, Any]:
    stack = None if trunk is None else {"baseRefName": trunk}
    return {"data": {"repository": {"pullRequest": {"stack": stack}}}}


def _listed(number: int, trunk: str | None) -> dict[str, Any]:
    item: dict[str, Any] = {"number": number}
    if trunk is not None:
        item["stack"] = {"base": {"ref": trunk}}
    return item


class _Requester:
    """Answers the GraphQL query with ``graphql`` and the head listing with ``listing``; an exception raises."""

    def __init__(self, *, graphql: object = None, listing: object = None) -> None:
        self.graphql = graphql
        self.listing = listing
        self.graphql_calls: list[dict[str, Any]] = []
        self.list_calls: list[tuple[str, str, dict[str, Any] | None]] = []

    def graphql_query(self, query: str, variables: dict[str, Any]) -> tuple[dict[str, Any], Any]:
        self.graphql_calls.append(variables)
        if isinstance(self.graphql, BaseException):
            raise self.graphql
        return {}, self.graphql

    def requestJsonAndCheck(
        self, verb: str, url: str, parameters: dict[str, Any] | None = None
    ) -> tuple[dict[str, Any], Any]:
        self.list_calls.append((verb, url, parameters))
        if isinstance(self.listing, BaseException):
            raise self.listing
        return {}, self.listing


class _Client:
    def __init__(self, requester: _Requester) -> None:
        self.requester = requester


def _client(*, graphql: object = None, listing: object = None) -> tuple[_Client, _Requester]:
    requester = _Requester(graphql=graphql, listing=listing)
    return _Client(requester), requester


def _pr(*, native: str | None = None, head: dict[str, Any] | None = None) -> SimpleNamespace:
    raw: dict[str, Any] = {"head": {"label": "pytorch:part-2", "ref": "part-2"} if head is None else head}
    if native is not None:
        raw["stack"] = {"base": {"ref": native}}
    return SimpleNamespace(
        raw_data=raw, base=SimpleNamespace(ref="part-1"), head=SimpleNamespace(ref="part-2", sha="a" * 40)
    )


def _resolver(clock: _Clock, store: MemoryScanStore | None = None) -> NativeStackResolver:
    return NativeStackResolver(store, clock=clock)


class _FailingStore:
    def __init__(self) -> None:
        self.saved: list[StackFallbackRecord] = []

    def load_stack_fallback(self) -> StackFallbackRecord | None:
        raise OSError("table unreachable")

    def save_stack_fallback(self, record: StackFallbackRecord) -> None:
        raise OSError("table unreachable")


# --- native ---


def test_native_answers_with_no_request() -> None:
    client, requester = _client(graphql=AssertionError("asked GraphQL"), listing=AssertionError("listed"))

    assert _resolver(_Clock()).trunk(client, REPO, 7, _pr(native="main")) == "main"
    assert requester.graphql_calls == []
    assert requester.list_calls == []


# --- GraphQL ---


def test_graphql_answers_when_native_is_missing_and_latches_it_for_the_window(caplog: pytest.LogCaptureFixture) -> None:
    clock, store = _Clock(), MemoryScanStore()
    client, requester = _client(graphql=_graphql("main"), listing=AssertionError("listed"))
    resolver = _resolver(clock, store)

    with caplog.at_level(logging.INFO, logger="greenlight.stack_lookup"):
        assert resolver.trunk(client, REPO, 7, _pr()) == "main"

    assert requester.graphql_calls == [{"owner": "pytorch", "name": "pytorch", "number": 7}]
    assert store.load_stack_fallback() == StackFallbackRecord("graphql", NOW + WINDOW)
    assert "GraphQL stack lookup answered 'main'" in caplog.text
    assert "switched to the graphql fallback" in caplog.text
    clock.now += WINDOW - 1
    requester.graphql = _graphql("release/2.9")
    assert resolver.trunk(client, REPO, 8, _pr(native="main")) == "release/2.9"
    assert store.load_stack_fallback() == StackFallbackRecord("graphql", NOW + WINDOW)


def test_graphql_saying_no_stack_reads_as_none_and_latches_nothing() -> None:
    store = MemoryScanStore()
    client, requester = _client(graphql=_graphql(None), listing=AssertionError("listed"))

    assert _resolver(_Clock(), store).trunk(client, REPO, 7, _pr()) is None
    assert requester.list_calls == []
    assert store.load_stack_fallback() is None


@pytest.mark.parametrize(
    "graphql",
    [
        pytest.param(GithubException(400, {"errors": [{"type": "RATE_LIMITED"}]}), id="rate-limited"),
        pytest.param(GithubException(502), id="bad-gateway"),
        pytest.param(TimeoutError("read timed out"), id="timeout"),
        pytest.param([], id="not-an-object"),
        pytest.param({"data": None}, id="no-data"),
        pytest.param({"data": {"repository": None}}, id="no-repository"),
        pytest.param({"data": {"repository": {"pullRequest": None}}}, id="no-pull-request"),
        pytest.param({"data": {"repository": {"pullRequest": {"stack": "main"}}}}, id="stack-not-an-object"),
        pytest.param({"data": {"repository": {"pullRequest": {"stack": {}}}}}, id="no-base-ref-name"),
    ],
)
def test_head_listing_answers_when_graphql_fails_and_latches_it(
    graphql: object, caplog: pytest.LogCaptureFixture
) -> None:
    clock, store = _Clock(), MemoryScanStore()
    client, requester = _client(graphql=graphql, listing=[_listed(6, None), _listed(7, "main")])
    resolver = _resolver(clock, store)

    with caplog.at_level(logging.INFO, logger="greenlight.stack_lookup"):
        assert resolver.trunk(client, REPO, 7, _pr()) == "main"

    assert requester.list_calls == [
        ("GET", "/repos/pytorch/pytorch/pulls", {"head": "pytorch:part-2", "state": "all", "per_page": 100})
    ]
    assert store.load_stack_fallback() == StackFallbackRecord("head_list", NOW + WINDOW)
    assert "GraphQL stack lookup failed" in caplog.text
    assert "switched to the head_list fallback" in caplog.text
    clock.now += 60
    assert resolver.trunk(client, REPO, 7, _pr(native="main")) == "main"
    assert len(requester.graphql_calls) == 1


def test_a_failing_graphql_inside_its_window_moves_to_the_head_listing() -> None:
    clock = _Clock()
    client, requester = _client(graphql=_graphql("main"), listing=[_listed(7, "main")])
    resolver = _resolver(clock)
    resolver.trunk(client, REPO, 7, _pr())

    clock.now += 100
    requester.graphql = GithubException(502)
    assert resolver.trunk(client, REPO, 7, _pr()) == "main"
    clock.now += 100
    assert resolver.trunk(client, REPO, 7, _pr()) == "main"

    assert len(requester.graphql_calls) == 2
    assert len(requester.list_calls) == 2


def test_a_head_listing_without_a_trunk_inside_a_graphql_window_keeps_graphql() -> None:
    clock, store = _Clock(), MemoryScanStore()
    client, requester = _client(graphql=_graphql("main"), listing=[_listed(7, None)])
    resolver = _resolver(clock, store)
    resolver.trunk(client, REPO, 7, _pr())

    requester.graphql = GithubException(502)
    assert resolver.trunk(client, REPO, 7, _pr()) is None
    assert store.load_stack_fallback() == StackFallbackRecord("graphql", NOW + WINDOW)


# --- every method failing ---


def test_every_method_failing_raises_and_logs(caplog: pytest.LogCaptureFixture) -> None:
    store = MemoryScanStore()
    client, _ = _client(graphql=GithubException(502), listing=GithubException(503))

    with caplog.at_level(logging.WARNING, logger="greenlight.stack_lookup"), pytest.raises(GithubException):
        _resolver(_Clock(), store).trunk(client, REPO, 7, _pr())

    assert "every stack lookup failed" in caplog.text
    assert store.load_stack_fallback() is None


def test_a_failing_head_listing_inside_its_window_raises_without_asking_graphql() -> None:
    store = MemoryScanStore()
    store.save_stack_fallback(StackFallbackRecord("head_list", NOW + 60))
    client, requester = _client(graphql=_graphql("main"), listing=ValueError("bad page"))

    with pytest.raises(ValueError, match="bad page"):
        _resolver(_Clock(), store).trunk(client, REPO, 7, _pr(native="main"))
    assert requester.graphql_calls == []


@pytest.mark.parametrize("error", [IterationTimeout(), RateLimitActiveError(NOW + 60)])
@pytest.mark.parametrize("where", ["graphql", "listing"])
def test_a_timeout_or_an_active_rate_limit_propagates_untouched(error: Exception, where: str) -> None:
    graphql: object = error if where == "graphql" else GithubException(502)
    client, requester = _client(graphql=graphql, listing=error if where == "listing" else [])

    with pytest.raises(type(error)):
        _resolver(_Clock()).trunk(client, REPO, 7, _pr())
    assert len(requester.list_calls) == (where == "listing")


# --- the window's end ---


def test_native_is_tried_again_once_the_window_ends(caplog: pytest.LogCaptureFixture) -> None:
    clock, store = _Clock(), MemoryScanStore()
    client, requester = _client(graphql=_graphql("main"))
    resolver = _resolver(clock, store)
    resolver.trunk(client, REPO, 7, _pr())

    clock.now = NOW + WINDOW
    with caplog.at_level(logging.INFO, logger="greenlight.stack_lookup"):
        assert resolver.trunk(client, REPO, 7, _pr(native="main")) == "main"
        assert resolver.trunk(client, REPO, 7, _pr(native="main")) == "main"
    assert len(requester.graphql_calls) == 1
    assert caplog.text.count("native stack lookup answered again after the graphql fallback expired") == 1

    assert resolver.trunk(client, REPO, 7, _pr()) == "main"
    assert store.load_stack_fallback() == StackFallbackRecord("graphql", NOW + 2 * WINDOW)


def test_main_based_and_ghstack_prs_never_ask_the_resolver() -> None:
    def resolve(pr: object) -> str | None:
        raise AssertionError("resolver asked")

    main_pr = SimpleNamespace(base=SimpleNamespace(ref="main"), head=SimpleNamespace(ref="feature"), raw_data={})
    ghstack = SimpleNamespace(
        base=SimpleNamespace(ref="gh/a/1/base"), head=SimpleNamespace(ref="gh/a/1/head"), raw_data={}
    )
    assert merge_authz.accepts_base(main_pr, resolve)
    assert merge_authz.accepts_base(ghstack, resolve)


# --- the head listing ---


@pytest.mark.parametrize(
    ("head", "expected"),
    [
        pytest.param({"label": "forkowner:patch-1", "ref": "patch-1"}, "forkowner:patch-1", id="label"),
        pytest.param({"label": "nolabel", "ref": "patch-1", "user": {"login": "forkowner"}}, "forkowner:patch-1"),
        pytest.param({"ref": "patch-1", "user": {"login": ""}}, "pytorch:patch-1", id="repo-owner"),
        pytest.param({"ref": "patch-1", "user": None}, "pytorch:patch-1", id="no-user"),
    ],
)
def test_the_head_listing_names_the_head_owner(head: dict[str, Any], expected: str) -> None:
    client, requester = _client(graphql=GithubException(502), listing=[_listed(7, "main")])

    assert _resolver(_Clock()).trunk(client, REPO, 7, _pr(head=head)) == "main"
    assert requester.list_calls[0][2] == {"head": expected, "state": "all", "per_page": 100}


@pytest.mark.parametrize("raw", [{}, {"head": None}, {"head": {"ref": ""}}])
def test_a_payload_without_a_head_ref_fails_the_head_listing(raw: dict[str, Any]) -> None:
    client, requester = _client(graphql=GithubException(502), listing=[])
    pr = SimpleNamespace(raw_data=raw)

    with pytest.raises(ValueError, match="no head ref"):
        _resolver(_Clock()).trunk(client, REPO, 7, pr)
    assert requester.list_calls == []


@pytest.mark.parametrize(
    ("listing", "said"),
    [
        pytest.param([_listed(6, "main"), "junk"], "does not list it", id="missing"),
        pytest.param([_listed(7, None)], "carries no stack for it", id="no-stack"),
    ],
)
def test_a_head_listing_without_the_stack_warns_and_reads_as_none(
    listing: list[object], said: str, caplog: pytest.LogCaptureFixture
) -> None:
    store = MemoryScanStore()
    client, _ = _client(graphql=GithubException(502), listing=listing)

    with caplog.at_level(logging.WARNING, logger="greenlight.stack_lookup"):
        assert _resolver(_Clock(), store).trunk(client, REPO, 7, _pr()) is None

    assert said in caplog.text
    assert store.load_stack_fallback() is None


def test_a_head_listing_that_is_not_a_list_raises() -> None:
    client, _ = _client(graphql=GithubException(502), listing={"message": "odd"})

    with pytest.raises(ValueError, match="not a list"):
        _resolver(_Clock()).trunk(client, REPO, 7, _pr())


# --- the shared store ---


def test_another_workers_latch_is_picked_up_at_the_next_recheck() -> None:
    clock, store = _Clock(), MemoryScanStore()
    client, requester = _client(graphql=_graphql("main"), listing=[_listed(7, "main")])
    resolver = _resolver(clock, store)
    assert resolver.trunk(client, REPO, 7, _pr(native="main")) == "main"

    store.save_stack_fallback(StackFallbackRecord("head_list", NOW + 600))
    clock.now += 30
    resolver.trunk(client, REPO, 7, _pr(native="main"))
    assert requester.list_calls == []
    clock.now += 30
    resolver.trunk(client, REPO, 7, _pr(native="main"))
    assert len(requester.list_calls) == 1
    assert requester.graphql_calls == []


def test_an_earlier_shared_record_never_shortens_this_processs_window() -> None:
    clock, store = _Clock(), MemoryScanStore()
    client, requester = _client(graphql=_graphql("main"))
    resolver = _resolver(clock, store)
    resolver.trunk(client, REPO, 7, _pr())

    store.save_stack_fallback(StackFallbackRecord("graphql", NOW + 10))
    clock.now += 120
    assert resolver.trunk(client, REPO, 7, _pr(native="release/2.9")) == "main"
    assert len(requester.graphql_calls) == 2


def test_an_unreachable_store_falls_back_to_this_processs_window(caplog: pytest.LogCaptureFixture) -> None:
    clock = _Clock()
    client, requester = _client(graphql=_graphql("main"))
    resolver = NativeStackResolver(_FailingStore(), clock=clock)

    with caplog.at_level(logging.ERROR, logger="greenlight.stack_lookup"):
        assert resolver.trunk(client, REPO, 7, _pr()) == "main"
        clock.now += 120
        assert resolver.trunk(client, REPO, 7, _pr(native="release/2.9")) == "main"

    assert len(requester.graphql_calls) == 2
    assert "failed to read the shared native-stack fallback" in caplog.text
    assert "failed to save the shared native-stack fallback" in caplog.text


# --- one PR read ---


def test_for_pr_looks_up_once_per_read() -> None:
    client, requester = _client(graphql=_graphql("main"))
    resolver = _resolver(_Clock())
    resolve = resolver.for_pr(client, REPO, 7)

    pr = _pr()
    assert resolve(pr) == resolve(pr) == "main"
    assert len(requester.graphql_calls) == 1
    resolver.for_pr(client, REPO, 7)(pr)
    assert len(requester.graphql_calls) == 2


def test_for_pr_does_not_remember_a_failure() -> None:
    client, requester = _client(graphql=GithubException(502), listing=GithubException(503))
    resolve = _resolver(_Clock()).for_pr(client, REPO, 7)

    with pytest.raises(GithubException):
        resolve(_pr())
    requester.listing = [_listed(7, "main")]
    assert resolve(_pr()) == "main"


# --- through the real client and quota guard ---


class _Latch:
    def __init__(self) -> None:
        self.trips: list[float] = []

    def tripped_until(self) -> float:
        return 0.0

    def trip(self, until: float) -> None:
        self.trips.append(until)


def test_a_graphql_rate_limit_falls_back_to_the_rest_listing_through_the_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    latch = _Latch()
    guard = QuotaGuard(latch, clock=lambda: NOW)
    graphql_headers = {"x-ratelimit-remaining": "0", "x-ratelimit-resource": "graphql"}
    limited = json.dumps({"errors": [{"type": "RATE_LIMITED", "message": "API rate limit exceeded"}]})
    listing = json.dumps([_listed(7, "main")])
    calls: list[tuple[str, str]] = []

    def send(cnx: object, verb: str, url: str, *args: object, **kwargs: object) -> tuple[int, dict[str, str], str]:
        calls.append((verb, url))
        if url == "/graphql":
            return 200, graphql_headers, limited
        return 200, {"x-ratelimit-remaining": "4000", "x-ratelimit-resource": "core"}, listing

    client = guard.build_client("token")
    monkeypatch.setattr(client.requester, "_Requester__requestRaw", send)

    assert _resolver(_Clock()).trunk(client, REPO, 7, _pr()) == "main"
    assert latch.trips == []
    assert calls[0] == ("POST", "/graphql")
    assert calls[1][0] == "GET"
    assert calls[1][1].startswith("/repos/pytorch/pytorch/pulls?")


# --- the gate child: confirmed answers ---


def test_the_gate_child_is_created_once_per_parent_and_is_confirmed() -> None:
    parent = _resolver(_Clock(), MemoryScanStore())

    assert parent.gate is parent.gate
    assert parent.gate is not _resolver(_Clock()).gate
    assert parent.gate is not parent


def test_the_gate_child_takes_graphqls_explicit_null_stack_as_in_no_stack() -> None:
    client, requester = _client(graphql=_graphql(None), listing=AssertionError("listed"))

    assert _resolver(_Clock()).gate.trunk(client, REPO, 7, _pr()) is None
    assert requester.list_calls == []


def test_the_gate_child_reads_a_graphql_answer_without_stack_as_undetermined_and_asks_the_head_listing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    client, requester = _client(graphql={"data": {"repository": {"pullRequest": {}}}}, listing=[_listed(7, "main")])

    with caplog.at_level(logging.WARNING, logger="greenlight.stack_lookup"):
        assert _resolver(_Clock()).gate.trunk(client, REPO, 7, _pr()) == "main"

    assert len(requester.list_calls) == 1
    assert "GraphQL pullRequest carries no stack field" in caplog.text


def test_the_parent_reads_a_graphql_answer_without_stack_as_in_no_stack() -> None:
    client, requester = _client(graphql={"data": {"repository": {"pullRequest": {}}}}, listing=AssertionError("listed"))

    assert _resolver(_Clock()).trunk(client, REPO, 7, _pr()) is None
    assert requester.list_calls == []


def test_the_gate_child_raises_when_the_head_listing_does_not_list_the_pr() -> None:
    client, _ = _client(graphql={"data": {"repository": {"pullRequest": {}}}}, listing=[_listed(6, "main")])

    with pytest.raises(ValueError, match="does not list PR #7"):
        _resolver(_Clock()).gate.trunk(client, REPO, 7, _pr())


def test_the_gate_child_reads_a_listed_pr_without_stack_as_in_no_stack() -> None:
    client, _ = _client(graphql=GithubException(502), listing=[_listed(7, None)])

    assert _resolver(_Clock()).gate.trunk(client, REPO, 7, _pr()) is None


@pytest.mark.parametrize("stack", [{}, {"base": {}}, {"base": {"ref": 7}}, {"base": {"ref": ""}}, "main"])
def test_the_gate_child_raises_on_a_listed_stack_without_a_trunk(stack: object) -> None:
    item = {**_listed(7, None), "stack": stack}
    client, _ = _client(graphql=GithubException(502), listing=[item])

    with pytest.raises(ValueError, match="stack without a trunk for PR #7"):
        _resolver(_Clock()).gate.trunk(client, REPO, 7, _pr())


def test_the_gate_child_reads_a_listed_pr_with_a_null_stack_as_in_no_stack() -> None:
    item = {**_listed(7, None), "stack": None}
    client, _ = _client(graphql=GithubException(502), listing=[item])

    assert _resolver(_Clock()).gate.trunk(client, REPO, 7, _pr()) is None


def test_the_parent_reads_a_listed_stack_without_a_trunk_as_in_no_stack() -> None:
    item = {**_listed(7, None), "stack": {"base": {}}}
    client, _ = _client(graphql=GithubException(502), listing=[item])

    assert _resolver(_Clock()).trunk(client, REPO, 7, _pr()) is None


def test_the_gate_childs_latch_never_touches_the_parents_record_or_the_store() -> None:
    clock, store = _Clock(), MemoryScanStore()
    parent = _resolver(clock, store)
    client, requester = _client(graphql=GithubException(502), listing=[_listed(7, "main")])

    assert parent.gate.trunk(client, REPO, 7, _pr()) == "main"
    assert store.load_stack_fallback() is None

    requester.graphql = _graphql("release/2.9")
    assert parent.trunk(client, REPO, 7, _pr(native="main")) == "main"
    assert parent.gate.trunk(client, REPO, 7, _pr(native="main")) == "main"
    assert len(requester.graphql_calls) == 1
    assert len(requester.list_calls) == 2


def test_the_gate_child_never_reads_the_parents_shared_window() -> None:
    store = MemoryScanStore()
    store.save_stack_fallback(StackFallbackRecord("head_list", NOW + 600))
    parent = _resolver(_Clock(), store)
    client, requester = _client(graphql=AssertionError("asked GraphQL"), listing=AssertionError("listed"))

    assert parent.gate.trunk(client, REPO, 7, _pr(native="main")) == "main"
    assert requester.list_calls == []


def test_the_gate_childs_for_pr_looks_up_through_the_child() -> None:
    client, requester = _client(graphql={"data": {"repository": {"pullRequest": {}}}}, listing=[_listed(6, None)])
    resolve = _resolver(_Clock()).gate.for_pr(client, REPO, 7)

    with pytest.raises(ValueError, match="does not list PR #7"):
        resolve(_pr())
    assert len(requester.graphql_calls) == 1
