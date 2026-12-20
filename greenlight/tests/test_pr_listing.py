from __future__ import annotations

import dataclasses
import logging
import threading
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from typing import TYPE_CHECKING, NoReturn, cast

import pytest

from greenlight import pr_listing
from greenlight.change_feed import ChangeFeed
from greenlight.constants import TARGET_REPO
from greenlight.pr_listing import OpenPR
from greenlight.repo_config import BUILTIN_PYTORCH, RepoEntry
from greenlight.scan_memory import ScanMemory
from tests.test_pr_bases import LivePR

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence

    from github import Github

_NOW = datetime(2026, 10, 13, 12, 0, 0)
_CUTOFF = _NOW - timedelta(hours=24)


class _FakeUser:
    def __init__(self, login: str) -> None:
        self.login = login


class _FakeLabel:
    def __init__(self, name: str) -> None:
        self.name = name


class _FakeHead:
    def __init__(self, sha: str, ref: str) -> None:
        self.sha = sha
        self.ref = ref


class _FakeRef:
    def __init__(self, ref: str) -> None:
        self.ref = ref


class _FakePull:
    def __init__(
        self,
        number: int,
        login: str | None,
        title: str = "fix",
        html_url: str = "",
        head_sha: str = "head-sha",
        updated_at: datetime | None = None,
        labels: list[str] | None = None,
        draft: bool = False,
        base_ref: str = "main",
        head_ref: str = "feature",
        stack_trunk: str | None = None,
    ) -> None:
        self.number = number
        self.user = _FakeUser(login) if login is not None else None
        self.title = title
        self.html_url = html_url or f"https://example.test/{number}"
        self.head = _FakeHead(head_sha, head_ref)
        self.base = _FakeRef(base_ref)
        self._rawData: dict[str, object] = {} if stack_trunk is None else {"stack": {"base": {"ref": stack_trunk}}}
        self.updated_at = updated_at
        self.labels = [_FakeLabel(name) for name in (labels or [])]
        self.draft = draft

    @property
    def raw_data(self) -> dict[str, object]:
        raise AssertionError("raw_data completes a listed PR with one GET per PR")


class _FakeIssue:
    """An issues-endpoint item: a PR carries a pull_request link, a plain issue carries None."""

    def __init__(
        self,
        number: int,
        login: str | None,
        *,
        is_pr: bool = True,
        updated_at: datetime | None = None,
        labels: list[str] | None = None,
        draft: bool = False,
    ) -> None:
        self.number = number
        self.user = _FakeUser(login) if login is not None else None
        self.title = f"fix {number}"
        self.html_url = f"https://example.test/{number}"
        self.updated_at = updated_at
        self.labels = [_FakeLabel(name) for name in (labels or ["Reverted"])]
        self.draft = draft
        self.pull_request: object | None = object() if is_pr else None


class _Pages:
    """Hands out pulls one page at a time, as PyGithub's PaginatedList does, recording each page reached."""

    def __init__(self, pages: list[list[_FakePull]]) -> None:
        self._pages = pages
        self.fetched: list[int] = []

    def __iter__(self) -> Iterator[_FakePull]:
        for index, page in enumerate(self._pages):
            self.fetched.append(index)
            yield from page


class _FakeRepo:
    def __init__(
        self,
        pages: list[list[_FakePull]] | None = None,
        *,
        issues: list[_FakeIssue] | None = None,
        issues_by_label: dict[str, list[_FakeIssue]] | None = None,
    ) -> None:
        self.pages = _Pages(pages or [])
        self._issues = issues or []
        self._issues_by_label = issues_by_label
        self.get_pulls_calls: list[dict[str, str | None]] = []
        self.get_issues_calls: list[dict[str, object]] = []

    def get_pulls(self, state: str = "", sort: str = "", direction: str = "") -> _Pages:
        self.get_pulls_calls.append({"state": state, "sort": sort or None, "direction": direction or None})
        return self.pages

    def get_issues(self, *, state: str, labels: list[str]) -> list[_FakeIssue]:
        self.get_issues_calls.append({"state": state, "labels": labels})
        if self._issues_by_label is not None:
            return self._issues_by_label.get(labels[0], [])
        return self._issues


class _RaisingRepo(_FakeRepo):
    def get_pulls(self, state: str = "", sort: str = "", direction: str = "") -> _Pages:
        raise RuntimeError("boom")


class _FakeClient:
    def __init__(self, repo: _FakeRepo) -> None:
        self.repo = repo
        self.get_repo_names: list[str] = []

    def get_repo(self, full_name_or_id: str) -> _FakeRepo:
        self.get_repo_names.append(full_name_or_id)
        return self.repo


def _client(*pulls: _FakePull) -> _FakeClient:
    return _FakeClient(_FakeRepo([list(pulls)]))


def _numbers(prs: list[OpenPR]) -> list[int]:
    return [pr.number for pr in prs]


