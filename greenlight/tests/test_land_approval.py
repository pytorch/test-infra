from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, NoReturn, cast

import pytest

from greenlight import gate_rules, github_client, land_approval
from greenlight.approvals import GREENLIGHT_LOGIN

if TYPE_CHECKING:
    from github.Commit import Commit

    from greenlight.github_types import VerdictClient, VerdictPR

_BOT = "greenlight-app[bot]"
_REPO = "pytorch/vision"
_HEAD = "a" * 40
_OLD = "b" * 40
_NEW = "c" * 40


class _Review:
    def __init__(self, id: int, login: str | None, state: str, commit_id: str | None, events: list[str]) -> None:
        self.id = id
        self.user: SimpleNamespace | None = SimpleNamespace(login=login, type="Bot")
        self.state = state
        self.commit_id = commit_id
        self._events = events
        self.dismissed_with: str | None = None
        self.dismiss_error: Exception | None = None

    def dismiss(self, message: str) -> None:
        self._events.append(f"dismiss:{self.id}")
        if self.dismiss_error is not None:
            raise self.dismiss_error
        self.dismissed_with = message
        self.state = "DISMISSED"


class _PR:
    """A PR whose reviews GitHub lists in order; an approval it creates joins them."""

    def __init__(
        self,
        events: list[str],
        *,
        head: str = _HEAD,
        base: str = "main",
        reviews: list[_Review] | None = None,
        trunk: str | None = None,
        default_branch: str = "main",
    ) -> None:
        self.head = SimpleNamespace(sha=head, ref="feature")
        self.base = SimpleNamespace(ref=base, repo=SimpleNamespace(default_branch=default_branch))
        self.raw_data: dict[str, object] = {} if trunk is None else {"stack": {"base": {"ref": trunk}}}
        self.reviews = reviews if reviews is not None else []
        self._events = events
        self.pinned: list[str] = []
        self.review_reads = 0

    def get_reviews(self) -> list[_Review]:
        self.review_reads += 1
        return list(self.reviews)

    def create_review(self, *, commit: Commit, body: str, event: str) -> _Review:
        self._events.append(f"approve:{commit.sha}")
        self.pinned.append(commit.sha)
        review = _Review(100 + len(self.pinned), _BOT, "APPROVED", commit.sha, self._events)
        self.reviews.append(review)
        return review


class _Client:
    """Serves the PR the verdict holds; the re-read returns ``fresh`` (or raises ``reread_error``)."""

    def __init__(self, events: list[str], fresh: _PR | None = None, reread_error: Exception | None = None) -> None:
        self._events = events
        self.fresh = fresh
        self.reread_error = reread_error

    def get_repo(self, name: str) -> _Client:
        assert name == _REPO
        return self

    def get_commit(self, sha: str) -> Commit:
        return cast("Commit", SimpleNamespace(sha=sha))

    def get_pull(self, number: int) -> _PR:
        self._events.append(f"reread:{number}")
        if self.reread_error is not None:
            raise self.reread_error
        assert self.fresh is not None
        return self.fresh


def _approve(
    client: _Client,
    pr: _PR,
    *,
    gate: bool = True,
    bot_login: str = _BOT,
    reviewed_base: str | None = "main",
    stack_resolver: Any = None,
) -> bool:
    return land_approval.approve(
        cast("VerdictClient", client),
        cast("VerdictPR", cast("Any", pr)),
        repo=_REPO,
        number=7,
        head_sha=_HEAD,
        bot_login=bot_login,
        gate=gate,
        reviewed_base=reviewed_base,
        stack_resolver=stack_resolver,
    )


def test_the_approval_is_pinned_to_the_reviewed_head_and_confirmed_by_a_fresh_read(caplog):
    events: list[str] = []
    pr = _PR(events)
    client = _Client(events, fresh=_PR(events, reviews=pr.reviews))

    with caplog.at_level(logging.INFO, logger="greenlight"):
        assert _approve(client, pr) is True

    assert pr.pinned == [_HEAD]
    assert events == [f"approve:{_HEAD}", "reread:7"]
    assert pr.reviews[0].state == "APPROVED"
    assert f"approved {_REPO}#7 at {_HEAD}" in caplog.text


