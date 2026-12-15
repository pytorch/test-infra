from __future__ import annotations

import json
import logging
import threading
from typing import TYPE_CHECKING, Any

import pytest
from github import Github, GithubException, RateLimitExceededException

from greenlight import github_client, quota
from greenlight.quota import QuotaGuard, RateLimitActiveError, parse_rate_limit_until

if TYPE_CHECKING:
    from greenlight.review_finish import BuildClient

NOW = 1_000_000.0
_API = "https://api.github.com"


class _Clock:
    def __init__(self, now: float = NOW) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class _Latch:
    def __init__(self, until: float = 0.0) -> None:
        self.until = until
        self.reads = 0
        self.trips: list[float] = []
        self.read_error: Exception | None = None
        self.trip_error: Exception | None = None
        self._lock = threading.Lock()

    def tripped_until(self) -> float:
        with self._lock:
            self.reads += 1
        if self.read_error is not None:
            raise self.read_error
        return self.until

    def trip(self, until: float) -> None:
        with self._lock:
            self.trips.append(until)
        if self.trip_error is not None:
            raise self.trip_error
        self.until = max(self.until, until)


Response = tuple[int, dict[str, str], str]


class _FakeHTTP:
    """Stands in for ``Requester.__requestRaw``, the layer below ``requestJson`` that sends the HTTP request."""

    def __init__(self, routes: dict[str, Response] | None = None) -> None:
        self.routes = routes or {}
        self.calls: list[tuple[str, str]] = []
        self.error: Exception | None = None
        self._lock = threading.Lock()

    def __call__(self, cnx: object, verb: str, url: str, *args: object, **kwargs: object) -> Response:
        with self._lock:
            self.calls.append((verb, url))
        if self.error is not None:
            raise self.error
        return self.routes.get(url, (200, {}, "{}"))


def _client(guard: QuotaGuard, http: _FakeHTTP, monkeypatch: pytest.MonkeyPatch) -> Github:
    client = guard.build_client("token")
    monkeypatch.setattr(client.requester, "_Requester__requestRaw", http)
    return client


def _send(client: Github) -> tuple[int, dict[str, Any], str]:
    return client.requester.requestJson("GET", "/rate_limit")