def test_full_listing_maps_pull_fields():
    client = _client(
        _FakePull(
            42,
            "jeanschmidt",
            "fix flaky test",
            "https://github.com/pytorch/pytorch/pull/42",
            head_sha="abc123",
            updated_at=datetime(2026, 7, 30, 9, 0, 0),
        )
    )

    prs = pr_listing.list_open_prs_by_authors(client, "pytorch/pytorch", ["jeanschmidt"])

    assert prs == [
        OpenPR(
            repo="pytorch/pytorch",
            number=42,
            author="jeanschmidt",
            title="fix flaky test",
            url="https://github.com/pytorch/pytorch/pull/42",
            head_sha="abc123",
            updated_at=datetime(2026, 7, 30, 9, 0, 0),
            base_accepted=True,
            labels=(),
            base_ref="main",
        )
    ]


@pytest.mark.parametrize(
    ("pull", "accepted"),
    [
        pytest.param({}, True, id="main"),
        pytest.param({"base_ref": "release/2.9"}, False, id="release-base"),
        pytest.param({"base_ref": "gh/alice/1/base", "head_ref": "gh/alice/1/head"}, True, id="ghstack-off-main"),
        pytest.param({"base_ref": "alice/part-1", "stack_trunk": "main"}, True, id="native-stack-on-main"),
        pytest.param(
            {"base_ref": "alice/part-1", "stack_trunk": "release/2.9"}, False, id="native-stack-on-another-trunk"
        ),
    ],
)
def test_every_pulls_listing_records_whether_trymerge_accepts_each_prs_base(pull, accepted):
    client = _client(_FakePull(1, "alice", updated_at=_NOW, **pull))

    full = pr_listing.list_open_prs_by_authors(client, TARGET_REPO, ["alice"])
    fast = pr_listing.list_recently_updated_prs(client, TARGET_REPO, ["alice"], cutoff=_CUTOFF)

    assert [pr.base_accepted for pr in full] == [accepted]
    assert [pr.base_accepted for pr in fast] == [accepted]


def test_full_listing_maps_labels():
    client = _client(_FakePull(1, "alice", labels=["Stale", "ci-no-td"]))

    prs = pr_listing.list_open_prs_by_authors(client, "pytorch/pytorch", ["alice"])

    # Each label's name is carried onto OpenPR.labels in listing order, read from the get_pulls
    # payload with no extra API call.
    assert prs[0].labels == ("Stale", "ci-no-td")


def test_full_listing_normalizes_tz_aware_updated_at():
    client = _client(_FakePull(1, "alice", updated_at=datetime(2026, 7, 30, 9, 0, 0, tzinfo=UTC)))

    prs = pr_listing.list_open_prs_by_authors(client, "pytorch/pytorch", ["alice"])

    # A tz-aware updated_at is normalized to naive UTC (via state.naive_utc) so it can be
    # compared against the naive scan clock without raising.
    assert prs[0].updated_at == datetime(2026, 7, 30, 9, 0, 0)
    assert prs[0].updated_at.tzinfo is None


def test_full_listing_updated_at_none_stays_none():
    client = _client(_FakePull(1, "alice", updated_at=None))

    prs = pr_listing.list_open_prs_by_authors(client, "pytorch/pytorch", ["alice"])

    assert prs[0].updated_at is None


def test_full_listing_returns_only_the_cohort_in_one_default_traversal():
    client = _client(_FakePull(1, "alice"), _FakePull(2, "carol"), _FakePull(3, "bob"))

    prs = pr_listing.list_open_prs_by_authors(client, "pytorch/pytorch", ["alice", "bob"])

    assert {pr.author for pr in prs} == {"alice", "bob"}
    assert client.get_repo_names == ["pytorch/pytorch"]
    # The full listing keeps GitHub's default order and walks every page.
    assert client.repo.get_pulls_calls == [{"state": "open", "sort": None, "direction": None}]


def test_full_listing_matches_authors_case_insensitively():
    client = _client(_FakePull(1, "JeanSchmidt"), _FakePull(2, "ALICE"))

    prs = pr_listing.list_open_prs_by_authors(client, "pytorch/pytorch", ["jeanschmidt", "Alice"])

    assert _numbers(prs) == [1, 2]
    assert [pr.author for pr in prs] == ["JeanSchmidt", "ALICE"]


def test_full_listing_skips_pulls_with_no_user():
    client = _client(_FakePull(1, None), _FakePull(2, "alice"))

    prs = pr_listing.list_open_prs_by_authors(client, "pytorch/pytorch", ["alice"])

    assert _numbers(prs) == [2]
    assert [pr.author for pr in prs] == ["alice"]


def test_full_listing_skips_draft_pulls():
    client = _client(_FakePull(1, "alice", draft=True), _FakePull(2, "alice", draft=False))

    prs = pr_listing.list_open_prs_by_authors(client, "pytorch/pytorch", ["alice"])

    assert _numbers(prs) == [2]
    assert [pr.author for pr in prs] == ["alice"]


