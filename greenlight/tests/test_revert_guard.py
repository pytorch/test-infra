from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, NoReturn, cast

import pytest

from greenlight import revert_guard
from greenlight.constants import STATUS_AI_REVIEW_STARTED, STATUS_LAND, STATUS_REVERTED, TARGET_REPO
from greenlight.guards import IterationTimeout
from greenlight.state import PRState

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from github import Github

# Every seam below is faked, so the client is never inspected -- a bare sentinel is enough.
_CLIENT = cast("Github", object())
_BOT = "pytorchgreenlight[bot]"
_VERSION = datetime(2026, 7, 31, 12, 0, 0)


@dataclass(frozen=True)
class _FakeHead:
    sha: str


@dataclass(frozen=True)
class _FakeLabel:
    name: str


@dataclass(frozen=True)
class _FakePR:
    number: int
    head: _FakeHead
    labels: tuple[_FakeLabel, ...] = ()


class _LazyPR:
    """A lazy PyGithub PR whose deferred GET fails when its labels are first read."""

    def __init__(self, number: int, error: Exception) -> None:
        self.number = number
        self.head = _FakeHead(f"headsha{number}")
        self._error = error

    @property
    def labels(self) -> tuple[_FakeLabel, ...]:
        raise self._error


def _state(number: int, status: str = STATUS_LAND, run_id: int = 0) -> PRState:
    return PRState(
        pr_number=number, status=status, eval_hash="a" * 64, head_sha=f"rec{number}", version=_VERSION, run_id=run_id
    )


@dataclass
class _Guard:
    excluded: frozenset[int]
    failed: list[int] = field(default_factory=list)
    label_fetches: list[int] = field(default_factory=list)
    got_pr: list[int] = field(default_factory=list)
    dismissals: list[tuple[int, str, str]] = field(default_factory=list)
    emitted: list[tuple[str, int, str, int]] = field(default_factory=list)
    shadow_stamped: list[tuple[int, bool]] = field(default_factory=list)
    shadow_asked: list[int] = field(default_factory=list)
    shadow_asked_after_get_pr: list[bool] = field(default_factory=list)
    poked: list[int] = field(default_factory=list)
    events: list[str] = field(default_factory=list)
    cancelled: bool = False
    repos_read: list[str] = field(default_factory=list)


