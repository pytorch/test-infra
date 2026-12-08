import logging

import pytest
from github import Github, GithubException, RateLimitExceededException
from requests.exceptions import RetryError
from urllib3.util.retry import Retry

from greenlight import github_client
from greenlight.constants import EVAL_HASH_RE
from greenlight.pr_hash import HumanEvent, PRFingerprint, compute_pr_hash
from greenlight.review_gate import CHANGES_REQUESTED, HUMAN_APPROVED, ReviewSkip


class _FakeActor:
    def __init__(self, login: str | None, type: str = "User") -> None:
        self.login = login
        self.type = type


class _FakeComment:
    def __init__(self, id: int, user: _FakeActor | None, body: str) -> None:
        self.id = id
        self.user = user
        self.body = body


class _FakeReview:
    def __init__(self, id: int, user: _FakeActor | None, body: str, state: str = "COMMENTED") -> None:
        self.id = id
        self.user = user
        self.body = body
        self.state = state


class _FakeBase:
    def __init__(self, sha: str) -> None:
        self.sha = sha


class _FakePR:
    def __init__(
        self,
        issue_comments: list[_FakeComment],
        review_comments: list[_FakeComment],
        reviews: list[_FakeReview],
        head_sha: str = "head-sha",
    ) -> None:
        self._head_sha = head_sha
        self._issue_comments = issue_comments
        self._review_comments = review_comments
        self._reviews = reviews
        self.calls: list[str] = []

    @property
    def head(self) -> _FakeBase:
        self.calls.append("head")
        return _FakeBase(self._head_sha)

    def get_issue_comments(self) -> list[_FakeComment]:
        self.calls.append("get_issue_comments")
        return self._issue_comments

    def get_review_comments(self) -> list[_FakeComment]:
        self.calls.append("get_review_comments")
        return self._review_comments

    def get_reviews(self) -> list[_FakeReview]:
        self.calls.append("get_reviews")
        return self._reviews


class _FakeScanRepo:
    def __init__(self, pr: _FakePR) -> None:
        self._pr = pr
        self.get_pull_numbers: list[int] = []

    def get_pull(self, number: int) -> _FakePR:
        self.get_pull_numbers.append(number)
        return self._pr


class _FakeScanClient:
    def __init__(self, repo: _FakeScanRepo) -> None:
        self._repo = repo
        self.get_repo_names: list[str] = []

    def get_repo(self, full_name_or_id: str) -> _FakeScanRepo:
        self.get_repo_names.append(full_name_or_id)
        return self._repo


def test_build_client_returns_github_instance_with_per_page_100():
    client = github_client.build_client("x")

    assert isinstance(client, Github)
    assert client.per_page == 100


def test_build_client_pins_request_timeout():
    client = github_client.build_client("x")

    # PyGithub exposes no public timeout accessor; read the mangled requester internals.
    requester = client.__dict__["_Github__requester"]
    assert requester.__dict__["_Requester__timeout"] == 15


def test_build_retry_is_bounded_and_omits_rate_limit_statuses():
    retry = github_client._build_retry()

    # GithubRetry subclasses urllib3.Retry, so assert the exact type -- isinstance would
    # pass for the GithubRetry we're rejecting.
    assert type(retry) is Retry
    assert 403 not in retry.status_forcelist
    assert 429 not in retry.status_forcelist
    assert 500 in retry.status_forcelist
    assert 503 in retry.status_forcelist
    assert retry.respect_retry_after_header is False
    assert retry.allowed_methods == frozenset({"GET", "HEAD", "PUT", "DELETE"})
    assert "PUT" in retry.allowed_methods
    assert "DELETE" in retry.allowed_methods
    assert "POST" not in retry.allowed_methods
    assert "PATCH" not in retry.allowed_methods
    assert retry.total == 2
    assert retry.backoff_factor == 0.5
    assert retry.backoff_max == 5.0


def test_build_client_wires_bounded_retry_into_github(monkeypatch):
    captured: dict[str, object] = {}

    def _fake_github(**kwargs: object) -> object:
        captured.update(kwargs)
        return object()

    # build_client re-runs `from github import ... Github` per call, so patching the attribute on
    # the github module is picked up; Auth is left real (Auth.Token is a pure, offline wrapper).
    monkeypatch.setattr("github.Github", _fake_github)

    github_client.build_client("tok")

    retry = captured["retry"]
    assert isinstance(retry, Retry)
    assert 403 not in retry.status_forcelist
    assert retry.respect_retry_after_header is False


def test_build_client_passes_seconds_between_requests_when_given(monkeypatch):
    captured: dict[str, object] = {}

    def _fake_github(**kwargs: object) -> object:
        captured.update(kwargs)
        return object()

    monkeypatch.setattr("github.Github", _fake_github)

    github_client.build_client("tok", seconds_between_requests=0.5)

    assert captured["seconds_between_requests"] == 0.5


def test_build_client_defaults_pacing_to_pygithub_default(monkeypatch):
    captured: dict[str, object] = {}

    def _fake_github(**kwargs: object) -> object:
        captured.update(kwargs)
        return object()

    monkeypatch.setattr("github.Github", _fake_github)

    github_client.build_client("tok")

    # Pins PyGithub's 0.25s default explicitly, so a library default change cannot silently alter
    # the request rate.
    assert captured["seconds_between_requests"] == 0.25


