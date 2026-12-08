from __future__ import annotations

import contextlib
import logging
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, NoReturn

import pytest
from github import GithubException, RateLimitExceededException

from greenlight import merge_authz, quota, review_finish, verdict_labels
from greenlight.authority import Authority
from greenlight.latch import RateLimitLatch, SharedLatch
from greenlight.repo_config import BUILTIN_PYTORCH, RepoEntry
from greenlight.review_finish import PreparedScan
from greenlight.review_gate import CHANGES_REQUESTED, ReviewSkip
from greenlight.scan_memory import FingerprintCache, ScanMemory
from greenlight.state import PRState
from greenlight.state_store import InProcessStore

_NOW = datetime(2026, 11, 16, 12, 0, 0)
_HASH = "a" * 64
_VISION = RepoEntry("pytorch/vision", "greenlight", "gate", "merge_rules", "active")
_RULES = (merge_authz.compile_rule("all", ["*"], frozenset({"alice"})),)


@dataclass(frozen=True)
class _Ref:
    ref: str
    sha: str = ""


@dataclass(frozen=True)
class _File:
    filename: str
    previous_filename: str | None = None


@dataclass
class _FilesPR:
    files: tuple[str, ...]
    head: _Ref = field(default_factory=lambda: _Ref("feature", "h" * 40))
    base: _Ref = field(default_factory=lambda: _Ref("main"))
    raw_data: dict[str, object] = field(default_factory=dict)

    @property
    def changed_files(self) -> int:
        return len(self.files)

    def get_files(self) -> list[_File]:
        return [_File(name) for name in self.files]


def _unreachable(*_args: object, **_kwargs: object) -> NoReturn:
    raise AssertionError("optional work ran")


def prepared_scan(**overrides: Any) -> PreparedScan:
    """A listing scan of PR 1 by ``alice``; ``authors`` replaces whom its ``Authority`` knows (``_RULES``)."""
    failed: list[int] = overrides.get("failed", [])
    cancel_event: threading.Event = overrides.get("cancel_event", threading.Event())
    authors: dict[int, str | None] = overrides.pop("authors", {1: "alice"})
    fields: dict[str, Any] = {
        "entry": BUILTIN_PYTORCH,
        "stack": contextlib.ExitStack(),
        "client": object(),
        "token": "t",
        "dispatch_token": "t",
        "build_github": _unreachable,
        "pr": None,
        "max_dispatches": None,
        "ref": "main",
        "force": False,
        "bot_login": "",
        "timeout": timedelta(minutes=45),
        "memory": None,
        "full_tick": True,
        "listed_at": _NOW,
        "evaluated_at": _NOW,
        "states": {},
        "authority": Authority(
            rules=_RULES,
            authors=authors,
            fetch_pr=_unreachable,
            failed=failed,
            cancel_event=cancel_event,
            recorded=(),
        ),
        "authorized_logins": frozenset({"alice"}),
        "fingerprint_numbers": [1],
        "recent": [1],
        "excluded": frozenset(),
        "skip_on_approval": True,
        "labels_by_number": {1: ()},
        "head_sha_by_number": {1: "h" * 40},
        "updated_at_by_number": {1: _NOW},
        "cancel_event": cancel_event,
        "poke": _unreachable,
        "fingerprint": _unreachable,
        "dispatch": _unreachable,
        "emit_dispatched": _unreachable,
        "label_prs": _unreachable,
        "get_pr": _unreachable,
        "upsert_comment": _unreachable,
        "now": lambda: _NOW,
        "failed": failed,
    }
    fields.update(overrides)
    return PreparedScan(**fields)


def test_without_optional_work_nothing_optional_runs_and_a_clean_safety_pass_returns():
    review_finish.finish(prepared_scan(), optional=False)


