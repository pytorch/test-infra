from __future__ import annotations

import json
import logging

from utils import demotion, jwt_helper
from utils.config import get_config
from utils.misc import HTTPException, JSON_HEADERS, parse_lambda_event

from . import callback_handler, cleanup_handler, release_dispatch_handler


logging.getLogger().setLevel(logging.INFO)
logger = logging.getLogger(__name__)

_RELEASE_DISPATCH_PATH = "/github/release-dispatch"
_ROUTES = frozenset({"/github/callback", _RELEASE_DISPATCH_PATH})


def lambda_handler(event, context):
    # EventBridge scheduled events trigger zombie-job cleanup.
    if event.get("source") == "crcr.sweeper":
        config = get_config()
        result = cleanup_handler.handle(config)
        try:
            demotion.reconcile(config)
        except Exception:
            logger.exception("demotion reconcile failed")
        return {
            "statusCode": 200,
            "headers": JSON_HEADERS,
            "body": json.dumps(result),
        }

    method, path, body_bytes, headers = parse_lambda_event(event)

    logger.info("request method=%s path=%s", method, path)

    if method != "POST" or path not in _ROUTES:
        if path in _ROUTES:
            return {
                "statusCode": 405,
                "headers": JSON_HEADERS,
                "body": json.dumps({"detail": "Method not allowed"}),
            }
        return {
            "statusCode": 404,
            "headers": JSON_HEADERS,
            "body": json.dumps({"detail": "Not found"}),
        }

    try:
        config = get_config()
        body = json.loads(body_bytes) if body_bytes else {}

        # Load external CI provider repo mappings (Buildkite, etc.) so
        # verify_oidc_token can resolve non-GitHub OIDC tokens.  Cached
        # in Redis; no-op when CI_PROVIDERS_URL is not configured.
        jwt_helper.load_ci_providers(config)

        oidc_claims = jwt_helper.verify_oidc_token(headers.get("authorization", ""))
        if path == _RELEASE_DISPATCH_PATH:
            # Not a callback: a workflow of this repo asking for a release run.
            result = release_dispatch_handler.handle(config, oidc_claims, body)
            return {
                "statusCode": 200,
                "headers": JSON_HEADERS,
                "body": json.dumps(result),
            }

        # The repo whose rows this callback may touch: the OIDC repository,
        # or for a late report from a configured delegate, the repo it reports for.
        verified_repo = jwt_helper.resolve_reporting_repo(
            oidc_claims, body.get("event_type", "")
        )

        result = callback_handler.handle(config, body, verified_repo)
        return {"statusCode": 200, "headers": JSON_HEADERS, "body": json.dumps(result)}

    except json.JSONDecodeError:
        logger.exception("Invalid JSON body")
        return {
            "statusCode": 400,
            "headers": JSON_HEADERS,
            "body": json.dumps({"detail": "Invalid JSON body"}),
        }
    except HTTPException as exc:
        logger.exception(exc.detail)
        return {
            "statusCode": exc.status_code,
            "headers": {**JSON_HEADERS, **exc.headers},
            "body": json.dumps({"detail": exc.detail}),
        }
    except Exception:
        logger.exception("Internal server error")
        return {
            "statusCode": 500,
            "headers": JSON_HEADERS,
            "body": json.dumps({"detail": "Internal server error"}),
        }