def test_live_approvals_all_on_the_reviewed_head_are_left_as_they_are_on_a_pytorchbot_repo(caplog):
    events: list[str] = []
    standing = [
        _Review(1, _BOT, "APPROVED", _HEAD, events),
        _Review(2, "GreenLight-App[Bot]", "APPROVED", _HEAD.upper(), events),
        _Review(3, _BOT, "COMMENTED", _OLD, events),
    ]
    pr = _PR(events, reviews=standing)

    with caplog.at_level(logging.INFO, logger="greenlight"):
        assert _approve(_Client(events), pr, gate=False) is True

    # Nothing to re-read either: no approval was posted.
    assert events == []
    assert pr.review_reads == 1
    assert f"already approved {_REPO}#7; skipping re-approval" in caplog.text


@pytest.mark.parametrize(
    ("reviews", "kept"),
    [
        pytest.param([(_BOT, "APPROVED")], True, id="own-approval"),
        pytest.param([], False, id="no-reviews"),
        pytest.param([("GreenLight-App[Bot]", "APPROVED")], True, id="login-in-another-case"),
        pytest.param([(None, "APPROVED"), ("", "APPROVED")], False, id="null-user-and-empty-login"),
        pytest.param([(_BOT, "COMMENTED"), (_BOT, "DISMISSED")], False, id="commented-and-dismissed"),
        pytest.param(
            [("alice", "APPROVED"), (_BOT, "COMMENTED"), (_BOT, "APPROVED")], True, id="latest-counted-approved"
        ),
        pytest.param([(_BOT, "DISMISSED"), (_BOT, "APPROVED")], True, id="dismissed-then-approved"),
        pytest.param([(_BOT, "APPROVED"), (_BOT, "COMMENTED")], True, id="commented-after-approved"),
        pytest.param([(_BOT, "APPROVED"), (_BOT, "CHANGES_REQUESTED")], False, id="latest-changes-requested"),
        pytest.param([(_BOT, "APPROVED"), (_BOT, "PENDING")], False, id="latest-pending"),
        pytest.param([("alice", "APPROVED")], False, id="only-another-author-approved"),
    ],
)
def test_a_pytorchbot_repo_keeps_greenlights_approval_only_when_its_counted_review_is_an_approval(reviews, kept):
    events: list[str] = []
    standing = [_Review(i, login, state, _HEAD, events) for i, (login, state) in enumerate(reviews, start=1)]
    for review, (login, _state) in zip(standing, reviews, strict=True):
        if login is None:
            review.user = None
    pr = _PR(events, reviews=standing)

    _approve(_Client(events, reread_error=AssertionError("re-read")), pr, gate=False)

    assert (pr.pinned == []) is kept


@pytest.mark.parametrize(
    "commits",
    [
        pytest.param([_OLD], id="counted-approval-on-an-older-commit"),
        pytest.param([_OLD, _HEAD], id="counted-on-head-another-live-on-an-older-commit"),
        pytest.param([None], id="counted-approval-on-no-known-commit"),
    ],
)
def test_a_pytorchbot_repo_keeps_a_counted_approval_on_any_commit(commits):
    events: list[str] = []
    standing = [_Review(i, _BOT, "APPROVED", commit, events) for i, commit in enumerate(commits, start=1)]
    pr = _PR(events, reviews=standing)

    assert _approve(_Client(events), pr, gate=False) is True

    assert events == []
    assert pr.pinned == []
    assert [review.state for review in standing] == ["APPROVED"] * len(standing)


def test_a_gate_repo_never_keeps_an_approval_even_one_standing_on_the_reviewed_head():
    events: list[str] = []
    standing = _Review(1, _BOT, "APPROVED", _HEAD, events)
    pr = _PR(events, reviews=[standing])

    assert _approve(_Client(events, fresh=_PR(events, reviews=pr.reviews)), pr) is True

    # The new approval postdates any re-review's in-flight ledger rows, so the backing check waits for its LAND.
    assert events == [f"approve:{_HEAD}", "reread:7", "dismiss:1"]
    assert standing.dismissed_with == land_approval.SUPERSEDED_MESSAGE
    assert pr.pinned == [_HEAD]