def test_full_listing_sorts_output_by_pr_number():
    client = _client(_FakePull(30, "alice"), _FakePull(10, "bob"), _FakePull(20, "alice"))

    prs = pr_listing.list_open_prs_by_authors(client, "pytorch/pytorch", ["alice", "bob"])

    assert _numbers(prs) == [10, 20, 30]


def test_full_listing_lists_a_pull_repeated_across_pages_once():
    repeated = _FakePull(20, "alice")
    client = _FakeClient(_FakeRepo([[_FakePull(30, "alice"), repeated], [repeated, _FakePull(10, "alice")]]))

    prs = pr_listing.list_open_prs_by_authors(client, "pytorch/pytorch", ["alice"])

    assert _numbers(prs) == [10, 20, 30]


def test_full_listing_empty_results():
    assert pr_listing.list_open_prs_by_authors(_client(), "pytorch/pytorch", ["alice"]) == []


def test_full_listing_propagates_errors():
    with pytest.raises(RuntimeError, match="boom"):
        pr_listing.list_open_prs_by_authors(_FakeClient(_RaisingRepo()), "pytorch/pytorch", ["alice"])


def test_updated_listing_walks_most_recently_updated_first_and_stops_at_the_cutoff():
    repo = _FakeRepo(
        [
            [_FakePull(5, "alice", updated_at=_NOW - timedelta(hours=1))],
            [_FakePull(3, "alice", updated_at=_NOW - timedelta(hours=23)), _FakePull(9, "alice", updated_at=_CUTOFF)],
            [_FakePull(1, "alice", updated_at=_NOW - timedelta(hours=30))],
        ]
    )

    prs = pr_listing.list_recently_updated_prs(_FakeClient(repo), TARGET_REPO, ["alice"], cutoff=_CUTOFF)

    # GitHub sorts by updated ascending unless asked otherwise, so the direction must be explicit.
    assert repo.get_pulls_calls == [{"state": "open", "sort": "updated", "direction": "desc"}]
    # A PR updated exactly at the cutoff stops the walk and is not listed, and the page after it is
    # never requested.
    assert _numbers(prs) == [3, 5]
    assert repo.pages.fetched == [0, 1]


def test_updated_listing_lists_a_pull_repeated_across_pages_once_and_sorted_by_number():
    repeated = _FakePull(7, "alice", updated_at=_NOW - timedelta(hours=2))
    repo = _FakeRepo(
        [
            [_FakePull(8, "alice", updated_at=_NOW - timedelta(hours=1)), repeated],
            [repeated, _FakePull(2, "alice", updated_at=_NOW - timedelta(hours=3))],
        ]
    )

    prs = pr_listing.list_recently_updated_prs(_FakeClient(repo), TARGET_REPO, ["alice"], cutoff=_CUTOFF)

    assert _numbers(prs) == [2, 7, 8]


def test_updated_listing_never_stops_at_a_pull_with_no_updated_at():
    repo = _FakeRepo(
        [
            [_FakePull(4, "alice", updated_at=None), _FakePull(6, "alice", updated_at=_NOW - timedelta(hours=5))],
            [_FakePull(1, "alice", updated_at=_NOW - timedelta(days=3))],
        ]
    )

    prs = pr_listing.list_recently_updated_prs(_FakeClient(repo), TARGET_REPO, ["alice"], cutoff=_CUTOFF)

    assert _numbers(prs) == [4, 6]
    assert prs[0].updated_at is None


def test_updated_listing_compares_a_tz_aware_updated_at_in_utc():
    plus_two = timezone(timedelta(hours=2))
    # 13:30 at UTC+2 is 11:30 UTC, half an hour before the cutoff: read as a naive 13:30 it would not
    # stop the walk.
    in_window = datetime(2026, 10, 13, 13, 0, 0, tzinfo=plus_two)
    past_cutoff = datetime(2026, 10, 12, 13, 30, 0, tzinfo=plus_two)
    repo = _FakeRepo(
        [
            [_FakePull(2, "alice", updated_at=in_window), _FakePull(1, "alice", updated_at=past_cutoff)],
            [_FakePull(3, "alice", updated_at=None)],
        ]
    )

    prs = pr_listing.list_recently_updated_prs(_FakeClient(repo), TARGET_REPO, ["alice"], cutoff=_CUTOFF)

    assert _numbers(prs) == [2]
    assert prs[0].updated_at == datetime(2026, 10, 13, 11, 0, 0)
    assert repo.pages.fetched == [0]


def test_updated_listing_applies_the_cohort_and_draft_predicate_without_stopping_the_walk():
    repo = _FakeRepo(
        [
            [
                _FakePull(1, "carol", updated_at=_NOW - timedelta(hours=1)),
                _FakePull(2, "alice", updated_at=_NOW - timedelta(hours=2), draft=True),
                _FakePull(3, None, updated_at=_NOW - timedelta(hours=3)),
                _FakePull(4, "Alice", updated_at=_NOW - timedelta(hours=4)),
            ]
        ]
    )

    prs = pr_listing.list_recently_updated_prs(_FakeClient(repo), TARGET_REPO, ["alice"], cutoff=_CUTOFF)

    assert _numbers(prs) == [4]


