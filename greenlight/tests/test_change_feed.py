from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, cast

import pytest
from clickhouse_connect.driver.binding import bind_query

from greenlight import change_feed, clickhouse_client, state
from greenlight.change_feed import ChangeFeed, read_changes
from greenlight.guards import IterationTimeout
from greenlight.pr_listing import OpenPR

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from clickhouse_connect.driver.client import Client

_REPO = "pytorch/pytorch"
_CUTOFF = datetime(2026, 12, 10, 19, 0, 0)
_CUTOFF_EPOCH = 1796929200
_PREFIX = "https://api.github.com/repos/pytorch/pytorch/issues/"
_FRESH = {"pull_request": 40, "issue_comment": 9, "pull_request_review": 420, "pull_request_review_comment": 580}
_QUERIES = {
    "freshness": change_feed._FRESHNESS_QUERY,
    "secondary": change_feed._SECONDARY_QUERY,
    "open": change_feed._OPEN_QUERY,
    "events": change_feed._EVENTS_QUERY,
}


class _FakeResult:
    def __init__(self, rows: list[dict[str, object]]) -> None:
        self._rows = rows

    def named_results(self) -> Iterator[dict[str, object]]:
        return iter(self._rows)


class _FakeClient:
    def __init__(
        self, rows: dict[str, list[dict[str, object]]], raise_on: str | None = None, exc: Exception | None = None
    ):
        self._rows = rows
        self._raise_on = raise_on
        self._exc = exc
        self.queries: list[tuple[str, dict[str, object]]] = []
        self.closed = 0

    def query(self, query: str, parameters: dict[str, object]) -> _FakeResult:
        kind = next(kind for kind, sql in _QUERIES.items() if sql == query)
        self.queries.append((kind, parameters))
        if kind == self._raise_on:
            assert self._exc is not None
            raise self._exc
        return _FakeResult(self._rows.get(kind, []))

    def close(self) -> None:
        self.closed += 1

    def params(self, kind: str) -> dict[str, object]:
        return next(params for k, params in self.queries if k == kind)


def _freshness(lags: dict[str, int | None] | None = None, coverage: int = 1) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = [{"t": t, "lag": lag} for t, lag in (lags or _FRESH).items()]
    return [*rows, {"t": "coverage", "lag": coverage}]


def _pr(number: int, **overrides: Any) -> dict[str, object]:
    row: dict[str, object] = {
        "number": number,
        "author": "alice",
        "title": f"PR {number}",
        "html_url": f"https://github.com/pytorch/pytorch/pull/{number}",
        "head_sha": f"sha{number}",
        "head_ref": f"feature-{number}",
        "base_ref": "main",
        "stack_base_ref": "",
        "updated_at": datetime(2026, 12, 11, 10, 0, 0),
        "label_names": [],
    }
    return {**row, **overrides}


class _Ledger:
    def __init__(self, result: set[int]) -> None:
        self.result = result
        self.calls: list[tuple[str, Callable[[], Client]]] = []

    def __call__(self, repo: str, *, connect: Callable[[], Client]) -> set[int]:
        self.calls.append((repo, connect))
        return self.result


def _read(
    client: _FakeClient,
    *,
    authors: frozenset[str] = frozenset({"alice"}),
    non_terminal: set[int] | None = None,
    reverted: set[int] | None = None,
) -> ChangeFeed | None:
    return read_changes(
        _REPO,
        authors,
        _CUTOFF,
        connect=lambda: cast("Client", client),
        read_non_terminal=_Ledger(non_terminal or set()),
        read_reverted=_Ledger(reverted or set()),
    )


def _client(**rows: list[dict[str, object]]) -> _FakeClient:
    return _FakeClient({"freshness": _freshness(), **rows})


