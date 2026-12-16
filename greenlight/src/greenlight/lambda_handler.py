"""AWS Lambda entry point for the greenlight review scan: a planner tick, then one worker per repo.

The scheduled event runs the planner: it reads the configured repos (``discovery``) and invokes this
function asynchronously, once per free worker slot, with ``{"greenlight_worker": true, "repo": ...}``
for the repos with no held lease, least recently started first. Every repo, pytorch/pytorch included,
takes the same worker path: take the repo's lease, mint an App installation token scoped to the repo
and the reviewer workflow's repo, and run one scan as ``greenlight review --ref main --max N`` would,
its scan memory and eligibility snapshot kept in the DynamoDB state table. Leases, not reserved
concurrency, keep two workers off one repo; a rate limit one worker sees latches all (``quota``).
A worker reads the invocation's remaining time from the Lambda context: its lease lasts that long
plus a margin, and its scan runs under a cooperative soft deadline (``guards.ScanDeadline``) built
from it, checkpointing its state along the way, so a slow tick still saves its progress and
dispatches before the function timeout kills it. The in-process hang guards are disabled here
(their hard watchdog force-exits via ``os._exit``, which is wrong under the Lambda runtime).
"""

from __future__ import annotations

import base64
import functools
import json
import logging
import math
import os
import time
import uuid
from typing import TYPE_CHECKING, NamedTuple

from greenlight import discovery, github_client, lambda_state, repo_scan, runner
from greenlight.config import Config
from greenlight.constants import BOT_LOGIN_SUFFIX, DEFAULT_TIMEOUT_MINUTES, DISPATCH_REPO, is_app_login, validate_repo
from greenlight.guards import ScanDeadline
from greenlight.log import configure_logging
from greenlight.quota import QuotaGuard
from greenlight.scan_memory import ScanMemory
from greenlight.scan_store import AWS_REGION, DynamoScanStore
from greenlight.stack_lookup import NativeStackResolver

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from github import GithubIntegration

    from greenlight.scan_store import ScanStore

logger = logging.getLogger(__name__)

# Least-privilege scope for the installation token: only the repos and permissions the scan
# needs, even though the App itself holds broader org-level grants. pull_requests is write, not
# read: the scan revokes greenlight's own approval on a reverted or ineligible PR and writes greenlight's
# GL/* labels, whose issue-label endpoints GitHub's App-permission table lists under pull_requests: write.
# Keep in sync with the actions/create-github-app-token scope in .github/workflows/greenlight-review.yml.
_TOKEN_PERMISSIONS = {"actions": "write", "pull_requests": "write", "contents": "read", "members": "read"}
_DISCOVERY_PERMISSIONS = {"contents": "read"}

# A dispatch costs 3-8s of serial main-thread work inside a tick bounded by the function timeout: an
# uncapped scan against the full evaluation cohort would run out of clock mid-pass. Deferring is
# free -- no state row is written for a deferred PR, so the next tick that lists it re-evaluates
# and dispatches it -- while overrunning the timeout kills the scan after arbitrary partial work.
_DEFAULT_MAX_DISPATCHES_PER_SCAN = 30
_MAX_DISPATCHES_ENV = "PYTORCH_GREENLIGHT_MAX_DISPATCHES_PER_SCAN"
_STATE_TABLE_ENV = "PYTORCH_GREENLIGHT_STATE_TABLE"
_MAX_WORKERS_ENV = "PYTORCH_GREENLIGHT_MAX_WORKERS"
_DEFAULT_MAX_WORKERS = 8
_DISCOVERY_TTL_ENV = "PYTORCH_GREENLIGHT_DISCOVERY_TTL_SECONDS"
_DEFAULT_DISCOVERY_TTL = 600.0
_WORKER_FLAG = "greenlight_worker"
_DISPATCH_REF = "main"

# A worker's lease lasts the invocation's remaining time plus this margin, so it outlives the worker
# holding it; a context with no usable remaining time gets the fixed lease instead.
_LEASE_MARGIN_SECONDS = 30.0
_LEASE_SECONDS = 330.0

_BOT_LOGINS: dict[str, str] = {}


class _Env(NamedTuple):
    secret_store_name: str
    app_id: str
    installation_id: int
    max_dispatches: int
    state_table: str
    max_workers: int
    discovery_ttl_seconds: float


def _require_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise ValueError(f"{name} is required for the greenlight Lambda handler")
    return value


def _require_key(mapping: dict[str, str], key: str, source: str) -> str:
    if key not in mapping:
        raise ValueError(f"{source} is missing required key {key!r}")
    return mapping[key]