@pytest.mark.parametrize(
    ("full_tick", "rate_limited", "pr", "marked"),
    [
        pytest.param(True, False, None, True, id="clean-full-tick"),
        pytest.param(True, True, None, False, id="rate-limited"),
        pytest.param(False, False, None, False, id="fast-tick"),
        pytest.param(True, False, 5, False, id="recheck"),
    ],
)
def test_a_safety_only_full_tick_counts_as_the_last_full_tick_unless_rate_limited(full_tick, rate_limited, pr, marked):
    memory = ScanMemory()
    cancel_event = threading.Event()
    if rate_limited:
        cancel_event.set()

    review_finish.finish(
        prepared_scan(memory=memory, full_tick=full_tick, cancel_event=cancel_event, pr=pr), optional=False
    )

    assert memory.full_tick_due(_NOW + timedelta(minutes=1)) is not marked


def test_a_safety_only_full_tick_is_marked_even_when_its_safety_work_failed_on_a_pr():
    memory = ScanMemory()

    with pytest.raises(RuntimeError):
        review_finish.finish(prepared_scan(memory=memory, failed=[3]), optional=False)

    assert not memory.full_tick_due(_NOW + timedelta(minutes=1))


def test_without_optional_work_the_safety_works_failures_still_raise():
    with pytest.raises(RuntimeError, match=r"^2 PR\(s\) failed during scan: \[3, 7\]$"):
        review_finish.finish(prepared_scan(failed=[7, 3, 7]), optional=False)


def test_without_optional_work_the_optional_works_failures_never_raise():
    review_finish.finish(prepared_scan(optional_failed=[5]), optional=False)


def test_the_optional_works_failures_are_kept_apart_and_raised_with_the_safety_works():
    def fingerprint(_client, _repo, number, _authorized, _skip):
        raise RuntimeError(f"fingerprint {number} down")

    prepared = prepared_scan(
        build_github=lambda _token, **_kwargs: object(),
        fingerprint=fingerprint,
        poke=lambda _number: None,
        label_prs=lambda _label_pass: None,
        failed=[7],
    )
    with pytest.raises(RuntimeError, match=r"^2 PR\(s\) failed during scan: \[1, 7\]$"), prepared.stack:
        review_finish.finish(prepared)

    assert (prepared.failed, prepared.optional_failed) == ([7], [1])


def test_a_safety_only_full_tick_clears_cached_fingerprints_when_marking_full_tick():
    memory = ScanMemory()
    old = _NOW - timedelta(minutes=5)
    seed = FingerprintCache(
        memory,
        reuse=False,
        authorized_logins=frozenset({"alice"}),
        updated_at={1: old},
        head_sha={1: "h" * 40},
        now=_NOW,
    )
    seed.store(1, ("h" * 40, _HASH))
    seed.commit()

    def _has_cached() -> bool:
        check = FingerprintCache(
            memory,
            reuse=True,
            authorized_logins=frozenset({"alice"}),
            updated_at={1: old},
            head_sha={1: "h" * 40},
            now=_NOW,
        )
        return check.lookup(1) is not None

    assert _has_cached() is True
    # Fast tick, rate-limited full tick, and --pr recheck must NOT clear cached fingerprints.
    review_finish.finish(prepared_scan(memory=memory, full_tick=False), optional=False)
    assert _has_cached() is True
    cancelled = threading.Event()
    cancelled.set()
    review_finish.finish(prepared_scan(memory=memory, full_tick=True, cancel_event=cancelled), optional=False)
    assert _has_cached() is True
    review_finish.finish(prepared_scan(memory=memory, full_tick=True, pr=5), optional=False)
    assert _has_cached() is True

    # Clean safety-only full tick clears pre-outage fingerprints and marks the full tick.
    review_finish.finish(prepared_scan(memory=memory, full_tick=True, pr=None), optional=False)
    assert _has_cached() is False
    assert not memory.full_tick_due(_NOW + timedelta(minutes=1))