def _exclude(
    pr_numbers: Sequence[int],
    *,
    recorded: frozenset[int] = frozenset(),
    known_labels: Mapping[int, Sequence[str]] | None = None,
    fetched_labels: Mapping[int, Sequence[str]] | None = None,
    states: Mapping[int, PRState] | None = None,
    bot_login: str = _BOT,
    dismissed_ids: Mapping[int, list[int]] | None = None,
    dismiss_errors: Mapping[int, Exception] | None = None,
    emit_errors: Mapping[int, Exception] | None = None,
    get_pr_errors: Mapping[int, Exception] | None = None,
    shadow: Mapping[int, bool] | None = None,
    repo: str = TARGET_REPO,
    live_labels: Mapping[int, Sequence[str]] | None = None,
    label_read_errors: Mapping[int, Exception] | None = None,
) -> _Guard:
    known_labels = {} if known_labels is None else known_labels
    fetched_labels = {} if fetched_labels is None else fetched_labels
    states = {} if states is None else states
    dismissed_ids = {} if dismissed_ids is None else dismissed_ids
    dismiss_errors = {} if dismiss_errors is None else dismiss_errors
    emit_errors = {} if emit_errors is None else emit_errors
    get_pr_errors = {} if get_pr_errors is None else get_pr_errors
    shadow = {} if shadow is None else shadow
    result = _Guard(frozenset())
    cancel_event = threading.Event()

    def fake_read_reverted(read_repo, numbers):
        result.repos_read.append(read_repo)
        return {n for n in numbers if n in recorded}

    def fake_fetch_labels(_client, label_repo, number):
        result.repos_read.append(label_repo)
        result.label_fetches.append(number)
        return tuple(fetched_labels.get(number, ()))

    def fake_get_pr(_client, pr_repo, number):
        result.repos_read.append(pr_repo)
        result.got_pr.append(number)
        error = get_pr_errors.get(number)
        if error is not None:
            raise error
        if (label_error := (label_read_errors or {}).get(number)) is not None:
            return _LazyPR(number, label_error)
        labels = (live_labels or {}).get(number, known_labels.get(number, fetched_labels.get(number, ())))
        return _FakePR(number, _FakeHead(f"headsha{number}"), tuple(_FakeLabel(name) for name in labels))

    def fake_dismiss(pr, *, bot_login, message):
        result.dismissals.append((pr.number, bot_login, message))
        result.events.append(f"dismiss:{pr.number}")
        error = dismiss_errors.get(pr.number)
        if error is not None:
            raise error
        return list(dismissed_ids.get(pr.number, ()))

    def fake_emit(*, repo, pr_number, head_sha, run_id, shadow):
        result.events.append(f"emit:{pr_number}")
        result.shadow_stamped.append((pr_number, shadow))
        error = emit_errors.get(pr_number)
        if error is not None:
            raise error
        result.emitted.append((repo, pr_number, head_sha, run_id))

    def fake_poke(number):
        result.poked.append(number)
        result.events.append(f"poke:{number}")

    def fake_shadow_for_pr(number):
        result.shadow_asked.append(number)
        result.shadow_asked_after_get_pr.append(number in result.got_pr)
        return shadow.get(number, False)

    result.excluded = revert_guard.exclude_reverted(
        _CLIENT,
        pr_numbers,
        repo=repo,
        known_labels=known_labels,
        states=states,
        bot_login=bot_login,
        read_reverted=fake_read_reverted,
        fetch_labels=fake_fetch_labels,
        get_pr=fake_get_pr,
        dismiss=fake_dismiss,
        emit=fake_emit,
        poke=fake_poke,
        shadow_for_pr=fake_shadow_for_pr,
        failed=result.failed,
        cancel_event=cancel_event,
    )
    result.cancelled = cancel_event.is_set()
    return result


def test_fetch_pr_labels_reads_the_names_off_the_pr():
    class _Label:
        def __init__(self, name: str) -> None:
            self.name = name

    class _PR:
        def __init__(self) -> None:
            self.labels = [_Label("Reverted"), _Label("open source")]

    class _Repo:
        def get_pull(self, number: int) -> _PR:
            asked.append(number)
            return _PR()

    class _Client:
        def get_repo(self, full_name_or_id: str) -> _Repo:
            asked.append(full_name_or_id)
            return _Repo()

    asked: list[object] = []

    assert revert_guard.fetch_pr_labels(_Client(), TARGET_REPO, 7) == ("Reverted", "open source")
    assert asked == [TARGET_REPO, 7]


def test_clean_pr_is_not_excluded_and_nothing_is_touched():
    guard = _exclude([1], known_labels={1: ("open source", "Merged")}, bot_login="")

    # No reverted PR means no writes at all -- and no BOT_LOGIN demand either, so the ordinary
    # listing scan is unaffected by a login it never needs.
    assert guard.excluded == frozenset()
    assert guard.got_pr == []
    assert guard.dismissals == []
    assert guard.emitted == []
    assert guard.poked == []


def test_label_excludes_dismisses_records_and_pokes():
    guard = _exclude([1], known_labels={1: ("Reverted",)}, dismissed_ids={1: [901]})

    assert guard.excluded == frozenset({1})
    assert guard.dismissals == [(1, _BOT, revert_guard._DISMISS_MESSAGE)]
    # head_sha comes from the PR read at dismissal time, and the first row for a PR with no prior
    # state is run_id 1.
    assert guard.emitted == [(TARGET_REPO, 1, "headsha1", 1)]
    assert guard.poked == [1]
    # The poke comes after the row: Dr. CI re-reads the table, so poking first would only
    # re-render the state the row is replacing.
    assert guard.events == ["dismiss:1", "emit:1", "poke:1"]


@pytest.mark.parametrize("label", ["Reverted", "reverted", "REVERTED"])
def test_reverted_label_matched_case_insensitively(label):
    # Unlike Stale (matched exactly), a case variant of the revert label still excludes.
    assert _exclude([1], known_labels={1: (label,)}).excluded == frozenset({1})


