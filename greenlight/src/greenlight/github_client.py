"""GitHub pull-request access for the greenlight service.

Builds the GitHub clients, reads the PR-fingerprint inputs, and performs the verdict write
actions: post an approving review, comment, and dismiss greenlight's own prior approvals.
"""

from __future__ import annotations

import contextlib
import logging
import re
from typing import TYPE_CHECKING

from greenlight import constants
from greenlight.pr_hash import HumanEvent, PRFingerprint, compute_pr_hash, is_bot, is_bot_command
from greenlight.review_gate import ReviewSkip, human_review_skip_reason

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Mapping

    from github import Github
    from urllib3.util.retry import Retry

    from greenlight.github_types import (
        ScanClient,
        VerdictClient,
        VerdictPR,
        _FingerprintPR,
        _PRActor,
        _PRComment,
        _PRReview,
        _VerdictReview,
    )
    from greenlight.quota import RequestMeter

logger = logging.getLogger(__name__)


# Pin the request timeout so a future PyGithub default change can't let
# worst-case pagination outlast the per-iteration runtime watchdog.
_GITHUB_TIMEOUT_SECONDS: int = 15

_SERVER_ERROR_STATUSES: frozenset[int] = frozenset(range(500, 600))

_GITHUB_RETRY_TOTAL: int = 2
_GITHUB_RETRY_BACKOFF_FACTOR: float = 0.5
_GITHUB_RETRY_BACKOFF_MAX_SECONDS: float = 5.0

_GITHUB_AUTHZ_RETRY_TOTAL: int = 2
_GITHUB_AUTHZ_RETRY_BACKOFF_FACTOR: float = 0.5
_GITHUB_AUTHZ_RETRY_BACKOFF_MAX_SECONDS: float = 5.0
_GITHUB_AUTHZ_RETRY_AFTER_MAX_SECONDS: int = 60
_GITHUB_AUTHZ_RETRY_STATUSES: frozenset[int] = _SERVER_ERROR_STATUSES | frozenset({429})


def _build_retry() -> Retry:
    # Not PyGithub's default GithubRetry: it force-lists 403 and sleeps in-call until the
    # rate-limit reset, which would stall a fingerprint worker past the per-iteration runtime
    # budget. A plain urllib3 Retry with a 5xx-only forcelist lets a rate limit raise at once.
    from urllib3.util.retry import Retry

    return Retry(
        total=_GITHUB_RETRY_TOTAL,
        backoff_factor=_GITHUB_RETRY_BACKOFF_FACTOR,
        backoff_max=_GITHUB_RETRY_BACKOFF_MAX_SECONDS,
        status_forcelist=_SERVER_ERROR_STATUSES,
        allowed_methods=frozenset({"GET", "HEAD", "PUT", "DELETE"}),
        respect_retry_after_header=False,
        raise_on_status=True,
    )


def _build_authz_retry() -> Retry:
    # Serves the scan's merge-rules refresh (merge_rules.yaml + team expansion) and the verdict's
    # eligibility check (merge rules, the PR): a handful of reads whose failure can cost a
    # whole pass or verdict, so a 429 is waited out rather than raised as the scan's fail-fast retry does.
    # respect_retry_after_header honors a 429/5xx Retry-After capped at retry_after_max: at worst
    # total x cap (<=120s), inside the scan's runtime budget, on the SIGALRM-interruptible main
    # thread. 403 is excluded so a permission denial is never retried; exhausted retries propagate:
    # the scan fails closed (a bounded-stale cached snapshot, else re-raise), the verdict writes no row.
    from urllib3.util.retry import Retry

    return Retry(
        total=_GITHUB_AUTHZ_RETRY_TOTAL,
        backoff_factor=_GITHUB_AUTHZ_RETRY_BACKOFF_FACTOR,
        backoff_max=_GITHUB_AUTHZ_RETRY_BACKOFF_MAX_SECONDS,
        status_forcelist=_GITHUB_AUTHZ_RETRY_STATUSES,
        allowed_methods=frozenset({"GET", "HEAD"}),
        respect_retry_after_header=True,
        retry_after_max=_GITHUB_AUTHZ_RETRY_AFTER_MAX_SECONDS,
        raise_on_status=True,
    )