def test_the_optional_work_fingerprints_dispatches_and_labels_on_the_entrys_repo():
    seen: dict[str, object] = {}
    closed_workers: list[int] = []

    class _WorkerClient:
        def close(self) -> None:
            closed_workers.append(1)

    def fingerprint(_client, repo, number, _authorized, _skip):
        seen["fingerprint"] = (repo, number)
        return ("h" * 40, _HASH)

    def dispatch(_client, number, _head, _hash, _ref, *, shadow, repo):
        seen["dispatch"] = (repo, number, shadow)

    def emit(*, repo, pr_number, **_kwargs):
        seen["emit"] = (repo, pr_number)

    def label_prs(label_pass):
        seen["labels"] = label_pass.repo

    prepared = prepared_scan(
        entry=_VISION,
        build_github=lambda _token, **_kwargs: _WorkerClient(),
        fingerprint=fingerprint,
        dispatch=dispatch,
        emit_dispatched=emit,
        poke=lambda _number: None,
        label_prs=label_prs,
    )
    review_finish.finish(prepared)

    assert closed_workers == [1]
    assert seen == {
        "fingerprint": ("pytorch/vision", 1),
        "dispatch": ("pytorch/vision", 1, False),
        "emit": ("pytorch/vision", 1),
        "labels": "pytorch/vision",
    }


@pytest.mark.parametrize(
    ("mode", "expect_comment"),
    [
        pytest.param("shadow", False, id="shadow-suppresses-refusal-comment"),
        pytest.param("active", True, id="active-posts-refusal-comment"),
    ],
)
def test_recheck_refusal_comment_is_suppressed_on_shadow_repos(mode: Any, expect_comment: bool) -> None:
    comments: list[str] = []

    def upsert(_pr: object, *, body: str, **_kwargs: object) -> None:
        comments.append(body)

    prepared = prepared_scan(
        entry=RepoEntry("pytorch/vision", "greenlight", "gate", "merge_rules", mode),
        pr=1,
        skip_on_approval=False,
        bot_login="greenlight-app[bot]",
        build_github=lambda _token, **_kwargs: object(),
        fingerprint=lambda *_args: ReviewSkip(CHANGES_REQUESTED, "changes requested by bob"),
        get_pr=lambda _client, _repo, _number: object(),
        upsert_comment=upsert,
    )
    review_finish.finish(prepared)

    assert bool(comments) is expect_comment


def test_errors_name_failed_dispatch_failed_and_abandoned_prs_once_each():
    def dispatch(*_args, **_kwargs):
        raise RuntimeError("dispatch down")

    prepared = prepared_scan(
        build_github=lambda _token, **_kwargs: object(),
        fingerprint=lambda *_args: ("h" * 40, _HASH),
        dispatch=dispatch,
        label_prs=lambda _label_pass: None,
        failed=[9],
    )
    with pytest.raises(RuntimeError) as excinfo:
        review_finish.finish(prepared)

    assert str(excinfo.value) == "1 PR(s) failed during scan: [9]; failed to dispatch 1 PR(s): [1]"


def test_optional_work_defers_a_candidate_whose_head_moved_after_its_files_were_read():
    docs_rules = (merge_authz.compile_rule("docs", ["docs/**"], frozenset({"carol"})),)
    failed: list[int] = []
    cancel_event = threading.Event()
    auth = Authority(
        rules=docs_rules,
        authors={1: "carol", 2: "carol"},
        fetch_pr=lambda n: _FilesPR(("docs/a.md",), head=_Ref("feature", f"read{n}")),
        failed=failed,
        cancel_event=cancel_event,
        recorded=(),
    )
    assert auth.eligible(1) is True
    assert auth.eligible(2) is True

    dispatched: list[int] = []

    def fingerprint(_client, _repo, number, _authorized, _skip):
        return ("read1" if number == 1 else "pushed2", _HASH)

    def dispatch(_client, number, _head, _hash, _ref, *, shadow, repo):
        dispatched.append(number)

    prepared = prepared_scan(
        authority=auth,
        fingerprint_numbers=[1, 2],
        recent=[1, 2],
        labels_by_number={1: (), 2: ()},
        head_sha_by_number={1: "read1", 2: "read2"},
        updated_at_by_number={1: _NOW, 2: _NOW},
        failed=failed,
        cancel_event=cancel_event,
        build_github=lambda _token, **_kwargs: object(),
        fingerprint=fingerprint,
        dispatch=dispatch,
        emit_dispatched=lambda **_kwargs: None,
        poke=lambda _number: None,
        label_prs=lambda _label_pass: None,
    )
    review_finish.finish(prepared)

    assert dispatched == [1]


