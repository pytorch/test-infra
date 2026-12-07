"""Send a release run to the downstream repos that opted in.

A workflow of pytorch/test-infra names the tag of the newest release candidate. The
relay checks the tag on the upstream repo and sends each repo a ``release``
``repository_dispatch`` with the tag, its commit and the index of its wheels. Nothing
is stored, so a repo that does not report back is not tracked.
"""

from __future__ import annotations

import logging
from concurrent.futures import as_completed, ThreadPoolExecutor

from utils import gh_helper, jwt_helper, release_tag
from utils.allowlist import AllowlistLevel, CrcrEvent, load_allowlist
from utils.config import RelayConfig
from utils.misc import HTTPException


logger = logging.getLogger(__name__)

EVENT_TYPE = "release"
# The wheel indexes of a candidate and of a release; the downstream adds e.g. /cpu.
TEST_INDEX = "https://download.pytorch.org/whl/test"
RELEASE_INDEX = "https://download.pytorch.org/whl"


def _targets(config: RelayConfig) -> list[str]:
    """The repos at L2 or above that opted in to release runs."""
    allowlist = load_allowlist(config)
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


def handle(config: RelayConfig, claims: dict, body: dict) -> dict:
    """Dispatch the run against ``body["tag"]``; ``claims`` are the caller's OIDC claims.

    The repos that could not be reached are listed under ``failed``; if none could, 502.
    """
    if not jwt_helper.is_release_dispatcher(claims):
        logger.warning(
            "release dispatch refused repository=%s job_workflow_ref=%s",
            claims.get("repository"),
            claims.get("job_workflow_ref"),
        )
        raise HTTPException(403, "this workflow may not dispatch release runs")

    tag = body.get("tag")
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

    targets = _targets(config)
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
    with ThreadPoolExecutor(
        max_workers=min(len(targets), config.max_dispatch_workers)
    ) as pool:
        future_to_repo = {
            pool.submit(_dispatch_one, config, repo, client_payload): repo
            for repo in targets
        }
        for future in as_completed(future_to_repo):
            repo = future_to_repo[future]
            try:
                future.result()
                dispatched.append({"repo": repo})
            except Exception as exc:
                logger.exception("release dispatch failed tag=%s repo=%s", tag, repo)
                failed.append({"repo": repo, "error": f"GitHub dispatch failed: {exc}"})
    dispatched.sort(key=lambda d: d["repo"])
    failed.sort(key=lambda d: d["repo"])

    logger.info(
        "release dispatch tag=%s sha=%s dispatched=%d failed=%d",
        tag,
        commit,
        len(dispatched),
        len(failed),
    )
    if failed and not dispatched:
        raise HTTPException(
            502,
            {"message": "No downstream dispatch succeeded", "failed": failed},
        )
    return {
        "ok": True,
        "tag": tag,
        "sha": commit,
        "dispatched": dispatched,
        "failed": failed,
    }