def test_recorded_row_excludes_after_the_label_is_removed():
    guard = _exclude([1], recorded=frozenset({1}), known_labels={1: ()}, dismissed_ids={1: [901]})

    # The no-escape guarantee: taking the label off does not restore eligibility, because the row
    # -- not the label -- is what the exclusion is keyed on from then on.
    assert guard.excluded == frozenset({1})
    assert guard.dismissals == [(1, _BOT, revert_guard._DISMISS_MESSAGE)]


def test_winning_row_is_not_rewritten():
    guard = _exclude(
        [1], recorded=frozenset({1}), states={1: _state(1, STATUS_REVERTED, run_id=7)}, dismissed_ids={1: [901]}
    )

    # The row is written once; a settled exclusion re-run writes nothing further.
    assert guard.emitted == []
    assert guard.poked == [1]


def test_outranked_row_is_rewritten_above_the_row_that_beat_it_and_then_settles():
    first = _exclude([1], recorded=frozenset({1}), states={1: _state(1, STATUS_LAND, run_id=19283746)})

    # A review still in flight when the revert landed posts its verdict at the real github.run_id,
    # which outranks the REVERTED row written at prior+1 -- so Dr. CI would go on rendering LAND on a
    # reverted PR. Recording again at one above it puts the exclusion back on top.
    assert first.emitted == [(TARGET_REPO, 1, "headsha1", 19283747)]
    assert first.poked == [1]

    second = _exclude([1], recorded=frozenset({1}), states={1: _state(1, STATUS_REVERTED, run_id=19283747)})

    # Bounded, because the rewrite is what makes the row win: the following scan writes nothing.
    assert second.emitted == []
    assert second.poked == []


def test_settled_exclusion_does_not_poke_when_nothing_changed():
    guard = _exclude([1], recorded=frozenset({1}), states={1: _state(1, STATUS_REVERTED)})

    # Dr. CI already renders this PR's REVERTED row, so a rebuild is only worth requesting when an
    # approval was actually revoked this pass.
    assert guard.dismissals == [(1, _BOT, revert_guard._DISMISS_MESSAGE)]
    assert guard.emitted == []
    assert guard.poked == []


@pytest.mark.parametrize(
    ("recorded", "states"),
    [
        pytest.param(frozenset(), None, id="no-row-at-all"),
        pytest.param(frozenset({1}), None, id="reverted-row-but-no-authoritative-state"),
        pytest.param(frozenset(), {1: _state(1, STATUS_AI_REVIEW_STARTED)}, id="in-flight-review"),
    ],
)
def test_dismissal_is_attempted_whatever_the_state_says(recorded, states):
    # A missing row is never read as "no approval": the reviewer posts its approving review a step
    # before it uploads the row, so a lost upload or replication lag leaves a live approval with
    # nothing recorded.
    guard = _exclude([1], recorded=recorded, known_labels={1: ("Reverted",)}, states=states)

    assert guard.dismissals == [(1, _BOT, revert_guard._DISMISS_MESSAGE)]


def test_row_supersedes_the_prior_row_by_run_id():
    guard = _exclude([1], known_labels={1: ("Reverted",)}, states={1: _state(1, run_id=7)})

    # Dr. CI renders a PR's latest row, so the exclusion must outrank the prior one.
    assert guard.emitted == [(TARGET_REPO, 1, "headsha1", 8)]


def test_failed_dismissal_still_records_the_row_and_still_drops_the_pr(caplog):
    with caplog.at_level(logging.ERROR, logger="greenlight"):
        guard = _exclude([1], known_labels={1: ("Reverted",)}, dismiss_errors={1: RuntimeError("dismiss boom")})

    # Recording is what makes the exclusion outlive the label: without the row, taking the label off
    # before the next scan would make this a candidate again, still carrying the unrevoked approval.
    # The row costs no retry -- the next scan dismisses it again, before reading any state.
    assert guard.emitted == [(TARGET_REPO, 1, "headsha1", 1)]
    assert guard.poked == [1]
    assert guard.failed == [1]
    assert guard.excluded == frozenset({1})
    assert "failed to revoke greenlight approval on reverted PR #1" in caplog.text
    assert any(record.exc_info is not None for record in caplog.records)


