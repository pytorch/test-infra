"""The per-repo decisions of one scan: its config, the live checks, its eligibility source, its mode.

``scan_repo`` reads the repo's own ``.github/greenlight/config.yml`` fresh every scan: with a
``ScanMemory``, conditionally on the ETag of its last read (``repo_config.read_settings_cached``: an
unchanged file answers 304 and its stored bytes are parsed again), storing the new ETag and bytes back;
for ``--pr``, with no memory, unconditionally (``repo_config.read_settings``). An unreadable file serves
the settings of the repo's last read in its ``ScanMemory``, kept for nothing else. It checks what GitHub
reports for the repo
(the exact canonical name, public, default branch ``main``: ``accepts_base`` judges bases against
``main``, so a repo on another default branch would get no reviews), and then drains it when its mode
is ``off`` or runs ``review.run`` on it otherwise: whole when served, only its safety work when
safety-only. With a ``ScanMemory``, a ``gate`` entry that is not off first runs the approval-backing check
(``backs_approvals``, ``approval_backing``, with the scan's ``stack_resolver``, which the review gets too), its errors
the scan's, and checkpoints the memory after it; an
``active`` one whose check could not read its branch rules, or found GreenLight's gate not enforced, gets only
its safety work (``dispatch_refusal``), the refusal an error. Every other entry forgets the check's memory
(``ScanMemory.clear_backing``). A repo whose settings give no entry (no file, a refused file, an unreadable one), or one
that fails a live check, gets no work at all. Every problem the settings carry fails the scan, after
the work they still allow ran.
"""

from __future__ import annotations

import functools
import logging
import time
from typing import TYPE_CHECKING, Any, NamedTuple, NoReturn, assert_never

from greenlight import approval_backing, drain, github_client, merge_authz, review, writers
from greenlight.constants import BACKING_DEADLINE, REPO_CONFIG_PATH, TARGET_BRANCH, validate_repo
from greenlight.guards import IterationTimeout
from greenlight.repo_config import is_primary, read_settings, read_settings_cached
from greenlight.scan_memory import ScanMemory
from greenlight.snapshot_cache import SnapshotCache

if TYPE_CHECKING:
    from collections.abc import Callable

    from github import Github

    from greenlight.approval_backing import BackingReport
    from greenlight.config import Config
    from greenlight.github_types import IdentityClient
    from greenlight.guards import ScanDeadline
    from greenlight.merge_authz import MergeRulesSnapshot
    from greenlight.repo_config import Eligibility, MinimumRole, RepoEntry, Settings
    from greenlight.review_finish import BuildClient
    from greenlight.stack_lookup import NativeStackResolver

    EligibilityKey = tuple[str, Eligibility, MinimumRole]
    EligibilityCaches = dict[EligibilityKey, SnapshotCache[Github, MergeRulesSnapshot]]

logger = logging.getLogger(__name__)

# An eligibility source may be served stale on a transient failure for this many TTLs; past that the
# repo's scan fails, as it would at once with no snapshot.
_ELIGIBILITY_MAX_STALE_TTLS = 3


class RepoIdentity(NamedTuple):
    full_name: str
    private: bool
    default_branch: str


def fetch_identity(client: IdentityClient, repo: str) -> RepoIdentity:
    """What GitHub reports for ``repo`` (``GET /repos/{repo}``), its canonical name included."""
    _headers, data = client.requester.requestJsonAndCheck("GET", f"/repos/{repo}")
    if not isinstance(data, dict):
        raise ValueError(f"GET /repos/{repo} returned an unexpected shape")
    full_name, private, default_branch = data.get("full_name"), data.get("private"), data.get("default_branch")
    if not isinstance(full_name, str) or not isinstance(private, bool) or not isinstance(default_branch, str):
        raise ValueError(f"GET /repos/{repo} returned an unexpected shape")
    return RepoIdentity(full_name, private, default_branch)


def identity_problem(entry: RepoEntry, identity: RepoIdentity) -> str | None:
    """Why GitHub's report refuses ``entry`` for this scan, or None when it passes every live check."""
    if identity.full_name != entry.repo:
        return f"GitHub names it {identity.full_name!r}; scan it by that exact name"
    if identity.private:
        return "it is private"
    if identity.default_branch != TARGET_BRANCH:
        return f"its default branch is {identity.default_branch!r}, not {TARGET_BRANCH!r}"
    return None


def eligibility_resolver(entry: RepoEntry) -> Callable[[Github], MergeRulesSnapshot]:
    """The fetch of ``entry``'s eligibility source: its merge rules, or its minimum role's holders as one rule."""
    return _resolver((entry.repo, entry.eligibility, entry.minimum_role))