@pytest.mark.parametrize(
    ("table", "lag"),
    [
        ("pull_request", 601),
        ("issue_comment", 901),
        ("pull_request_review", 3601),
        ("pull_request_review_comment", 3601),
        ("pull_request", None),
        ("issue_comment", None),
    ],
)
def test_a_stale_or_empty_table_falls_back_and_names_the_table(caplog, table, lag):
    client = _FakeClient({"freshness": _freshness({**_FRESH, table: lag})})

    with caplog.at_level(logging.WARNING, logger="greenlight.change_feed"):
        assert _read(client) is None

    assert f"default.{table} lags {lag} s" in caplog.text
    assert [kind for kind, _ in client.queries] == ["freshness"]
    assert client.closed == 1


def test_a_missing_table_row_falls_back():
    lags: dict[str, int | None] = {k: v for k, v in _FRESH.items() if k != "pull_request_review"}
    client = _FakeClient({"freshness": _freshness(lags)})

    assert _read(client) is None


def test_lags_at_their_max_are_fresh():
    client = _client()
    client._rows["freshness"] = _freshness(
        {"pull_request": 600, "issue_comment": 900, "pull_request_review": 3600, "pull_request_review_comment": 3600}
    )

    assert _read(client) == ChangeFeed(prs=[], event_counts={})


def test_no_webhook_coverage_falls_back(caplog):
    client = _FakeClient({"freshness": _freshness(coverage=0)})

    with caplog.at_level(logging.WARNING, logger="greenlight.change_feed"):
        assert _read(client) is None

    assert "no webhook coverage for pytorch/pytorch" in caplog.text
    assert client.params("freshness") == {"repo": _REPO}
    assert client.closed == 1


@pytest.mark.parametrize("kind", ["freshness", "secondary", "open", "events"])
def test_a_query_error_falls_back_logs_and_closes(caplog, kind):
    client = _FakeClient(
        {"freshness": _freshness(), "open": [_pr(7)]}, raise_on=kind, exc=RuntimeError("grant missing")
    )

    with caplog.at_level(logging.ERROR, logger="greenlight.change_feed"):
        assert _read(client) is None

    assert "change feed for pytorch/pytorch failed" in caplog.text
    assert caplog.records[-1].exc_info is not None
    assert client.closed == 1


def test_a_connect_error_falls_back(caplog):
    def unreachable() -> Client:
        raise ConnectionError("clickhouse unreachable")

    with caplog.at_level(logging.ERROR, logger="greenlight.change_feed"):
        assert read_changes(_REPO, frozenset({"alice"}), _CUTOFF, connect=unreachable) is None

    assert "clickhouse unreachable" in caplog.text


def test_a_ledger_error_falls_back_and_closes():
    client = _client()

    def broken(repo: str, *, connect: Callable[[], Client]) -> set[int]:
        raise RuntimeError("ledger boom")

    feed = read_changes(
        _REPO, frozenset({"alice"}), _CUTOFF, connect=lambda: cast("Client", client), read_non_terminal=broken
    )

    assert feed is None
    assert client.closed == 1


@pytest.mark.parametrize("kind", ["freshness", "open"])
def test_iteration_timeout_propagates_and_closes(kind):
    client = _FakeClient({"freshness": _freshness(), "open": [_pr(7)]}, raise_on=kind, exc=IterationTimeout("tick"))

    with pytest.raises(IterationTimeout):
        _read(client)

    assert client.closed == 1


def test_queries_bind_repo_cutoff_epoch_and_issue_prefix():
    client = _client(open=[_pr(7)])

    _read(client)

    assert [kind for kind, _ in client.queries] == ["freshness", "secondary", "open", "events"]
    assert client.params("secondary") == {"repo": _REPO, "cutoff": _CUTOFF_EPOCH, "issue_prefix": _PREFIX}
    open_params = client.params("open")
    assert open_params["cutoff"] == _CUTOFF_EPOCH
    assert isinstance(open_params["cutoff"], int)
    assert open_params["reverted"] == ["reverted"]
    assert client.closed == 1


def test_cutoff_epoch_is_timezone_independent():
    assert int(_CUTOFF.replace(tzinfo=UTC).timestamp()) == _CUTOFF_EPOCH


