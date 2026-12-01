from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from typing import Any

import pytest
from github import RateLimitExceededException

from greenlight import authority, cohort, merge_authz, scan_memory
from greenlight.guards import IterationTimeout

_CATCH_ALL_AUTHOR = "albanD"
_SCOPED_AUTHOR = "carol"
_CATCH_ALL = merge_authz.compile_rule("superuser", ["*"], frozenset({_CATCH_ALL_AUTHOR}))
_DOCS = merge_authz.compile_rule("docs", ["docs/**"], frozenset({_SCOPED_AUTHOR}))
_RULES = (_CATCH_ALL, _DOCS)
_DOCS_FILE = "docs/source/index.rst"
_TORCH_FILE = "torch/nn/functional.py"


@dataclass(frozen=True)
class _Ref:
    ref: str
    sha: str = ""


@dataclass(frozen=True)
class _File:
    filename: str
    previous_filename: str | None = None


@dataclass
class _PR:
    files: tuple[str, ...]
    head: _Ref = field(default_factory=lambda: _Ref("feature", "headsha"))
    base: _Ref = field(default_factory=lambda: _Ref("main"))
    raw_data: dict[str, object] = field(default_factory=dict)
    count: int | None = None

    @property
    def changed_files(self) -> int:
        return len(self.files) if self.count is None else self.count

    def get_files(self) -> list[_File]:
        return [_File(name) for name in self.files]


@pytest.mark.parametrize(
    ("login", "changed", "expected"),
    [
        pytest.param(_CATCH_ALL_AUTHOR, None, _CATCH_ALL, id="catch-all"),
        pytest.param(_SCOPED_AUTHOR, (_DOCS_FILE,), _DOCS, id="path-scoped-in-scope"),
        pytest.param(_SCOPED_AUTHOR, (_DOCS_FILE, _TORCH_FILE), None, id="path-scoped-out-of-scope"),
        pytest.param(_SCOPED_AUTHOR, None, None, id="path-scoped-files-unknown"),
        pytest.param(_CATCH_ALL_AUTHOR.upper(), None, None, id="named-only-in-another-case"),
        pytest.param("mallory", (_DOCS_FILE,), None, id="named-by-no-rule"),
        pytest.param(None, None, None, id="no-author"),
    ],
)
def test_eligible_rule_logs_every_assessed_prs_reason_and_never_a_rule_name(caplog, login, changed, expected):
    with caplog.at_level(logging.INFO, logger="greenlight"):
        rule = authority.eligible_rule(7, login, _RULES, lambda: changed)

    # The scan's logs are public, and which rule matched could reveal a concealed team membership.
    reason = cohort.assess_coverage(login, _RULES, lambda: changed).reason
    assert rule is expected
    (record,) = caplog.records
    assert record.levelno == logging.INFO
    assert record.getMessage() == f"PR #7 by {login}: {reason}"
    assert _CATCH_ALL.name not in caplog.text
    assert _DOCS.name not in caplog.text
    assert _TORCH_FILE not in caplog.text


def _authority(
    authors: dict[int, str | None],
    *,
    files: dict[int, tuple[str, ...]] | None = None,
    errors: dict[int, BaseException] | None = None,
    recorded: frozenset[int] = frozenset(),
    target: authority.Target | None = None,
    failed: list[int] | None = None,
    cancel_event: threading.Event | None = None,
    reads: list[int] | None = None,
    counts: dict[int, int] | None = None,
    cache: scan_memory.CoverageCache | None = None,
) -> authority.Authority:
    def fetch_pr(number: int) -> Any:
        if reads is not None:
            reads.append(number)
        error = (errors or {}).get(number)
        if error is not None:
            raise error
        return _PR(
            (files or {}).get(number, ()), head=_Ref("feature", f"headsha{number}"), count=(counts or {}).get(number)
        )

    return authority.Authority(
        rules=_RULES,
        authors=authors,
        fetch_pr=fetch_pr,
        failed=[] if failed is None else failed,
        cancel_event=threading.Event() if cancel_event is None else cancel_event,
        recorded=recorded,
        target=target,
        cache=cache,
    )


