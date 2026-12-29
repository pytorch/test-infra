#!/usr/bin/env python3
"""
Ask the downstream repos that opted in to CRCR release runs (`release` in their allowlist
events) to run their CI against the newest release candidate of pytorch/pytorch.

The candidate is the highest v<version>-rc<N> tag of the newest release in flight that
has no GA tag. Nothing is sent until its binary builds have all succeeded. The tag goes
to the relay with a GitHub OIDC token (see the README of aws/lambda/cross_repo_ci_relay).
Run daily, a candidate is sent again until the next one or GA is tagged: the test index
is updated hourly, so the downstream checks the wheel it installed.

Only the standard library and PyYAML (through the portal config) are needed.
"""

import argparse
import json
import os
import sys
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from dev_discuss_scan import github_get, releases_in_flight  # noqa: E402
from nightly_scan import DOCKER_WORKFLOW, latest_rc, rc_runs  # noqa: E402


UPSTREAM = "pytorch/pytorch"
# The relay's Lambda function URL, as the cross-repo-ci-relay-callback action has it.
RELAY_URL = (
    "https://gwuj7w5coh4y4l66urspge6mnm0pwaxq.lambda-url.us-east-1.on.aws"
    "/github/release-dispatch"
)
AUDIENCE = "pytorch-cross-repo-ci-relay"
ATTEMPTS = 4


def newest_candidate() -> Optional[Tuple[str, str]]:
    """The newest candidate of a release in flight that has no GA tag."""
    for version in releases_in_flight():
        found = latest_rc(UPSTREAM, version)
        if (
            found
            and github_get(f"repos/{UPSTREAM}/git/ref/tags/v{version}", allow_404=True)
            is None
        ):
            _, tag, sha = found
            return tag, sha
    return None


def builds_not_ready(tag: str, sha: str) -> Optional[str]:
    """Why the tag is not sent yet, or None when its binary builds have all succeeded.

    A failed build may leave the previous candidate's wheel on the test index. The docker
    images are not needed downstream."""
    runs = [
        run for run in rc_runs(UPSTREAM, tag, sha) if run["path"] != DOCKER_WORKFLOW
    ]
    if not runs or any(run["status"] != "completed" for run in runs):
        return f"The binary builds of {tag} have not all finished: nothing sent."
    failed = [run for run in runs if run["conclusion"] != "success"]
    if failed:
        lines = "".join(
            f"\n- {run['name']}: {run['conclusion']} {run['html_url']}"
            for run in failed
        )
        return f"Some binary builds of {tag} did not succeed: nothing sent.{lines}"
    return None


def request(req: Request, what: str) -> Any:
    """The JSON answer to a request; a 5xx or a network error is retried."""
    for attempt in range(ATTEMPTS):
        try:
            with urlopen(req, timeout=120) as data:
                return json.load(data)
        except HTTPError as err:
            detail = err.read().decode(errors="replace")
            if err.code < 500 or attempt == ATTEMPTS - 1:
                raise RuntimeError(f"{what}: HTTP {err.code}: {detail}") from err
            wait = int(err.headers.get("Retry-After") or 2**attempt)
        except URLError as err:
            if attempt == ATTEMPTS - 1:
                raise RuntimeError(f"{what}: {err}") from err
            wait = 2**attempt
        time.sleep(wait)


def oidc_token() -> str:
    """The OIDC token of this job, for the relay."""
    url = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_URL")
    bearer = os.environ.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN")
    if not url or not bearer:
        raise RuntimeError(
            "no OIDC token to ask for: the job needs `permissions: id-token: write`"
        )
    return request(
        Request(
            f"{url}&audience={AUDIENCE}", headers={"Authorization": f"Bearer {bearer}"}
        ),
        "OIDC token",
    )["value"]


def send(tag: str, relay_url: str) -> Dict[str, Any]:
    """Ask the relay to send the run against the tag; its answer."""
    return request(
        Request(
            relay_url,
            data=json.dumps({"tag": tag}).encode(),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {oidc_token()}",
            },
            method="POST",
        ),
        "relay",
    )


def log(message: str) -> None:
    """Print the message, and add it to the run summary if there is one."""
    print(message)
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a") as summary:
            summary.write(message + "\n\n")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--tag",
        help="send this tag (a v<version>-rc<N> tag or a release tag) instead of the "
        "newest candidate, without waiting for its builds",
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="only say what would be sent"
    )
    parser.add_argument("--relay-url", default=os.environ.get("RELAY_URL", RELAY_URL))
    args = parser.parse_args(argv)

    tag = args.tag
    if not tag:
        found = newest_candidate()
        if found is None:
            log("No release in flight has a release candidate tag yet: nothing sent.")
            return 0
        tag, sha = found
        reason = builds_not_ready(tag, sha)
        if reason:
            log(reason)
            return 0
    if args.dry_run:
        print(f"Would send {tag} to {args.relay_url}")
        return 0

    answer = send(tag, args.relay_url)
    dispatched = [d["repo"] for d in answer.get("dispatched", [])]
    failed = answer.get("failed", [])
    repos = "".join(f"\n- {repo}" for repo in dispatched)
    log(f"{tag} ({answer.get('sha')}): sent to {len(dispatched)} repos{repos}")
    if not dispatched:
        log("No repo has opted in to release runs.")
    for item in failed:
        print(f"::error::{item['repo']}: {item['error']}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