def build_client(
    token: str,
    *,
    seconds_between_requests: float = 0.25,
    retry: Retry | None = None,
    meter: RequestMeter | None = None,
) -> Github:
    from github import Auth, Github  # lazy: keeps this module importable without the dep

    # Pin PyGithub's 0.25s default pacing explicitly (cf. _GITHUB_TIMEOUT_SECONDS) so a library
    # default change can't silently alter our request rate; the fingerprint fan-out passes a
    # slower value to bound its aggregate rate. retry defaults to the fail-fast scan policy; the
    # authz client passes the patient policy via build_authz_client. A meter counts and stops the
    # client's requests and retries (``quota``).
    base_retry = _build_retry() if retry is None else retry
    return Github(
        auth=Auth.Token(token) if meter is None else meter.auth(token),
        per_page=100,
        timeout=_GITHUB_TIMEOUT_SECONDS,
        retry=base_retry if meter is None else meter.retry(base_retry),
        lazy=True,
        seconds_between_requests=seconds_between_requests,
    )


def build_authz_client(token: str, *, meter: RequestMeter | None = None) -> Github:
    # Rides out a short secondary rate limit for the scan's merge-rules refresh and the verdict's
    # eligibility check; every other client keeps build_client's fail-fast retry. See _build_authz_retry.
    return build_client(token, retry=_build_authz_retry(), meter=meter)


def close_client(client: object) -> None:
    close = getattr(client, "close", None)
    if callable(close):
        try:
            close()
        except Exception:
            logger.warning("failed to close GitHub client", exc_info=True)


@contextlib.contextmanager
def dispatch_client(
    client: Github, token: str, dispatch_token: str, build: Callable[[str], Github]
) -> Iterator[Github]:
    """``client`` (on ``token``) when ``dispatch_token`` is that token, else one ``build`` makes, closed on exit."""
    other = None if dispatch_token == token else build(dispatch_token)
    try:
        yield client if other is None else other
    finally:
        if other is not None:
            close_client(other)


def _is_rate_limit_retry(exc: BaseException) -> bool:
    # requests wraps urllib3's MaxRetryError in a RetryError; its reason names a 429 once the patient authz
    # client's retries run out (it force-lists 429), or is the RetryStopped of a metered retry a latch ended.
    from requests.exceptions import RetryError
    from urllib3.exceptions import MaxRetryError, ResponseError

    from greenlight.quota import RetryStopped

    if isinstance(exc, RetryError) and exc.args:
        exc = exc.args[0]
    if not isinstance(exc, MaxRetryError):
        return False
    reason = exc.reason
    if isinstance(reason, RetryStopped):
        return reason.rate_limit
    return isinstance(reason, ResponseError) and str(reason) == ResponseError.SPECIFIC_ERROR.format(status_code=429)


def is_rate_limit_status(status: int | None, headers: Mapping[str, str] | None) -> bool:
    """True when a response's status and headers are GitHub's rate limit: a 429, or a 403 carrying
    ``Retry-After`` or ``x-ratelimit-remaining: 0`` (header names matched in lower case)."""
    if status == 429:
        return True
    # PyGithub only maps a 403 to RateLimitExceededException when the body matches one of a few
    # literal message strings, so a rate-limit 403 whose wording drifts arrives as a bare
    # GithubException; key off the rate-limit headers GitHub sends with it instead of the message.
    if status == 403:
        found = headers or {}
        return "retry-after" in found or found.get("x-ratelimit-remaining") == "0"
    return False


def is_rate_limit_error(exc: BaseException) -> bool:
    # GitHub delivers a rate limit as 403 (usually -> RateLimitExceededException) or 429 (-> base
    # GithubException); 429 must stay off _build_retry's forcelist or it surfaces as a RetryError.
    from github import GithubException, RateLimitExceededException

    if isinstance(exc, RateLimitExceededException) or _is_rate_limit_retry(exc):
        return True
    if not isinstance(exc, GithubException):
        return False
    return is_rate_limit_status(getattr(exc, "status", None), getattr(exc, "headers", None))