@pytest.mark.parametrize("optional", [True, False], ids=["full", "safety-only"])
def test_authority_abandoned_prs_are_reported_and_deduplicated_against_failed(optional: bool) -> None:
    docs_rules = (merge_authz.compile_rule("docs", ["docs/**"], frozenset({"carol"})),)
    failed: list[int] = []
    cancel_event = threading.Event()

    def fetch_pr(number: int) -> Any:
        if number == 1:
            raise RateLimitExceededException(403)
        return _FilesPR(("docs/a.md",))

    auth = Authority(
        rules=docs_rules,
        authors={1: "carol", 2: "carol", 3: "carol"},
        fetch_pr=fetch_pr,
        failed=failed,
        cancel_event=cancel_event,
        recorded=(),
    )
    assert auth.eligible(1) is False
    assert auth.eligible(2) is False
    assert auth.eligible(3) is False
    # PR 2 also failed in another phase: it must appear only in failed, not also in abandoned.
    failed.append(2)

    prepared = prepared_scan(
        authority=auth,
        fingerprint_numbers=[],
        recent=[],
        failed=failed,
        cancel_event=cancel_event,
        build_github=lambda _token, **_kwargs: object(),
        fingerprint=_unreachable,
        dispatch=_unreachable,
        emit_dispatched=_unreachable,
        poke=_unreachable,
        label_prs=_unreachable,
    )
    with pytest.raises(RuntimeError) as excinfo:
        review_finish.finish(prepared, optional=optional)

    assert str(excinfo.value) == "2 PR(s) failed during scan: [1, 2]; 1 PR(s) abandoned due to rate limit: [3]"


class _Client:
    def __init__(self, token: str) -> None:
        self.token = token
        self.closed = 0

    def close(self) -> None:
        self.closed += 1


def _dispatching(**overrides: Any) -> tuple[PreparedScan, list[tuple[object, int]]]:
    """A prepared scan of PRs 1 to 3, all dispatchable, whose dispatch records the client and PR it got."""
    dispatched: list[tuple[object, int]] = []

    def dispatch(client, number, _head, _hash, _ref, *, shadow, repo):
        dispatched.append((client, number))

    fields: dict[str, Any] = {
        "build_github": lambda token, **_kwargs: _Client(token),
        "fingerprint": lambda *_args: ("h" * 40, _HASH),
        "dispatch": dispatch,
        "emit_dispatched": lambda **_kwargs: None,
        "poke": lambda _number: None,
        "label_prs": lambda _label_pass: None,
        "authors": dict.fromkeys((1, 2, 3), "alice"),
        "fingerprint_numbers": [1, 2, 3],
        "recent": [1, 2, 3],
        "labels_by_number": dict.fromkeys((1, 2, 3), ()),
        "head_sha_by_number": dict.fromkeys((1, 2, 3), "h" * 40),
        "updated_at_by_number": dict.fromkeys((1, 2, 3), _NOW),
    }
    fields.update(overrides)
    return prepared_scan(**fields), dispatched


def test_finish_dispatches_under_a_cap_set_after_prepare():
    prepared, dispatched = _dispatching()
    prepared.max_dispatches = 2

    with prepared.stack:
        review_finish.finish(prepared)

    assert len(dispatched) == 2


def test_the_dispatch_uses_the_scan_client_when_the_dispatch_token_is_the_scan_token():
    scan_client = _Client("t")
    prepared, dispatched = _dispatching(client=scan_client)

    with prepared.stack:
        review_finish.finish(prepared)

    assert {client for client, _number in dispatched} == {scan_client}