def test_reverted_listing_asks_the_issues_endpoint_once_for_open_reverted_prs():
    old = _NOW - timedelta(days=40)
    repo = _FakeRepo(
        issues=[
            _FakeIssue(30, "alice", updated_at=old, labels=["Merged", "Reverted"]),
            _FakeIssue(10, "bob", updated_at=old),
            _FakeIssue(20, "alice", is_pr=False),
            _FakeIssue(40, "carol"),
            _FakeIssue(50, "alice", draft=True),
            _FakeIssue(60, None),
        ]
    )

    prs = pr_listing.list_reverted_prs(_FakeClient(repo), TARGET_REPO, ["alice", "bob"])

    assert repo.get_issues_calls == [{"state": "open", "labels": ["Reverted"]}]
    # A plain issue, an author outside the cohort, a draft and a ghost author are all dropped; the
    # payload carries no head or base, so head_sha and base_accepted stay None.
    assert _numbers(prs) == [10, 30]
    assert prs[1] == OpenPR(
        repo=TARGET_REPO,
        number=30,
        author="alice",
        title="fix 30",
        url="https://example.test/30",
        head_sha=None,
        updated_at=old,
        base_accepted=None,
        labels=("Merged", "Reverted"),
    )


def test_reverted_listing_asks_once_per_label_the_revert_guard_matches_and_lists_each_pr_once(monkeypatch):
    monkeypatch.setattr(pr_listing, "REVERTED_LABELS", frozenset({"Reverted", "auto-reverted"}))
    repo = _FakeRepo(
        issues_by_label={
            "Reverted": [_FakeIssue(20, "alice"), _FakeIssue(10, "alice")],
            "auto-reverted": [_FakeIssue(30, "alice", labels=["auto-reverted"]), _FakeIssue(20, "alice")],
        }
    )

    prs = pr_listing.list_reverted_prs(_FakeClient(repo), TARGET_REPO, ["alice"])

    assert repo.get_issues_calls == [
        {"state": "open", "labels": ["Reverted"]},
        {"state": "open", "labels": ["auto-reverted"]},
    ]
    assert _numbers(prs) == [10, 20, 30]


def test_default_fetch_lists_the_target_repo_for_the_cohort(monkeypatch):
    captured: dict[str, object] = {}
    expected = [OpenPR(TARGET_REPO, 1, "alice", "fix", "url", "sha", None, True)]

    def fake_list(client, repo, authors):
        captured["client"] = client
        captured["repo"] = repo
        captured["authors"] = set(authors)
        return expected

    monkeypatch.setattr(pr_listing, "list_open_prs_by_authors", fake_list)
    client = cast("Github", object())

    result = pr_listing.default_fetch(client, TARGET_REPO, frozenset({"alice", "bob"}))

    assert result is expected
    assert captured["client"] is client
    assert captured["repo"] == TARGET_REPO
    # The author set is the caller's, not a module constant: the listing follows whatever author set
    # the scan resolved for this pass.
    assert captured["authors"] == {"alice", "bob"}


def _fast_repo() -> _FakeRepo:
    old = _NOW - timedelta(days=10)
    return _FakeRepo(
        [
            [
                _FakePull(5, "alice", head_sha="sha5", updated_at=_NOW - timedelta(hours=1)),
                _FakePull(6, "alice", head_sha="sha6", updated_at=_NOW - timedelta(hours=2)),
                _FakePull(1, "alice", updated_at=old),
            ]
        ],
        issues=[_FakeIssue(6, "alice", updated_at=_NOW - timedelta(hours=2)), _FakeIssue(2, "alice", updated_at=old)],
    )


def test_default_fetch_updated_adds_the_open_reverted_prs_the_walk_missed(caplog):
    repo = _fast_repo()

    with caplog.at_level(logging.INFO, logger="greenlight"):
        prs = pr_listing.default_fetch_updated(
            cast("Github", _FakeClient(repo)), TARGET_REPO, frozenset({"alice"}), _CUTOFF
        )

    # 5 and 6 come from the walk and 2 from the Reverted supplement; 1, past the cutoff and
    # unlabelled, is not listed. 6 was labelled after the walk read it: the supplement's later copy
    # wins, so the revert guard sees the label (and 6 has no head, like every issues-endpoint copy).
    assert _numbers(prs) == [2, 5, 6]
    assert [pr.labels for pr in prs] == [("Reverted",), (), ("Reverted",)]
    assert [pr.head_sha for pr in prs] == [None, "sha5", None]
    assert "fast tick: 2 PR(s) updated since the cutoff, plus 1 labelled Reverted" in caplog.text
    assert repo.get_issues_calls == [{"state": "open", "labels": ["Reverted"]}]
    assert repo.pages.fetched == [0]