def test_recorded_row_survives_a_failed_dismissal_and_the_label_coming_off():
    first = _exclude([1], known_labels={1: ("Reverted",)}, dismiss_errors={1: RuntimeError("dismiss boom")})

    assert first.emitted == [(TARGET_REPO, 1, "headsha1", 1)]

    second = _exclude([1], recorded=frozenset({1}), known_labels={1: ()}, dismissed_ids={1: [901]})

    # The scan the failure hands off to: the label is gone, and only the row written despite that
    # failure keeps the PR excluded long enough for the retried dismissal to land.
    assert second.excluded == frozenset({1})
    assert second.dismissals == [(1, _BOT, revert_guard._DISMISS_MESSAGE)]


def test_failed_pr_read_records_nothing_because_the_row_needs_its_head_sha(caplog):
    with caplog.at_level(logging.ERROR, logger="greenlight"):
        guard = _exclude([1], known_labels={1: ("Reverted",)}, get_pr_errors={1: RuntimeError("get_pr boom")})

    assert guard.dismissals == []
    assert guard.emitted == []
    assert guard.failed == [1]
    assert guard.excluded == frozenset({1})


def test_failed_emit_records_the_failure_and_does_not_poke(caplog):
    with caplog.at_level(logging.ERROR, logger="greenlight"):
        guard = _exclude([1], known_labels={1: ("Reverted",)}, emit_errors={1: RuntimeError("emit boom")})

    assert guard.emitted == []
    assert guard.poked == []
    assert guard.failed == [1]
    assert guard.excluded == frozenset({1})
    assert "failed to record REVERTED for PR #1" in caplog.text


def test_rate_limited_dismissal_trips_the_cancel_event():
    from github import RateLimitExceededException

    guard = _exclude([1], known_labels={1: ("Reverted",)}, dismiss_errors={1: RateLimitExceededException(403)})

    # Classified exactly as the fingerprint stage classifies it: the event gates the fan-out and the
    # dispatch phase so neither runs on a throttled token.
    assert guard.cancelled
    assert guard.failed == [1]


def test_non_rate_limit_dismissal_failure_leaves_the_cancel_event_clear():
    guard = _exclude([1], known_labels={1: ("Reverted",)}, dismiss_errors={1: RuntimeError("dismiss boom")})

    assert not guard.cancelled


@pytest.mark.parametrize("stage", ["get_pr", "dismiss", "emit"])
def test_iteration_timeout_propagates(stage):
    errors = {1: IterationTimeout("iteration exceeded")}

    # The soft per-iteration control signal is not a per-PR failure: it must halt the scan rather
    # than be swallowed into `failed`.
    with pytest.raises(IterationTimeout):
        _exclude(
            [1],
            known_labels={1: ("Reverted",)},
            get_pr_errors=errors if stage == "get_pr" else None,
            dismiss_errors=errors if stage == "dismiss" else None,
            emit_errors=errors if stage == "emit" else None,
        )


@pytest.mark.parametrize("bot_login", ["", "[bot]", "greenlight"])
def test_non_app_bot_login_refuses_the_whole_scan(bot_login):
    # Dismissal matches greenlight's own reviews by login, so a login that is not <slug>[bot]
    # silently dismisses nothing while reporting success -- every scan would then report a clean
    # revocation while the approval stays live on a reverted PR.
    with pytest.raises(ValueError, match="BOT_LOGIN must be the greenlight App login"):
        _exclude([1], known_labels={1: ("Reverted",)}, bot_login=bot_login)