def _captured_github(monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    captured: dict[str, object] = {}

    def _fake_github(**kwargs: object) -> object:
        captured.update(kwargs)
        return object()

    monkeypatch.setattr("github.Github", _fake_github)
    return captured


def test_build_client_without_a_meter_uses_a_plain_token_and_retry(monkeypatch):
    from github import Auth

    captured = _captured_github(monkeypatch)

    github_client.build_client("tok")

    assert type(captured["auth"]) is Auth.Token
    assert type(captured["retry"]) is Retry


@pytest.mark.parametrize(
    ("build", "base"),
    [
        pytest.param(github_client.build_client, github_client._build_retry, id="fail-fast"),
        pytest.param(github_client.build_authz_client, github_client._build_authz_retry, id="patient"),
    ],
)
def test_a_meter_counts_through_its_token_and_its_retry_of_the_clients_own_policy(monkeypatch, build, base):
    from greenlight import quota

    captured = _captured_github(monkeypatch)
    meter = quota.TickMeter().meter("pytorch/vision")

    build("tok", meter=meter)

    auth = captured["auth"]
    retry = captured["retry"]
    assert isinstance(auth, quota.CountingToken)
    assert (auth.meter, auth.token) == (meter, "tok")
    assert isinstance(retry, quota.MeteredRetry)
    assert retry.meter is meter
    expected = base()
    assert {name: getattr(retry, name) for name in quota._RETRY_PARAMETERS} == {
        name: getattr(expected, name) for name in quota._RETRY_PARAMETERS
    }


def test_build_client_meters_a_retry_it_is_given(monkeypatch):
    from greenlight import quota

    captured = _captured_github(monkeypatch)
    meter = quota.TickMeter().meter("pytorch/vision")

    github_client.build_client("tok", retry=Retry(total=7), meter=meter)

    retry = captured["retry"]
    assert isinstance(retry, quota.MeteredRetry)
    assert retry.total == 7


def test_build_authz_retry_is_patient_and_honors_retry_after():
    retry = github_client._build_authz_retry()

    # A plain urllib3 Retry (not GithubRetry), but unlike the fail-fast scan retry it rides out a
    # secondary limit: 429 and 5xx are force-listed and a Retry-After is honored, capped at 60s.
    assert type(retry) is Retry
    assert retry.respect_retry_after_header is True
    assert 429 in retry.status_forcelist
    assert 500 in retry.status_forcelist
    assert 503 in retry.status_forcelist
    # 403 stays off so a permission denial is never retried.
    assert 403 not in retry.status_forcelist
    assert retry.retry_after_max == 60
    # Authz is all reads; no write verbs are retried.
    assert retry.allowed_methods == frozenset({"GET", "HEAD"})
    assert "PUT" not in retry.allowed_methods
    assert "POST" not in retry.allowed_methods
    assert retry.total == 2
    assert retry.raise_on_status is True


def test_build_authz_retry_caps_worst_case_wait_under_budget():
    retry = github_client._build_authz_retry()

    # A huge/garbage Retry-After is clamped to retry_after_max, so worst-case wait is
    # total x retry_after_max (<=120s), well under the 300s Lambda / 600s daemon budget.
    assert retry.parse_retry_after("100000") == 60
    total = retry.total
    assert isinstance(total, int)
    assert total * retry.retry_after_max <= 120


def test_build_authz_client_wires_patient_retry_into_github(monkeypatch):
    captured: dict[str, object] = {}

    def _fake_github(**kwargs: object) -> object:
        captured.update(kwargs)
        return object()

    monkeypatch.setattr("github.Github", _fake_github)

    github_client.build_authz_client("tok")

    retry = captured["retry"]
    assert isinstance(retry, Retry)
    assert retry.respect_retry_after_header is True
    assert 429 in retry.status_forcelist
    assert retry.retry_after_max == 60
    assert retry.allowed_methods == frozenset({"GET", "HEAD"})


def test_authz_retry_differs_from_scan_retry_on_rate_limit_handling():
    scan = github_client._build_retry()
    authz = github_client._build_authz_retry()

    # The one behavioral split: authz waits out a 429 (forcelist + Retry-After); the scan does not,
    # so its 429 raises at once for is_rate_limit_error to classify.
    assert 429 in authz.status_forcelist
    assert authz.respect_retry_after_header is True
    assert 429 not in scan.status_forcelist
    assert scan.respect_retry_after_header is False


class _FailingCloseClient:
    def __init__(self) -> None:
        self.closed = 0

    def close(self) -> None:
        self.closed += 1
        raise RuntimeError("close boom")


def test_close_client_logs_and_swallows_a_failing_close(caplog):
    # A failing close must never raise, or it would mask the outcome of the work the client did.
    client = _FailingCloseClient()
    with caplog.at_level(logging.WARNING, logger="greenlight"):
        github_client.close_client(client)
    assert client.closed == 1
    [record] = caplog.records
    assert record.levelno == logging.WARNING
    assert record.exc_info is not None


def test_is_rate_limit_error_true_for_rate_limit_exceeded_exception():
    # A 403 rate limit arrives as RateLimitExceededException (status 403), matched by the isinstance
    # arm, not by the 429 status check.
    assert github_client.is_rate_limit_error(RateLimitExceededException(403)) is True


def test_is_rate_limit_error_true_for_github_exception_status_429():
    # A 429 arrives as a bare GithubException (never RateLimitExceededException), caught by the
    # status arm; this is why 429 must stay off the retry forcelist.
    assert github_client.is_rate_limit_error(GithubException(429)) is True


def test_is_rate_limit_error_false_for_github_exception_status_403():
    # A bare 403 with no rate-limit headers is a plain error (e.g. a permission denial), not a limit.
    assert github_client.is_rate_limit_error(GithubException(403)) is False


def test_is_rate_limit_error_true_for_403_with_retry_after_header():
    # A secondary-limit 403 whose body does not match PyGithub's literal rate-limit strings arrives
    # as a bare GithubException; the retry-after header is the robust signal that it is a rate limit.
    exc = GithubException(403, headers={"retry-after": "60"})
    assert github_client.is_rate_limit_error(exc) is True


def test_is_rate_limit_error_true_for_403_with_exhausted_ratelimit_remaining():
    # A primary-limit 403 that misclassifies is still recognizable by an exhausted budget.
    exc = GithubException(403, headers={"x-ratelimit-remaining": "0"})
    assert github_client.is_rate_limit_error(exc) is True


def test_is_rate_limit_error_false_for_403_with_budget_remaining():
    # A genuine permission 403 carries x-ratelimit-remaining with budget left and no retry-after, so
    # it must not be misread as a rate limit.
    exc = GithubException(403, headers={"x-ratelimit-remaining": "4999"})
    assert github_client.is_rate_limit_error(exc) is False


def test_is_rate_limit_error_false_for_github_exception_other_status():
    # A GithubException carrying any other status (e.g. a 500) is not a rate limit.
    assert github_client.is_rate_limit_error(GithubException(500)) is False


def test_is_rate_limit_error_false_for_retry_error():
    # A urllib3-exhausted retry surfaces as requests RetryError, not a GithubException, so it is not
    # classified as a rate limit.
    assert github_client.is_rate_limit_error(RetryError("too many retries")) is False


def test_is_rate_limit_error_false_for_plain_value_error():
    assert github_client.is_rate_limit_error(ValueError("unrelated")) is False


@pytest.mark.parametrize(
    ("status", "headers", "expected"),
    [
        pytest.param(429, None, True, id="429"),
        pytest.param(403, {"retry-after": "60"}, True, id="403-retry-after"),
        pytest.param(403, {"x-ratelimit-remaining": "0"}, True, id="403-no-quota-left"),
        pytest.param(403, {"x-ratelimit-remaining": "4999"}, False, id="403-quota-left"),
        pytest.param(403, None, False, id="403-no-headers"),
        pytest.param(500, {"retry-after": "60"}, False, id="500"),
        pytest.param(None, None, False, id="no-status"),
    ],
)
def test_is_rate_limit_status(status, headers, expected):
    assert github_client.is_rate_limit_status(status, headers) is expected


def test_is_rate_limit_status_reads_a_urllib3_responses_headers_in_any_case():
    from urllib3 import HTTPHeaderDict

    assert github_client.is_rate_limit_status(403, HTTPHeaderDict({"Retry-After": "1"})) is True
    assert github_client.is_rate_limit_status(403, HTTPHeaderDict({"X-RateLimit-Remaining": "0"})) is True
    assert github_client.is_rate_limit_status(403, HTTPHeaderDict({"X-RateLimit-Remaining": "12"})) is False


def _build_fp(
    pr: _FakePR,
    *,
    self_login: str | None = None,
    authorized_logins: frozenset[str] | None = None,
) -> PRFingerprint:
    """Build a fingerprint from ``pr``, materializing its reviews as ``fingerprint_pr`` does."""
    return github_client.build_pr_fingerprint(
        pr, reviews=pr.get_reviews(), self_login=self_login, authorized_logins=authorized_logins
    )


def test_build_pr_fingerprint_maps_shas_and_filters_bots_by_type_suffix_and_denylist():
    pr = _FakePR(
        issue_comments=[
            _FakeComment(1, _FakeActor("alice", "User"), "please fix"),
            _FakeComment(2, _FakeActor("ci-bot", "Bot"), "build failed"),
            _FakeComment(3, None, "ghost comment"),
        ],
        review_comments=[
            _FakeComment(4, _FakeActor("bob", "User"), "nit: rename this"),
            _FakeComment(5, _FakeActor("some-app[bot]", "User"), "automated nit"),
        ],
        reviews=[
            _FakeReview(6, _FakeActor("carol", "User"), "lgtm"),
            _FakeReview(7, _FakeActor("dependabot", "User"), "auto-approve"),
        ],
        head_sha="head-sha-123",
    )

    fingerprint = _build_fp(pr)

    assert fingerprint.head_sha == "head-sha-123"
    assert fingerprint.human_events == (
        HumanEvent(id=1, body="please fix"),
        HumanEvent(id=4, body="nit: rename this"),
        HumanEvent(id=6, body="lgtm"),
    )


def test_build_pr_fingerprint_excludes_self_login():
    pr = _FakePR(
        issue_comments=[_FakeComment(1, _FakeActor("jeanschmidt", "User"), "self note")],
        review_comments=[],
        reviews=[_FakeReview(2, _FakeActor("jeanschmidt", "User"), "self review")],
    )

    fingerprint = _build_fp(pr, self_login="jeanschmidt")

    assert fingerprint.human_events == ()


def test_build_pr_fingerprint_keeps_others_when_self_login_does_not_match():
    pr = _FakePR(
        issue_comments=[_FakeComment(1, _FakeActor("alice", "User"), "note")],
        review_comments=[],
        reviews=[],
    )

    fingerprint = _build_fp(pr, self_login="jeanschmidt")

    assert fingerprint.human_events == (HumanEvent(id=1, body="note"),)


def test_build_pr_fingerprint_with_no_activity_returns_empty_human_events():
    pr = _FakePR(issue_comments=[], review_comments=[], reviews=[])

    fingerprint = _build_fp(pr)

    assert fingerprint.human_events == ()


def test_build_pr_fingerprint_keeps_only_authorized_humans():
    pr = _FakePR(
        issue_comments=[
            _FakeComment(1, _FakeActor("alice", "User"), "authorized"),
            _FakeComment(2, _FakeActor("mallory", "User"), "unauthorized"),
            _FakeComment(3, _FakeActor("ci-bot", "Bot"), "bot"),
        ],
        review_comments=[_FakeComment(4, _FakeActor("BOB", "User"), "authorized upper-case")],
        reviews=[_FakeReview(5, _FakeActor("eve", "User"), "unauthorized review")],
    )

    fingerprint = _build_fp(pr, authorized_logins=frozenset({"alice", "bob"}))

    # Only authorized humans survive, matched case-insensitively (BOB -> bob); the unauthorized
    # humans and the bot are all dropped.
    assert fingerprint.human_events == (
        HumanEvent(id=1, body="authorized"),
        HumanEvent(id=4, body="authorized upper-case"),
    )


def test_build_pr_fingerprint_none_authorized_keeps_all_non_bot_humans():
    pr = _FakePR(
        issue_comments=[
            _FakeComment(1, _FakeActor("alice", "User"), "keep"),
            _FakeComment(2, _FakeActor("mallory", "User"), "also keep"),
        ],
        review_comments=[],
        reviews=[],
    )

    # None (the default) applies no authorization filter: every non-bot human is kept.
    assert _build_fp(pr).human_events == (
        HumanEvent(id=1, body="keep"),
        HumanEvent(id=2, body="also keep"),
    )


def test_build_pr_fingerprint_empty_authorized_drops_every_comment():
    pr = _FakePR(
        issue_comments=[_FakeComment(1, _FakeActor("alice", "User"), "note")],
        review_comments=[],
        reviews=[],
    )

    # An empty (but not None) set authorizes nobody, so no human comment feeds the hash.
    assert _build_fp(pr, authorized_logins=frozenset()).human_events == ()


def test_build_pr_fingerprint_self_login_excluded_even_when_authorized():
    pr = _FakePR(
        issue_comments=[
            _FakeComment(1, _FakeActor("alice", "User"), "authorized other"),
            _FakeComment(2, _FakeActor("greenlight", "User"), "authorized self"),
        ],
        review_comments=[],
        reviews=[],
    )

    # greenlight is in the authorized set yet still excluded as self_login: authorization must not
    # bypass the self-exclusion approval-bypass guard.
    fingerprint = _build_fp(pr, self_login="greenlight", authorized_logins=frozenset({"alice", "greenlight"}))

    assert fingerprint.human_events == (HumanEvent(id=1, body="authorized other"),)


def test_build_pr_fingerprint_excludes_bot_command_bodies_across_all_sources():
    pr = _FakePR(
        issue_comments=[
            _FakeComment(1, _FakeActor("alice", "User"), "please fix"),
            _FakeComment(2, _FakeActor("alice", "User"), "@pytorchbot merge"),
        ],
        review_comments=[
            _FakeComment(3, _FakeActor("bob", "User"), "nit: rename this"),
            _FakeComment(4, _FakeActor("bob", "User"), "@pytorchmergebot rebase"),
        ],
        reviews=[
            _FakeReview(5, _FakeActor("carol", "User"), "lgtm"),
            _FakeReview(6, _FakeActor("carol", "User"), "@claude take a look"),
        ],
    )

    fingerprint = _build_fp(pr)

    # One bot-command body per source is dropped whole; the three normal human comments survive, so a
    # trusted author's '@pytorchbot merge' never perturbs the digest.
    assert fingerprint.human_events == (
        HumanEvent(id=1, body="please fix"),
        HumanEvent(id=3, body="nit: rename this"),
        HumanEvent(id=5, body="lgtm"),
    )


def test_build_pr_fingerprint_bot_command_excluded_on_top_of_authorized_filter():
    pr = _FakePR(
        issue_comments=[
            _FakeComment(1, _FakeActor("alice", "User"), "genuine review note"),
            _FakeComment(2, _FakeActor("alice", "User"), "@greenlight status"),
        ],
        review_comments=[],
        reviews=[],
    )

    # alice is authorized, so the author filter keeps both comments; the bot-command body is still
    # dropped, proving is_bot_command runs in addition to (not instead of) the author filter.
    fingerprint = _build_fp(pr, authorized_logins=frozenset({"alice"}))

    assert fingerprint.human_events == (HumanEvent(id=1, body="genuine review note"),)


def test_build_pr_fingerprint_bot_command_does_not_change_eval_hash():
    authorized = frozenset({"alice"})
    base = _FakePR(
        issue_comments=[
            _FakeComment(1, _FakeActor("alice", "User"), "please fix"),
            _FakeComment(2, _FakeActor("alice", "User"), "one more thing"),
        ],
        review_comments=[],
        reviews=[],
    )
    base_hash = compute_pr_hash(_build_fp(base, authorized_logins=authorized))

    with_bot_command = _FakePR(
        issue_comments=[
            _FakeComment(1, _FakeActor("alice", "User"), "please fix"),
            _FakeComment(2, _FakeActor("alice", "User"), "one more thing"),
            _FakeComment(3, _FakeActor("alice", "User"), "@pytorchbot merge"),
        ],
        review_comments=[],
        reviews=[],
    )
    # A '@pytorchbot merge' from the same authorized author is dropped whole, so the eval_hash is
    # unchanged and the scan does not re-dispatch a review over it.
    assert compute_pr_hash(_build_fp(with_bot_command, authorized_logins=authorized)) == base_hash

    with_normal_comment = _FakePR(
        issue_comments=[
            _FakeComment(1, _FakeActor("alice", "User"), "please fix"),
            _FakeComment(2, _FakeActor("alice", "User"), "one more thing"),
            _FakeComment(3, _FakeActor("alice", "User"), "actually, rename this"),
        ],
        review_comments=[],
        reviews=[],
    )
    # Control: swapping only that one body for a non-command comment moves the eval_hash, proving
    # the equality above is not vacuous.
    assert compute_pr_hash(_build_fp(with_normal_comment, authorized_logins=authorized)) != base_hash


def test_fingerprint_pr_threads_authorized_logins():
    pr = _FakePR(
        issue_comments=[
            _FakeComment(1, _FakeActor("alice", "User"), "authorized"),
            _FakeComment(2, _FakeActor("mallory", "User"), "unauthorized"),
        ],
        review_comments=[],
        reviews=[],
        head_sha="deadbeef",
    )
    client = _FakeScanClient(_FakeScanRepo(pr))

    result = github_client.fingerprint_pr(client, "pytorch/pytorch", 3, authorized_logins=frozenset({"alice"}))
    assert not isinstance(result, ReviewSkip)
    head_sha, eval_hash = result

    assert head_sha == "deadbeef"
    # Equals the hash of the fingerprint built with the SAME filter (set threaded through), and
    # differs from the unfiltered hash (mallory would otherwise be included).
    assert eval_hash == compute_pr_hash(_build_fp(pr, authorized_logins=frozenset({"alice"})))
    assert eval_hash != compute_pr_hash(_build_fp(pr))


def _golden_pr() -> _FakePR:
    """Fixture for the end-to-end golden.

    Mixes a human, a BOT_LOGINS bot, the self account, a ``[bot]``-suffixed actor, a
    None-user, and a human review; only the two humans (alice, carol) survive.
    """
    return _FakePR(
        issue_comments=[
            _FakeComment(1, _FakeActor("alice", "User"), "please fix"),
            _FakeComment(2, _FakeActor("dependabot", "User"), "bump dep"),
            _FakeComment(3, _FakeActor("greenlight", "User"), "self note"),
            _FakeComment(4, None, "ghost comment"),
        ],
        review_comments=[
            _FakeComment(5, _FakeActor("some-app[bot]", "User"), "automated nit"),
        ],
        reviews=[
            _FakeReview(6, _FakeActor("carol", "User"), "lgtm"),
        ],
    )


def test_build_pr_fingerprint_golden_hash_scheme_v6():
    """End-to-end golden: build_pr_fingerprint -> compute_pr_hash pins the current-scheme (v6) digest.

    Guards against drift in is_bot / BOT_LOGINS / is_bot_command / self_login exclusion and the
    PR-field mapping. Uses the default scheme_version (6); a future HASH_SCHEME_VERSION bump
    regenerates this literal.
    """
    pr = _golden_pr()
    fingerprint = _build_fp(pr, self_login="greenlight")

    assert fingerprint.human_events == (
        HumanEvent(id=1, body="please fix"),
        HumanEvent(id=6, body="lgtm"),
    )
    assert compute_pr_hash(fingerprint) == "51a4e58faef3da88e3fe8506437a21d0d7e8060256a2428c410d37a2e8122926"


@pytest.mark.parametrize("null_login", [None, ""])
@pytest.mark.parametrize("self_login", [None, "greenlight"])
def test_build_pr_fingerprint_excludes_actor_with_missing_login(null_login: str | None, self_login: str | None) -> None:
    pr = _FakePR(
        issue_comments=[_FakeComment(1, _FakeActor(null_login, "User"), "ghost note")],
        review_comments=[],
        reviews=[_FakeReview(2, _FakeActor(null_login, "User"), "ghost review")],
    )

    fingerprint = _build_fp(pr, self_login=self_login)

    assert fingerprint.human_events == ()


def test_fingerprint_pr_returns_head_sha_and_eval_hash():
    pr = _FakePR(
        issue_comments=[],
        review_comments=[],
        reviews=[],
        head_sha="deadbeef",
    )
    repo = _FakeScanRepo(pr)
    client = _FakeScanClient(repo)

    result = github_client.fingerprint_pr(client, "pytorch/pytorch", 99)
    assert not isinstance(result, ReviewSkip)
    head_sha, eval_hash = result

    assert head_sha == "deadbeef"
    assert EVAL_HASH_RE.fullmatch(eval_hash)
    assert eval_hash == compute_pr_hash(_build_fp(pr))
    assert client.get_repo_names == ["pytorch/pytorch"]
    assert repo.get_pull_numbers == [99]


def test_fingerprint_pr_hashes_golden_fixture():
    pr = _golden_pr()
    client = _FakeScanClient(_FakeScanRepo(pr))

    result = github_client.fingerprint_pr(client, "pytorch/pytorch", 7)
    assert not isinstance(result, ReviewSkip)
    head_sha, eval_hash = result

    assert head_sha == "head-sha"
    assert EVAL_HASH_RE.fullmatch(eval_hash)
    assert eval_hash == compute_pr_hash(_build_fp(pr))


def test_fingerprint_pr_rejects_non_hex_hash(monkeypatch):
    pr = _FakePR(issue_comments=[], review_comments=[], reviews=[])
    client = _FakeScanClient(_FakeScanRepo(pr))
    monkeypatch.setattr(github_client, "compute_pr_hash", lambda _fingerprint: "not-a-64-hex-digest")

    with pytest.raises(ValueError, match="64 lowercase hex"):
        github_client.fingerprint_pr(client, "pytorch/pytorch", 1)


def test_fingerprint_pr_skips_on_human_approval_without_fetching_comments():
    pr = _FakePR(
        issue_comments=[_FakeComment(1, _FakeActor("alice", "User"), "must not be read")],
        review_comments=[_FakeComment(2, _FakeActor("bob", "User"), "must not be read")],
        reviews=[_FakeReview(3, _FakeActor("alice", "User"), "lgtm", state="APPROVED")],
    )
    client = _FakeScanClient(_FakeScanRepo(pr))

    result = github_client.fingerprint_pr(
        client,
        "pytorch/pytorch",
        5,
        authorized_logins=frozenset({"alice"}),
        allow_skip=True,
        skip_on_approval=True,
    )

    assert result == ReviewSkip(HUMAN_APPROVED, "approved by alice")
    # Only the one reviews call is spent: no comments fetched, no head read.
    assert pr.calls == ["get_reviews"]


def test_fingerprint_pr_skips_on_changes_requested_without_fetching_comments():
    pr = _FakePR(
        issue_comments=[_FakeComment(1, _FakeActor("alice", "User"), "must not be read")],
        review_comments=[],
        reviews=[_FakeReview(2, _FakeActor("bob", "User"), "please change", state="CHANGES_REQUESTED")],
    )
    client = _FakeScanClient(_FakeScanRepo(pr))

    result = github_client.fingerprint_pr(
        client,
        "pytorch/pytorch",
        6,
        authorized_logins=frozenset(),
        allow_skip=True,
        skip_on_approval=False,
    )

    # Changes-requested short-circuits even when approval-skip is off.
    assert result == ReviewSkip(CHANGES_REQUESTED, "changes requested by bob")
    assert pr.calls == ["get_reviews"]


def test_fingerprint_pr_allow_skip_false_never_skips_even_when_approved():
    pr = _FakePR(
        issue_comments=[],
        review_comments=[],
        reviews=[_FakeReview(1, _FakeActor("alice", "User"), "lgtm", state="APPROVED")],
        head_sha="deadbeef",
    )
    client = _FakeScanClient(_FakeScanRepo(pr))

    result = github_client.fingerprint_pr(
        client,
        "pytorch/pytorch",
        7,
        authorized_logins=frozenset({"alice"}),
        allow_skip=False,
        skip_on_approval=True,
    )

    assert not isinstance(result, ReviewSkip)
    head_sha, eval_hash = result
    assert head_sha == "deadbeef"
    assert EVAL_HASH_RE.fullmatch(eval_hash)
    assert "get_issue_comments" in pr.calls
    assert "get_review_comments" in pr.calls


def test_fingerprint_pr_allow_skip_no_decision_builds_fingerprint_fetching_reviews_once():
    pr = _FakePR(
        issue_comments=[_FakeComment(1, _FakeActor("alice", "User"), "just a note")],
        review_comments=[],
        reviews=[_FakeReview(2, _FakeActor("bob", "User"), "just commenting", state="COMMENTED")],
        head_sha="cafe",
    )
    client = _FakeScanClient(_FakeScanRepo(pr))

    result = github_client.fingerprint_pr(
        client,
        "pytorch/pytorch",
        8,
        authorized_logins=frozenset({"alice", "bob"}),
        allow_skip=True,
        skip_on_approval=True,
    )

    assert not isinstance(result, ReviewSkip)
    # Reviews are materialized once and reused by the fingerprint builder, never re-fetched.
    assert pr.calls.count("get_reviews") == 1
    assert "get_issue_comments" in pr.calls
    assert "get_review_comments" in pr.calls


def test_fingerprint_pr_golden_hash_scheme_v6():
    """End-to-end golden for the current scheme (v6) through the fingerprint_pr entry point.

    fingerprint_pr leaves self_login unset, so (unlike test_build_pr_fingerprint_golden_hash_scheme_v6)
    the greenlight self-note survives and this pins a distinct digest. A HASH_SCHEME_VERSION bump
    regenerates this literal.
    """
    pr = _golden_pr()
    client = _FakeScanClient(_FakeScanRepo(pr))

    result = github_client.fingerprint_pr(client, "pytorch/pytorch", 9)

    assert result == ("head-sha", "fed90fac1ad308b7149a622b6d81da3f309ab933d12c85f427d300534f700408")


class _FakeVerdictReview:
    def __init__(self, id: int, user: _FakeActor | None, state: str) -> None:
        self.id = id
        self.user = user
        self.state = state
        self.dismissed_with: str | None = None

    def dismiss(self, message: str) -> None:
        self.dismissed_with = message


class _FakeVerdictComment:
    def __init__(self, body: str, user: _FakeActor | None) -> None:
        self.body = body
        self.user = user
        self.edited_with: str | None = None

    def edit(self, body: str) -> None:
        self.body = body
        self.edited_with = body


class _FakeVerdictFile:
    def __init__(self, filename: str) -> None:
        self.filename = filename
        self.previous_filename: str | None = None


class _FakePRPart:
    def __init__(self, ref: str, sha: str) -> None:
        self.ref = ref
        self.sha = sha


class _FakeVerdictLabel:
    def __init__(self, name: str) -> None:
        self.name = name


class _FakeVerdictPR:
    def __init__(
        self,
        head_sha: str = "head",
        reviews: list[_FakeVerdictReview] | None = None,
        existing_comments: list[_FakeVerdictComment] | None = None,
        author: str | None = "albanD",
    ) -> None:
        self.head = _FakePRPart("feature", head_sha)
        self.base = _FakePRPart("main", "base")
        self.raw_data: dict[str, object] = {}
        self.changed_files = 0
        self.user = _FakeActor(author) if author is not None else None
        self.labels: list[_FakeVerdictLabel] = []
        self.state = "open"
        self._reviews = reviews or []
        self._existing_comments = existing_comments or []
        self.created_reviews: list[tuple[str, str]] = []
        self.issue_comments: list[str] = []

    def create_review(self, *, body: str, event: str) -> object:
        self.created_reviews.append((event, body))
        return object()

    def create_issue_comment(self, body: str) -> object:
        self.issue_comments.append(body)
        return object()

    def get_issue_comments(self) -> list[_FakeVerdictComment]:
        return self._existing_comments

    def get_reviews(self) -> list[_FakeVerdictReview]:
        return self._reviews

    def get_files(self) -> list[_FakeVerdictFile]:
        return []

    def add_to_labels(self, *labels: str) -> None: ...

    def remove_from_labels(self, label: str) -> None: ...


class _FakeVerdictRepo:
    def __init__(self, pr: _FakeVerdictPR) -> None:
        self._pr = pr
        self.get_pull_numbers: list[int] = []

    def get_pull(self, number: int) -> _FakeVerdictPR:
        self.get_pull_numbers.append(number)
        return self._pr


class _FakeVerdictClient:
    def __init__(self, repo: _FakeVerdictRepo) -> None:
        self._repo = repo
        self.get_repo_names: list[str] = []

    def get_repo(self, full_name_or_id: str) -> _FakeVerdictRepo:
        self.get_repo_names.append(full_name_or_id)
        return self._repo


def test_get_pr_fetches_repo_then_pull():
    pr = _FakeVerdictPR()
    repo = _FakeVerdictRepo(pr)
    client = _FakeVerdictClient(repo)

    result = github_client.get_pr(client, "pytorch/pytorch", 42)

    assert result is pr
    assert client.get_repo_names == ["pytorch/pytorch"]
    assert repo.get_pull_numbers == [42]


@pytest.mark.parametrize(
    "event",
    [
        github_client.REVIEW_EVENT_APPROVE,
        github_client.REVIEW_EVENT_REQUEST_CHANGES,
        github_client.REVIEW_EVENT_COMMENT,
    ],
)
def test_post_review_forwards_supported_events(event: str) -> None:
    pr = _FakeVerdictPR()

    github_client.post_review(pr, event=event, body="the body")

    assert pr.created_reviews == [(event, "the body")]


def test_post_review_rejects_unknown_event():
    pr = _FakeVerdictPR()

    with pytest.raises(ValueError, match="unsupported review event"):
        github_client.post_review(pr, event="MERGE", body="x")

    assert pr.created_reviews == []


def test_post_review_propagates_errors():
    class _BoomPR(_FakeVerdictPR):
        def create_review(self, *, body: str, event: str) -> object:
            raise RuntimeError("gh down")

    with pytest.raises(RuntimeError, match="gh down"):
        github_client.post_review(_BoomPR(), event=github_client.REVIEW_EVENT_APPROVE, body="x")


_MARKER = "<!-- mark -->"
_BOT_LOGIN = "greenlight-app[bot]"


def test_upsert_issue_comment_edits_bot_marked_comment():
    existing = _FakeVerdictComment(f"{_MARKER}\nold body", _FakeActor(_BOT_LOGIN))
    pr = _FakeVerdictPR(existing_comments=[existing])

    github_client.upsert_issue_comment(pr, marker=_MARKER, body="new body", author_login=_BOT_LOGIN)

    assert existing.edited_with == "new body"
    assert pr.issue_comments == []  # edited in place, not created


def test_upsert_issue_comment_creates_when_none_marked():
    existing = _FakeVerdictComment("unrelated comment", _FakeActor(_BOT_LOGIN))
    pr = _FakeVerdictPR(existing_comments=[existing])

    github_client.upsert_issue_comment(pr, marker=_MARKER, body="fresh body", author_login=_BOT_LOGIN)

    assert existing.edited_with is None
    assert pr.issue_comments == ["fresh body"]


def test_upsert_issue_comment_ignores_marked_comment_from_other_author():
    impostor = _FakeVerdictComment(f"{_MARKER} copied", _FakeActor("alice"))
    pr = _FakeVerdictPR(existing_comments=[impostor])

    github_client.upsert_issue_comment(pr, marker=_MARKER, body="fresh body", author_login=_BOT_LOGIN)

    assert impostor.edited_with is None  # a copied marker cannot hijack the upsert
    assert pr.issue_comments == ["fresh body"]


def test_upsert_issue_comment_matches_author_case_insensitively():
    existing = _FakeVerdictComment(f"{_MARKER} x", _FakeActor("GreenLight-App[Bot]"))
    pr = _FakeVerdictPR(existing_comments=[existing])

    github_client.upsert_issue_comment(pr, marker=_MARKER, body="new body", author_login=_BOT_LOGIN)

    assert existing.edited_with == "new body"


def test_upsert_issue_comment_handles_comment_with_no_user():
    ghost = _FakeVerdictComment(f"{_MARKER} ghost", None)
    pr = _FakeVerdictPR(existing_comments=[ghost])

    github_client.upsert_issue_comment(pr, marker=_MARKER, body="fresh body", author_login=_BOT_LOGIN)

    assert ghost.edited_with is None
    assert pr.issue_comments == ["fresh body"]


def test_upsert_issue_comment_handles_user_with_empty_login():
    ghost = _FakeVerdictComment(f"{_MARKER} x", _FakeActor(None))
    pr = _FakeVerdictPR(existing_comments=[ghost])

    github_client.upsert_issue_comment(pr, marker=_MARKER, body="fresh body", author_login=_BOT_LOGIN)

    assert ghost.edited_with is None
    assert pr.issue_comments == ["fresh body"]


@pytest.mark.parametrize("bad_login", ["", None])
def test_upsert_issue_comment_rejects_empty_author_login(bad_login: str | None) -> None:
    existing = _FakeVerdictComment(f"{_MARKER} anything", _FakeActor("alice"))
    pr = _FakeVerdictPR(existing_comments=[existing])

    with pytest.raises(ValueError, match="non-empty author_login"):
        github_client.upsert_issue_comment(
            pr,
            marker=_MARKER,
            body="new body",
            author_login=bad_login,  # type: ignore[arg-type]
        )

    assert existing.edited_with is None
    assert pr.issue_comments == []


def test_upsert_issue_comment_edits_first_matching_comment():
    first = _FakeVerdictComment(f"{_MARKER} first", _FakeActor(_BOT_LOGIN))
    second = _FakeVerdictComment(f"{_MARKER} second", _FakeActor(_BOT_LOGIN))
    pr = _FakeVerdictPR(existing_comments=[first, second])

    github_client.upsert_issue_comment(pr, marker=_MARKER, body="new body", author_login=_BOT_LOGIN)

    assert first.edited_with == "new body"
    assert second.edited_with is None
    assert pr.issue_comments == []


def test_format_and_parse_run_marker_round_trip():
    marker = github_client.format_run_marker(4567)

    assert marker == "<!-- greenlight-run: 4567 -->"
    assert github_client.parse_run_marker(f"header\n{marker}\nbody") == 4567


@pytest.mark.parametrize(
    "body",
    ["", "no marker here", "<!-- greenlight-run: abc -->", "<!-- greenlight-run:  -->"],
)
def test_parse_run_marker_returns_none_when_absent_or_garbled(body: str) -> None:
    assert github_client.parse_run_marker(body) is None


def test_parse_run_marker_reads_header_ignoring_stamp_in_message_body():
    body = (
        f"{_MARKER}\n{github_client.format_run_marker(5)}\n**headline**\n\n"
        "<details>\n<summary>Why</summary>\n\n"
        "```\ninjected <!-- greenlight-run: 999999 -->\n```\n</details>"
    )

    # The stamp is read from the controlled header, never from the untrusted message region.
    assert github_client.parse_run_marker(body) == 5


def test_parse_run_marker_none_when_only_message_body_has_stamp():
    body = (
        f"{_MARKER}\n**headline**\n\n<details>\n<summary>Why</summary>\n\n<!-- greenlight-run: 999999 -->\n</details>"
    )

    assert github_client.parse_run_marker(body) is None


def _run_stamped(run_id: int) -> str:
    return f"{_MARKER}\n{github_client.format_run_marker(run_id)}\nold"


def test_upsert_issue_comment_edits_when_existing_run_is_older():
    existing = _FakeVerdictComment(_run_stamped(5), _FakeActor(_BOT_LOGIN))
    pr = _FakeVerdictPR(existing_comments=[existing])

    github_client.upsert_issue_comment(pr, marker=_MARKER, body="new", author_login=_BOT_LOGIN, run_id=10)

    assert existing.edited_with == "new"


def test_upsert_issue_comment_edits_when_existing_run_equals_current():
    existing = _FakeVerdictComment(_run_stamped(10), _FakeActor(_BOT_LOGIN))
    pr = _FakeVerdictPR(existing_comments=[existing])

    github_client.upsert_issue_comment(pr, marker=_MARKER, body="new", author_login=_BOT_LOGIN, run_id=10)

    assert existing.edited_with == "new"


def test_upsert_issue_comment_edits_when_existing_has_no_run_stamp():
    existing = _FakeVerdictComment(f"{_MARKER}\nold", _FakeActor(_BOT_LOGIN))
    pr = _FakeVerdictPR(existing_comments=[existing])

    github_client.upsert_issue_comment(pr, marker=_MARKER, body="new", author_login=_BOT_LOGIN, run_id=10)

    assert existing.edited_with == "new"


def test_upsert_issue_comment_skips_when_existing_run_is_newer():
    existing = _FakeVerdictComment(_run_stamped(20), _FakeActor(_BOT_LOGIN))
    pr = _FakeVerdictPR(existing_comments=[existing])

    github_client.upsert_issue_comment(pr, marker=_MARKER, body="stale", author_login=_BOT_LOGIN, run_id=10)

    # A superseded (older) run must never regress the live run's comment.
    assert existing.edited_with is None
    assert pr.issue_comments == []


def test_upsert_issue_comment_creates_when_none_matched_even_with_run_id():
    pr = _FakeVerdictPR(existing_comments=[])

    github_client.upsert_issue_comment(pr, marker=_MARKER, body="fresh", author_login=_BOT_LOGIN, run_id=10)

    assert pr.issue_comments == ["fresh"]


def test_dismiss_prior_greenlight_approvals_only_dismisses_own_approved():
    reviews = [
        _FakeVerdictReview(1, _FakeActor("greenlight-app[bot]"), "APPROVED"),
        _FakeVerdictReview(2, _FakeActor("alice"), "APPROVED"),
        _FakeVerdictReview(3, _FakeActor("greenlight-app[bot]"), "COMMENTED"),
        _FakeVerdictReview(4, None, "APPROVED"),
        _FakeVerdictReview(5, _FakeActor(""), "APPROVED"),
        _FakeVerdictReview(6, _FakeActor("GreenLight-App[Bot]"), "APPROVED"),
    ]
    pr = _FakeVerdictPR(reviews=reviews)

    dismissed = github_client.dismiss_prior_greenlight_approvals(
        pr, bot_login="greenlight-app[bot]", message="superseded"
    )

    assert dismissed == [1, 6]
    assert reviews[0].dismissed_with == "superseded"
    assert reviews[5].dismissed_with == "superseded"
    assert [r.dismissed_with for r in reviews[1:5]] == [None, None, None, None]


def test_dismiss_prior_greenlight_approvals_when_none_match():
    reviews = [_FakeVerdictReview(1, _FakeActor("alice"), "APPROVED")]
    pr = _FakeVerdictPR(reviews=reviews)

    dismissed = github_client.dismiss_prior_greenlight_approvals(pr, bot_login="greenlight-app[bot]", message="x")

    assert dismissed == []
    assert reviews[0].dismissed_with is None


def test_has_live_greenlight_approval_true_for_own_approved():
    pr = _FakeVerdictPR(reviews=[_FakeVerdictReview(1, _FakeActor("greenlight-app[bot]"), "APPROVED")])

    assert github_client.has_live_greenlight_approval(pr, bot_login="greenlight-app[bot]") is True


def test_has_live_greenlight_approval_false_when_no_reviews():
    pr = _FakeVerdictPR(reviews=[])

    assert github_client.has_live_greenlight_approval(pr, bot_login="greenlight-app[bot]") is False


def test_has_live_greenlight_approval_matches_login_case_insensitively():
    pr = _FakeVerdictPR(reviews=[_FakeVerdictReview(1, _FakeActor("GreenLight-App[Bot]"), "APPROVED")])

    assert github_client.has_live_greenlight_approval(pr, bot_login="greenlight-app[bot]") is True


def test_has_live_greenlight_approval_skips_null_user_and_empty_login():
    reviews = [
        _FakeVerdictReview(1, None, "APPROVED"),
        _FakeVerdictReview(2, _FakeActor(""), "APPROVED"),
    ]
    pr = _FakeVerdictPR(reviews=reviews)

    # A null-user or empty-login APPROVED review cannot be attributed to greenlight.
    assert github_client.has_live_greenlight_approval(pr, bot_login="greenlight-app[bot]") is False


def test_has_live_greenlight_approval_false_for_commented_and_dismissed():
    reviews = [
        _FakeVerdictReview(1, _FakeActor("greenlight-app[bot]"), "COMMENTED"),
        _FakeVerdictReview(2, _FakeActor("greenlight-app[bot]"), "DISMISSED"),
    ]
    pr = _FakeVerdictPR(reviews=reviews)

    # Only APPROVED is a live approval; a dismissed review is no longer live.
    assert github_client.has_live_greenlight_approval(pr, bot_login="greenlight-app[bot]") is False


def test_has_live_greenlight_approval_true_when_latest_non_commented_approved():
    reviews = [
        _FakeVerdictReview(1, _FakeActor("alice"), "APPROVED"),
        _FakeVerdictReview(2, _FakeActor("greenlight-app[bot]"), "COMMENTED"),
        _FakeVerdictReview(3, _FakeActor("greenlight-app[bot]"), "APPROVED"),
    ]
    pr = _FakeVerdictPR(reviews=reviews)

    assert github_client.has_live_greenlight_approval(pr, bot_login="greenlight-app[bot]") is True


def test_has_live_greenlight_approval_false_when_approved_then_dismissed():
    reviews = [
        _FakeVerdictReview(1, _FakeActor("greenlight-app[bot]"), "APPROVED"),
        _FakeVerdictReview(2, _FakeActor("greenlight-app[bot]"), "DISMISSED"),
    ]
    pr = _FakeVerdictPR(reviews=reviews)

    # trymerge collapses greenlight to its latest non-COMMENTED state (DISMISSED), so it would
    # not count greenlight as an approver; an older APPROVED must not read as a live approval.
    assert github_client.has_live_greenlight_approval(pr, bot_login="greenlight-app[bot]") is False


def test_has_live_greenlight_approval_true_when_dismissed_then_approved():
    reviews = [
        _FakeVerdictReview(1, _FakeActor("greenlight-app[bot]"), "DISMISSED"),
        _FakeVerdictReview(2, _FakeActor("greenlight-app[bot]"), "APPROVED"),
    ]
    pr = _FakeVerdictPR(reviews=reviews)

    assert github_client.has_live_greenlight_approval(pr, bot_login="greenlight-app[bot]") is True


def test_has_live_greenlight_approval_true_when_commented_after_approved():
    reviews = [
        _FakeVerdictReview(1, _FakeActor("greenlight-app[bot]"), "APPROVED"),
        _FakeVerdictReview(2, _FakeActor("greenlight-app[bot]"), "COMMENTED"),
    ]
    pr = _FakeVerdictPR(reviews=reviews)

    assert github_client.has_live_greenlight_approval(pr, bot_login="greenlight-app[bot]") is True


def test_has_live_greenlight_approval_false_when_latest_changes_requested():
    reviews = [
        _FakeVerdictReview(1, _FakeActor("greenlight-app[bot]"), "APPROVED"),
        _FakeVerdictReview(2, _FakeActor("greenlight-app[bot]"), "CHANGES_REQUESTED"),
    ]
    pr = _FakeVerdictPR(reviews=reviews)

    assert github_client.has_live_greenlight_approval(pr, bot_login="greenlight-app[bot]") is False


def test_has_live_greenlight_approval_false_when_only_other_author_approved():
    reviews = [_FakeVerdictReview(1, _FakeActor("alice"), "APPROVED")]
    pr = _FakeVerdictPR(reviews=reviews)

    assert github_client.has_live_greenlight_approval(pr, bot_login="greenlight-app[bot]") is False


def _max_retry(status: int) -> Exception:
    from urllib3.exceptions import MaxRetryError, ResponseError

    return MaxRetryError(
        None,  # type: ignore[arg-type]
        "/repos/x",
        reason=ResponseError(ResponseError.SPECIFIC_ERROR.format(status_code=status)),
    )


def test_is_rate_limit_error_true_for_an_exhausted_429_retry():
    from requests.exceptions import RetryError

    assert github_client.is_rate_limit_error(RetryError(_max_retry(429))) is True
    assert github_client.is_rate_limit_error(_max_retry(429)) is True


def test_is_rate_limit_error_false_for_an_exhausted_retry_of_another_status():
    from requests.exceptions import RetryError
    from urllib3.exceptions import MaxRetryError

    assert github_client.is_rate_limit_error(RetryError(_max_retry(503))) is False
    unrelated = MaxRetryError(None, "/x", reason=OSError("refused"))  # type: ignore[arg-type]
    assert github_client.is_rate_limit_error(unrelated) is False
    assert github_client.is_rate_limit_error(RetryError()) is False


def test_is_rate_limit_error_true_only_for_a_retry_the_rate_limit_latch_stopped():
    from urllib3.exceptions import MaxRetryError

    from greenlight import quota

    def stopped(stop: str) -> MaxRetryError:
        return MaxRetryError(None, "/x", reason=quota.RetryStopped(stop))  # type: ignore[arg-type]

    assert github_client.is_rate_limit_error(RetryError(stopped(quota.RATE_LIMIT))) is True
    assert github_client.is_rate_limit_error(stopped(quota.RATE_LIMIT)) is True
    assert github_client.is_rate_limit_error(RetryError(stopped("past its deadline"))) is False


def test_is_rate_limit_error_classifies_a_real_exhausted_429_from_a_requests_stack():
    import http.server
    import threading

    import requests
    from requests.adapters import HTTPAdapter
    from urllib3.util.retry import Retry

    statuses = iter([429, 429, 503, 503])

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(next(statuses))
            self.end_headers()

        def log_message(self, *_args: object) -> None:
            return None

    server = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    session = requests.Session()
    session.trust_env = False
    retry = Retry(total=1, backoff_factor=0, status_forcelist={429, 503}, raise_on_status=True)
    session.mount("http://", HTTPAdapter(max_retries=retry))
    try:
        outcomes = []
        for _ in range(2):
            with pytest.raises(requests.exceptions.RetryError) as excinfo:
                session.get(f"http://127.0.0.1:{server.server_port}/")
            outcomes.append(github_client.is_rate_limit_error(excinfo.value))
    finally:
        server.shutdown()
        session.close()
    assert outcomes == [True, False]
