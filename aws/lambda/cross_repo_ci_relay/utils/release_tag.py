"""The release tags of the upstream repo: ``v2.16.0-rc9``, or the release's own ``v2.16.0``."""

from __future__ import annotations

import logging
import re

from . import gh_helper
from .config import RelayConfig
from .misc import HTTPException


logger = logging.getLogger(__name__)

_RELEASE_TAG = re.compile(r"v(\d+\.\d+\.\d+)(?:-rc(\d+))?", re.ASCII)


def parse(tag: object) -> dict[str, str] | None:
    """The ``release`` (``2.16.0``) and ``rc`` (``rc9``, "" for the release's own tag)
    a tag name stands for, or None when it is not a release tag."""
    match = _RELEASE_TAG.fullmatch(tag) if isinstance(tag, str) else None
    if match is None:
        return None
    release, rc = match.groups()
    return {"release": release, "rc": "" if rc is None else f"rc{int(rc)}"}


def commit_of(config: RelayConfig, tag: str) -> str | None:
    """The commit ``tag`` points at upstream, or None; a retryable 503 if GitHub fails."""
    try:
        token = gh_helper.get_repo_access_token(
            config.github_app_id,
            config.github_app_private_key,
            config.upstream_repo,
        )
        return gh_helper.get_tag_commit(
            token=token, repo_full_name=config.upstream_repo, tag=tag
        )
    except Exception as exc:
        logger.exception("could not look up release tag=%s", tag)
        raise HTTPException(
            503,
            "could not check the release tag: try again later",
            headers={"Retry-After": "60"},
        ) from exc