def test_non_app_bot_login_refuses_before_any_write():
    def boom(*_args: object, **_kwargs: object) -> NoReturn:
        raise AssertionError("nothing may be written before the BOT_LOGIN check")

    with pytest.raises(ValueError, match="BOT_LOGIN must be the greenlight App login"):
        revert_guard.exclude_reverted(
            _CLIENT,
            [1],
            repo=TARGET_REPO,
            known_labels={1: ("Reverted",)},
            states={},
            bot_login="",
            read_reverted=lambda _repo, _numbers: set(),
            fetch_labels=lambda _client, _repo, _number: (),
            get_pr=boom,
            dismiss=boom,
            emit=boom,
            poke=boom,
            shadow_for_pr=boom,
            failed=[],
            cancel_event=threading.Event(),
        )


def test_labels_are_only_fetched_for_prs_the_caller_has_none_for():
    guard = _exclude([1, 2], known_labels={1: ("Reverted",)}, fetched_labels={2: ("Reverted",)})

    # The listing scan gets labels free from the open-PR payload; only a PR absent from that map
    # (the --pr path, which has no listing) costs an extra read.
    assert guard.label_fetches == [2]
    assert guard.excluded == frozenset({1, 2})


def test_each_reverted_pr_is_acted_on_independently():
    guard = _exclude(
        [1, 2, 3],
        known_labels={1: ("Reverted",), 2: (), 3: ("Reverted",)},
        dismiss_errors={1: RuntimeError("dismiss boom")},
    )

    # PR1's failure isolates: it is recorded anyway, PR3 is still dismissed and recorded, and clean
    # PR2 is left alone.
    assert guard.excluded == frozenset({1, 3})
    assert guard.failed == [1]
    assert guard.emitted == [(TARGET_REPO, 1, "headsha1", 1), (TARGET_REPO, 3, "headsha3", 1)]


def test_no_candidates_returns_empty_without_reading_labels():
    guard = _exclude([])

    assert guard.excluded == frozenset()
    assert guard.label_fetches == []


@pytest.mark.parametrize(
    ("shadow", "expected_pokes"),
    [
        pytest.param(True, [], id="shadow-author"),
        pytest.param(False, [1], id="trusted-author"),
    ],
)
def test_row_is_stamped_with_the_prs_shadow_and_only_visible_prs_are_poked(shadow, expected_pokes):
    guard = _exclude([1], known_labels={1: ("Reverted",)}, shadow={1: shadow})

    # One answer drives both: the row carries the caller's verdict verbatim, and a shadow row is
    # filtered out of the query Dr. CI would rebuild from, so poking it would rebuild nothing.
    assert guard.shadow_stamped == [(1, shadow)]
    assert guard.emitted == [(TARGET_REPO, 1, "headsha1", 1)]
    assert guard.poked == expected_pokes


def test_shadow_pr_is_still_dismissed_and_still_recorded():
    guard = _exclude([1], known_labels={1: ("Reverted",)}, dismissed_ids={1: [901]}, shadow={1: True})

    # Shadow suppresses the render, never the revert: an approval greenlight already posted before
    # the author moved into shadow is still live on the PR and must still be revoked, and the row is
    # what makes the exclusion outlive the label.
    assert guard.dismissals == [(1, _BOT, revert_guard._DISMISS_MESSAGE)]
    assert guard.emitted == [(TARGET_REPO, 1, "headsha1", 1)]
    assert guard.excluded == frozenset({1})


def test_settled_shadow_exclusion_does_not_poke_even_when_an_approval_was_revoked():
    guard = _exclude(
        [1],
        recorded=frozenset({1}),
        states={1: _state(1, STATUS_REVERTED)},
        dismissed_ids={1: [901]},
        shadow={1: True},
    )

    # The settled-exclusion path pokes on a live revocation rather than on a new row; that poke is
    # suppressed for a shadow PR too, or the one branch that skips the emit would leak a request.
    assert guard.dismissals == [(1, _BOT, revert_guard._DISMISS_MESSAGE)]
    assert guard.emitted == []
    assert guard.poked == []


def test_shadow_is_resolved_per_pr_not_once_for_the_batch():
    guard = _exclude([1, 2], known_labels={1: ("Reverted",), 2: ("Reverted",)}, shadow={2: True})

    # A mixed batch must not collapse to one answer: PR1's row stays visible and pokes, PR2's does
    # neither, and both are still excluded.
    assert guard.shadow_stamped == [(1, False), (2, True)]
    assert guard.poked == [1]
    assert guard.excluded == frozenset({1, 2})