def test_a_gate_repo_posts_first_then_dismisses_every_other_approval_once_confirmed(caplog):
    events: list[str] = []
    standing = [_Review(1, _BOT, "APPROVED", _HEAD, events), _Review(2, _BOT, "APPROVED", _OLD, events)]
    others = [_Review(3, "alice", "APPROVED", _OLD, events), _Review(4, _BOT, "COMMENTED", _OLD, events)]
    pr = _PR(events, reviews=[*standing, *others])
    fresh = _PR(events, reviews=pr.reviews)

    with caplog.at_level(logging.INFO, logger="greenlight"):
        assert _approve(_Client(events, fresh=fresh), pr) is True

    assert events == [f"approve:{_HEAD}", "reread:7", "dismiss:1", "dismiss:2"]
    assert [review.dismissed_with for review in standing] == [land_approval.SUPERSEDED_MESSAGE] * 2
    assert [review.dismissed_with for review in others] == [None, None]
    assert (pr.reviews[-1].id, pr.reviews[-1].state) == (101, "APPROVED")
    assert (pr.review_reads, fresh.review_reads) == (0, 1)
    assert f"dismissed 2 other greenlight approval(s) on {_REPO}#7" in caplog.text


def test_an_approval_on_the_head_behind_a_newer_dismissed_review_is_given_again_without_dismissing():
    # trymerge counts an author's latest review that is not a comment: once a human dismisses GreenLight's
    # newest approval, the older one on the head no longer counts on pytorch/pytorch.
    events: list[str] = []
    older = _Review(1, _BOT, "APPROVED", _HEAD, events)
    dismissed = _Review(2, _BOT, "DISMISSED", _HEAD, events)
    pr = _PR(events, reviews=[older, dismissed])

    _approve(_Client(events), pr, gate=False)

    assert events == [f"approve:{_HEAD}"]
    assert older.state == "APPROVED"
    assert pr.review_reads == 1


def test_no_review_of_greenlights_yet_approves_without_dismissing():
    events: list[str] = []
    pr = _PR(
        events, reviews=[_Review(1, _BOT, "COMMENTED", _HEAD, events), _Review(2, "alice", "APPROVED", _HEAD, events)]
    )

    _approve(_Client(events, fresh=_PR(events, reviews=pr.reviews)), pr)

    assert events == [f"approve:{_HEAD}", "reread:7"]


@pytest.mark.parametrize(
    ("gate", "expected"),
    [
        pytest.param(False, [], id="pytorchbot-keeps-it"),
        pytest.param(True, [f"approve:{_HEAD}", "reread:7", "dismiss:1"], id="gate-replaces-it"),
    ],
)
def test_a_live_approval_on_an_unknown_commit(gate, expected):
    events: list[str] = []
    pr = _PR(events, reviews=[_Review(1, _BOT, "APPROVED", None, events)])

    _approve(_Client(events, fresh=_PR(events, reviews=pr.reviews)), pr, gate=gate)

    assert events == expected


def test_a_head_that_moved_by_the_re_read_dismisses_greenlights_approvals(caplog):
    events: list[str] = []
    pr = _PR(events)
    fresh = _PR(events, head=_NEW, reviews=pr.reviews)

    with caplog.at_level(logging.WARNING, logger="greenlight"):
        assert _approve(_Client(events, fresh=fresh), pr) is False

    assert events == [f"approve:{_HEAD}", "reread:7", "dismiss:101"]
    assert pr.reviews[0].dismissed_with == land_approval.MOVED_MESSAGE
    assert f"head {_HEAD} -> {_NEW}, base 'main' -> 'main'" in caplog.text


def test_a_pytorchbot_repo_posts_its_pinned_approval_without_reading_the_pr_again(caplog):
    events: list[str] = []
    stale = _Review(1, _BOT, "DISMISSED", _OLD, events)
    pr = _PR(events, reviews=[stale])

    with caplog.at_level(logging.INFO, logger="greenlight"):
        assert _approve(_Client(events, reread_error=AssertionError("re-read")), pr, gate=False) is True

    # trymerge's land guard lands only the head a LAND row names, so a PR that moved meanwhile gains nothing.
    assert events == [f"approve:{_HEAD}"]
    assert (pr.pinned, pr.reviews[-1].state) == ([_HEAD], "APPROVED")
    assert f"approved {_REPO}#7 at {_HEAD}" in caplog.text


def test_a_pytorchbot_repos_failed_approval_raises_without_reading_or_dismissing():
    events: list[str] = []
    standing = _Review(1, _BOT, "APPROVED", _OLD, events)
    dismissed = _Review(2, _BOT, "DISMISSED", _OLD, events)
    pr = _Refusing(events, reviews=[standing, dismissed])

    with pytest.raises(RuntimeError, match="approve 422"):
        _approve(_Client(events, reread_error=AssertionError("re-read")), pr, gate=False)

    assert events == []
    assert standing.state == "APPROVED"


