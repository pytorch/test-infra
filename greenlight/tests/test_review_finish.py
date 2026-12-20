from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, NoReturn, cast

import pytest
from github import RateLimitExceededException

from greenlight import merge_authz, review_finish
from greenlight.authority import Authority
from greenlight.comment_format import RECHECK_REFUSAL_MARKER
from greenlight.fingerprint_cache import FingerprintCache
from greenlight.guards import IterationTimeout
from greenlight.repo_config import BUILTIN_PYTORCH, RepoEntry
from greenlight.review_finish import PreparedScan
from greenlight.review_gate import CHANGES_REQUESTED, HUMAN_APPROVED, ReviewSkip
from greenlight.scan_memory import ScanMemory

if TYPE_CHECKING:
    from github import Github

_NOW = datetime(2026, 11, 16, 12, 0, 0)
_HASH = "a" * 64
_VISION = RepoEntry("pytorch/vision", "greenlight", "gate", "merge_rules", "active")
_RULES = (merge_authz.compile_rule("all", ["*"], frozenset({"alice"})),)
# post_refusals threads the client straight through to the get_pr seam and never inspects it.
_CLIENT = cast("Github", object())
_REPO = "pytorch/pytorch"


def _skip(detail: str = "changes requested by bob") -> ReviewSkip:
    return ReviewSkip(CHANGES_REQUESTED, detail)


@dataclass(frozen=True)
class _BaseRepo:
    default_branch: str = "main"


@dataclass(frozen=True)
class _Ref:
    ref: str
    sha: str = ""
    repo: _BaseRepo = field(default_factory=_BaseRepo)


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


@pytest.mark.parametrize("rate_limited", [False, True], ids=["clean", "rate-limited"])
def test_an_uncapped_fast_tick_keeps_unreached_results_only_after_a_rate_limit_and_saves_its_memory(rate_limited):
    old = _NOW - timedelta(minutes=5)
    memory = ScanMemory()
    seed = FingerprintCache(
        memory,
        reuse=False,
        authorized_logins=frozenset({"alice"}),
        updated_at={2: old},
        head_sha={2: "h" * 40},
        now=_NOW,
    )
    seed.store(2, ("h" * 40, _HASH))
    seed.commit()
    cancel_event = threading.Event()
    if rate_limited:
        cancel_event.set()
    saved: list[tuple[ScanMemory, datetime | None]] = []

    def checkpoint(target: ScanMemory, /, *, mark_full_tick_at: datetime | None = None) -> None:
        saved.append((target, mark_full_tick_at))

    prepared = _prepared(
        memory=memory,
        full_tick=False,
        fingerprint_numbers=[],
        recent=[1],
        updated_at_by_number={1: _NOW, 2: old},
        head_sha_by_number={1: "h" * 40, 2: "h" * 40},
        cancel_event=cancel_event,
        build_github=lambda _token, **_kwargs: object(),
        dispatch=lambda *_args, **_kwargs: None,
        label_prs=lambda _label_pass: None,
        on_progress_checkpoint=checkpoint,
    )
    review_finish.finish(prepared)

    # PR2 was never looked up this tick: its kept result survives only when a rate limit cut the tick
    # short. Either way the memory is saved once the fingerprints are done, carrying no mark of its own.
    assert (2 in memory.fingerprints()) is rate_limited
    assert saved == [(memory, None)]


def test_post_refusals_no_skips_is_noop():
    calls: list[str] = []

    def get_pr(_client, _repo, number):
        calls.append("get_pr")
        return number

    def upsert(_pr, **_kwargs):
        calls.append("upsert")

    review_finish.post_refusals(_CLIENT, _REPO, [], bot_login="gl[bot]", get_pr=get_pr, upsert_comment=upsert)

    assert calls == []


def test_post_refusals_empty_bot_login_logs_and_skips_posting(caplog):
    upserts: list[object] = []

    def get_pr(_client, _repo, number):
        return number

    def upsert(pr, **_kwargs):
        upserts.append(pr)

    with caplog.at_level(logging.ERROR, logger="greenlight"):
        review_finish.post_refusals(_CLIENT, _REPO, [(5, _skip())], bot_login="", get_pr=get_pr, upsert_comment=upsert)

    # No bot login -> the comment cannot be author-scoped, so posting is skipped with an error.
    assert upserts == []
    assert "BOT_LOGIN is required to post" in caplog.text


def test_post_refusals_posts_one_comment_per_skip_without_run_id():
    posted: list[tuple[object, dict[str, object]]] = []

    def get_pr(_client, repo, number):
        return (repo, number)

    def upsert(pr, **kwargs):
        posted.append((pr, kwargs))

    review_finish.post_refusals(
        _CLIENT,
        _REPO,
        [(5, _skip("changes requested by bob")), (7, _skip("changes requested by carol"))],
        bot_login="gl[bot]",
        get_pr=get_pr,
        upsert_comment=upsert,
    )

    assert [pr for pr, _ in posted] == [(_REPO, 5), (_REPO, 7)]
    for _pr, kwargs in posted:
        assert kwargs["marker"] == RECHECK_REFUSAL_MARKER
        assert kwargs["author_login"] == "gl[bot]"
        # A refusal is standalone, not a run-owned status comment, so it passes no run_id.
        assert "run_id" not in kwargs
    assert "changes requested by bob" in str(posted[0][1]["body"])
    assert "changes requested by carol" in str(posted[1][1]["body"])


def test_post_refusals_swallows_per_pr_failure_and_continues(caplog):
    posted: list[int] = []

    def get_pr(_client, _repo, number):
        if number == 5:
            raise RuntimeError("fetch boom")
        return number

    def upsert(pr, **_kwargs):
        posted.append(pr)

    with caplog.at_level(logging.ERROR, logger="greenlight"):
        review_finish.post_refusals(
            _CLIENT, _REPO, [(5, _skip()), (7, _skip())], bot_login="gl[bot]", get_pr=get_pr, upsert_comment=upsert
        )

    # PR5's post failure is isolated and logged; PR7 still gets its refusal, and nothing is raised.
    assert posted == [7]
    assert "failed to post recheck refusal for PR #5" in caplog.text
    assert any(record.exc_info is not None for record in caplog.records)


def test_post_refusals_iteration_timeout_propagates():
    def get_pr(_client, _repo, number):
        return number

    def upsert(_pr, **_kwargs):
        raise IterationTimeout("iteration exceeded")

    # IterationTimeout is the per-iteration watchdog signal, not a post failure: it must propagate
    # past the swallow arm rather than being logged and ignored.
    with pytest.raises(IterationTimeout):
        review_finish.post_refusals(
            _CLIENT, _REPO, [(5, _skip())], bot_login="gl[bot]", get_pr=get_pr, upsert_comment=upsert
        )


def test_post_refusals_skips_non_changes_requested_reason(caplog):
    posted: list[object] = []

    def get_pr(_client, _repo, number):
        return number

    def upsert(pr, **_kwargs):
        posted.append(pr)

    with caplog.at_level(logging.WARNING, logger="greenlight"):
        review_finish.post_refusals(
            _CLIENT,
            _REPO,
            [(5, ReviewSkip(HUMAN_APPROVED, "approved by bob"))],
            bot_login="gl[bot]",
            get_pr=get_pr,
            upsert_comment=upsert,
        )

    # The "changes requested" body only fits a CHANGES_REQUESTED skip; any other reason must be
    # dropped with a warning, never posted with a body that misdescribes the skip.
    assert posted == []
    assert "unexpected skip reason" in caplog.text