def test_extras_union_secondary_non_terminal_and_reverted_as_a_sorted_array():
    client = _client(secondary=[{"number": 9, "ts": datetime(2026, 12, 11, 9, 0, 0)}])
    non_terminal = _Ledger({5, 9})
    reverted = _Ledger({3})
    connect = lambda: cast("Client", client)  # noqa: E731

    read_changes(
        _REPO, frozenset({"alice"}), _CUTOFF, connect=connect, read_non_terminal=non_terminal, read_reverted=reverted
    )

    assert client.params("open")["extra"] == [3, 5, 9]
    assert non_terminal.calls == [(_REPO, connect)]
    assert reverted.calls == [(_REPO, connect)]


def test_empty_extras_bind_as_a_typed_empty_array():
    client = _client()

    _read(client)

    params = client.params("open")
    assert params["extra"] == []
    rendered, _ = bind_query(change_feed._OPEN_QUERY, params)
    assert "arrayJoin(CAST([], 'Array(Int64)'))" in rendered
    assert "has(CAST([], 'Array(Int64)'), number)" in rendered


def test_open_query_takes_each_prs_newest_snapshot_preferring_ready_on_a_timestamp_tie():
    sql = change_feed._OPEN_QUERY

    assert "FINAL" not in sql
    assert "SELECT DISTINCT number FROM default.pull_request WHERE" in sql
    assert sql.count("ORDER BY number, updated_at DESC, draft ASC LIMIT 1 BY number") == 1
    assert "stack.base.ref AS stack_base_ref" in sql


def test_event_counts_dedupe_issue_comments_by_id_and_count_review_rows():
    branches = change_feed._EVENTS_QUERY.split(" UNION ALL ")

    assert [b.count("count()") for b in branches] == [1, 1, 0]
    assert "uniqExact(id) FROM default.issue_comment" in branches[2]


def test_cohort_filter_is_case_insensitive():
    client = _client(open=[_pr(7, author="Alice"), _pr(8, author="mallory"), _pr(9, author="BOB")])

    feed = _read(client, authors=frozenset({"alice", "Bob"}))

    assert feed is not None
    assert [(pr.number, pr.author) for pr in feed.prs] == [(7, "Alice"), (9, "BOB")]


def test_prs_map_to_open_prs_sorted_by_number():
    client = _client(open=[_pr(9, label_names=["Reverted", "ciflow/trunk"]), _pr(7)])

    feed = _read(client)

    assert feed is not None
    assert feed.prs == [
        OpenPR(
            repo=_REPO,
            number=7,
            author="alice",
            title="PR 7",
            url="https://github.com/pytorch/pytorch/pull/7",
            head_sha="sha7",
            updated_at=datetime(2026, 12, 11, 10, 0, 0),
            base_accepted=True,
            labels=(),
            base_ref="main",
            head_ref="feature-7",
        ),
        OpenPR(
            repo=_REPO,
            number=9,
            author="alice",
            title="PR 9",
            url="https://github.com/pytorch/pytorch/pull/9",
            head_sha="sha9",
            updated_at=datetime(2026, 12, 11, 10, 0, 0),
            base_accepted=True,
            labels=("Reverted", "ciflow/trunk"),
            base_ref="main",
            head_ref="feature-9",
        ),
    ]


@pytest.mark.parametrize(
    ("pr_ts", "secondary_ts", "expected"),
    [
        (datetime(2026, 12, 11, 10, 0), datetime(2026, 12, 11, 11, 0), datetime(2026, 12, 11, 11, 0)),
        (datetime(2026, 12, 11, 12, 0), datetime(2026, 12, 11, 11, 0), datetime(2026, 12, 11, 12, 0)),
        (None, datetime(2026, 12, 11, 11, 0), datetime(2026, 12, 11, 11, 0)),
        (datetime(2026, 12, 11, 10, 0), None, datetime(2026, 12, 11, 10, 0)),
        (None, None, None),
        (
            datetime(2026, 12, 11, 10, 0, tzinfo=timezone(timedelta(hours=-8))),
            datetime(2026, 12, 11, 17, 0, tzinfo=UTC),
            datetime(2026, 12, 11, 18, 0),
        ),
    ],
)
def test_updated_at_is_the_newer_of_the_pr_row_and_its_secondary_events(pr_ts, secondary_ts, expected):
    secondary = [] if secondary_ts is None else [{"number": 7, "ts": secondary_ts}]
    client = _client(secondary=secondary, open=[_pr(7, updated_at=pr_ts)])

    feed = _read(client)

    assert feed is not None
    assert feed.prs[0].updated_at == expected


