"""``greenlight target``: validate the reviewer workflow's dispatch inputs and name what it needs.

The reviewer workflow (``greenlight-pr-review.yml``) runs this before a dispatch input reaches a token
scope, checkout, URL or prompt, and uses only what it prints. The offline checks run in both modes: an
empty ``--repo`` is pytorch/pytorch, any other value must be an ``owner/name`` slug owned by ``pytorch``
and is kept exactly as given; ``--pr`` must be a positive decimal number without leading zeros; the head
SHA must be 40 hex digits and is lowercased.

- ``--strict`` (``announce_start``, ``review``, and ``record`` when neither of them exported a repo) admits
  pytorch/pytorch with no read. Any other repo is read with the job's read-only token
  (``PYTORCH_GREENLIGHT_GITHUB_TOKEN``) and admitted only as the scan would start a review there: its
  GreenLight config gives a served entry whose mode is not ``off``, and GitHub names it exactly as
  given, public, with ``main`` as its default branch (``repo_scan.identity_problem``).
- ``--offline`` (``record``, once ``review`` or else ``announce_start`` exported a repo) makes no read:
  the repo must equal the one that job exported, and ``--drci-poke`` must be its ``true``/``false``, so a
  GitHub outage, or a config switched off since, never stands between a validated review and its
  terminal row or its verdict's dismissal.

On success it writes ``key=value`` lines (repo, owner, name, pr_number, head_sha, checkout, drci_poke)
to ``--github-output`` or stdout. On failure it writes nothing there, one line to stderr (the error's
whitespace collapsed), and exits non-zero. Logging is never configured here: the service's handler
writes to stdout, which the workflow may append to its step outputs.
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from greenlight import github_client, repo_config, repo_scan
from greenlight.constants import TARGET_REPO, validate_head_sha, validate_repo
from greenlight.exit_codes import EXIT_FAILURE, EXIT_OK

if TYPE_CHECKING:
    import argparse
    from collections.abc import Mapping

    from github import Github

PRIMARY_CHECKOUT = "pytorch"
OTHER_CHECKOUT = "target"
ALLOWED_OWNER = "pytorch"
TOKEN_ENV = "PYTORCH_GREENLIGHT_GITHUB_TOKEN"  # noqa: S105

_PR_RE = re.compile(r"[123456789][0123456789]*")
_FLAGS = {"true": True, "false": False}

BuildClient = Callable[[str], "Github"]


@dataclass(frozen=True)
class Target:
    repo: str
    pr_number: str
    head_sha: str
    drci_poke: bool

    def outputs(self) -> str:
        """The ``key=value`` lines the workflow appends to ``$GITHUB_OUTPUT``."""
        owner, name = self.repo.split("/", 1)
        values = {
            "repo": self.repo,
            "owner": owner,
            "name": name,
            "pr_number": self.pr_number,
            "head_sha": self.head_sha,
            "checkout": checkout_dirname(self.repo),
            "drci_poke": "true" if self.drci_poke else "false",
        }
        return "".join(f"{key}={value}\n" for key, value in values.items())


def checkout_dirname(repo: str) -> str:
    """The workspace directory the reviewed repo is checked out into; stage-policy.py's ``checkout-dir``."""
    return PRIMARY_CHECKOUT if repo == TARGET_REPO else OTHER_CHECKOUT


def canonical_repo(repo: str) -> str:
    """The repo a dispatch's ``repo`` input names: empty is pytorch/pytorch, anything else a pytorch slug."""
    if not repo:
        return TARGET_REPO
    owner = validate_repo(repo).split("/", 1)[0]
    if owner != ALLOWED_OWNER:
        raise ValueError(f"repo {repo!r} is not owned by {ALLOWED_OWNER!r}")
    return repo


def _pr_number(pr: str) -> str:
    if not _PR_RE.fullmatch(pr):
        raise ValueError(f"pr must be a positive decimal number without leading zeros, got {pr!r}")
    return pr


def _head_sha(head_sha: str) -> str:
    validate_head_sha(head_sha)
    return head_sha.lower()


def _admitted_drci_poke(client: Github, repo: str) -> bool:
    """Whether Dr. CI renders ``repo``'s status, once ``repo`` passes the scan's admission checks."""
    identity = repo_scan.fetch_identity(client, repo)
    settings = repo_config.read_settings(client, repo)
    entry = settings.entry
    if entry is None or settings.kind == "unreadable":
        raise ValueError(f"repo {repo!r} has no usable GreenLight config ({settings.problem or settings.kind})")
    if not settings.served:
        raise ValueError(f"repo {repo!r} is not served ({settings.problem})")
    if entry.mode == "off":
        raise ValueError(f"repo {repo!r} has mode: off")
    if (problem := repo_scan.identity_problem(entry, identity)) is not None:
        raise ValueError(f"repo {repo!r} cannot be reviewed: {problem}")
    return entry.status_comment == "drci"