def _resolver(key: EligibilityKey) -> Callable[[Github], MergeRulesSnapshot]:
    repo, eligibility, minimum_role = key
    match eligibility:
        case "write_permission":

            def resolve_writers(client: Github) -> MergeRulesSnapshot:
                return writers.resolve_writers(client, repo, minimum_role=minimum_role)

            resolve_writers.__name__ = f"{minimum_role}-role writers of {repo}"
            return resolve_writers
        case "merge_rules":

            def resolve(client: Github) -> MergeRulesSnapshot:
                return merge_authz.resolve_merge_rules(client, repo)

            resolve.__name__ = f"merge rules of {repo}"
            return resolve
        case _:
            assert_never(eligibility)


def eligibility_client(entry: RepoEntry, token: str) -> Callable[[], Github]:
    """The primary's eligibility reads ride out a short rate limit (``build_authz_client``); others fail fast."""
    if is_primary(entry.repo):
        return lambda: github_client.build_authz_client(token)
    return lambda: github_client.build_client(token)


def eligibility_cache(
    caches: EligibilityCaches, entry: RepoEntry, ttl_seconds: float
) -> SnapshotCache[Github, MergeRulesSnapshot]:
    """``entry``'s cache in ``caches``, made on first use: TTL ``ttl_seconds``, stale for at most three TTLs."""
    return _cache(caches, (entry.repo, entry.eligibility, entry.minimum_role), ttl_seconds)


def _cache(
    caches: EligibilityCaches, key: EligibilityKey, ttl_seconds: float
) -> SnapshotCache[Github, MergeRulesSnapshot]:
    cache = caches.get(key)
    if cache is None:
        cache = SnapshotCache(
            _resolver(key),
            ttl_seconds=ttl_seconds,
            max_stale_seconds=_ELIGIBILITY_MAX_STALE_TTLS * ttl_seconds,
        )
        caches[key] = cache
    return cache


def seed_eligibility(
    caches: EligibilityCaches,
    *,
    repo: str,
    eligibility: Eligibility,
    minimum_role: MinimumRole,
    snapshot: MergeRulesSnapshot,
    fetched_at: float,
    ttl_seconds: float,
) -> None:
    """Hold ``snapshot``, fetched at ``fetched_at``, in the cache ``eligibility_cache`` uses for these fields.

    A cache already holding a snapshot fetched at or after ``fetched_at`` keeps its own.
    """
    cache = _cache(caches, (repo, eligibility, minimum_role), ttl_seconds)
    held = cache.state()
    if held is None or held[1] < fetched_at:
        cache.seed(snapshot, fetched_at)


def _raise(repo: str, errors: list[str]) -> NoReturn:
    raise RuntimeError(f"{repo}: " + "; ".join(errors))


def _raise_any(repo: str, errors: list[str]) -> None:
    if errors:
        _raise(repo, errors)


def backs_approvals(entry: RepoEntry) -> bool:
    """Whether ``entry`` runs the approval-backing check as safety work: a ``gate`` entry that is not off."""
    return entry.safety == "gate" and entry.mode != "off"


def dispatch_refusal(entry: RepoEntry, report: BackingReport | None) -> str | None:
    """Why ``entry`` gets only its safety work this scan, or None.

    Only an ``active`` gate entry is refused: when its backing ``report`` (None: the check did not finish) has no
    rules answer, or says GreenLight's gate is not enforced on it.
    """
    if entry.safety != "gate" or entry.mode != "active":
        return None
    rules = None if report is None else report.rules
    if rules is None:
        return "only the safety work runs this scan: GreenLight's gate rules could not be read"
    if not rules.enforced:
        return (
            f"only the safety work runs this scan: GreenLight's gate is not enforced on {entry.repo}: "
            f"{'; '.join(rules.problems)}"
        )
    return None


def _check_backing(
    config: Config,
    entry: RepoEntry,
    memory: ScanMemory,
    errors: list[str],
    *,
    run_backing: Callable[..., BackingReport],
    deadline: ScanDeadline | None,
    **check_kwargs: Any,
) -> BackingReport | None:
    """Run ``entry``'s approval-backing check, its report's errors added to ``errors``; None when it raised.

    It starts no read ``BACKING_DEADLINE`` from now, nor past ``deadline``'s eligibility cutoff (None: no soft
    deadline), on that deadline's clock.
    """
    monotonic = time.monotonic if deadline is None else deadline.monotonic
    limit = monotonic() + BACKING_DEADLINE.total_seconds()
    if deadline is not None:
        limit = min(limit, deadline.authority_at)
    try:
        report = run_backing(config, entry=entry, memory=memory, deadline=limit, monotonic=monotonic, **check_kwargs)
    except IterationTimeout:
        raise
    except Exception as exc:
        logger.error("%s: the approval-backing check failed: %s", entry.repo, exc, exc_info=True)
        errors.append(f"the approval-backing check failed: {exc}")
        return None
    errors.extend(report.errors)
    return report