def test_default_fetch_updated_with_nothing_to_add_reports_zero_supplements(caplog):
    repo = _FakeRepo([[_FakePull(5, "alice", updated_at=_NOW - timedelta(hours=1))]])

    with caplog.at_level(logging.INFO, logger="greenlight"):
        prs = pr_listing.default_fetch_updated(
            cast("Github", _FakeClient(repo)), TARGET_REPO, frozenset({"alice"}), _CUTOFF
        )

    assert _numbers(prs) == [5]
    assert "fast tick: 1 PR(s) updated since the cutoff, plus 0 labelled Reverted" in caplog.text


def _open_pr(number: int, head_sha: str | None = None, *, base_accepted: bool | None = True) -> OpenPR:
    return OpenPR(
        TARGET_REPO, number, "alice", f"fix {number}", f"https://example.test/{number}", head_sha, None, base_accepted
    )


def _candidates(
    *,
    pr: int | None = None,
    cutoff: datetime | None = None,
    full: list[OpenPR] | None = None,
    fast: list[OpenPR] | None = None,
    repo: str = TARGET_REPO,
    listed: list[OpenPR] | None = None,
    strict_base: bool = False,
) -> tuple[tuple[object, ...], list[str]]:
    calls: list[str] = []

    def fetch(_client, listed_repo, _authors):
        calls.append(f"fetch:{listed_repo}")
        return list(full or [])

    def fetch_updated(_client, listed_repo, _authors, cutoff_seen):
        calls.append(f"fetch_updated:{listed_repo}:{cutoff_seen.isoformat()}")
        return list(fast or [])

    result = pr_listing.candidate_numbers(
        cast("Github", object()),
        repo=repo,
        pr=pr,
        authors=frozenset({"alice"}),
        fetch=fetch,
        cutoff=cutoff,
        fetch_updated=fetch_updated,
        listed=listed,
        strict_base=strict_base,
    )
    return result, calls


def test_candidate_numbers_without_a_cutoff_runs_the_full_listing(caplog):
    with caplog.at_level(logging.INFO, logger="greenlight"):
        (numbers, updated, labels, authors, heads, _proven), calls = _candidates(
            full=[_open_pr(2, "sha2"), _open_pr(1)]
        )

    assert calls == [f"fetch:{TARGET_REPO}"]
    assert numbers == [2, 1]
    assert updated == {1: None, 2: None}
    assert labels == {1: (), 2: ()}
    assert authors == {1: "alice", 2: "alice"}
    assert heads == {1: None, 2: "sha2"}
    assert "found 2 open PR(s) from 1 author(s) in pytorch/pytorch (full tick)" in caplog.text


def test_candidate_numbers_hands_no_author_for_a_pr_on_a_base_trymerge_refuses(caplog):
    with caplog.at_level(logging.INFO, logger="greenlight"):
        (numbers, updated, labels, authors, heads, _proven), _calls = _candidates(
            full=[_open_pr(1), _open_pr(2, "sha2", base_accepted=False), _open_pr(3, base_accepted=None)]
        )

    # The refused-base PR stays a candidate, so the revert guard and the approval revoke still see it;
    # an issues-endpoint PR, whose base is unknown, keeps its author.
    assert numbers == [1, 2, 3]
    assert updated == {1: None, 2: None, 3: None}
    assert labels == {1: (), 2: (), 3: ()}
    assert heads == {1: None, 2: "sha2", 3: None}
    assert authors == {1: "alice", 3: "alice"}
    assert "PR #2 by alice: base not accepted" in caplog.text
    assert "PR #3" not in caplog.text


def test_a_listed_pull_on_a_refused_base_never_reaches_the_authors_the_scan_judges():
    repo = _FakeRepo([[_FakePull(1, "alice"), _FakePull(2, "alice", base_ref="release/2.9")]])

    (numbers, _updated, _labels, authors, _heads, _proven), _calls = _candidates(
        full=pr_listing.list_open_prs_by_authors(_FakeClient(repo), TARGET_REPO, ["alice"])
    )

    assert numbers == [1, 2]
    assert authors == {1: "alice"}


def test_under_strict_base_every_listed_pr_keeps_its_author_and_only_main_or_a_stack_on_main_is_proven(caplog):
    listed = [
        dataclasses.replace(_open_pr(1), base_ref="main"),
        dataclasses.replace(_open_pr(2), base_ref="gh/alice/1/base"),
        dataclasses.replace(_open_pr(3), base_ref="alice/part-1"),
        _open_pr(4, base_accepted=None),
        dataclasses.replace(_open_pr(5), base_ref="alice/part-1", stack_trunk="main"),
        dataclasses.replace(_open_pr(6, base_accepted=False), base_ref="alice/part-1", stack_trunk="release/2.9"),
    ]

    with caplog.at_level(logging.INFO, logger="greenlight"):
        (numbers, _updated, _labels, authors, _heads, proven), _calls = _candidates(full=listed, strict_base=True)

    # Nothing is refused from a gate repo's listing: an unproven base is read live by the scan's Authority.
    assert numbers == [1, 2, 3, 4, 5, 6]
    assert authors == dict.fromkeys(numbers, "alice")
    assert proven == frozenset({1, 5})
    assert "base not accepted" not in caplog.text
    assert all(f"PR #{n} by alice: listed base unproven; read live" in caplog.text for n in (2, 3, 4, 6))
    assert "PR #1 by alice: listed base unproven" not in caplog.text