def test_the_dispatch_goes_through_a_client_on_the_dispatch_token_when_it_differs():
    built: list[_Client] = []

    def build_github(token, **_kwargs):
        built.append(_Client(token))
        return built[-1]

    prepared, dispatched = _dispatching(dispatch_token="dispatch", build_github=build_github)

    with prepared.stack:
        review_finish.finish(prepared)

    [dispatch_client] = [client for client in built if client.token == "dispatch"]
    assert {client for client, _number in dispatched} == {dispatch_client}
    assert dispatch_client.closed == 1


def test_nothing_to_dispatch_builds_no_dispatch_client():
    built: list[str] = []

    def build_github(token, **_kwargs):
        built.append(token)
        return _Client(token)

    prepared, _dispatched = _dispatching(
        dispatch_token="dispatch", build_github=build_github, fingerprint=lambda *_args: ("h" * 40, _HASH)
    )
    prepared.states.update(
        {
            number: PRState(pr_number=number, status="LAND", eval_hash=_HASH, head_sha="h" * 40, version=_NOW, run_id=1)
            for number in (1, 2, 3)
        }
    )

    with prepared.stack:
        review_finish.finish(prepared)

    assert "dispatch" not in built


def test_a_rate_limit_on_a_dispatch_sets_the_event_defers_the_rest_and_skips_the_label_pass(caplog):
    def dispatch(_client, number, _head, _hash, _ref, *, shadow, repo):
        raise GithubException(429, {"message": "secondary rate limit"})

    prepared, _dispatched = _dispatching(dispatch=dispatch, label_prs=verdict_labels.label_listed_prs)

    with caplog.at_level(logging.INFO, logger="greenlight"), pytest.raises(RuntimeError) as excinfo, prepared.stack:
        review_finish.finish(prepared)

    assert prepared.cancel_event.is_set()
    assert str(excinfo.value) == "failed to dispatch 1 PR(s): [1]"
    messages = [record.getMessage() for record in caplog.records]
    assert "deferred PR #2 dispatch: a rate limit stopped this tick's GitHub work" in messages
    assert "deferred PR #3 dispatch: a rate limit stopped this tick's GitHub work" in messages
    assert "label pass skipped: a rate limit stopped this tick's GitHub work" in messages


def test_fingerprint_results_already_stored_survive_a_stop_that_ends_the_fan_out():
    def fingerprint(_client, _repo, number, _authorized, _skip):
        if number == 2:
            raise quota.RepoBudgetExceeded("pytorch/pytorch: past its deadline")
        return ("h" * 40, _HASH)

    memory = ScanMemory()
    quiet = _NOW - timedelta(minutes=10)
    prepared, dispatched = _dispatching(
        fingerprint=fingerprint,
        memory=memory,
        fingerprint_numbers=[1, 2],
        updated_at_by_number=dict.fromkeys((1, 2), quiet),
        states={
            1: PRState(pr_number=1, status="LAND", eval_hash=_HASH, head_sha="h" * 40, version=_NOW, run_id=1),
        },
    )

    with pytest.raises(quota.RepoBudgetExceeded), prepared.stack:
        review_finish.finish(prepared)

    assert set(memory._fingerprints) == {1}
    assert dispatched == []
    assert memory.full_tick_due(_NOW + timedelta(minutes=1))


