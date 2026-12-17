"""Find the trunk of the GitHub-native stack a PR is in when GitHub's single-PR payload may lack it.

GitHub's REST ``GET /repos/{o}/{r}/pulls/{n}`` stopped returning ``stack`` for some callers, the
GreenLight App among them, with no setting to bring it back; GraphQL's ``PullRequest.stack`` and the
REST list endpoint filtered by head branch still carry it. ``NativeStackResolver`` asks, in order:

1. ``native``: the PR payload's own ``stack`` (no request);
2. ``graphql``: ``repository.pullRequest.stack.baseRefName``;
3. ``head_list``: ``GET /repos/{o}/{r}/pulls?head=<owner>:<ref>&state=all``, the matching item's ``stack``.

Once a fallback finds a trunk, every lookup for ``STICKY_WINDOW_SECONDS`` starts at that fallback,
never trying a better method before the window ends; a GraphQL failure inside a GraphQL window moves
it to ``head_list``. Only a found trunk latches: ``native`` and GraphQL both answer "in no stack" for
a PR in none, so such a PR never moves the mode. With a store (the scan Lambda's DynamoDB table) the
window is shared by every planner and worker, re-read at most every ``recheck_seconds``; without one
it lives in the process. GraphQL failing for any reason falls through to ``head_list``; ``head_list``
failing raises, so every caller keeps treating the PR as undetermined, never as refused.

A ``safety: gate`` repo asks ``NativeStackResolver.gate``, a child with no store whose window lives in
its own memory alone, and whose answers are **confirmed**: "in no stack" counts only when GraphQL's
``stack`` is an explicit null or the head listing lists the PR without a ``stack``; a GraphQL answer
missing ``stack`` and a head listing that does not list the PR raise instead.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from typing import TYPE_CHECKING, Any, Protocol

from greenlight.guards import IterationTimeout
from greenlight.merge_authz import extract_stack_trunk
from greenlight.quota import RateLimitActiveError
from greenlight.scan_store import StackFallbackRecord

if TYPE_CHECKING:
    from collections.abc import Callable

    from greenlight.github_types import _BasedPR
    from greenlight.scan_store import StackFallbackMethod

    ResolveTrunkForPR = Callable[[int], Callable[[_BasedPR], str | None]]

__all__ = ["STICKY_WINDOW_SECONDS", "NativeStackResolver", "StackClient", "StackFallbackStore"]

logger = logging.getLogger(__name__)

STICKY_WINDOW_SECONDS = 3 * 3600.0
_RECHECK_SECONDS = 60.0

_STACK_QUERY = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      stack {
        baseRefName
      }
    }
  }
}
"""


class _StackRequester(Protocol):
    def graphql_query(self, query: str, variables: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]: ...
    def requestJsonAndCheck(
        self, verb: str, url: str, parameters: dict[str, Any] | None = ...
    ) -> tuple[dict[str, Any], Any]: ...


class StackClient(Protocol):
    """Structural GitHub client for the fallbacks; the real ``github.Github`` satisfies it."""

    @property
    def requester(self) -> _StackRequester: ...


class StackFallbackStore(Protocol):
    def load_stack_fallback(self) -> StackFallbackRecord | None: ...
    def save_stack_fallback(self, record: StackFallbackRecord) -> None: ...


def _mapping(value: object, what: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"GraphQL {what} is {type(value).__name__}, not an object")
    return value


def graphql_trunk(client: StackClient, repo: str, number: int, *, confirmed: bool = False) -> str | None:
    """The PR's stack trunk from GraphQL, or None when GraphQL says it is in no stack; raises on anything else.

    ``confirmed`` takes only an explicit ``stack: null`` as "in no stack": an answer without ``stack`` raises.
    """
    owner, _, name = repo.partition("/")
    _headers, response = client.requester.graphql_query(_STACK_QUERY, {"owner": owner, "name": name, "number": number})
    data = _mapping(_mapping(response, "response").get("data"), "data")
    pull = _mapping(_mapping(data.get("repository"), "repository").get("pullRequest"), "pullRequest")
    if confirmed and "stack" not in pull:
        raise ValueError("GraphQL pullRequest carries no stack field")
    stack = pull.get("stack")
    if stack is None:
        return None
    trunk = _mapping(stack, "stack").get("baseRefName")
    if not isinstance(trunk, str):
        raise ValueError(f"GraphQL stack.baseRefName is {type(trunk).__name__}, not a string")
    return trunk


def _head_param(repo: str, raw: object) -> str:
    head = raw.get("head") if isinstance(raw, dict) else None
    head = head if isinstance(head, dict) else {}
    label = head.get("label")
    if isinstance(label, str) and ":" in label:
        return label
    ref = head.get("ref")
    if not isinstance(ref, str) or not ref:
        raise ValueError("the PR payload has no head ref to list by")
    user = head.get("user")
    login = user.get("login") if isinstance(user, dict) else None
    owner = login if isinstance(login, str) and login else repo.partition("/")[0]
    return f"{owner}:{ref}"