def _actor_login(
    user: _PRActor | None, self_login: str | None, authorized_logins: frozenset[str] | None = None
) -> str | None:
    """Return the login to attribute an event to, or None if the actor is excluded.

    Excludes ghost/deleted actors (``user`` or its login missing), bots, and the
    greenlight account itself (``self_login``). The falsy-login guard runs before the
    ``self_login`` comparison so a null login never reaches ``.lower()``.

    When ``authorized_logins`` is given, an actor outside that (lowercased) set is also
    excluded, so only merge-authorized humans feed the fingerprint. ``None`` applies no
    such filter and keeps every non-bot, non-self human.
    """
    if user is None:
        return None
    login = user.login
    if is_bot(login, user.type):
        return None
    if not login:
        return None
    if self_login is not None and login.lower() == self_login.lower():
        return None
    if authorized_logins is not None and login.lower() not in authorized_logins:
        return None
    return login


def _fingerprint_events(
    events: Iterable[_PRComment | _PRReview],
    self_login: str | None,
    authorized_logins: frozenset[str] | None,
) -> Iterator[HumanEvent]:
    """Yield a ``HumanEvent`` for each event passing BOTH fingerprint filters.

    Shared across all three sources so every source filters identically: an event is kept only
    when ``_actor_login`` attributes it (non-ghost, non-bot, non-self, authorized) AND its body
    is not a bot command (``is_bot_command``), so a trusted author's ``@pytorchbot merge`` never
    enters the fingerprint.
    """
    for event in events:
        if _actor_login(event.user, self_login, authorized_logins) is None:
            continue
        if is_bot_command(event.body):
            continue
        yield HumanEvent(id=event.id, body=event.body)


def build_pr_fingerprint(
    pr: _FingerprintPR,
    *,
    reviews: Iterable[_PRReview],
    self_login: str | None = None,
    authorized_logins: frozenset[str] | None = None,
) -> PRFingerprint:
    """Build the deterministic fingerprint for a PR.

    ``reviews`` is the caller-materialized ``pr.get_reviews()`` list, threaded in so the
    reviews are fetched exactly once per fingerprint; issue comments and review comments are
    still fetched here.

    ``self_login`` MUST be exactly the greenlight bot account and identical on the
    writer and the verifier: the login passed here has its own events dropped, so a
    human login would exclude that human's reviews and open an approval-bypass.

    ``authorized_logins`` restricts the events to comments from that merge-authorized set
    (see ``merge_authz``); ``None`` keeps every non-bot, non-self human. The writer and
    the verifier MUST pass the identically-resolved set or their digests diverge.

    Coverage: the fingerprint covers ``head_sha`` and the ``id`` and ``body`` of
    non-bot, non-self human events (issue comments, review comments, and reviews),
    EXCLUDING any whose body is a bot command (contains a bot-command @-mention such as
    ``@pytorchbot merge``; see ``is_bot_command``). It also deliberately EXCLUDES the
    changed files, event kind/author/state/timestamp, and the PR title/body.
    """
    human_events: list[HumanEvent] = []
    human_events.extend(_fingerprint_events(pr.get_issue_comments(), self_login, authorized_logins))
    human_events.extend(_fingerprint_events(pr.get_review_comments(), self_login, authorized_logins))
    human_events.extend(_fingerprint_events(reviews, self_login, authorized_logins))

    return PRFingerprint(
        head_sha=pr.head.sha,
        human_events=tuple(human_events),
    )


def fingerprint_pr(
    client: ScanClient,
    repo: str,
    pr_number: int,
    *,
    authorized_logins: frozenset[str] | None = None,
    allow_skip: bool = False,
    skip_on_approval: bool = False,
) -> tuple[str, str] | ReviewSkip:
    """Return the PR's ``(head_sha, eval_hash)``, or a ``ReviewSkip`` when it is human-decided.

    Reviews are materialized once. When ``allow_skip`` is set and a human has already
    decided the PR (``human_review_skip_reason``), that ``ReviewSkip`` is returned before
    reading ``head_sha`` or fetching comments -- so a skip costs only the one reviews call.
    Otherwise the full fingerprint is built (issue comments, review comments, and the same
    reviews list), costing ~3 paginated calls. ``authorized_logins`` is the merge-authorized
    filter threaded into both the skip check and ``build_pr_fingerprint``.
    """
    pr = client.get_repo(repo).get_pull(pr_number)
    reviews = list(pr.get_reviews())
    if allow_skip:
        skip = human_review_skip_reason(reviews, authorized_logins or frozenset(), skip_on_approval=skip_on_approval)
        if skip is not None:
            return skip
    head_sha = pr.head.sha
    eval_hash = compute_pr_hash(build_pr_fingerprint(pr, reviews=reviews, authorized_logins=authorized_logins))
    constants.validate_eval_hash(eval_hash)
    return head_sha, eval_hash