@pytest.mark.parametrize(
    ("finished", "kept"),
    [pytest.param(False, {1, 3}, id="stopped"), pytest.param(True, {1, 2}, id="finished")],
)
def test_a_stopped_fast_tick_keeps_the_earlier_results_of_the_prs_it_never_looked_up(finished, kept):
    quiet = _NOW - timedelta(minutes=10)
    memory = ScanMemory()
    seed = FingerprintCache(
        memory,
        reuse=False,
        authorized_logins=frozenset({"alice"}),
        updated_at=dict.fromkeys((1, 2, 3), quiet),
        head_sha=dict.fromkeys((1, 2, 3), "h" * 40),
        now=_NOW,
    )
    for number in (1, 2, 3):
        seed.store(number, ("h" * 40, _HASH))
    seed.commit()

    def fingerprint(_client, _repo, number, _authorized, _skip):
        if not finished:
            raise quota.RepoBudgetExceeded("pytorch/pytorch: past its deadline")
        return ("h" * 40, _HASH)

    # PR1 is settled from the cache, PR2 was updated since its result was stored, PR3 is not listed this tick.
    prepared, _dispatched = _dispatching(
        fingerprint=fingerprint,
        memory=memory,
        full_tick=False,
        fingerprint_numbers=[1, 2],
        updated_at_by_number={1: quiet, 2: quiet + timedelta(minutes=1)},
        head_sha_by_number=dict.fromkeys((1, 2), "h" * 40),
        states={
            1: PRState(pr_number=1, status="LAND", eval_hash=_HASH, head_sha="h" * 40, version=_NOW, run_id=1),
        },
    )

    with contextlib.suppress(quota.RepoBudgetExceeded), prepared.stack:
        review_finish.finish(prepared)

    assert set(memory._fingerprints) == kept


@pytest.mark.parametrize(
    ("failure", "raised", "marked"),
    [
        pytest.param(RuntimeError("dispatch down"), RuntimeError, True, id="one-pr-failed"),
        pytest.param(GithubException(429, {"message": "secondary rate limit"}), RuntimeError, False, id="rate-limit"),
        pytest.param(
            quota.RepoBudgetExceeded("pytorch/pytorch: past its deadline"), quota.RepoBudgetExceeded, False, id="cut"
        ),
    ],
)
def test_a_full_tick_is_marked_after_its_dispatch_unless_a_stop_ended_it(failure, raised, marked):
    def dispatch(*_args, **_kwargs):
        raise failure

    memory = ScanMemory()
    prepared, _dispatched = _dispatching(dispatch=dispatch, memory=memory)

    with pytest.raises(raised), prepared.stack:
        review_finish.finish(prepared)

    assert memory.full_tick_due(_NOW + timedelta(minutes=1)) is not marked


@pytest.mark.parametrize(
    "stop",
    [quota.RepoBudgetExceeded("pytorch/pytorch: past its deadline"), quota.RateLimitStop("latched")],
    ids=["cut", "rate-limit"],
)
def test_a_stop_raised_by_the_label_pass_leaves_the_full_tick_due(stop):
    def label_prs(_label_pass: verdict_labels.LabelPass) -> None:
        raise stop

    memory = ScanMemory()
    prepared, dispatched = _dispatching(label_prs=label_prs, memory=memory)

    with pytest.raises(type(stop)), prepared.stack:
        review_finish.finish(prepared)

    assert len(dispatched) == 3
    assert memory.full_tick_due(_NOW + timedelta(minutes=1))


def test_a_retry_the_meter_stopped_during_the_last_dispatch_leaves_the_full_tick_due():
    def dispatch(*_args, **_kwargs):
        raise RuntimeError("retry stopped: past its deadline")

    memory = ScanMemory()
    prepared, _dispatched = _dispatching(dispatch=dispatch, memory=memory)
    prepared.stopped = lambda: "past its deadline"

    with pytest.raises(RuntimeError), prepared.stack:
        review_finish.finish(prepared)

    assert memory.full_tick_due(_NOW + timedelta(minutes=1))


def test_a_failed_dispatch_stays_on_the_scan_when_a_later_dispatch_is_cut():
    attempts: list[int] = []

    def dispatch(_client, number, _head, _hash, _ref, *, shadow, repo):
        attempts.append(number)
        if len(attempts) == 1:
            raise GithubException(500, {"message": "server error"})
        raise quota.RepoBudgetExceeded("pytorch/pytorch: past its deadline")

    prepared, _dispatched = _dispatching(dispatch=dispatch)

    with pytest.raises(quota.RepoBudgetExceeded), prepared.stack:
        review_finish.finish(prepared)

    assert len(attempts) == 2
    assert prepared.dispatch_failed == attempts[:1]


def test_a_safety_only_finish_leaves_the_failed_dispatches_to_the_optional_works_report():
    prepared, _dispatched = _dispatching()
    prepared.dispatch_failed.append(2)

    review_finish.finish(prepared, optional=False, marks_full_tick=False)


