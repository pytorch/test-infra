"""Authorize workflows asking the relay to dispatch a release."""

import logging

from utils import jwt_helper, release_dispatch
from utils.config import RelayConfig
from utils.misc import HTTPException


logger = logging.getLogger(__name__)


def handle(config: RelayConfig, claims: dict, body: dict) -> dict:
    if not jwt_helper.is_release_dispatcher(claims):
        logger.warning(
            "release dispatch refused repository=%s job_workflow_ref=%s",
            claims.get("repository"),
            claims.get("job_workflow_ref"),
        )
        raise HTTPException(403, "this workflow may not dispatch release runs")
    return release_dispatch.dispatch(config, body.get("tag"))