REVIEW_EVENT_APPROVE = "APPROVE"
REVIEW_EVENT_REQUEST_CHANGES = "REQUEST_CHANGES"
REVIEW_EVENT_COMMENT = "COMMENT"
_REVIEW_EVENTS: frozenset[str] = frozenset({REVIEW_EVENT_APPROVE, REVIEW_EVENT_REQUEST_CHANGES, REVIEW_EVENT_COMMENT})
_REVIEW_STATE_APPROVED = "APPROVED"
_REVIEW_STATE_COMMENTED = "COMMENTED"


def get_pr(client: VerdictClient, repo: str, number: int) -> VerdictPR:
    return client.get_repo(repo).get_pull(number)


def post_review(pr: VerdictPR, *, event: str, body: str) -> None:
    if event not in _REVIEW_EVENTS:
        raise ValueError(f"unsupported review event {event!r}; expected one of {sorted(_REVIEW_EVENTS)}")
    pr.create_review(body=body, event=event)


_RUN_MARKER_RE = re.compile(r"<!-- greenlight-run: (\d+) -->")
# The run stamp lives in the header we fully control, above the <details> block that holds the
# untrusted (only defanged) model message; parsing stops there so a message cannot spoof a stamp.
_COMMENT_HEADER_END = "<details>"


def format_run_marker(run_id: int) -> str:
    return f"<!-- greenlight-run: {run_id} -->"


def parse_run_marker(body: str) -> int | None:
    header = body.split(_COMMENT_HEADER_END, 1)[0]
    match = _RUN_MARKER_RE.search(header)
    return int(match.group(1)) if match else None


def upsert_issue_comment(
    pr: VerdictPR, *, marker: str, body: str, author_login: str, run_id: int | None = None
) -> None:
    """Edit greenlight's own ``marker``-bearing comment in place, or create it if none exists.

    The author filter restricts edits to a comment authored by ``author_login`` so a copied
    ``marker`` in a third party's comment cannot hijack the canonical verdict comment.

    When ``run_id`` is given and the existing comment carries a strictly newer run's stamp, the
    edit is skipped: a superseded run must never regress the live run's comment.
    """
    if not author_login:
        raise ValueError("upsert_issue_comment requires a non-empty author_login")
    target = author_login.lower()
    for comment in pr.get_issue_comments():
        if marker not in comment.body:
            continue
        user = comment.user
        if user is None or not user.login or user.login.lower() != target:
            continue
        if run_id is not None:
            existing = parse_run_marker(comment.body)
            if existing is not None and existing > run_id:
                return
        comment.edit(body)
        return
    pr.create_issue_comment(body)


def _iter_greenlight_reviews(pr: VerdictPR, bot_login: str) -> Iterator[_VerdictReview]:
    """Yield every review authored by ``bot_login`` (any state) -- greenlight's own reviews.

    The login is passed in (the greenlight App's ``<slug>[bot]`` account) since an App token
    cannot call ``get_user``. Null-user and empty-login reviews are skipped; match is case-insensitive.
    """
    target = bot_login.lower()
    for review in pr.get_reviews():
        user = review.user
        if user is not None and user.login and user.login.lower() == target:
            yield review


def has_live_greenlight_approval(pr: VerdictPR, *, bot_login: str) -> bool:
    """Return True iff greenlight's latest non-COMMENTED review on ``pr`` is APPROVED.

    Mirrors trymerge's approver rule (latest non-COMMENTED state per login wins), so a stale
    APPROVED behind a newer DISMISSED never reads as approved. Assumes ``get_reviews()`` is oldest-first.
    """
    states = [r.state for r in _iter_greenlight_reviews(pr, bot_login) if r.state != _REVIEW_STATE_COMMENTED]
    return bool(states) and states[-1] == _REVIEW_STATE_APPROVED


def dismiss_prior_greenlight_approvals(pr: VerdictPR, *, bot_login: str, message: str) -> list[int]:
    """Dismiss every prior APPROVED review authored by ``bot_login`` (see ``_iter_greenlight_reviews``)."""
    dismissed: list[int] = []
    for review in _iter_greenlight_reviews(pr, bot_login):
        if review.state == _REVIEW_STATE_APPROVED:
            review.dismiss(message)
            dismissed.append(review.id)
    return dismissed
