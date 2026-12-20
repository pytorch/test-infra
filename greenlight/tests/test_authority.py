from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from typing import Any

import pytest
from github import RateLimitExceededException

from greenlight import authority, cohort, merge_authz
from greenlight.guards import IterationTimeout

_CATCH_ALL_AUTHOR = "albanD"
_SCOPED_AUTHOR = "carol"
_CATCH_ALL = merge_authz.compile_rule("superuser", ["*"], frozenset({_CATCH_ALL_AUTHOR}))
_DOCS = merge_authz.compile_rule("docs", ["docs/**"], frozenset({_SCOPED_AUTHOR}))
_RULES = (_CATCH_ALL, _DOCS)
_DOCS_FILE = "docs/source/index.rst"
_TORCH_FILE = "torch/nn/functional.py"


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
    forced_shadow: bool = False,
    bases: dict[int, str] | None = None,
    strict_base: bool = False,
    trunks: dict[int, str] | None = None,
    proven: frozenset[int] = frozenset(),
    resolve_trunk_for_pr: Any = None,
) -> authority.Authority:
    def fetch_pr(number: int) -> Any:
        if reads is not None:
            reads.append(number)
        error = (errors or {}).get(number)
        if error is not None:
            raise error
        return _PR(
            (files or {}).get(number, ()),
            head=_Ref("feature", f"headsha{number}"),
            base=_Ref((bases or {}).get(number, "main")),
            raw_data={"stack": {"base": {"ref": trunk}}} if (trunk := (trunks or {}).get(number)) else {},
            count=(counts or {}).get(number),
        )

    return authority.Authority(
        rules=_RULES,
        authors=authors,
        fetch_pr=fetch_pr,
        failed=[] if failed is None else failed,
        cancel_event=threading.Event() if cancel_event is None else cancel_event,
        recorded=recorded,
        target=target,
        forced_shadow=forced_shadow,
        strict_base=strict_base,
        proven_bases=proven,
        resolve_trunk_for_pr=resolve_trunk_for_pr,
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
    # Every shadow answer here is conclusive, so each may lose a standing approval.
    assert [judge.revocable(number) for number in (1, 2, 3, 4, 5, 6)] == [False, False, True, True, True, True]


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

    assert judge.revocable(1) is False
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
    assert not judge.revocable(1)
    assert not judge.revocable(2)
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


def test_a_pr_past_the_file_cap_is_firmly_ineligible_and_revocable():
    many = tuple(f"docs/page{index}.rst" for index in range(201))
    judge = _authority({1: _SCOPED_AUTHOR}, files={1: many})

    # GitHub's own count says the PR changes more files than the scan checks; that is no glitch, and the
    # verdict refuses it too, so an approval granted before the push must go.
    assert judge.shadow(1) is True
    assert judge.revocable(1) is True


def test_eligible_is_the_converse_of_shadow_when_nothing_forces_it():
    judge = _authority(
        {1: _CATCH_ALL_AUTHOR, 2: "mallory"}, target=authority.Target(9, _CATCH_ALL_AUTHOR, shadow=False)
    )

    assert [judge.eligible(number) for number in (1, 2, 3, 9)] == [True, False, False, True]


def test_a_forced_shadow_stamps_every_pr_shadow_but_keeps_eligibility_and_revocability():
    judge = _authority(
        {
            1: _CATCH_ALL_AUTHOR,
            2: _SCOPED_AUTHOR,
            3: _SCOPED_AUTHOR,
            4: "mallory",
            5: _SCOPED_AUTHOR,
            6: _SCOPED_AUTHOR,
        },
        files={2: (_DOCS_FILE,), 3: (_DOCS_FILE, _TORCH_FILE), 5: (_TORCH_FILE,)},
        counts={5: 2},
        errors={6: RuntimeError("boom")},
        recorded=frozenset({1, 4}),
        forced_shadow=True,
    )

    assert [judge.eligible(number) for number in (1, 2, 3, 4, 5, 6)] == [True, True, False, False, False, False]
    assert [judge.shadow(number) for number in (1, 2, 3, 4, 5, 6)] == [True, True, True, True, True, True]
    # Eligible PRs (1, 2) are never revocable in shadow mode; conclusively ineligible PRs (3, 4)
    # remain revocable; inconclusive (5) and undetermined (6) PRs stay unrevocable.
    assert [judge.revocable(number) for number in (1, 2, 3, 4, 5, 6)] == [False, False, True, True, False, False]
    # A REVERTED row can only deny, so it stays visible on a recorded PR even in shadow mode.
    assert [judge.reverted_shadow(number) for number in (1, 4, 7)] == [False, False, True]


def test_forced_shadow_reverted_shadow_short_circuits_on_unrecorded_prs_without_reading_files():
    reads: list[int] = []
    judge = _authority(
        {1: _SCOPED_AUTHOR, 2: _SCOPED_AUTHOR},
        files={1: (_DOCS_FILE,), 2: (_DOCS_FILE,)},
        recorded=frozenset({1}),
        reads=reads,
        forced_shadow=True,
    )

    assert judge.reverted_shadow(1) is False
    assert judge.reverted_shadow(2) is True
    assert reads == []


def test_under_strict_base_a_files_read_on_a_base_other_than_main_is_firmly_ineligible(caplog):
    reads: list[int] = []
    judge = _authority(
        {1: _SCOPED_AUTHOR, 2: _SCOPED_AUTHOR},
        files={1: (_DOCS_FILE,), 2: (_DOCS_FILE,)},
        bases={2: "gh/carol/1/base"},
        reads=reads,
        strict_base=True,
    )

    with caplog.at_level(logging.INFO, logger="greenlight"):
        assert [judge.shadow(number) for number in (1, 2)] == [False, True]

    assert reads == [1, 2]
    assert judge.revocable(2) is True
    assert judge.assessed_head(2) == "headsha2"
    assert "PR #2: its base 'gh/carol/1/base' is not accepted" in caplog.text


@pytest.mark.parametrize(("strict_base", "shadow"), [(False, False), (True, True)])
def test_a_ghstack_pr_trymerge_lands_is_eligible_only_without_strict_base(strict_base, shadow):
    ghstack = _PR((_DOCS_FILE,), head=_Ref("gh/carol/1/head", "headsha1"), base=_Ref("gh/carol/1/base"))
    judge = authority.Authority(
        rules=_RULES,
        authors={1: _SCOPED_AUTHOR},
        fetch_pr=lambda number: ghstack,
        failed=[],
        cancel_event=threading.Event(),
        recorded=frozenset(),
        strict_base=strict_base,
    )

    assert judge.shadow(1) is shadow


def _stacked_authority(resolve: Any, failed: list[int]) -> authority.Authority:
    return authority.Authority(
        rules=_RULES,
        authors={1: _SCOPED_AUTHOR},
        fetch_pr=lambda number: _PR((_DOCS_FILE,), base=_Ref("part-1")),
        failed=failed,
        cancel_event=threading.Event(),
        recorded=frozenset(),
        resolve_trunk_for_pr=resolve,
    )


def test_a_native_stack_pr_whose_trunk_the_resolver_finds_on_main_is_eligible():
    asked: list[int] = []

    def resolve_for(number: int) -> Any:
        asked.append(number)
        return lambda pr: "main"

    judge = _stacked_authority(resolve_for, [])

    assert judge.eligible(1) is True
    assert asked == [1]


def test_a_failed_native_stack_lookup_is_undetermined_never_revocable():
    failed: list[int] = []

    def resolve(pr: object) -> str | None:
        raise RuntimeError("every stack lookup failed")

    judge = _stacked_authority(lambda number: resolve, failed)

    assert judge.shadow(1) is True
    assert judge.revocable(1) is False
    assert failed == [1]


def test_under_strict_base_a_proven_catch_all_pr_costs_no_read():
    reads: list[int] = []
    judge = _authority({1: _CATCH_ALL_AUTHOR}, reads=reads, strict_base=True, proven=frozenset({1}))

    assert judge.eligible(1) is True
    assert reads == []
    assert judge.refused_for_base(1) is False


@pytest.mark.parametrize("author", [_CATCH_ALL_AUTHOR, _SCOPED_AUTHOR])
def test_under_strict_base_an_unproven_base_is_read_before_coverage_and_refused_for_any_author(caplog, author):
    reads: list[int] = []
    judge = _authority(
        {1: author},
        files={1: (_DOCS_FILE,)},
        bases={1: "part-1"},
        trunks={1: "release/2.9"},
        reads=reads,
        strict_base=True,
    )

    with caplog.at_level(logging.INFO, logger="greenlight"):
        assert judge.eligible(1) is False

    assert reads == [1]
    assert judge.revocable(1) is True
    assert judge.refused_for_base(1) is True
    assert judge.assessed_head(1) == "headsha1"
    assert "PR #1: its base 'part-1' is not accepted" in caplog.text
    assert f"PR #1 by {author}" not in caplog.text


@pytest.mark.parametrize("author", [_CATCH_ALL_AUTHOR, _SCOPED_AUTHOR])
def test_under_strict_base_an_unproven_native_stack_on_main_is_eligible_with_one_read(author):
    reads: list[int] = []
    judge = _authority(
        {1: author}, files={1: (_DOCS_FILE,)}, bases={1: "part-1"}, trunks={1: "main"}, reads=reads, strict_base=True
    )

    assert judge.eligible(1) is True
    assert reads == [1]
    assert judge.refused_for_base(1) is False


def test_under_strict_base_the_gate_resolver_finds_the_trunk_the_payload_lacks():
    asked: list[int] = []

    def resolve_for(number: int) -> Any:
        asked.append(number)
        return lambda pr: "main"

    judge = _authority({1: _CATCH_ALL_AUTHOR}, bases={1: "part-1"}, strict_base=True, resolve_trunk_for_pr=resolve_for)

    assert judge.eligible(1) is True
    assert asked == [1]


def test_under_strict_base_a_failed_base_lookup_is_undetermined_never_revocable(caplog):
    failed: list[int] = []

    def resolve(pr: object) -> str | None:
        raise RuntimeError("every stack lookup failed")

    judge = _authority(
        {1: _CATCH_ALL_AUTHOR},
        bases={1: "part-1"},
        strict_base=True,
        failed=failed,
        resolve_trunk_for_pr=lambda number: resolve,
    )

    assert judge.shadow(1) is True
    assert judge.revocable(1) is False
    assert judge.refused_for_base(1) is False
    assert failed == [1]


def test_under_strict_base_a_failed_base_read_is_undetermined_and_a_rate_limit_abandons_the_rest():
    failed: list[int] = []
    cancel = threading.Event()
    reads: list[int] = []
    judge = _authority(
        {1: _CATCH_ALL_AUTHOR, 2: _CATCH_ALL_AUTHOR},
        errors={1: RateLimitExceededException(403)},
        failed=failed,
        cancel_event=cancel,
        reads=reads,
        strict_base=True,
    )

    assert [judge.eligible(n) for n in (1, 2)] == [False, False]
    assert (failed, judge.abandoned, reads) == ([1], frozenset({2}), [1])
    assert not judge.revocable(1)
    assert not judge.revocable(2)


def test_under_strict_base_a_proven_pr_retargeted_before_its_files_read_is_refused_for_base():
    judge = _authority(
        {1: _SCOPED_AUTHOR}, files={1: (_DOCS_FILE,)}, bases={1: "release/2.9"}, strict_base=True, proven=frozenset({1})
    )

    assert judge.eligible(1) is False
    assert judge.revocable(1) is True
    assert judge.refused_for_base(1) is True


def test_without_strict_base_a_catch_all_author_costs_no_read_and_nothing_is_refused_for_base():
    reads: list[int] = []
    judge = _authority({1: _CATCH_ALL_AUTHOR, 2: _SCOPED_AUTHOR}, bases={2: "release/2.9"}, reads=reads)

    assert [judge.eligible(n) for n in (1, 2)] == [True, False]
    assert reads == [2]
    assert judge.revocable(2) is True
    assert judge.refused_for_base(2) is False