# --- parse_rate_limit_until ---


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ({"retry-after": "60"}, NOW + 60),
        ({"Retry-After": "60"}, NOW + 60),
        ({"retry-after": "30", "x-ratelimit-remaining": "0", "x-ratelimit-reset": str(NOW + 500)}, NOW + 30),
        ({"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(NOW + 500)}, NOW + 500),
        ({"x-ratelimit-reset": str(NOW + 500)}, NOW + 120),
        ({"x-ratelimit-remaining": "12", "x-ratelimit-reset": str(NOW + 500)}, NOW + 120),
        ({"retry-after": "soon", "x-ratelimit-remaining": "0", "x-ratelimit-reset": str(NOW + 500)}, NOW + 500),
        ({"retry-after": "-5", "x-ratelimit-remaining": "0", "x-ratelimit-reset": str(NOW + 500)}, NOW + 500),
        ({"retry-after": "nan", "x-ratelimit-remaining": "0", "x-ratelimit-reset": str(NOW + 500)}, NOW + 500),
        ({"retry-after": "inf", "x-ratelimit-remaining": "0", "x-ratelimit-reset": str(NOW + 500)}, NOW + 500),
        ({"x-ratelimit-remaining": "0", "x-ratelimit-reset": "tomorrow"}, NOW + 120),
        ({"x-ratelimit-remaining": "0", "x-ratelimit-reset": "-1"}, NOW + 120),
        ({}, NOW + 120),
        (None, NOW + 120),
        ({"retry-after": "3000"}, NOW + 3000),
        ({"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(NOW + 3000)}, NOW + 3000),
        ({"retry-after": "5000"}, NOW + 3600),
        ({"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(NOW + 5000)}, NOW + 3600),
        ({"retry-after": "0"}, NOW + 1),
        ({"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(NOW - 30)}, NOW + 1),
    ],
)
def test_parse_rate_limit_until(headers: dict[str, str] | None, expected: float) -> None:
    assert parse_rate_limit_until(headers, NOW) == expected


# --- check ---


def test_check_reads_the_latch_at_most_once_per_recheck_interval() -> None:
    latch, clock = _Latch(), _Clock()
    guard = QuotaGuard(latch, clock=clock, recheck_seconds=10)

    guard.check()
    clock.now += 9.9
    guard.check()
    assert latch.reads == 1

    clock.now += 0.1
    guard.check()
    assert latch.reads == 2


def test_check_rereads_when_the_clock_goes_backwards() -> None:
    latch, clock = _Latch(), _Clock()
    guard = QuotaGuard(latch, clock=clock)

    guard.check()
    clock.now -= 1
    guard.check()

    assert latch.reads == 2


def test_check_raises_while_the_latch_holds_and_remembers_it_without_rereading() -> None:
    latch, clock = _Latch(until=NOW + 60), _Clock()
    guard = QuotaGuard(latch, clock=clock, recheck_seconds=10)

    with pytest.raises(RateLimitActiveError) as first:
        guard.check()
    assert first.value.until == NOW + 60

    clock.now += 30
    with pytest.raises(RateLimitActiveError) as second:
        guard.check()
    assert second.value.until == NOW + 60
    assert latch.reads == 1


def test_check_rereads_once_the_known_latch_expires() -> None:
    latch, clock = _Latch(until=NOW + 60), _Clock()
    guard = QuotaGuard(latch, clock=clock)
    with pytest.raises(RateLimitActiveError):
        guard.check()

    clock.now = NOW + 60
    guard.check()

    assert latch.reads == 2


def test_check_raises_when_another_worker_trips_the_latch_after_the_recheck_interval() -> None:
    latch, clock = _Latch(), _Clock()
    guard = QuotaGuard(latch, clock=clock, recheck_seconds=10)
    guard.check()

    latch.until = NOW + 300
    clock.now += 5
    guard.check()
    clock.now += 5
    with pytest.raises(RateLimitActiveError) as raised:
        guard.check()

    assert raised.value.until == NOW + 300


def test_check_raises_and_rereads_while_the_latch_cannot_be_read(caplog: pytest.LogCaptureFixture) -> None:
    latch, clock = _Latch(), _Clock()
    error = RuntimeError("dynamodb down")
    latch.read_error = error
    guard = QuotaGuard(latch, clock=clock, recheck_seconds=10)

    with caplog.at_level(logging.ERROR, logger=quota.__name__):
        for _ in range(2):
            with pytest.raises(RuntimeError) as raised:
                guard.check()
            assert raised.value is error

    assert latch.reads == 2
    assert [record.exc_info is not None for record in caplog.records] == [True, True]

    latch.read_error = None
    guard.check()
    assert latch.reads == 3


def test_attach_sends_nothing_while_the_latch_cannot_be_read(monkeypatch: pytest.MonkeyPatch) -> None:
    latch = _Latch()
    latch.read_error = RuntimeError("dynamodb down")
    http = _FakeHTTP()
    client = _client(QuotaGuard(latch, clock=_Clock()), http, monkeypatch)

    for _ in range(2):
        with pytest.raises(RuntimeError, match="dynamodb down"):
            _send(client)

    assert http.calls == []


def test_check_reads_the_latch_once_across_threads() -> None:
    latch = _Latch()
    guard = QuotaGuard(latch, clock=_Clock())
    barrier = threading.Barrier(8)

    def hammer() -> None:
        barrier.wait()
        for _ in range(200):
            guard.check()

    threads = [threading.Thread(target=hammer) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert latch.reads == 1


# --- attach: responses ---


@pytest.mark.parametrize(
    ("status", "headers", "expected_until"),
    [
        (429, {"x-ratelimit-reset": str(NOW + 400)}, NOW + 120),
        (429, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(NOW + 400)}, NOW + 400),
        (429, {}, NOW + 120),
        (403, {"retry-after": "60"}, NOW + 60),
        (403, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(NOW + 200)}, NOW + 200),
        (200, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(NOW + 200)}, NOW + 200),
        (404, {"x-ratelimit-remaining": "0"}, NOW + 120),
    ],
)
def test_attach_trips_on_a_rate_limited_response_and_returns_it_unchanged(
    monkeypatch: pytest.MonkeyPatch, status: int, headers: dict[str, str], expected_until: float
) -> None:
    latch, clock = _Latch(), _Clock()
    guard = QuotaGuard(latch, clock=clock)
    http = _FakeHTTP({"/rate_limit": (status, headers, '{"message": "limited"}')})
    client = _client(guard, http, monkeypatch)

    assert _send(client) == (status, headers, '{"message": "limited"}')
    assert latch.trips == [expected_until]

    with pytest.raises(RateLimitActiveError) as raised:
        _send(client)
    assert raised.value.until == expected_until
    assert len(http.calls) == 1


@pytest.mark.parametrize(
    ("status", "headers"),
    [
        (200, {"x-ratelimit-remaining": "4999"}),
        (403, {}),
        (403, {"x-ratelimit-remaining": "12"}),
        (200, {"retry-after": "60"}),
        (500, {}),
    ],
)
def test_attach_leaves_the_latch_alone_on_other_responses(
    monkeypatch: pytest.MonkeyPatch, status: int, headers: dict[str, str]
) -> None:
    latch = _Latch()
    http = _FakeHTTP({"/rate_limit": (status, headers, "{}")})
    client = _client(QuotaGuard(latch, clock=_Clock()), http, monkeypatch)

    assert _send(client) == (status, headers, "{}")
    _send(client)

    assert latch.trips == []
    assert len(http.calls) == 2


def test_attach_does_not_send_while_latched(monkeypatch: pytest.MonkeyPatch) -> None:
    http = _FakeHTTP()
    client = _client(QuotaGuard(_Latch(until=NOW + 60), clock=_Clock()), http, monkeypatch)

    with pytest.raises(RateLimitActiveError):
        _send(client)

    assert http.calls == []


def test_attach_keeps_the_local_latch_when_tripping_the_shared_one_fails(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    latch = _Latch()
    latch.trip_error = RuntimeError("dynamodb down")
    http = _FakeHTTP({"/rate_limit": (429, {"retry-after": "30"}, "{}")})
    client = _client(QuotaGuard(latch, clock=_Clock()), http, monkeypatch)

    with caplog.at_level(logging.ERROR, logger=quota.__name__):
        assert _send(client) == (429, {"retry-after": "30"}, "{}")

    assert latch.trips == [NOW + 30]
    [record] = caplog.records
    assert record.exc_info is not None
    with pytest.raises(RateLimitActiveError):
        _send(client)


# --- attach: exceptions ---


def test_attach_trips_on_a_rate_limit_exception_and_reraises(monkeypatch: pytest.MonkeyPatch) -> None:
    latch = _Latch()
    http = _FakeHTTP()
    http.error = RateLimitExceededException(403, headers={"retry-after": "45"})
    client = _client(QuotaGuard(latch, clock=_Clock()), http, monkeypatch)

    with pytest.raises(RateLimitExceededException):
        _send(client)

    assert latch.trips == [NOW + 45]


def test_attach_trips_on_a_headerless_rate_limit_exception(monkeypatch: pytest.MonkeyPatch) -> None:
    latch = _Latch()
    http = _FakeHTTP()
    http.error = GithubException(429)
    client = _client(QuotaGuard(latch, clock=_Clock()), http, monkeypatch)

    with pytest.raises(GithubException):
        _send(client)

    assert latch.trips == [NOW + 120]


@pytest.mark.parametrize("error", [ValueError("boom"), GithubException(500), RateLimitActiveError(NOW + 10)])
def test_attach_reraises_other_exceptions_without_tripping(monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
    latch = _Latch()
    http = _FakeHTTP()
    http.error = error
    client = _client(QuotaGuard(latch, clock=_Clock()), http, monkeypatch)

    with pytest.raises(type(error)):
        _send(client)

    assert latch.trips == []


def test_attached_clients_on_threads_all_stop_after_one_rate_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    latch = _Latch()
    guard = QuotaGuard(latch, clock=_Clock())
    limited = _FakeHTTP({"/rate_limit": (429, {"retry-after": "60"}, "{}")})
    _send(_client(guard, limited, monkeypatch))
    outcomes: list[str] = []
    lock = threading.Lock()

    def work() -> None:
        http = _FakeHTTP()
        client = _client(guard, http, monkeypatch)
        for _ in range(50):
            try:
                _send(client)
                outcome = "sent"
            except RateLimitActiveError:
                outcome = "latched"
            with lock:
                outcomes.append(outcome)

    threads = [threading.Thread(target=work) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert outcomes == ["latched"] * 200
    assert latch.trips == [NOW + 60]


# --- real PyGithub routing ---


def _page(numbers: list[int], next_url: str | None) -> Response:
    headers = {"link": f'<{next_url}>; rel="next"'} if next_url else {}
    body = [{"number": n, "url": f"{_API}/repos/o/r/pulls/{n}"} for n in numbers]
    return 200, headers, json.dumps(body)


def test_every_pygithub_request_path_goes_through_the_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    latch, clock = _Latch(), _Clock()
    guard = QuotaGuard(latch, clock=clock, recheck_seconds=10)
    pull = {"number": 1, "url": f"{_API}/repos/o/r/pulls/1", "head": {"sha": "abc"}}
    http = _FakeHTTP(
        {
            "/repos/o/r/pulls/1": (200, {}, json.dumps(pull)),
            "/repos/o/r/pulls?per_page=100": _page([1, 2], f"{_API}/repos/o/r/pulls?per_page=100&page=2"),
            "/repos/o/r/pulls?per_page=100&page=2": _page([3], None),
            "/repos/o/r/pulls/1/reviews": (200, {}, json.dumps({"id": 9})),
            "/repos/o/r": (200, {}, json.dumps({"full_name": "o/r", "url": f"{_API}/repos/o/r"})),
        }
    )
    client = _client(guard, http, monkeypatch)

    repo = client.get_repo("o/r")
    assert http.calls == []
    pr = repo.get_pull(1)
    assert pr.head.sha == "abc"
    pages = iter(repo.get_pulls())
    assert [next(pages).number, next(pages).number] == [1, 2]
    pr.create_review(body="ok", event="APPROVE")
    client.requester.requestJsonAndCheck("GET", "/repos/o/r")
    sent = len(http.calls)
    assert sent == 4

    latch.until = NOW + 300
    clock.now += 10
    with pytest.raises(RateLimitActiveError):
        next(pages)
    with pytest.raises(RateLimitActiveError):
        _ = repo.get_pull(2).title
    with pytest.raises(RateLimitActiveError):
        list(repo.get_pulls())
    with pytest.raises(RateLimitActiveError):
        pr.create_review(body="ok", event="APPROVE")
    with pytest.raises(RateLimitActiveError):
        client.requester.requestJsonAndCheck("GET", "/repos/o/r")
    assert len(http.calls) == sent


def test_a_rate_limited_pygithub_call_raises_its_github_error_and_latches(monkeypatch: pytest.MonkeyPatch) -> None:
    latch = _Latch()
    http = _FakeHTTP({"/repos/o/r/pulls/1": (429, {"retry-after": "60"}, '{"message": "slow down"}')})
    client = _client(QuotaGuard(latch, clock=_Clock()), http, monkeypatch)
    repo = client.get_repo("o/r")

    with pytest.raises(GithubException) as raised:
        _ = repo.get_pull(1).head
    assert raised.value.status == 429
    assert github_client.is_rate_limit_error(raised.value)
    assert latch.trips == [NOW + 60]

    with pytest.raises(RateLimitActiveError) as latched:
        _ = repo.get_pull(2).head
    assert github_client.is_rate_limit_error(latched.value)


_SECONDARY_LIMIT = "You have exceeded a secondary rate limit. Please wait a few minutes before you try again."


def test_a_secondary_rate_limit_403_with_quota_left_raises_and_latches(monkeypatch: pytest.MonkeyPatch) -> None:
    latch = _Latch()
    guard = QuotaGuard(latch, clock=_Clock())
    headers = {"x-ratelimit-remaining": "4900"}
    http = _FakeHTTP({"/repos/o/r": (403, headers, json.dumps({"message": _SECONDARY_LIMIT}))})
    client = _client(guard, http, monkeypatch)

    with pytest.raises(RateLimitExceededException):
        client.requester.requestJsonAndCheck("GET", "/repos/o/r")

    assert latch.trips == [NOW + 120]
    with pytest.raises(RateLimitActiveError):
        client.requester.requestJsonAndCheck("GET", "/repos/o/r")
    with pytest.raises(RateLimitActiveError):
        _send(_client(QuotaGuard(latch, clock=_Clock()), _FakeHTTP(), monkeypatch))
    assert len(http.calls) == 1


def test_a_permission_denied_403_raises_without_latching(monkeypatch: pytest.MonkeyPatch) -> None:
    latch = _Latch()
    body = json.dumps({"message": "Resource not accessible by integration"})
    http = _FakeHTTP({"/repos/o/r": (403, {"x-ratelimit-remaining": "4900"}, body)})
    client = _client(QuotaGuard(latch, clock=_Clock()), http, monkeypatch)

    for _ in range(2):
        with pytest.raises(GithubException) as raised:
            client.requester.requestJsonAndCheck("GET", "/repos/o/r")
        assert not isinstance(raised.value, RateLimitExceededException)

    assert latch.trips == []
    assert len(http.calls) == 2


@pytest.mark.parametrize(
    ("body", "trips"),
    [
        (json.dumps({"message": _SECONDARY_LIMIT}), True),
        (json.dumps({"message": "API rate limit exceeded for installation ID 1."}), True),
        (json.dumps({"message": "Too many requests. Please retry your request again later."}), True),
        (json.dumps({"message": "Must have admin rights to Repository."}), False),
        (json.dumps([{"message": _SECONDARY_LIMIT}]), False),
        (json.dumps(_SECONDARY_LIMIT), False),
        ("{not json", False),
        (_SECONDARY_LIMIT, False),
        ("", False),
    ],
)
def test_attach_classifies_a_403_body_as_pygithub_does(monkeypatch: pytest.MonkeyPatch, body: str, trips: bool) -> None:
    latch = _Latch()
    headers = {"x-ratelimit-remaining": "4900"}
    http = _FakeHTTP({"/rate_limit": (403, headers, body)})
    client = _client(QuotaGuard(latch, clock=_Clock()), http, monkeypatch)

    assert _send(client) == (403, headers, body)

    assert latch.trips == ([NOW + 120] if trips else [])


def test_attach_ignores_a_rate_limit_message_on_a_non_403(monkeypatch: pytest.MonkeyPatch) -> None:
    latch = _Latch()
    http = _FakeHTTP({"/rate_limit": (404, {}, json.dumps({"message": _SECONDARY_LIMIT}))})
    client = _client(QuotaGuard(latch, clock=_Clock()), http, monkeypatch)

    _send(client)

    assert latch.trips == []


# --- build_client ---


def test_build_client_wraps_the_fail_fast_client(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}
    real_build = github_client.build_client

    def spy(token: str, *, seconds_between_requests: float = 0.25) -> Github:
        captured.update(token=token, seconds_between_requests=seconds_between_requests)
        return real_build(token, seconds_between_requests=seconds_between_requests)

    monkeypatch.setattr(github_client, "build_client", spy)
    guard = QuotaGuard(_Latch(until=NOW + 60), clock=_Clock())
    build: BuildClient = guard.build_client

    client = build("token", seconds_between_requests=0.5)

    assert isinstance(client, Github)
    assert captured == {"token": "token", "seconds_between_requests": 0.5}
    with pytest.raises(RateLimitActiveError):
        _send(client)


def test_rate_limit_active_error_carries_until() -> None:
    error = RateLimitActiveError(NOW + 5)

    assert error.until == NOW + 5
    assert "1000005" in str(error)


_GRAPHQL_LIMITED = json.dumps({"errors": [{"type": "RATE_LIMITED", "message": "API rate limit exceeded"}]})


def test_a_spent_graphql_quota_raises_without_latching_rest(monkeypatch: pytest.MonkeyPatch) -> None:
    latch = _Latch()
    headers = {"x-ratelimit-remaining": "0", "x-ratelimit-resource": "graphql", "x-ratelimit-reset": str(NOW + 900)}
    http = _FakeHTTP({"/graphql": (200, headers, _GRAPHQL_LIMITED)})
    client = _client(QuotaGuard(latch, clock=_Clock()), http, monkeypatch)

    with pytest.raises(GithubException) as raised:
        client.requester.graphql_query("query { viewer { login } }", {})

    assert not github_client.is_rate_limit_error(raised.value)
    assert latch.trips == []
    assert _send(client)[0] == 200
    assert http.calls == [("POST", "/graphql"), ("GET", "/rate_limit")]


@pytest.mark.parametrize(
    ("status", "headers", "trips"),
    [
        pytest.param(403, {"x-ratelimit-remaining": "0", "X-RateLimit-Resource": "GraphQL"}, False, id="graphql-403"),
        pytest.param(429, {"x-ratelimit-remaining": "0", "x-ratelimit-resource": "graphql"}, False, id="graphql-429"),
        pytest.param(429, {"x-ratelimit-resource": "graphql"}, True, id="graphql-429-quota-unknown"),
        pytest.param(
            403,
            {"x-ratelimit-remaining": "0", "x-ratelimit-resource": "graphql", "retry-after": "30"},
            True,
            id="graphql-secondary",
        ),
        pytest.param(200, {"x-ratelimit-remaining": "0", "x-ratelimit-resource": "core"}, True, id="core-spent"),
    ],
)
def test_only_a_graphql_primary_limit_spares_the_rest_latch(
    monkeypatch: pytest.MonkeyPatch, status: int, headers: dict[str, str], trips: bool
) -> None:
    latch = _Latch()
    http = _FakeHTTP({"/rate_limit": (status, headers, "{}")})
    client = _client(QuotaGuard(latch, clock=_Clock()), http, monkeypatch)

    _send(client)

    assert bool(latch.trips) is trips


def test_a_graphql_rate_limit_exception_does_not_latch_rest(monkeypatch: pytest.MonkeyPatch) -> None:
    latch = _Latch()
    http = _FakeHTTP()
    http.error = GithubException(429, {}, {"x-ratelimit-remaining": "0", "x-ratelimit-resource": "graphql"})
    client = _client(QuotaGuard(latch, clock=_Clock()), http, monkeypatch)

    with pytest.raises(GithubException):
        _send(client)

    assert latch.trips == []


def test_a_graphql_secondary_limit_with_quota_left_still_latches(monkeypatch: pytest.MonkeyPatch) -> None:
    latch = _Latch()
    headers = {"x-ratelimit-remaining": "4950", "x-ratelimit-resource": "graphql"}
    http = _FakeHTTP({"/graphql": (403, headers, json.dumps({"message": _SECONDARY_LIMIT}))})
    client = _client(QuotaGuard(latch, clock=_Clock()), http, monkeypatch)

    with pytest.raises(RateLimitExceededException):
        client.requester.graphql_query("query { viewer { login } }", {})

    assert latch.trips == [NOW + 120]