def test_under_strict_base_a_change_feed_listing_proves_main_and_a_stack_on_main(caplog):
    feed = [
        dataclasses.replace(_open_pr(1, base_accepted=True), base_ref="main", head_ref="alice/a"),
        dataclasses.replace(
            _open_pr(2, base_accepted=True), base_ref="alice/part-1", head_ref="alice/part-2", stack_trunk="main"
        ),
        dataclasses.replace(_open_pr(3, base_accepted=None), base_ref="alice/part-1", head_ref="alice/part-2"),
    ]

    (numbers, _updated, _labels, authors, _heads, proven), calls = _candidates(listed=feed, strict_base=True)

    assert (numbers, authors, proven, calls) == ([1, 2, 3], dict.fromkeys((1, 2, 3), "alice"), frozenset({1, 2}), [])


def test_a_pytorchbot_listing_proves_nothing():
    listed = [_open_pr(1), dataclasses.replace(_open_pr(2), base_ref="alice/part-1", stack_trunk="main")]

    (_numbers, _updated, _labels, authors, _heads, proven), _calls = _candidates(full=listed)

    assert (authors, proven) == ({1: "alice", 2: "alice"}, frozenset())


def test_a_listed_pull_carries_its_base_branch_and_payload_stack_trunk_for_the_strict_rule():
    repo = _FakeRepo(
        [
            [
                _FakePull(1, "alice"),
                _FakePull(2, "alice", base_ref="alice/part-1", stack_trunk="main"),
                _FakePull(3, "alice", base_ref="alice/part-1", stack_trunk="release/2.9"),
            ]
        ]
    )

    listed = pr_listing.list_open_prs_by_authors(_FakeClient(repo), TARGET_REPO, ["alice"])
    fast = pr_listing.list_recently_updated_prs(_FakeClient(repo), TARGET_REPO, ["alice"], cutoff=_CUTOFF)
    (_numbers, _updated, _labels, lenient, _heads, _proven), _calls = _candidates(full=listed)
    (_numbers, _updated, _labels, strict, _heads, proven), _calls = _candidates(full=listed, strict_base=True)

    # _FakePull.raw_data raises: the trunk comes from the listing payload (_rawData), never a completing GET.
    assert [(pr.base_ref, pr.stack_trunk) for pr in listed] == [
        ("main", None),
        ("alice/part-1", "main"),
        ("alice/part-1", "release/2.9"),
    ]
    assert [pr.stack_trunk for pr in fast] == [None, "main", "release/2.9"]
    assert (lenient, strict, proven) == ({1: "alice", 2: "alice"}, dict.fromkeys((1, 2, 3), "alice"), {1, 2})


def test_an_issues_endpoint_pr_carries_no_stack_trunk():
    issue = _FakeIssue(9, "alice")
    repo = _FakeRepo(issues=[issue])

    (listed,) = pr_listing.list_reverted_prs(_FakeClient(repo), TARGET_REPO, ["alice"])

    assert (listed.base_ref, listed.stack_trunk, listed.base_accepted) == (None, None, None)


def test_candidate_numbers_with_a_cutoff_runs_the_fast_listing(caplog):
    with caplog.at_level(logging.INFO, logger="greenlight"):
        (numbers, *_), calls = _candidates(cutoff=_CUTOFF, fast=[_open_pr(4), _open_pr(8)])

    assert calls == [f"fetch_updated:{TARGET_REPO}:{_CUTOFF.isoformat()}"]
    assert numbers == [4, 8]
    assert (
        "found 2 open PR(s) from 1 author(s) in pytorch/pytorch (fast tick, updated since 2026-10-12 12:00:00 UTC)"
        in caplog.text
    )


def test_candidate_numbers_for_a_single_pr_lists_nothing():
    result, calls = _candidates(pr=7, cutoff=_CUTOFF)

    assert result == ([7], {}, {}, {}, {}, frozenset())
    assert calls == []


def test_candidate_numbers_lists_and_logs_the_scanned_repo(caplog):
    with caplog.at_level(logging.INFO, logger="greenlight"):
        _result, calls = _candidates(full=[_open_pr(1)], repo="pytorch/vision")
        _candidates(pr=3, repo="pytorch/vision")

    assert calls == ["fetch:pytorch/vision"]
    assert "in pytorch/vision (full tick)" in caplog.text
    assert "targeting single PR #3 in pytorch/vision" in caplog.text


def test_candidate_numbers_uses_a_change_feed_listing_as_it_is(caplog):
    with caplog.at_level(logging.INFO, logger="greenlight"):
        (numbers, _updated, _labels, authors, heads, _proven), calls = _candidates(
            cutoff=_CUTOFF, listed=[_open_pr(3, "sha3"), _open_pr(5, base_accepted=False)]
        )

    assert calls == []
    assert numbers == [3, 5]
    assert authors == {3: "alice"}
    assert heads == {3: "sha3", 5: None}
    assert "found 2 open PR(s) from 1 author(s) in pytorch/pytorch (ClickHouse fast tick)" in caplog.text