def _number_from_env[N: (int, float)](
    name: str, default: N, parse: Callable[[str], N], valid: Callable[[N], bool], rule: str
) -> N:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = parse(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be {rule}, got {raw!r}") from exc
    if not (math.isfinite(value) and valid(value)):
        raise ValueError(f"{name} must be {rule}, got {raw!r}")
    return value


def _require_clickhouse_host() -> None:
    if not (os.environ.get("CLICKHOUSE_HOST") or os.environ.get("CLICKHOUSE_ENDPOINT")):
        raise ValueError("CLICKHOUSE_HOST or CLICKHOUSE_ENDPOINT is required for the greenlight Lambda handler")


def _env() -> _Env:
    secret_store_name = _require_env("SECRET_STORE_NAME")
    app_id = _require_env("GITHUB_APP_ID")
    installation_id = int(_require_env("GITHUB_INSTALLATION_ID"))
    _require_env("CLICKHOUSE_USERNAME")
    _require_clickhouse_host()
    # Zero is a deliberate pause switch: the scan still lists, still revokes its approval on a
    # reverted or ineligible PR and still writes GL/* labels, it just fingerprints and dispatches
    # nothing. A negative magnitude means the same thing once the scan clamps it, so it can only be
    # a typo -- and one whose symptom is a silent stall. "-0" is not that typo and is accepted: it
    # parses to zero because it is zero.
    max_dispatches = _number_from_env(
        _MAX_DISPATCHES_ENV, _DEFAULT_MAX_DISPATCHES_PER_SCAN, int, lambda n: n >= 0, "a non-negative integer"
    )
    max_workers = _number_from_env(_MAX_WORKERS_ENV, _DEFAULT_MAX_WORKERS, int, lambda n: n >= 1, "an integer >= 1")
    discovery_ttl = _number_from_env(
        _DISCOVERY_TTL_ENV, _DEFAULT_DISCOVERY_TTL, float, lambda t: t > 0, "a positive number"
    )
    state_table = _require_env(_STATE_TABLE_ENV)
    return _Env(secret_store_name, app_id, installation_id, max_dispatches, state_table, max_workers, discovery_ttl)


def _load_secret(secret_store_name: str) -> dict[str, str]:
    import boto3  # lazy: keeps this module importable without the AWS SDK

    client = boto3.client("secretsmanager", region_name=AWS_REGION)
    response = client.get_secret_value(SecretId=secret_store_name)
    secret: dict[str, str] = json.loads(response["SecretString"])
    return secret


def _github_integration(app_id: str, secret: dict[str, str], source: str) -> GithubIntegration:
    import github  # lazy: keeps this module importable without PyGithub

    pem = base64.b64decode(_require_key(secret, "GITHUB_APP_SECRET", source)).decode("utf-8")
    return github.GithubIntegration(auth=github.Auth.AppAuth(app_id, pem))


def _mint_installation_token(
    integration: GithubIntegration,
    installation_id: int,
    permissions: dict[str, str],
    repositories: list[str] | None,
) -> str:
    # PyGithub 2.9.1's GithubIntegration.get_access_token sends only ``permissions`` and cannot
    # scope ``repositories``; the token is minted through the integration's public requester
    # (its documented escape hatch for endpoints PyGithub does not model) so both are applied.
    body: dict[str, object] = {"permissions": permissions}
    if repositories is not None:
        body["repositories"] = repositories
    _, data = integration.requester.requestJsonAndCheck(
        "POST", f"/app/installations/{installation_id}/access_tokens", input=body
    )
    return _require_key(data, "token", "installation token response")


def _resolve_bot_login(integration: GithubIntegration) -> str:
    """Return the App's own ``<slug>[bot]`` account login, read from ``GET /app``.

    The scan matches greenlight's own approving reviews by this login before revoking them on a
    reverted PR, so a wrong or empty one would dismiss nothing while reporting success. Anything
    that is not ``<slug>[bot]`` raises here rather than reaching the scan.
    """
    slug = integration.get_app().slug
    # PyGithub annotates GithubApp.slug as str but returns None when the response omits it (the
    # unset attribute's .value), and interpolating that yields the App-shaped literal "None[bot]".
    login = f"{slug}{BOT_LOGIN_SUFFIX}" if slug else ""
    if not is_app_login(login):
        raise ValueError(f"GET /app returned an unusable app slug {slug!r} for the greenlight bot login")
    return login


def _bot_login(app_id: str, integration: GithubIntegration) -> str:
    login = _BOT_LOGINS.get(app_id)
    if login is None:
        login = _BOT_LOGINS[app_id] = _resolve_bot_login(integration)
    return login


def token_repositories(repo: str) -> list[str]:
    """The repo names a worker's token for ``repo`` is scoped to: ``repo`` and the reviewer workflow's repo.

    One App installation covers one owner, so a repo under another owner than ``DISPATCH_REPO`` raises.
    """
    owner, name = validate_repo(repo).split("/", 1)
    dispatch_owner, dispatch_name = DISPATCH_REPO.split("/", 1)
    if owner != dispatch_owner:
        raise ValueError(f"{repo} is not under {dispatch_owner!r}, the owner of {DISPATCH_REPO}'s App installation")
    return sorted({name, dispatch_name})


def _run_with_cleanup(action: Callable[[], None], cleanup: Callable[[], None], what: str) -> None:
    """Run ``action``, then ``cleanup``: a failing ``cleanup`` is only logged when ``action`` failed first."""
    try:
        action()
    except BaseException:
        try:
            cleanup()
        except Exception:
            logger.error("Failed to %s after the scan failed", what, exc_info=True)
        raise
    cleanup()


def _latched(store: ScanStore, now: float, what: str) -> bool:
    until = store.tripped_until()
    if until > now:
        logger.warning("GitHub rate limit latched until %.0f; skipping %s", until, what)
        return True
    return False


def _run_planner(env: _Env) -> dict[str, object]:
    function_name = _require_env("AWS_LAMBDA_FUNCTION_NAME")
    store = DynamoScanStore(env.state_table)
    if _latched(store, time.time(), "this tick's plan"):
        return {"status": "rate_limited"}

    def mint_token() -> str:
        source = f"secret {env.secret_store_name!r}"
        integration = _github_integration(env.app_id, _load_secret(env.secret_store_name), source)
        return _mint_installation_token(integration, env.installation_id, _DISCOVERY_PERMISSIONS, None)

    guard, ttl = QuotaGuard(store), env.discovery_ttl_seconds
    try:
        repos = discovery.discover_configured_repos(
            store, mint_token=mint_token, guard=guard, now=time.time(), ttl_seconds=ttl
        )
    except Exception as exc:
        if not github_client.is_rate_limit_error(exc):
            raise
        logger.warning("Discovering the configured repos hit the GitHub rate limit; skipping this tick", exc_info=True)
        return {"status": "rate_limited"}
    leases = store.leases(repos)
    now = time.time()
    active = sorted(repo for repo, lease in leases.items() if lease.expires_at > now)
    free = max(0, env.max_workers - len(active))
    candidates = sorted(
        (repo for repo in repos if repo not in active),
        key=lambda repo: (leases[repo].last_started if repo in leases else 0.0, repo),
    )
    chosen, deferred = candidates[:free], candidates[free:]
    invoked: list[str] = []
    if chosen:
        import boto3  # lazy: keeps this module importable without the AWS SDK

        client = boto3.client("lambda", region_name=AWS_REGION)
        for repo in chosen:
            payload = json.dumps({_WORKER_FLAG: True, "repo": repo})
            try:
                client.invoke(FunctionName=function_name, InvocationType="Event", Payload=payload)
            except Exception:
                logger.error("Failed to invoke the worker for %s", repo, exc_info=True)
            else:
                invoked.append(repo)
    logger.info("Planned %s: active %s, invoked %s, deferred %s", list(repos), active, invoked, deferred)
    if failed := [repo for repo in chosen if repo not in invoked]:
        raise RuntimeError(f"Failed to invoke the worker for {failed}; invoked {invoked}")
    return {"status": "ok", "invoked": invoked}


def _remaining_seconds(context: object) -> float | None:
    """The invocation's remaining time, in seconds, from the Lambda context; None when it gives no usable one."""
    remaining = getattr(context, "get_remaining_time_in_millis", None)
    if not callable(remaining):
        return None
    millis = remaining()
    if isinstance(millis, bool) or not isinstance(millis, int | float) or not 0 <= millis < math.inf:
        return None
    return millis / 1000.0


def _scan(
    env: _Env, store: ScanStore, repo: str, repositories: list[str], now: float, deadline: ScanDeadline | None
) -> None:
    source = f"secret {env.secret_store_name!r}"
    secret = _load_secret(env.secret_store_name)
    os.environ["CLICKHOUSE_PASSWORD"] = _require_key(secret, "CLICKHOUSE_PASSWORD", source)
    integration = _github_integration(env.app_id, secret, source)
    token = _mint_installation_token(integration, env.installation_id, _TOKEN_PERMISSIONS, repositories)
    os.environ["PYTORCH_GREENLIGHT_GITHUB_TOKEN"] = token
    bot_login = os.environ["BOT_LOGIN"] = _bot_login(env.app_id, integration)
    # The soft deadline and the function timeout bound the tick; a zero max-runtime disables both the
    # SIGALRM soft timeout and the hard watchdog (whose os._exit would abort the runtime uncleanly).
    os.environ["PYTORCH_GREENLIGHT_MAX_RUNTIME_SECONDS"] = "0"
    config = Config.from_env()
    data = store.load_memory(repo, now=now)
    memory = ScanMemory() if data is None else ScanMemory.from_bytes(data)
    caches: repo_scan.EligibilityCaches = {}
    saved_eligibility_at = lambda_state.seed_eligibility(store, caches, repo, config.merge_rules_ttl_seconds, now)
    saved_memory: bytes | None = None

    def save_memory(target: ScanMemory, mark_full_tick_at: datetime | None = None) -> None:
        nonlocal saved_memory
        data = lambda_state.serialize_memory(repo, target, mark_full_tick_at=mark_full_tick_at)
        if data != saved_memory:
            store.save_memory(repo, data, now=time.time())
            saved_memory = data

    def save_eligibility() -> None:
        nonlocal saved_eligibility_at
        saved_eligibility_at = lambda_state.save_eligibility(store, repo, caches, saved_eligibility_at)

    def on_eligibility_checkpoint() -> None:
        try:
            save_eligibility()
        except Exception:
            logger.warning("Failed to checkpoint the eligibility snapshot of %s", repo, exc_info=True)

    def on_progress_checkpoint(target: ScanMemory, /, *, mark_full_tick_at: datetime | None = None) -> None:
        if deadline is not None and deadline.dispatch_expired():
            return
        try:
            save_memory(target, mark_full_tick_at)
        except Exception:
            logger.warning("Failed to checkpoint the scan memory of %s", repo, exc_info=True)

    guard = QuotaGuard(store)
    run = functools.partial(
        repo_scan.scan_repo,
        repo=repo,
        eligibility_caches=caches,
        memories={repo: memory},
        pr=None,
        max_dispatches=env.max_dispatches,
        ref=_DISPATCH_REF,
        timeout_minutes=DEFAULT_TIMEOUT_MINUTES,
        force=False,
        requester=None,
        allow_untrusted_author=False,
        bot_login=bot_login,
        build_github=guard.build_client,
        build_eligibility_github=guard.build_client,
        on_memory_checkpoint=save_memory,
        stack_resolver=NativeStackResolver(store),
        deadline=deadline,
        on_eligibility_checkpoint=on_eligibility_checkpoint,
        on_progress_checkpoint=on_progress_checkpoint,
    )

    def save_state() -> None:
        save_memory(memory)
        save_eligibility()

    _run_with_cleanup(lambda: runner.execute_once(config, run), save_state, f"save the scan state of {repo}")


def _run_worker(env: _Env, repo: object, context: object) -> dict[str, object]:
    if not isinstance(repo, str):
        raise ValueError(f"a worker event needs a string repo, got {repo!r}")
    repositories = token_repositories(repo)
    store = DynamoScanStore(env.state_table)
    if _latched(store, time.time(), f"the scan of {repo}"):
        return {"status": "rate_limited", "repo": repo}
    owner = uuid.uuid4().hex
    now, mono_now, remaining = time.time(), time.monotonic(), _remaining_seconds(context)
    if remaining is None:
        fallback = "The Lambda context gives no usable remaining time: %s runs on a %.0fs lease with no soft deadline"
        logger.warning(fallback, repo, _LEASE_SECONDS)
        duration, deadline = _LEASE_SECONDS, None
    else:
        duration, deadline = remaining + _LEASE_MARGIN_SECONDS, ScanDeadline.from_remaining(remaining, start=mono_now)
    if not store.acquire_lease(repo, owner, now=now, duration=duration):
        logger.info("%s is leased by another worker; skipping", repo)
        return {"status": "leased", "repo": repo}
    _run_with_cleanup(
        lambda: _scan(env, store, repo, repositories, now, deadline),
        lambda: store.release_lease(repo, owner),
        f"release the lease on {repo}",
    )
    return {"status": "ok", "repo": repo}


def handler(event: dict[str, object], context: object) -> dict[str, object]:
    env = _env()
    configure_logging(Config.from_env().log_level)
    if event.get(_WORKER_FLAG) is True:
        return _run_worker(env, event.get("repo"), context)
    return _run_planner(env)