def test_every_read_and_the_row_use_the_scanned_repo():
    guard = _exclude([1, 2], recorded=frozenset({1}), fetched_labels={2: ("Reverted",)}, repo="pytorch/vision")

    assert guard.excluded == frozenset({1, 2})
    assert set(guard.repos_read) == {"pytorch/vision"}
    assert [row[0] for row in guard.emitted] == ["pytorch/vision", "pytorch/vision"]


def test_a_label_only_exclusion_the_live_pr_does_not_confirm_is_dropped_untouched(caplog):
    with caplog.at_level(logging.INFO, logger="greenlight"):
        guard = _exclude([1, 2], known_labels={1: ("Reverted",), 2: ("Reverted",)}, live_labels={1: ("Merged",)})

    # The listing's labels lagged: PR1 carries no Reverted label live, so it stays a candidate.
    assert guard.excluded == frozenset({2})
    assert guard.got_pr == [1, 2]
    assert [number for number, _bot, _message in guard.dismissals] == [2]
    assert [number for _repo, number, _head, _run in guard.emitted] == [2]
    assert guard.poked == [2]
    assert guard.failed == []
    assert "PR #1: listed as Reverted but the live PR carries no Reverted label; not excluded" in caplog.text


def test_a_label_only_exclusion_is_confirmed_by_a_live_label_in_any_case():
    guard = _exclude([1], known_labels={1: ("Reverted",)}, live_labels={1: ("REVERTED",)})

    assert guard.excluded == frozenset({1})
    assert guard.emitted == [(TARGET_REPO, 1, "headsha1", 1)]


def test_a_recorded_exclusion_ignores_the_live_labels():
    guard = _exclude([1], recorded=frozenset({1}), known_labels={1: ("Reverted",)}, live_labels={1: ()})

    assert guard.excluded == frozenset({1})
    assert guard.dismissals == [(1, _BOT, revert_guard._DISMISS_MESSAGE)]
    assert guard.emitted == [(TARGET_REPO, 1, "headsha1", 1)]


def test_an_unconfirmed_label_only_exclusion_never_asks_for_the_shadow():
    guard = _exclude([1], known_labels={1: ("Reverted",)}, live_labels={1: ()})

    # The shadow lookup may spend an eligibility read (and fail the scan) on a PR that turns out not
    # reverted; it is asked only once the live PR confirms the exclusion.
    assert guard.excluded == frozenset()
    assert guard.got_pr == [1]
    assert guard.shadow_asked == []
    assert guard.failed == []


def test_a_confirmed_label_only_exclusion_asks_for_the_shadow_after_the_live_read():
    guard = _exclude([1], known_labels={1: ("Reverted",)})

    assert guard.excluded == frozenset({1})
    assert guard.shadow_asked == [1]
    assert guard.shadow_asked_after_get_pr == [True]


def test_a_recorded_exclusion_asks_for_the_shadow():
    guard = _exclude([1], recorded=frozenset({1}), live_labels={1: ()})

    assert guard.excluded == frozenset({1})
    assert guard.shadow_asked == [1]


def test_a_failed_pr_read_does_not_ask_for_the_shadow():
    guard = _exclude([1], known_labels={1: ("Reverted",)}, get_pr_errors={1: RuntimeError("get_pr boom")})

    # The PR stays excluded and nothing is written, so no row needs its shadow stamp.
    assert guard.excluded == frozenset({1})
    assert guard.shadow_asked == []
    assert guard.failed == [1]


def test_a_failed_lazy_label_read_keeps_that_pr_excluded_and_the_guard_going():
    guard = _exclude(
        [1, 2],
        known_labels={1: ("Reverted",), 2: ("Reverted",)},
        label_read_errors={1: RuntimeError("502 on the deferred PR read")},
    )

    assert guard.excluded == frozenset({1, 2})
    assert guard.failed == [1]
    assert guard.shadow_asked == [2]
    assert [number for number, _bot, _message in guard.dismissals] == [2]
    assert [number for _repo, number, _head, _run in guard.emitted] == [2]