def test_a_gate_repo_whose_head_moved_by_the_re_read_dismisses_only_the_approval_just_posted(caplog):
    events: list[str] = []
    older = _Review(2, _BOT, "APPROVED", _OLD, events)
    on_reviewed = _Review(3, _BOT, "APPROVED", _HEAD, events)
    newer = _Review(4, _BOT, "APPROVED", _NEW, events)
    pr = _PR(events, reviews=[older, on_reviewed, newer])
    fresh = _PR(events, head=_NEW, reviews=pr.reviews)

    with caplog.at_level(logging.INFO, logger="greenlight"):
        assert _approve(_Client(events, fresh=fresh), pr) is False

    # The new head's gate check may have seen the older approvals already: they stay, so it holds on them.
    assert events == [f"approve:{_HEAD}", "reread:7", "dismiss:101"]
    assert pr.reviews[-1].dismissed_with == land_approval.MOVED_MESSAGE
    assert [review.state for review in (older, on_reviewed, newer)] == ["APPROVED"] * 3
    assert fresh.review_reads == 0
    assert f"dismissed the approval just posted on {_REPO}#7; greenlight's approvals on other commits stand" in (
        caplog.text
    )


def test_a_listing_that_omits_the_approval_just_posted_still_sees_it_dismissed():
    events: list[str] = []
    pr = _PR(events)
    stale = _Review(3, _BOT, "APPROVED", _OLD, events)
    fresh = _PR(events, head=_NEW, base="release/2.9", reviews=[stale])

    _approve(_Client(events, fresh=fresh), pr)

    assert events == [f"approve:{_HEAD}", "reread:7", "dismiss:101", "dismiss:3"]
    assert pr.reviews[0].dismissed_with == land_approval.MOVED_MESSAGE


def test_a_lagging_listing_that_still_shows_the_approval_just_posted_does_not_dismiss_it_twice():
    events: list[str] = []
    pr = _PR(events)
    lagging_copy = _Review(101, _BOT, "APPROVED", _HEAD, events)
    fresh = _PR(events, head=_NEW, base="release/2.9", reviews=[lagging_copy])

    _approve(_Client(events, fresh=fresh), pr)

    assert events == [f"approve:{_HEAD}", "reread:7", "dismiss:101"]
    assert lagging_copy.dismissed_with is None


def test_a_head_that_moved_onto_a_refused_base_dismisses_every_live_approval():
    events: list[str] = []
    pr = _PR(events)
    newer = _Review(2, _BOT, "APPROVED", _NEW, events)
    fresh = _PR(events, head=_NEW, base="release/2.9", reviews=pr.reviews)

    def post_then_race(*, commit: Commit, body: str, event: str) -> _Review:
        posted = _PR.create_review(pr, commit=commit, body=body, event=event)
        pr.reviews.append(newer)
        return posted

    pr.create_review = post_then_race  # type: ignore[method-assign]

    assert _approve(_Client(events, fresh=fresh), pr) is False

    assert events == [f"approve:{_HEAD}", "reread:7", "dismiss:101", "dismiss:2"]
    assert newer.dismissed_with == land_approval.MOVED_MESSAGE


class _Unlistable(_PR):
    def get_reviews(self) -> list[_Review]:
        raise RuntimeError("reviews 502")


def test_a_failed_listing_after_the_re_read_withdraws_the_approval_just_posted_then_raises(caplog):
    events: list[str] = []
    pr = _PR(events)

    with caplog.at_level(logging.ERROR, logger="greenlight"), pytest.raises(RuntimeError, match="reviews 502"):
        _approve(_Client(events, fresh=_Unlistable(events, base="release/2.9")), pr)

    assert events == [f"approve:{_HEAD}", "reread:7", "dismiss:101"]
    assert pr.reviews[0].dismissed_with == land_approval.MOVED_MESSAGE
    [record] = [r for r in caplog.records if "but not every other one" in r.getMessage()]
    assert record.exc_info is not None