def test_candidate_numbers_for_a_single_pr_ignores_a_change_feed_listing():
    result, calls = _candidates(pr=7, cutoff=_CUTOFF, listed=[_open_pr(3)])

    assert result == ([7], {}, {}, {}, {}, frozenset())
    assert calls == []


def _select(
    entry: RepoEntry,
    memory: ScanMemory | None,
    feed: ChangeFeed | None,
    *,
    pr: int | None = None,
    reverted: Sequence[OpenPR] = (),
) -> tuple[pr_listing.TickListing, list[tuple[str, frozenset[str], datetime]]]:
    feed_calls: list[tuple[str, frozenset[str], datetime]] = []

    def read_feed(repo: str, authors: frozenset[str], cutoff: datetime) -> ChangeFeed | None:
        feed_calls.append((repo, authors, cutoff))
        return feed

    def fetch_reverted() -> list[OpenPR]:
        if feed is None:
            raise AssertionError("the Reverted listing joins only a change feed listing")
        return list(reverted)

    def unreachable(_number: int) -> NoReturn:
        raise AssertionError("no base read expected")

    listing = pr_listing.select_listing(
        entry,
        memory=memory,
        pr=pr,
        authors=frozenset({"alice"}),
        listed_at=_NOW,
        window=timedelta(hours=24),
        read_feed=read_feed,
        fetch_reverted=fetch_reverted,
        fetch_pr=unreachable,
        failed=[],
        cancel_event=threading.Event(),
    )
    return listing, feed_calls


def _memory_marked(age: timedelta) -> ScanMemory:
    memory = ScanMemory()
    memory.mark_full_tick(_NOW - age)
    return memory


_FEED_REPO = replace(BUILTIN_PYTORCH, change_source="clickhouse", full_tick_minutes=60)
_FEED = ChangeFeed(prs=[_open_pr(1, "sha1")], event_counts={1: 6})


@pytest.mark.parametrize(
    ("entry", "memory", "pr", "full_tick"),
    [
        pytest.param(_FEED_REPO, None, None, True, id="no-memory"),
        pytest.param(BUILTIN_PYTORCH, timedelta(minutes=5), None, False, id="github-fast"),
        pytest.param(BUILTIN_PYTORCH, timedelta(minutes=15), None, True, id="github-full"),
        pytest.param(_FEED_REPO, timedelta(minutes=15), 4, True, id="pr-target-on-the-default-interval"),
        pytest.param(_FEED_REPO, timedelta(minutes=60), None, True, id="clickhouse-full-tick-minutes-due"),
    ],
)
def test_select_listing_reads_no_change_feed_off_a_clickhouse_fast_tick(entry, memory, pr, full_tick):
    listing, feed_calls = _select(entry, None if memory is None else _memory_marked(memory), _FEED, pr=pr)

    assert listing == pr_listing.TickListing(full_tick=full_tick)
    assert feed_calls == []


def test_select_listing_hands_over_the_change_feeds_prs_and_event_counts():
    listing, feed_calls = _select(_FEED_REPO, _memory_marked(timedelta(minutes=20)), _FEED)

    assert listing == pr_listing.TickListing(full_tick=False, feed=_FEED.prs, event_counts={1: 6})
    assert feed_calls == [(TARGET_REPO, frozenset({"alice"}), _NOW - timedelta(hours=24))]


def test_select_listing_takes_the_reverted_listings_labels_for_a_pr_the_feed_lists_unlabelled():
    reverted = replace(_open_pr(1), labels=("Reverted",), base_accepted=None)

    listing, _ = _select(_FEED_REPO, _memory_marked(timedelta(minutes=20)), _FEED, reverted=[reverted])

    assert listing.feed == [replace(_FEED.prs[0], labels=("Reverted",))]


def test_select_listing_reads_the_reverted_listing_before_a_base_read_can_trip_a_rate_limit():
    calls: list[str] = []
    cancel = threading.Event()
    missed = replace(_open_pr(9), labels=("Reverted",), base_accepted=None)

    def fetch_reverted() -> list[OpenPR]:
        calls.append("reverted")
        return [missed]

    def fetch_pr(number: int) -> LivePR:
        calls.append(f"base:{number}")
        cancel.set()
        raise RuntimeError("rate limited")

    listing = pr_listing.select_listing(
        _FEED_REPO,
        memory=_memory_marked(timedelta(minutes=20)),
        pr=None,
        authors=frozenset({"alice"}),
        listed_at=_NOW,
        window=timedelta(hours=24),
        read_feed=lambda _repo, _authors, _cutoff: _STACK_FEED,
        fetch_reverted=fetch_reverted,
        fetch_pr=fetch_pr,
        failed=[],
        cancel_event=cancel,
    )

    assert calls == ["reverted", "base:1"]
    assert listing.feed == [missed]


