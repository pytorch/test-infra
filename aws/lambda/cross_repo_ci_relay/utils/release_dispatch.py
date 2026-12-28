"""Dispatch verified release tags to opted-in downstream repositories."""

from __future__ import annotations

import logging
import re
from concurrent.futures import as_completed, ThreadPoolExecutor
from urllib.parse import quote
from uuid import uuid4

from utils import gh_helper, jwt_helper, redis_helper, release_tag
from utils.allowlist import AllowlistLevel, CrcrEvent, load_allowlist
from utils.config import RelayConfig
from utils.misc import HTTPException


logger = logging.getLogger(__name__)

EVENT_TYPE = "release"
# The wheel indexes of a candidate and of a release; the downstream adds e.g. /cpu.
TEST_INDEX = "https://download.pytorch.org/whl/test"
RELEASE_INDEX = "https://download.pytorch.org/whl"
_CLAIM_TTL = 600
_SENT_TTL = 90 * 24 * 60 * 60
_MARK_SENT = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    redis.call('SET', KEYS[1], 'sent', 'EX', ARGV[2])
    return 1
end
return 0
"""
_RELEASE_CLAIM = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('DEL', KEYS[1])
end
return 0
"""


def _targets(config: RelayConfig) -> list[str]:
    """The repos that opted in to release runs, in either allowlist layout."""
    allowlist = load_allowlist(config)
    # The independent Release roster is introduced by the allowlist migration.
    if hasattr(allowlist, "get_release_repos"):
        return sorted(allowlist.get_release_repos())
    repos, _ = allowlist.get_repos_at_or_above_level(AllowlistLevel.L2)
    return sorted(
        repo for repo in repos if CrcrEvent.RELEASE in allowlist.get_repo_events(repo)
    )


def _dispatch_one(
    config: RelayConfig, downstream_repo: str, client_payload: dict
) -> None:
    token = gh_helper.get_repo_access_token(
        config.github_app_id, config.github_app_private_key, downstream_repo
    )
    gh_helper.create_repository_dispatch(
        token=token,
        repo_full_name=downstream_repo,
        event_type=EVENT_TYPE,
        client_payload=client_payload,
    )


def _dispatch_tag_once(
    config: RelayConfig, repo: str, client_payload: dict
) -> bool:
    """Suppress repeated delivery of the same tag and commit to a repository."""
    client = redis_helper.create_client(config)
    tag = quote(client_payload["release_tag"], safe="")
    sha = client_payload["delivery_id"]
    key = f"crcr:release-tag:{tag}:{sha}:{quote(repo.lower(), safe='')}"
    claim = uuid4().hex
    if not client.set(key, claim, nx=True, ex=_CLAIM_TTL):
        if client.get(key) == "sent":
            return False
        raise RuntimeError("release dispatch is already in progress")
    try:
        _dispatch_one(config, repo, client_payload)
    except Exception:
        try:
            client.eval(_RELEASE_CLAIM, 1, key, claim)
        except Exception:
            logger.exception("could not release tag dispatch claim repo=%s", repo)
        raise
    if not client.eval(_MARK_SENT, 1, key, claim, _SENT_TTL):
        raise RuntimeError("release dispatch claim expired before it could be recorded")
    return True


def tag_targets(config: RelayConfig) -> set[str]:
    """Source-building repositories that requested dispatch on tag creation."""
    raw = jwt_helper.get_ci_providers(config)
    if raw is None:
        raise RuntimeError("CI provider configuration is required for tag dispatch")
    providers = raw.get("providers") or {}
    if not isinstance(providers, dict):
        raise RuntimeError("CI provider configuration providers must be a mapping")
    github = providers.get("github") or {}
    if not isinstance(github, dict):
        raise RuntimeError("CI provider configuration github must be a mapping")
    targets = github.get("release_tag_targets", [])
    if not isinstance(targets, list) or not all(
        isinstance(repo, str)
        and re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo)
        for repo in targets
    ):
        raise RuntimeError("release_tag_targets must be a list of owner/repo names")
    return {repo.lower() for repo in targets}


def dispatch(
    config: RelayConfig,
    tag: object,
    *,
    target_repos: set[str] | None = None,
    expected_sha: str | None = None,
    deduplicate: bool = False,
) -> dict:
    """Dispatch a verified release to all opted-in targets, or an allowed subset."""
    release = release_tag.parse(tag)
    if release is None:
        raise HTTPException(
            400,
            f"release dispatch rejected: tag must be vX.Y.Z-rcN or vX.Y.Z, got {tag!r}",
        )
    commit = release_tag.commit_of(config, tag)
    if commit is None:
        raise HTTPException(
            400, f"release dispatch rejected: {config.upstream_repo} has no tag {tag}"
        )
    if expected_sha is not None and commit.lower() != expected_sha.lower():
        raise HTTPException(409, f"release tag {tag} changed since the push event")

    targets = _targets(config)
    if target_repos is not None:
        targets = [repo for repo in targets if repo.lower() in target_repos]
    if not targets:
        logger.info("release dispatch tag=%s: no repo opted in, nothing sent", tag)
        return {"ok": True, "tag": tag, "sha": commit, "dispatched": [], "failed": []}

    # ``payload`` has the shape of a self-report.
    client_payload = {
        "event_type": EVENT_TYPE,
        "delivery_id": commit,
        "release_tag": tag,
        "release": release["release"],
        "index_base_url": TEST_INDEX if release["rc"] else RELEASE_INDEX,
        "payload": {
            "repository": {"full_name": config.upstream_repo},
            "head_sha": commit,
        },
    }

    dispatched: list[dict] = []
    failed: list[dict] = []
    already_dispatched: list[dict] = []
    with ThreadPoolExecutor(
        max_workers=min(len(targets), config.max_dispatch_workers)
    ) as pool:
        future_to_repo = {}
        for repo in targets:
            if deduplicate:
                future = pool.submit(_dispatch_tag_once, config, repo, client_payload)
            else:
                future = pool.submit(_dispatch_one, config, repo, client_payload)
            future_to_repo[future] = repo
        for future in as_completed(future_to_repo):
            repo = future_to_repo[future]
            try:
                if future.result() is False:
                    already_dispatched.append({"repo": repo})
                else:
                    dispatched.append({"repo": repo})
            except Exception as exc:
                logger.exception("release dispatch failed tag=%s repo=%s", tag, repo)
                failed.append({"repo": repo, "error": f"GitHub dispatch failed: {exc}"})
    dispatched.sort(key=lambda d: d["repo"])
    failed.sort(key=lambda d: d["repo"])
    already_dispatched.sort(key=lambda d: d["repo"])

    logger.info(
        "release dispatch tag=%s sha=%s dispatched=%d failed=%d",
        tag,
        commit,
        len(dispatched),
        len(failed),
    )
    if failed and not dispatched and not already_dispatched:
        raise HTTPException(
            502,
            {"message": "No downstream dispatch succeeded", "failed": failed},
        )
    result = {
        "ok": True,
        "tag": tag,
        "sha": commit,
        "dispatched": dispatched,
        "failed": failed,
    }
    if deduplicate:
        result["already_dispatched"] = already_dispatched
    return result