def test_a_shared_latch_set_meanwhile_is_read_before_the_dispatch_and_holds_it_back():
    store = InProcessStore()
    shared = SharedLatch(store, lambda: 1000.0)
    prepared, dispatched = _dispatching(cancel_event=RateLimitLatch(lambda: 1000.0, shared), memory=ScanMemory())
    store.extend_latch(1300.0, 1000.0)

    with prepared.stack:
        review_finish.finish(prepared)

    assert dispatched == []
    assert prepared.cancel_event.is_set()
    assert prepared.memory is not None
    assert prepared.memory.full_tick_due(_NOW + timedelta(minutes=1))


def test_a_rate_limit_on_a_dispatch_through_finish_latches_until_the_wait_github_asked_for():
    def dispatch(_client, number, _head, _hash, _ref, *, shadow, repo):
        raise GithubException(403, {"message": "You have exceeded a secondary rate limit"}, {"retry-after": "300"})

    latch = RateLimitLatch(lambda: 1000.0)
    prepared, _dispatched = _dispatching(dispatch=dispatch, cancel_event=latch)

    with pytest.raises(RuntimeError, match=r"failed to dispatch 1 PR\(s\)"), prepared.stack:
        review_finish.finish(prepared)

    assert latch.until == 1300.0


@pytest.mark.parametrize(("marks", "marked"), [(True, True), (False, False)])
def test_a_safety_only_finish_marks_the_full_tick_only_when_the_caller_says_its_optional_work_did_not_stop(
    marks, marked
):
    memory = ScanMemory()

    review_finish.finish(prepared_scan(memory=memory), optional=False, marks_full_tick=marks)

    assert memory.full_tick_due(_NOW + timedelta(minutes=1)) is not marked


def test_a_dispatch_without_a_dispatch_token_fails_loudly():
    prepared, dispatched = _dispatching(dispatch_token=None)

    with pytest.raises(ValueError, match="there is no dispatch token"), prepared.stack:
        review_finish.finish(prepared)

    assert dispatched == []


def test_the_optional_works_files_reads_are_recorded_apart_from_the_safety_works():
    docs_rules = (merge_authz.compile_rule("docs", ["docs/**"], frozenset({"carol"})),)
    failed: list[int] = []
    cancel_event = threading.Event()

    def fetch_pr(number: int) -> Any:
        if number == 1:
            raise RuntimeError("files of 1 down")
        raise RateLimitExceededException(403)

    auth = Authority(
        rules=docs_rules,
        authors=dict.fromkeys((1, 2, 3), "carol"),
        fetch_pr=fetch_pr,
        failed=failed,
        cancel_event=cancel_event,
        recorded=(),
    )
    assert auth.revocable(1) is False
    prepared = prepared_scan(
        authority=auth,
        failed=failed,
        cancel_event=cancel_event,
        fingerprint_numbers=[1, 2, 3],
        recent=[1, 2, 3],
        build_github=lambda _token, **_kwargs: object(),
    )

    with pytest.raises(RuntimeError) as excinfo:
        review_finish.finish(prepared)

    assert str(excinfo.value) == "2 PR(s) failed during scan: [1, 2]; 1 PR(s) abandoned due to rate limit: [3]"
    assert (prepared.failed, prepared.optional_failed, auth.abandoned) == ([1], [2], frozenset())
    with pytest.raises(RuntimeError, match=r"^1 PR\(s\) failed during scan: \[1\]$"):
        review_finish.finish(prepared, optional=False, marks_full_tick=False)