def test_authority_is_shadow_unless_one_rule_naming_the_author_covers_every_file():
    reads: list[int] = []
    judge = _authority(
        {1: _CATCH_ALL_AUTHOR, 2: _SCOPED_AUTHOR, 3: _SCOPED_AUTHOR, 4: "mallory", 5: None},
        files={2: (_DOCS_FILE,), 3: (_DOCS_FILE, _TORCH_FILE)},
        reads=reads,
    )

    # 6 stands for a PR listed on a base trymerge refuses: the listing hands no author for it.
    assert [judge.shadow(number) for number in (1, 2, 3, 4, 5, 6)] == [False, False, True, True, True, True]
    # Only the path-scoped author's PRs cost a read; a catch-all author and an unnamed one cost none.
    assert reads == [2, 3]
    assert judge.undetermined == frozenset()


def test_authority_judges_each_pr_once_per_pass(caplog):
    reads: list[int] = []
    judge = _authority({1: _SCOPED_AUTHOR}, files={1: (_DOCS_FILE,)}, reads=reads)

    with caplog.at_level(logging.INFO, logger="greenlight"):
        assert judge.shadow(1) is False
        assert judge.shadow(1) is False

    assert reads == [1]
    assert len(caplog.records) == 1


def test_authority_keeps_the_pr_gates_answer_for_its_target():
    reads: list[int] = []
    judge = _authority({}, target=authority.Target(9, _SCOPED_AUTHOR, shadow=True), reads=reads)

    assert judge.shadow(9) is True
    assert reads == []


def test_a_recorded_prs_reverted_row_is_never_shadow_and_reads_no_files():
    reads: list[int] = []
    judge = _authority({1: _SCOPED_AUTHOR, 2: "mallory"}, recorded=frozenset({1, 3}), reads=reads)

    assert judge.reverted_shadow(1) is False
    assert judge.reverted_shadow(2) is True
    assert judge.reverted_shadow(3) is False
    assert reads == []


def test_a_failed_files_read_is_shadow_undetermined_and_failed(caplog):
    failed: list[int] = []
    cancel_event = threading.Event()
    judge = _authority({1: _SCOPED_AUTHOR}, errors={1: RuntimeError("boom")}, failed=failed, cancel_event=cancel_event)

    with caplog.at_level(logging.ERROR, logger="greenlight"):
        assert judge.shadow(1) is True

    assert judge.undetermined == frozenset({1})
    assert judge.abandoned == frozenset()
    assert failed == [1]
    assert not cancel_event.is_set()
    assert "failed to read the changed files of PR #1" in caplog.text


def test_a_rate_limited_files_read_trips_the_cancel_event_and_later_reads_are_skipped():
    failed: list[int] = []
    cancel_event = threading.Event()
    reads: list[int] = []
    judge = _authority(
        {1: _SCOPED_AUTHOR, 2: _SCOPED_AUTHOR},
        files={2: (_DOCS_FILE,)},
        errors={1: RateLimitExceededException(403)},
        failed=failed,
        cancel_event=cancel_event,
        reads=reads,
    )

    assert judge.shadow(1) is True
    assert cancel_event.is_set()
    assert judge.shadow(2) is True

    assert reads == [1]
    assert failed == [1]
    assert judge.undetermined == frozenset({1, 2})
    assert judge.abandoned == frozenset({2})


def test_an_iteration_timeout_during_a_files_read_propagates():
    judge = _authority({1: _SCOPED_AUTHOR}, errors={1: IterationTimeout()})

    with pytest.raises(IterationTimeout):
        judge.shadow(1)


@dataclass(frozen=True)
class _Candidate:
    pr_number: int
    head_sha: str