@pytest.mark.parametrize(
    ("reviewed", "fresh", "dismissed"),
    [
        pytest.param({"base": "main"}, {"base": "release/2.9"}, True, id="retarget-off-main"),
        pytest.param({"base": "main"}, {"base": "alice/part-1", "trunk": "main"}, True, id="retarget-onto-a-stack"),
        pytest.param(
            {"base": "alice/part-1", "trunk": "main"},
            {"base": "alice/part-1", "trunk": "main"},
            False,
            id="native-stack-on-main",
        ),
        pytest.param(
            {"base": "alice/part-1", "trunk": "main"},
            {"base": "alice/part-1", "trunk": "release/2.9"},
            True,
            id="native-stack-off-main",
        ),
        pytest.param({"base": "main"}, {"base": "main"}, False, id="still-on-main"),
        pytest.param(
            {"base": "main"}, {"base": "main", "default_branch": "trunk"}, True, id="main-no-longer-the-default"
        ),
    ],
)
def test_a_base_the_gate_rule_refuses_by_the_re_read_dismisses_greenlights_approvals(reviewed, fresh, dismissed):
    events: list[str] = []
    pr = _PR(events, **reviewed)
    re_read = _PR(events, reviews=pr.reviews, **fresh)

    assert _approve(_Client(events, fresh=re_read), pr, reviewed_base=reviewed["base"]) is not dismissed

    assert events == [f"approve:{_HEAD}", "reread:7", *(["dismiss:101"] if dismissed else [])]


def test_a_failed_re_read_dismisses_the_approval_just_posted_then_raises(caplog):
    events: list[str] = []
    standing = _Review(1, "alice", "APPROVED", _HEAD, events)
    pr = _PR(events, reviews=[standing])

    with caplog.at_level(logging.WARNING, logger="greenlight"), pytest.raises(RuntimeError, match="502"):
        _approve(_Client(events, reread_error=RuntimeError("502")), pr)

    assert events == [f"approve:{_HEAD}", "reread:7", "dismiss:101"]
    assert pr.reviews[1].dismissed_with == land_approval.UNCONFIRMED_MESSAGE
    assert standing.dismissed_with is None
    assert f"dismissed the approval just posted on {_REPO}#7" in caplog.text


def test_a_failed_dismissal_after_a_failed_re_read_is_logged_and_the_read_error_raised(caplog, monkeypatch):
    events: list[str] = []
    pr = _PR(events)
    posted: list[_Review] = []
    real_post = github_client.post_review

    def post_then_break_dismissal(*args: Any, **kwargs: Any) -> Any:
        review = real_post(*args, **kwargs)
        cast("_Review", review).dismiss_error = RuntimeError("dismiss 403")
        posted.append(cast("_Review", review))
        return review

    monkeypatch.setattr(github_client, "post_review", post_then_break_dismissal)

    with caplog.at_level(logging.ERROR, logger="greenlight"), pytest.raises(RuntimeError, match="read 502"):
        _approve(_Client(events, reread_error=RuntimeError("read 502")), pr)

    assert events == [f"approve:{_HEAD}", "reread:7", "dismiss:101"]
    [record] = [r for r in caplog.records if "cannot dismiss the approval just posted" in r.getMessage()]
    assert record.exc_info is not None
    assert str(record.exc_info[1]) == "dismiss 403"


def test_a_failed_dismissal_of_the_approval_just_posted_raises():
    events: list[str] = []
    pr = _PR(events)
    client = _Client(events, fresh=_PR(events, head=_NEW, reviews=pr.reviews))
    original = pr.create_review

    def create_unremovable(**kwargs: Any) -> _Review:
        review = original(**kwargs)
        review.dismiss_error = RuntimeError("dismiss 403")
        return review

    pr.create_review = create_unremovable  # type: ignore[method-assign]

    with pytest.raises(RuntimeError, match="dismiss 403"):
        _approve(client, pr)

    assert events[-1] == "dismiss:101"


def test_a_gate_repos_failed_dismissal_of_the_others_after_confirming_is_logged_and_raised(caplog):
    events: list[str] = []
    stale = _Review(1, _BOT, "APPROVED", _OLD, events)
    stale.dismiss_error = RuntimeError("dismiss 403")
    pr = _PR(events, reviews=[stale])

    with caplog.at_level(logging.ERROR, logger="greenlight"), pytest.raises(RuntimeError, match="dismiss 403"):
        _approve(_Client(events, fresh=_PR(events, reviews=pr.reviews)), pr)

    assert events == [f"approve:{_HEAD}", "reread:7", "dismiss:1"]
    assert pr.reviews[-1].state == "APPROVED"
    [record] = [r for r in caplog.records if "could not dismiss every other greenlight approval" in r.getMessage()]
    assert record.exc_info is not None


