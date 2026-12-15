from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, NoReturn

import pytest
from github import RateLimitExceededException

from greenlight import merge_authz, review_finish
from greenlight.authority import Authority
from greenlight.fingerprint_cache import FingerprintCache
from greenlight.repo_config import BUILTIN_PYTORCH, RepoEntry
from greenlight.review_finish import PreparedScan
from greenlight.review_gate import CHANGES_REQUESTED, ReviewSkip
from greenlight.scan_memory import ScanMemory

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


def _prepared(**overrides: Any) -> PreparedScan:
    failed: list[int] = overrides.get("failed", [])
    cancel_event: threading.Event = overrides.get("cancel_event", threading.Event())
    fields: dict[str, Any] = {
        "entry": BUILTIN_PYTORCH,
        "client": object(),
        "token": "t",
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
            authors={1: "alice"},
            fetch_pr=_unreachable,
            failed=failed,
            cancel_event=cancel_event,
            recorded=(),
        ),
        "authorized_logins": frozenset({"alice"}),
        "fingerprint_numbers": [1],
        "recent": [1],
        "ineligible": [],
        "excluded": frozenset(),
        "skip_on_approval": True,
        "labels_by_number": {1: ()},
        "head_sha_by_number": {1: "h" * 40},
        "updated_at_by_number": {1: _NOW},
        "event_counts": {},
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
    review_finish.finish(_prepared(), optional=False)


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
        _prepared(memory=memory, full_tick=full_tick, cancel_event=cancel_event, pr=pr), optional=False
    )

    assert memory.full_tick_due(_NOW + timedelta(minutes=1)) is not marked


def test_a_safety_only_full_tick_is_marked_even_when_its_safety_work_failed_on_a_pr():
    memory = ScanMemory()

    with pytest.raises(RuntimeError):
        review_finish.finish(_prepared(memory=memory, failed=[3]), optional=False)

    assert not memory.full_tick_due(_NOW + timedelta(minutes=1))


def test_without_optional_work_the_safety_works_failures_still_raise():
    with pytest.raises(RuntimeError, match=r"^2 PR\(s\) failed during scan: \[3, 7\]$"):
        review_finish.finish(_prepared(failed=[7, 3, 7]), optional=False)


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
    review_finish.finish(_prepared(memory=memory, full_tick=False), optional=False)
    assert _has_cached() is True
    cancelled = threading.Event()
    cancelled.set()
    review_finish.finish(_prepared(memory=memory, full_tick=True, cancel_event=cancelled), optional=False)
    assert _has_cached() is True
    review_finish.finish(_prepared(memory=memory, full_tick=True, pr=5), optional=False)
    assert _has_cached() is True

    # Clean safety-only full tick clears pre-outage fingerprints and marks the full tick.
    review_finish.finish(_prepared(memory=memory, full_tick=True, pr=None), optional=False)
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

    prepared = _prepared(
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

    prepared = _prepared(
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

    prepared = _prepared(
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

    prepared = _prepared(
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

    prepared = _prepared(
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


def test_the_prepared_event_counts_reach_the_fingerprint_cache(monkeypatch):
    seen: dict[str, Any] = {}

    class _Stop(Exception):
        pass

    def spy(memory: ScanMemory, **kwargs: Any) -> NoReturn:
        seen.update(kwargs)
        raise _Stop

    monkeypatch.setattr(review_finish, "FingerprintCache", spy)

    with pytest.raises(_Stop):
        review_finish.finish(_prepared(memory=ScanMemory(), full_tick=False, event_counts={1: 4}))

    assert seen["event_counts"] == {1: 4}
    assert seen["reuse"] is True


def test_a_scan_past_the_worker_deadline_defers_all_its_optional_work_and_is_no_full_tick(caplog):
    memory = ScanMemory()
    prepared = _prepared(memory=memory, full_tick=True, deadline=100.0, monotonic=lambda: 100.0, failed=[])

    with caplog.at_level("WARNING", logger="greenlight"):
        review_finish.finish(prepared)

    assert memory.full_tick_due(_NOW + timedelta(minutes=1))
    assert "the worker deadline has passed; the fan-out, dispatch and labels of 1 PR(s) wait" in caplog.text


def test_a_past_deadline_still_raises_the_safety_works_failures():
    prepared = _prepared(deadline=100.0, monotonic=lambda: 101.0, failed=[4])

    with pytest.raises(RuntimeError, match=r"1 PR\(s\) failed during scan: \[4\]"):
        review_finish.finish(prepared)


def test_a_scan_before_its_deadline_hands_the_deadline_to_the_dispatches_and_the_label_pass():
    seen: dict[str, object] = {}
    clock = lambda: 50.0  # noqa: E731

    def dispatch(_client, number, _head, _hash, _ref, *, shadow, repo):
        seen["dispatch"] = number

    def label_prs(label_pass):
        seen["labels"] = (label_pass.deadline, label_pass.monotonic)

    memory = ScanMemory()
    prepared = _prepared(
        memory=memory,
        build_github=lambda _token, **_kwargs: object(),
        fingerprint=lambda *_args: ("h" * 40, _HASH),
        dispatch=dispatch,
        emit_dispatched=lambda **_kwargs: None,
        poke=lambda _number: None,
        label_prs=label_prs,
        deadline=100.0,
        monotonic=clock,
    )

    review_finish.finish(prepared)

    assert seen == {"dispatch": 1, "labels": (100.0, clock)}
    assert not memory.full_tick_due(_NOW + timedelta(minutes=1))


def test_the_dispatch_phase_reached_past_the_deadline_dispatches_nothing():
    times = iter([50.0, 150.0])
    seen: dict[str, object] = {}
    prepared = _prepared(
        build_github=lambda _token, **_kwargs: object(),
        fingerprint=lambda *_args: ("h" * 40, _HASH),
        dispatch=_unreachable,
        label_prs=lambda label_pass: seen.setdefault("labels", label_pass.deadline),
        deadline=100.0,
        monotonic=lambda: next(times),
    )

    review_finish.finish(prepared)

    assert seen == {"labels": 100.0}