def test_the_label_pass_reads_no_files_and_judges_only_the_recent_prs_this_tick_judged():
    docs_rules = (merge_authz.compile_rule("docs", ["docs/**"], frozenset({"carol"})),)
    numbers = list(range(1, 9))
    reads: list[int] = []
    labelled: list[verdict_labels.LabelPass] = []

    def fetch_pr(number: int) -> Any:
        reads.append(number)
        return _FilesPR(("torch/a.py",) if number >= 7 else ("docs/a.md",), head=_Ref("feature", f"h{number}"))

    state = PRState(pr_number=8, status="LAND", eval_hash=_HASH, head_sha="h8", version=_NOW, run_id=1)
    prepared = prepared_scan(
        max_dispatches=1,
        fingerprint_numbers=numbers,
        recent=numbers,
        states={8: state},
        labels_by_number=dict.fromkeys(numbers, ()),
        head_sha_by_number={number: f"h{number}" for number in numbers},
        updated_at_by_number=dict.fromkeys(numbers, _NOW),
        build_github=lambda _token, **_kwargs: object(),
        fingerprint=lambda _client, _repo, number, _authorized, _skip: (f"h{number}", _HASH),
        dispatch=lambda *_args, **_kwargs: None,
        emit_dispatched=lambda **_kwargs: None,
        poke=lambda _number: None,
        label_prs=labelled.append,
    )
    prepared.authority = Authority(
        rules=docs_rules,
        authors=dict.fromkeys(numbers, "carol"),
        fetch_pr=fetch_pr,
        failed=prepared.failed,
        cancel_event=prepared.cancel_event,
        recorded=prepared.states.keys(),
    )
    assert prepared.authority.revocable(7)

    with prepared.stack:
        review_finish.finish(prepared)

    # PR 7 was judged before the fan-out; four workers ask about PRs 1-4 and the cap of one stops the
    # fan-out there. The label pass reads nothing: the recorded PR 8, never judged this tick, keeps its
    # labels, like PRs 5 and 6.
    [label_pass] = labelled
    assert reads == [7, 1, 2, 3, 4]
    assert (list(label_pass.eligible), list(label_pass.ineligible)) == ([1, 2, 3, 4], [7])


def test_the_label_pass_decides_without_reads_the_prs_whose_eligibility_needs_no_files():
    rules = (
        merge_authz.compile_rule("docs", ["docs/**"], frozenset({"carol"})),
        merge_authz.compile_rule("all", ["**"], frozenset({"dave"})),
    )
    numbers = [1, 2, 3]
    reads: list[int] = []
    labelled: list[verdict_labels.LabelPass] = []

    def fetch_pr(number: int) -> Any:
        reads.append(number)
        return _FilesPR(("docs/a.md",), head=_Ref("feature", f"h{number}"))

    states = {
        number: PRState(
            pr_number=number, status="NO_LAND", eval_hash=_HASH, head_sha=f"h{number}", version=_NOW, run_id=1
        )
        for number in numbers
    }
    prepared = prepared_scan(
        max_dispatches=0,
        fingerprint_numbers=numbers,
        recent=numbers,
        states=states,
        labels_by_number=dict.fromkeys(numbers, ()),
        head_sha_by_number={number: f"h{number}" for number in numbers},
        updated_at_by_number=dict.fromkeys(numbers, _NOW),
        build_github=lambda _token, **_kwargs: object(),
        fingerprint=lambda _client, _repo, number, _authorized, _skip: (f"h{number}", _HASH),
        dispatch=lambda *_args, **_kwargs: None,
        emit_dispatched=lambda **_kwargs: None,
        poke=lambda _number: None,
        label_prs=labelled.append,
    )
    # PR 3 is listed on a base trymerge refuses, so it has no author entry.
    prepared.authority = Authority(
        rules=rules,
        authors={1: "carol", 2: "dave"},
        fetch_pr=fetch_pr,
        failed=prepared.failed,
        cancel_event=prepared.cancel_event,
        recorded=prepared.states.keys(),
    )

    with prepared.stack:
        review_finish.finish(prepared)

    # With dispatching paused nothing is fingerprinted; the catch-all author's PR 2 and the refused-base
    # PR 3 are still decided for the label pass, and the path-scoped PR 1 is left undecided unread.
    [label_pass] = labelled
    assert reads == []
    assert (list(label_pass.eligible), list(label_pass.ineligible)) == ([2], [3])