class _NoCommit(_Client):
    def get_commit(self, sha: str) -> Commit:
        self._events.append(f"commit:{sha}")
        raise RuntimeError("commit 502")


def test_a_gate_repos_failed_commit_lookup_dismisses_nothing_and_raises():
    events: list[str] = []
    stale = _Review(1, _BOT, "APPROVED", _OLD, events)
    pr = _PR(events, reviews=[stale])

    with pytest.raises(RuntimeError, match="commit 502"):
        _approve(_NoCommit(events), pr)

    assert events == [f"commit:{_HEAD}"]
    assert (stale.state, pr.review_reads) == ("APPROVED", 0)


class _Refusing(_PR):
    def create_review(self, *, commit: Commit, body: str, event: str) -> _Review:
        raise RuntimeError("approve 422")


def test_a_failed_approval_on_an_unmoved_pr_re_reads_keeps_what_stands_on_its_head_and_raises():
    events: list[str] = []
    on_head = _Review(2, _BOT, "APPROVED", _HEAD, events)

    with pytest.raises(RuntimeError, match="approve 422"):
        _approve(_Client(events, fresh=_PR(events, reviews=[on_head])), _Refusing(events))

    assert events == ["reread:7"]
    assert on_head.dismissed_with is None


def test_a_failed_approval_after_the_pr_moved_onto_a_refused_base_dismisses_every_approval_then_raises(caplog):
    events: list[str] = []
    newer = _Review(2, _BOT, "APPROVED", _NEW, events)
    stale = _Review(3, _BOT, "APPROVED", _OLD, events)

    with caplog.at_level(logging.WARNING, logger="greenlight"), pytest.raises(RuntimeError, match="approve 422"):
        _approve(
            _Client(events, fresh=_PR(events, head=_NEW, base="release/2.9", reviews=[newer, stale])), _Refusing(events)
        )

    assert events == ["reread:7", "dismiss:2", "dismiss:3"]
    assert stale.dismissed_with == land_approval.UNPOSTED_MESSAGE
    assert f"greenlight's approval of {_REPO}#7 failed; dismissed 2 approval(s)" in caplog.text


def test_a_gate_repos_failed_approval_on_an_unmoved_pr_dismisses_nothing_and_raises(caplog):
    events: list[str] = []
    older = _Review(2, _BOT, "APPROVED", _OLD, events)
    fresh = _PR(events, reviews=[older])

    pr = _Refusing(events, reviews=[older])

    with caplog.at_level(logging.WARNING, logger="greenlight"), pytest.raises(RuntimeError, match="approve 422"):
        _approve(_Client(events, fresh=fresh), pr)

    # The approval on the older commit holds the gate until a verdict completes for the head.
    assert events == ["reread:7"]
    assert (older.state, pr.review_reads, fresh.review_reads) == ("APPROVED", 0, 0)
    assert f"greenlight's approval of {_REPO}#7 failed; dismissed 0 approval(s)" in caplog.text


def test_a_gate_repos_failed_approval_after_the_head_moved_dismisses_nothing():
    events: list[str] = []
    older = _Review(2, _BOT, "APPROVED", _OLD, events)
    on_reviewed = _Review(3, _BOT, "APPROVED", _HEAD, events)
    newer = _Review(4, _BOT, "APPROVED", _NEW, events)
    fresh = _PR(events, head=_NEW, reviews=[older, on_reviewed, newer])

    with pytest.raises(RuntimeError, match="approve 422"):
        _approve(_Client(events, fresh=fresh), _Refusing(events))

    # An approval the failed post may have applied cannot be told from one already on the reviewed head: the new
    # head's gate holds on both, and the scan's backing check dismisses one posted after that gate passed.
    assert events == ["reread:7"]
    assert [review.state for review in (older, on_reviewed, newer)] == ["APPROVED"] * 3


def test_a_confirmed_gate_approval_leaves_a_newer_record_jobs_approval_standing():
    events: list[str] = []
    older = _Review(1, _BOT, "APPROVED", _OLD, events)
    newer_job = _Review(500, _BOT, "APPROVED", _NEW, events)
    pr = _PR(events, reviews=[older])
    fresh = _PR(events, reviews=[older, newer_job])

    assert _approve(_Client(events, fresh=fresh), pr) is True

    assert events == [f"approve:{_HEAD}", "reread:7", "dismiss:1"]
    assert (older.dismissed_with, newer_job.state) == (land_approval.SUPERSEDED_MESSAGE, "APPROVED")