def head_list_trunk(
    client: StackClient, repo: str, number: int, pr: _BasedPR, *, confirmed: bool = False
) -> str | None:
    """The PR's stack trunk from the pulls listing filtered by its head branch; raises on a malformed answer.

    ``confirmed`` raises when the listing does not list the PR, or lists it with a ``stack`` that names no trunk; a
    listed item without ``stack``, or with ``stack: null``, is in no stack.
    """
    head = _head_param(repo, pr.raw_data)
    _headers, items = client.requester.requestJsonAndCheck(
        "GET", f"/repos/{repo}/pulls", parameters={"head": head, "state": "all", "per_page": 100}
    )
    if not isinstance(items, list):
        raise ValueError(f"the pulls listing for head {head!r} is {type(items).__name__}, not a list")
    item = next((i for i in items if isinstance(i, dict) and i.get("number") == number), None)
    if item is None and confirmed:
        raise ValueError(f"the pulls listing for head {head!r} does not list PR #{number}")
    trunk = None if item is None else extract_stack_trunk(item)
    if trunk is None and confirmed and item is not None and item.get("stack") is not None:
        raise ValueError(f"the pulls listing for head {head!r} carries a stack without a trunk for PR #{number}")
    if trunk is None:
        logger.warning(
            "PR #%d in %s: the pulls listing for head %r %s; read as in no stack",
            number,
            repo,
            head,
            "does not list it" if item is None else "carries no stack for it",
        )
    return trunk


class NativeStackResolver:
    """The three-method lookup with its sticky window; safe to share between threads.

    ``confirmed`` makes every "in no stack" answer a confirmed one (the module docstring); ``gate`` builds
    such a child for the ``safety: gate`` repos.
    """

    def __init__(
        self,
        store: StackFallbackStore | None = None,
        *,
        clock: Callable[[], float] = time.time,
        window_seconds: float = STICKY_WINDOW_SECONDS,
        recheck_seconds: float = _RECHECK_SECONDS,
        confirmed: bool = False,
    ) -> None:
        self._store = store
        self._clock = clock
        self._window = window_seconds
        self._recheck = recheck_seconds
        self._confirmed = confirmed
        self._lock = threading.Lock()
        self._record: StackFallbackRecord | None = None
        self._read_at = -math.inf
        self._recovered_from = -math.inf
        self._gate: NativeStackResolver | None = None

    @property
    def gate(self) -> NativeStackResolver:
        """The confirmed-answer child for ``safety: gate`` repos, created once: no store, its own window."""
        with self._lock:
            if self._gate is None:
                self._gate = NativeStackResolver(
                    clock=self._clock, window_seconds=self._window, recheck_seconds=self._recheck, confirmed=True
                )
            return self._gate

    def for_pr(self, client: StackClient, repo: str, number: int) -> Callable[[_BasedPR], str | None]:
        """A ``merge_authz`` ``resolve_trunk`` for one read of PR ``number``: it looks up once, then repeats it."""
        found: list[str | None] = []

        def resolve(pr: _BasedPR) -> str | None:
            if not found:
                found.append(self.trunk(client, repo, number, pr))
            return found[0]

        return resolve

    def trunk(self, client: StackClient, repo: str, number: int, pr: _BasedPR) -> str | None:
        """The trunk of the stack PR ``number`` is in, or None when it is in none; raises when no method answers."""
        now = self._clock()
        record = self._current(now)
        if record is not None and record.until > now:
            return self._fallback(client, repo, number, pr, sticky=record.method)
        native = extract_stack_trunk(pr.raw_data)
        if native is not None:
            if record is not None and record.until != self._recovered_from:
                self._recovered_from = record.until
                logger.info("native stack lookup answered again after the %s fallback expired", record.method)
            logger.info("PR #%d in %s: native stack lookup answered %r", number, repo, native)
            return native
        return self._fallback(client, repo, number, pr, sticky=None)

    def _fallback(
        self, client: StackClient, repo: str, number: int, pr: _BasedPR, *, sticky: StackFallbackMethod | None
    ) -> str | None:
        if sticky != "head_list":
            try:
                trunk = graphql_trunk(client, repo, number, confirmed=self._confirmed)
            except (IterationTimeout, RateLimitActiveError):
                raise
            except Exception as exc:
                logger.warning(
                    "PR #%d in %s: GraphQL stack lookup failed; listing by head branch: %s",
                    number,
                    repo,
                    exc,
                    exc_info=True,
                )
            else:
                logger.info("PR #%d in %s: GraphQL stack lookup answered %r", number, repo, trunk)
                if trunk is not None and sticky is None:
                    self._latch("graphql")
                return trunk
        try:
            trunk = head_list_trunk(client, repo, number, pr, confirmed=self._confirmed)
        except (IterationTimeout, RateLimitActiveError):
            raise
        except Exception as exc:
            logger.error("PR #%d in %s: every stack lookup failed: %s", number, repo, exc, exc_info=True)
            raise
        logger.info("PR #%d in %s: head-branch stack lookup answered %r", number, repo, trunk)
        if trunk is not None and sticky != "head_list":
            self._latch("head_list")
        return trunk

    def _current(self, now: float) -> StackFallbackRecord | None:
        store = self._store
        with self._lock:
            due = store is not None and not 0 <= now - self._read_at < self._recheck
            if due:
                self._read_at = now
            local = self._record
        if not due or store is None:
            return local
        try:
            remote = store.load_stack_fallback()
        except Exception:
            logger.error("failed to read the shared native-stack fallback; using this process's", exc_info=True)
            return local
        with self._lock:
            if remote is not None and (self._record is None or remote.until > self._record.until):
                self._record = remote
            return self._record

    def _latch(self, method: StackFallbackMethod) -> None:
        record = StackFallbackRecord(method, self._clock() + self._window)
        with self._lock:
            self._record = record
        logger.warning(
            "native stack lookup switched to the %s fallback until %.0f; better methods are skipped until then",
            method,
            record.until,
        )
        if self._store is None:
            return
        try:
            self._store.save_stack_fallback(record)
        except Exception:
            logger.error("failed to save the shared native-stack fallback %r", record, exc_info=True)