def test_select_listing_adds_a_reverted_pr_missing_from_the_feed_without_reading_its_base(caplog):
    missed = replace(_open_pr(9), labels=("Reverted",), base_accepted=None)

    with caplog.at_level(logging.WARNING, logger="greenlight"):
        listing, _ = _select(_FEED_REPO, _memory_marked(timedelta(minutes=20)), _FEED, reverted=[missed])

    assert listing.feed == [_FEED.prs[0], missed]
    assert "1 open Reverted PR(s) missing from the change feed: [9]" in caplog.text


@pytest.mark.parametrize(
    ("age", "full_tick"),
    [pytest.param(timedelta(minutes=5), False, id="fast"), pytest.param(timedelta(minutes=15), True, id="full")],
)
def test_select_listing_falls_back_to_github_when_the_feed_is_unavailable(caplog, age, full_tick):
    with caplog.at_level(logging.WARNING, logger="greenlight"):
        listing, feed_calls = _select(_FEED_REPO, _memory_marked(age), None)

    assert listing == pr_listing.TickListing(full_tick=full_tick)
    assert len(feed_calls) == 1
    kind = "full tick" if full_tick else "fast tick"
    assert f"change feed unavailable for pytorch/pytorch; listing from GitHub ({kind})" in caplog.text


_STACK_KEY = ("sha1", "stack-below", "stack-top")
_STACK_FEED = ChangeFeed(
    prs=[replace(_open_pr(1, "sha1", base_accepted=None), base_ref="stack-below", head_ref="stack-top")],
    event_counts={1: 6},
)


@pytest.mark.parametrize(
    ("entry", "age", "feed", "pr", "cleared"),
    [
        pytest.param(BUILTIN_PYTORCH, timedelta(minutes=15), None, None, True, id="github-full"),
        pytest.param(_FEED_REPO, timedelta(minutes=60), None, None, True, id="full-tick-minutes-due"),
        pytest.param(_FEED_REPO, timedelta(minutes=15), None, None, True, id="feed-unavailable-promoted"),
        pytest.param(_FEED_REPO, timedelta(minutes=5), None, None, False, id="feed-unavailable-fast"),
        pytest.param(BUILTIN_PYTORCH, timedelta(minutes=5), None, None, False, id="github-fast"),
        pytest.param(_FEED_REPO, timedelta(minutes=15), None, 1, False, id="pr-target"),
        pytest.param(_FEED_REPO, timedelta(minutes=20), _STACK_FEED, None, False, id="feed-listing"),
    ],
)
def test_a_full_listing_forgets_every_accepted_base(entry, age, feed, pr, cleared):
    memory = _memory_marked(age)
    memory.remember_base(1, _STACK_KEY)

    _select(entry, memory, feed, pr=pr)

    assert memory.base_accepted(1, _STACK_KEY) is not cleared


def test_a_feed_pr_whose_stack_trunk_only_the_resolver_finds_on_main_is_accepted_and_kept():
    memory = _memory_marked(timedelta(minutes=20))
    asked: list[int] = []

    def resolve_for(number: int) -> Callable[[object], str | None]:
        asked.append(number)
        return lambda pr: "main"

    listing = pr_listing.select_listing(
        _FEED_REPO,
        memory=memory,
        pr=None,
        authors=frozenset({"alice"}),
        listed_at=_NOW,
        window=timedelta(hours=24),
        read_feed=lambda repo, authors, cutoff: _STACK_FEED,
        fetch_reverted=list,
        fetch_pr=lambda number: LivePR("stack-below", None),
        failed=[],
        cancel_event=threading.Event(),
        resolve_trunk_for_pr=resolve_for,
    )

    assert listing.feed is not None
    assert [pr.base_accepted for pr in listing.feed] == [True]
    assert asked == [1]
    assert memory.base_accepted(1, _STACK_KEY)


def test_a_gate_repos_feed_tick_reads_no_base_and_keeps_no_base_memory():
    memory = _memory_marked(timedelta(minutes=20))
    memory.remember_base(1, _STACK_KEY)
    gate_feed_repo = replace(_FEED_REPO, repo="pytorch/vision", safety="gate", mode="shadow")
    failed: list[int] = []

    def unreachable_read(number: int) -> NoReturn:
        raise AssertionError(f"PR #{number}'s base read on a gate repo's feed tick")

    def unreachable_resolver(number: int) -> NoReturn:
        raise AssertionError("a gate repo's feed tick looks up no native stack")

    listing = pr_listing.select_listing(
        gate_feed_repo,
        memory=memory,
        pr=None,
        authors=frozenset({"alice"}),
        listed_at=_NOW,
        window=timedelta(hours=24),
        read_feed=lambda repo, authors, cutoff: _STACK_FEED,
        fetch_reverted=list,
        fetch_pr=unreachable_read,
        failed=failed,
        cancel_event=threading.Event(),
        resolve_trunk_for_pr=unreachable_resolver,
    )

    assert listing.feed == _STACK_FEED.prs
    assert failed == []
    assert memory.base_accepted(1, _STACK_KEY)