def strict(
    repo: str,
    pr: str,
    head_sha: str,
    *,
    env: Mapping[str, str],
    build_client: BuildClient = github_client.build_authz_client,
) -> Target:
    canonical = canonical_repo(repo)
    target = Target(canonical, _pr_number(pr), _head_sha(head_sha), drci_poke=True)
    if repo_config.is_primary(canonical):
        return target
    token = env.get(TOKEN_ENV, "")
    if not token:
        raise ValueError(f"{TOKEN_ENV} is required to admit {canonical!r}")
    client = build_client(token)
    try:
        poke = _admitted_drci_poke(client, canonical)
    finally:
        github_client.close_client(client)
    return Target(target.repo, target.pr_number, target.head_sha, drci_poke=poke)


def offline(repo: str, review_repo: str, drci_poke: str, pr: str, head_sha: str) -> Target:
    canonical = canonical_repo(repo)
    if review_repo != canonical:
        raise ValueError(f"the validated repo {review_repo!r} is not the dispatch's {canonical!r}")
    if drci_poke not in _FLAGS:
        raise ValueError(f"drci_poke must be true or false, got {drci_poke!r}")
    if repo_config.is_primary(canonical) and not _FLAGS[drci_poke]:
        raise ValueError(f"drci_poke must be true for {canonical}")
    return Target(canonical, _pr_number(pr), _head_sha(head_sha), drci_poke=_FLAGS[drci_poke])


def add_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    parser = subparsers.add_parser(
        "target",
        help="validate the reviewer workflow's repo, PR and head SHA and print its step outputs",
        description=(
            "Validate the reviewer workflow's dispatch inputs and write key=value lines for $GITHUB_OUTPUT. "
            f"--repo empty means {TARGET_REPO}; any other value must be a {ALLOWED_OWNER}/<name> slug. "
            f"--strict admits a repo other than {TARGET_REPO} only when, read with {TOKEN_ENV}, its "
            "GreenLight config serves it with a mode other than off and GitHub names it exactly, public, "
            "on main. --offline re-checks, with no read, the --review-repo and --drci-poke an earlier job "
            "(review, else announce_start) exported."
        ),
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--strict", action="store_true", help="validate the dispatch inputs, reading GitHub")
    mode.add_argument("--offline", action="store_true", help="re-check an earlier job's validated outputs with no read")
    parser.add_argument("--repo", required=True, help=f"the dispatch's repo input (empty for {TARGET_REPO})")
    parser.add_argument(
        "--review-repo", default=None, help="--offline: the repo an earlier job (review, else announce_start) exported"
    )
    parser.add_argument("--drci-poke", default=None, help="--offline: the drci_poke that same job exported")
    parser.add_argument("--pr", required=True, help="pull-request number")
    parser.add_argument("--head-sha", required=True, help="head commit SHA the review is pinned to")
    parser.add_argument("--github-output", default=None, help="file to append the outputs to (default: stdout)")


def _target(args: argparse.Namespace, env: Mapping[str, str], build_client: BuildClient) -> Target:
    if args.offline:
        if args.review_repo is None or args.drci_poke is None:
            raise ValueError("--offline requires --review-repo and --drci-poke")
        return offline(args.repo, args.review_repo, args.drci_poke, args.pr, args.head_sha)
    if args.review_repo is not None or args.drci_poke is not None:
        raise ValueError("--review-repo and --drci-poke are only for --offline")
    return strict(args.repo, args.pr, args.head_sha, env=env, build_client=build_client)


def run(
    args: argparse.Namespace,
    *,
    env: Mapping[str, str] | None = None,
    build_client: BuildClient = github_client.build_authz_client,
) -> int:
    try:
        outputs = _target(args, os.environ if env is None else env, build_client).outputs()
        if args.github_output is None:
            sys.stdout.write(outputs)
        else:
            with open(args.github_output, "a", encoding="utf-8") as handle:
                handle.write(outputs)
    except Exception as exc:
        message = " ".join(str(exc).split())
        sys.stderr.write(f"greenlight target: {type(exc).__name__}: {message}\n")
        return EXIT_FAILURE
    return EXIT_OK