def test_a_failed_cleanup_after_a_failed_approval_is_logged_and_the_approval_error_raised(caplog):
    events: list[str] = []

    with caplog.at_level(logging.ERROR, logger="greenlight"), pytest.raises(RuntimeError, match="approve 422"):
        _approve(_Client(events, reread_error=RuntimeError("read 502")), _Refusing(events))

    assert events == ["reread:7"]
    [record] = [r for r in caplog.records if "after its approval failed" in r.getMessage()]
    assert record.exc_info is not None
    assert str(record.exc_info[1]) == "read 502"


def test_dismiss_prior_logs_what_it_dismissed(caplog):
    events: list[str] = []
    pr = _PR(events, reviews=[_Review(1, _BOT, "APPROVED", _OLD, events)])

    with caplog.at_level(logging.INFO, logger="greenlight"):
        land_approval.dismiss_prior(cast("VerdictPR", cast("Any", pr)), repo=_REPO, number=7, bot_login=_BOT)
        land_approval.dismiss_prior(cast("VerdictPR", cast("Any", pr)), repo=_REPO, number=7, bot_login=_BOT)

    assert f"dismissed 1 prior greenlight approval(s) on {_REPO}#7" in caplog.text
    assert f"no prior greenlight approval to dismiss on {_REPO}#7" in caplog.text


class _ClosingClient:
    def __init__(self) -> None:
        self.closed = 0

    def close(self) -> None:
        self.closed += 1


def test_gate_backs_a_land_by_greenlights_account_on_rules_that_enforce_the_gate(monkeypatch, gate_rules_reader):
    client = _ClosingClient()
    tokens: list[str] = []

    def build(token: str) -> _ClosingClient:
        tokens.append(token)
        return client

    monkeypatch.setattr(github_client, "build_authz_client", build)

    assert land_approval.gate_backs("tok", _REPO, bot_login=GREENLIGHT_LOGIN) is True
    assert (tokens, gate_rules_reader.repos, client.closed) == (["tok"], [_REPO], 1)


def test_gate_backs_no_land_whose_rules_do_not_enforce_the_gate(monkeypatch, gate_rules_reader, caplog):
    gate_rules_reader.result = gate_rules.GateRules(enforced=False, problems=("p1", "p2"))
    monkeypatch.setattr(github_client, "build_authz_client", lambda token: _ClosingClient())

    with caplog.at_level(logging.WARNING, logger="greenlight"):
        assert land_approval.gate_backs("tok", _REPO, bot_login=GREENLIGHT_LOGIN) is False

    assert f"{_REPO} does not enforce the gate: p1; p2" in caplog.text


def test_gate_backs_raises_a_failed_rules_read_and_closes_its_client(monkeypatch, gate_rules_reader):
    gate_rules_reader.result = RuntimeError("rules 502")
    client = _ClosingClient()
    monkeypatch.setattr(github_client, "build_authz_client", lambda token: client)

    with pytest.raises(RuntimeError, match="rules 502"):
        land_approval.gate_backs("tok", _REPO, bot_login=GREENLIGHT_LOGIN)

    assert client.closed == 1


@pytest.mark.parametrize("bot_login", [_BOT, GREENLIGHT_LOGIN.upper(), "pytorchgreenlight-staging[bot]"])
def test_gate_backs_no_land_by_another_account_and_reads_nothing(monkeypatch, gate_rules_reader, caplog, bot_login):
    monkeypatch.setattr(github_client, "build_authz_client", _refuse_client)

    with caplog.at_level(logging.WARNING, logger="greenlight"):
        assert land_approval.gate_backs("tok", _REPO, bot_login=bot_login) is False

    assert gate_rules_reader.repos == []
    assert f"{_REPO}: --bot-login {bot_login!r} is not {GREENLIGHT_LOGIN}, whom the gate judges" in caplog.text


def _refuse_client(token: str) -> NoReturn:
    raise AssertionError("a client was built")


class _Lookup:
    """A ``NativeStackResolver`` whose ``gate`` child answers ``trunk`` for every PR, recording each ``for_pr``."""

    def __init__(self, trunk: str | None) -> None:
        self._trunk = trunk
        self.asked: list[tuple[Any, str, int]] = []
        self.looked_up: list[str] = []

    @property
    def gate(self) -> _Lookup:
        return self

    def for_pr(self, client: Any, repo: str, number: int) -> Any:
        self.asked.append((client, repo, number))

        def resolve(pr: Any) -> str | None:
            self.looked_up.append(pr.base.ref)
            return self._trunk

        return resolve