def test_dispatchable_defers_only_a_candidate_fingerprinted_past_the_head_its_files_were_read_at(caplog):
    judge = _authority(
        {1: _SCOPED_AUTHOR, 2: _SCOPED_AUTHOR, 3: _CATCH_ALL_AUTHOR},
        files={1: (_DOCS_FILE,), 2: (_DOCS_FILE,)},
    )
    for number in (1, 2, 3):
        assert judge.shadow(number) is False

    with caplog.at_level(logging.WARNING, logger="greenlight"):
        kept = judge.dispatchable([_Candidate(1, "headsha1"), _Candidate(2, "pushed2"), _Candidate(3, "pushed3")])

    assert kept == [_Candidate(1, "headsha1"), _Candidate(3, "pushed3")]
    assert "PR #2: fingerprinted at pushed2 but its files were read at headsha2" in caplog.text


def test_only_a_conclusive_uncovered_answer_is_revocable():
    judge = _authority(
        {1: _SCOPED_AUTHOR, 2: _SCOPED_AUTHOR, 3: _SCOPED_AUTHOR, 4: "mallory", 5: _CATCH_ALL_AUTHOR},
        files={1: (_DOCS_FILE, _TORCH_FILE), 2: (_DOCS_FILE,), 3: (_TORCH_FILE,)},
        errors={},
        counts={3: 2},
    )

    # PR 3's listing disagrees with its count, as a push mid-read leaves it: shadow, so never
    # dispatched, but it decides nothing, so its approval stays.
    assert [judge.shadow(number) for number in (1, 2, 3, 4, 5)] == [True, False, True, True, False]
    assert [judge.revocable(number) for number in (1, 2, 3, 4, 5)] == [True, False, False, True, False]
    assert judge.assessed_head(1) == "headsha1"
    assert judge.assessed_head(4) is None


def test_an_undetermined_pr_is_not_revocable():
    judge = _authority({1: _SCOPED_AUTHOR}, errors={1: RuntimeError("boom")})

    assert judge.shadow(1) is True
    assert judge.revocable(1) is False


def _cache(
    memory: scan_memory.ScanMemory, heads: dict[int, str | None], *, reuse: bool = True
) -> scan_memory.CoverageCache:
    return scan_memory.CoverageCache(memory, reuse=reuse, rules=_RULES, head_sha=heads)


def test_a_conclusive_answer_read_at_the_listed_head_is_reused_on_the_next_tick_without_a_read(caplog):
    memory = scan_memory.ScanMemory()
    heads: dict[int, str | None] = {1: "headsha1", 2: "headsha2", 3: "headsha3"}
    first_tick = _cache(memory, heads)
    first = _authority(
        {1: _SCOPED_AUTHOR, 2: _SCOPED_AUTHOR, 3: _SCOPED_AUTHOR},
        files={1: (_DOCS_FILE,), 2: (_TORCH_FILE,), 3: (_DOCS_FILE,)},
        counts={3: 5},
        cache=first_tick,
    )
    assert [first.shadow(number) for number in (1, 2, 3)] == [False, True, True]
    first_tick.commit()

    reads: list[int] = []
    second_tick = _cache(memory, heads)
    second = _authority({1: _SCOPED_AUTHOR, 2: _SCOPED_AUTHOR, 3: _SCOPED_AUTHOR}, cache=second_tick, reads=reads)
    with caplog.at_level(logging.INFO, logger="greenlight"):
        assert [second.shadow(number) for number in (1, 2, 3)] == [False, True, True]

    # The inconclusive listing was never kept, so only PR 3 is read again; the reused answers keep
    # their head for the dispatch and dismissal checks, and stay revocable as they were.
    assert reads == [3]
    assert second.assessed_head(2) == "headsha2"
    assert second.revocable(2) is True
    assert "PR #1 by carol: coverage at headsha1 reused from the cache" in caplog.text
    assert _DOCS.name not in caplog.text


def test_a_pushed_pr_is_read_again_despite_a_kept_answer():
    memory = scan_memory.ScanMemory()
    seed = _cache(memory, {1: "headsha1"})
    seed.store(1, "headsha1", shadow=False)
    seed.commit()

    reads: list[int] = []
    judge = _authority(
        {1: _SCOPED_AUTHOR}, files={1: (_TORCH_FILE,)}, cache=_cache(memory, {1: "pushed1"}), reads=reads
    )

    assert judge.shadow(1) is True
    assert reads == [1]