@pytest.mark.parametrize(
    ("base_ref", "head_ref", "stack_base_ref", "expected"),
    [
        ("main", "feature", "", True),
        ("gh/alice/12/base", "gh/alice/12/head", "", True),
        ("release/2.9", "feature", "", None),
        ("gh/alice/12/head", "feature", "", None),
        ("feature-1", "feature-2", "main", True),
        ("feature-1", "feature-2", "release/2.11", None),
        ("feature-1", "feature-2", "", None),
    ],
)
def test_base_accepted_is_known_only_for_main_ghstack_heads_and_native_stacks_on_main(
    base_ref, head_ref, stack_base_ref, expected
):
    client = _client(open=[_pr(7, base_ref=base_ref, head_ref=head_ref, stack_base_ref=stack_base_ref)])

    feed = _read(client)

    assert feed is not None
    assert feed.prs[0].base_accepted is expected
    assert (feed.prs[0].base_ref, feed.prs[0].head_ref) == (base_ref, head_ref)
    assert feed.prs[0].stack_trunk == (stack_base_ref or None)


@pytest.mark.parametrize(("stack_base_ref", "trunk"), [("main", "main"), ("release/2.11", "release/2.11"), ("", None)])
def test_each_pr_carries_its_stack_trunk_with_an_empty_one_read_as_none(stack_base_ref, trunk):
    client = _client(open=[_pr(7, base_ref="feature-1", head_ref="feature-2", stack_base_ref=stack_base_ref)])

    feed = _read(client)

    assert feed is not None
    assert feed.prs[0].stack_trunk == trunk


def test_event_counts_cover_listed_prs_and_default_to_zero():
    client = _client(
        open=[_pr(7), _pr(9), _pr(11, author="mallory")],
        events=[{"number": 7, "events": 12}, {"number": 11, "events": 4}],
    )

    feed = _read(client)

    assert feed is not None
    assert feed.event_counts == {7: 12, 9: 0}
    assert client.params("events") == {
        "repo": _REPO,
        "prs": (7, 9),
        "issue_urls": (f"{_PREFIX}7", f"{_PREFIX}9"),
    }


def test_no_event_count_query_when_nothing_is_listed():
    client = _client(open=[_pr(7, author="mallory")])

    feed = _read(client)

    assert feed == ChangeFeed(prs=[], event_counts={})
    assert [kind for kind, _ in client.queries] == ["freshness", "secondary", "open"]
    assert client.closed == 1


def test_success_logs_one_summary_line(caplog):
    client = _client(secondary=[{"number": 9, "ts": datetime(2026, 12, 11, 9, 0)}], open=[_pr(7)])

    with caplog.at_level(logging.INFO, logger="greenlight.change_feed"):
        _read(client, non_terminal={5})

    assert (
        "change feed for pytorch/pytorch: 1 PR(s) listed, 1 with a review or comment since the cutoff,"
        " 2 extra candidate(s)" in caplog.text
    )


def test_default_connect_passes_the_feed_timeouts(monkeypatch):
    seen: list[dict[str, object]] = []
    sentinel = object()

    def fake_connect(**kwargs: object) -> object:
        seen.append(kwargs)
        return sentinel

    monkeypatch.setattr(clickhouse_client, "connect", fake_connect)

    assert change_feed._connect() is sentinel
    assert seen == [{"connect_timeout": 10, "send_receive_timeout": 20}]


def test_read_changes_defaults_to_the_feed_connect_and_state_readers():
    defaults = read_changes.__kwdefaults__
    assert defaults is not None
    assert defaults["connect"] is change_feed._connect
    assert defaults["read_non_terminal"] is state.read_non_terminal_pr_numbers
    assert defaults["read_reverted"] is state.read_reverted_pr_numbers