def test_a_gate_repo_without_the_reviewed_base_raises_before_posting():
    events: list[str] = []

    with pytest.raises(
        ValueError, match=r"pytorch/vision#7: a gate repo's LAND needs the reviewed base \(--base-ref\)"
    ):
        _approve(_Client(events), _PR(events), reviewed_base=None)

    assert events == []


def test_a_gate_repo_whose_base_is_not_the_reviewed_one_posts_nothing(caplog):
    events: list[str] = []
    older = _Review(1, _BOT, "APPROVED", _OLD, events)
    pr = _PR(events, base="alice/part-1", trunk="main", reviews=[older])

    with caplog.at_level(logging.WARNING, logger="greenlight"):
        assert _approve(_Client(events), pr, reviewed_base="main") is False

    assert (events, pr.pinned, older.state) == ([], [], "APPROVED")
    assert f"{_REPO}#7: the base is 'alice/part-1', not the reviewed 'main'; posting no approval" in caplog.text


def test_a_base_moved_onto_an_accepted_base_by_the_re_read_dismisses_only_the_approval_just_posted(caplog):
    events: list[str] = []
    older = _Review(1, _BOT, "APPROVED", _OLD, events)
    pr = _PR(events, reviews=[older])
    re_read = _PR(events, base="alice/part-1", trunk="main", reviews=pr.reviews)

    with caplog.at_level(logging.WARNING, logger="greenlight"):
        assert _approve(_Client(events, fresh=re_read), pr) is False

    assert events == [f"approve:{_HEAD}", "reread:7", "dismiss:101"]
    assert (older.state, pr.reviews[1].dismissed_with) == ("APPROVED", land_approval.MOVED_MESSAGE)
    assert "base 'main' -> 'alice/part-1' (accepted)" in caplog.text


@pytest.mark.parametrize(("trunk", "stands"), [("main", True), ("release/2.9", False)])
def test_the_re_read_asks_the_gate_stack_lookup_for_a_trunk_its_payload_lacks(trunk, stands):
    events: list[str] = []
    pr = _PR(events, base="alice/part-1")
    client = _Client(events, fresh=_PR(events, base="alice/part-1", reviews=pr.reviews))
    lookup = _Lookup(trunk)

    assert _approve(client, pr, reviewed_base="alice/part-1", stack_resolver=lookup) is stands

    assert (lookup.asked, lookup.looked_up) == ([(client, _REPO, 7)], ["alice/part-1"])
    assert events == [f"approve:{_HEAD}", "reread:7", *([] if stands else ["dismiss:101"])]


def test_without_a_resolver_the_re_read_reads_the_trunk_from_its_payload_and_fails_closed():
    events: list[str] = []
    pr = _PR(events, base="alice/part-1")

    assert (
        _approve(
            _Client(events, fresh=_PR(events, base="alice/part-1", reviews=pr.reviews)),
            pr,
            reviewed_base="alice/part-1",
        )
        is False
    )

    assert events == [f"approve:{_HEAD}", "reread:7", "dismiss:101"]


def test_a_failed_approval_asks_the_gate_stack_lookup_before_clearing():
    events: list[str] = []
    older = _Review(2, _BOT, "APPROVED", _OLD, events)
    client = _Client(events, fresh=_PR(events, base="alice/part-1", reviews=[older]))
    lookup = _Lookup("release/2.9")

    with pytest.raises(RuntimeError, match="approve 422"):
        _approve(client, _Refusing(events, base="alice/part-1"), reviewed_base="alice/part-1", stack_resolver=lookup)

    assert (lookup.asked, lookup.looked_up) == ([(client, _REPO, 7)], ["alice/part-1"])
    assert events == ["reread:7", "dismiss:2"]


def test_a_pytorchbot_repo_checks_no_base_and_asks_no_lookup():
    events: list[str] = []
    pr = _PR(events, base="release/2.9")
    lookup = _Lookup("main")

    assert _approve(_Client(events), pr, gate=False, reviewed_base=None, stack_resolver=lookup) is True

    assert (events, lookup.asked) == ([f"approve:{_HEAD}"], [])