def _read_settings(client: Github, repo: str, memory: ScanMemory | None) -> Settings:
    """``repo``'s settings; with ``memory``, read on its cached ETag and bytes. The new ones are stored back,
    and the settings too unless unreadable."""
    if memory is None:
        return read_settings(client, repo)
    read = read_settings_cached(
        client,
        repo,
        last=memory.last_settings,
        cached_etag=memory.last_settings_etag,
        cached_raw=memory.last_settings_raw,
    )
    memory.last_settings_etag, memory.last_settings_raw = read.etag, read.raw
    if read.settings.kind != "unreadable":
        memory.last_settings = read.settings
    return read.settings


def scan_repo(
    config: Config,
    *,
    repo: str,
    eligibility_caches: EligibilityCaches,
    memories: dict[str, ScanMemory] | None,
    pr: int | None = None,
    bot_login: str = "",
    build_github: BuildClient = github_client.build_client,
    get_identity: Callable[[Github, str], RepoIdentity] = fetch_identity,
    run_review: Callable[..., None] = review.run,
    run_drain: Callable[..., drain.DrainReport] = drain.drain,
    run_backing: Callable[..., BackingReport] = approval_backing.check,
    build_eligibility_github: Callable[[str], Github] | None = None,
    on_memory_checkpoint: Callable[[ScanMemory], None] | None = None,
    deadline: ScanDeadline | None = None,
    on_eligibility_checkpoint: Callable[[], None] | None = None,
    stack_resolver: NativeStackResolver | None = None,
    **review_kwargs: Any,
) -> None:
    """Scan ``repo`` once as its config says.

    ``memories`` is None for ``--pr``; ``review_kwargs`` go to ``review.run``. ``build_eligibility_github``,
    when given, builds every eligibility refresh's client from the token, the primary's included; without it
    ``eligibility_client`` picks. ``on_memory_checkpoint`` gets the memory once a drain it held is cleared,
    and after an approval-backing check, before any review: what it raises stops the scan. ``deadline`` is the
    scan's soft deadline, handed to the review and the drain and bounding the backing check (None: no deadline).
    ``on_eligibility_checkpoint`` is called each time the review has resolved its eligibility snapshot, so the
    caller can persist a refreshed one early. ``stack_resolver`` looks up native stacks for both the backing
    check and the review.
    """
    validate_repo(repo)
    token = config.github_token
    if not token:
        raise ValueError("PYTORCH_GREENLIGHT_GITHUB_TOKEN is required to query GitHub")
    memory = None if memories is None else memories.setdefault(repo, ScanMemory())
    client = build_github(token)
    try:
        settings = _read_settings(client, repo, memory)
        if settings.entry is None:
            if settings.problem is None:
                raise RuntimeError(f"{repo} has no GreenLight config at {REPO_CONFIG_PATH}")
            _raise(repo, [settings.problem])
        entry = settings.entry
        problem = identity_problem(entry, get_identity(client, repo))
    finally:
        github_client.close_client(client)
    errors: list[str] = [] if settings.problem is None else [settings.problem]
    if problem is not None:
        errors.append(f"refused for this scan: {problem}")
        _raise(repo, errors)
    if entry.mode == "off":
        if memory is None:
            logger.warning("%s is off: --pr reviews nothing", repo)
        else:
            memory.clear_backing()
            report = run_drain(
                config, repo=repo, memory=memory, bot_login=bot_login, build_github=build_github, deadline=deadline
            )
            if report.failed:
                errors.append(f"the drain failed on {len(report.failed)} PR(s): {list(report.failed)}")
        _raise_any(repo, errors)
        return
    if memory is not None:
        drained = memory.has_drain()
        memory.clear_drain()
        if drained and on_memory_checkpoint is not None:
            on_memory_checkpoint(memory)
    optional = settings.served
    if memory is not None and backs_approvals(entry):
        backing = _check_backing(
            config,
            entry,
            memory,
            errors,
            run_backing=run_backing,
            deadline=deadline,
            bot_login=bot_login,
            build_github=build_github,
            stack_resolver=stack_resolver,
        )
        if on_memory_checkpoint is not None:
            on_memory_checkpoint(memory)
        if (refusal := dispatch_refusal(entry, backing)) is not None:
            logger.error("%s: %s", repo, refusal)
            errors.append(refusal)
            optional = False
    elif memory is not None:
        memory.clear_backing()
    cache = eligibility_cache(eligibility_caches, entry, config.merge_rules_ttl_seconds)
    if build_eligibility_github is None:
        build_eligibility_client = eligibility_client(entry, token)
    else:
        build_eligibility_client = functools.partial(build_eligibility_github, token)

    def resolve_merge_rules() -> MergeRulesSnapshot:
        snapshot = cache.snapshot(build_eligibility_client)
        if on_eligibility_checkpoint is not None:
            on_eligibility_checkpoint()
        return snapshot

    run_review(
        config,
        entry=entry,
        optional=optional,
        pr=pr,
        bot_login=bot_login,
        build_github=build_github,
        resolve_merge_rules=resolve_merge_rules,
        memory=memory,
        deadline=deadline,
        stack_resolver=stack_resolver,
        **review_kwargs,
    )
    _raise_any(repo, errors)
