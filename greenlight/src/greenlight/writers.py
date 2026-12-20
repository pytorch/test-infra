"""Resolve write_permission eligibility: who holds a repo's minimum role, as one synthetic merge rule.

The minimum role is ``write`` (push access) or ``maintain`` (the maintain or admin role), per the repo's
``minimum_role``. ``resolve_writers`` feeds the scan (``repo_scan``): every collaborator with that role,
of any affiliation, User accounts only, compiled into one valid catch-all rule (``**``, ``covers_all``),
so the evaluation cohort, the fingerprint's comment filter, the "a human already decided" skip,
``cohort.assess_rules`` and ``cohort.assess_coverage`` (without reading PR files) treat it as they treat
merge_rules.yaml. ``author_holds_role`` answers the record job's question for one author with one live
read.
"""

from __future__ import annotations

import urllib.parse
from typing import TYPE_CHECKING, Any, Protocol, assert_never

from greenlight import cohort, constants, github_types, merge_authz

if TYPE_CHECKING:
    from collections.abc import Iterable

    from greenlight.repo_config import MinimumRole

    class _Collaborator(Protocol):
        @property
        def login(self) -> str: ...
        @property
        def type(self) -> str: ...

    class _WritersRepo(Protocol):
        def get_collaborators(self, affiliation: str = ..., permission: str = ...) -> Iterable[_Collaborator]: ...


__all__ = ["REPO_ROLE_RULE", "WritersClient", "author_holds_role", "holds_write", "resolve_writers"]

_USER_TYPE = "User"
REPO_ROLE_RULE = "repo role"

# The legacy ``permission`` field of GET /repos/{repo}/collaborators/{user}/permission, which maps
# maintain to write and triage to read.
_WRITE_PERMISSIONS = frozenset({"admin", "write"})
_MAINTAIN_ROLE_NAMES = frozenset({"maintain", "admin"})


class WritersClient(github_types.IdentityClient, Protocol):
    """Structural GitHub client for write_permission eligibility; the real ``github.Github`` satisfies it."""

    def get_repo(self, full_name_or_id: str) -> _WritersRepo: ...


def _role_rule(logins: frozenset[str]) -> merge_authz.MergeRule:
    return merge_authz.compile_rule(REPO_ROLE_RULE, ("**",), logins)


def _listed_permission(minimum_role: MinimumRole) -> str:
    """The collaborators listing's ``permission`` filter for ``minimum_role``: it returns that role and above."""
    match minimum_role:
        case "write":
            return "push"
        case "maintain":
            return "maintain"
        case _:
            assert_never(minimum_role)


def resolve_writers(client: WritersClient, repo: str, *, minimum_role: MinimumRole) -> merge_authz.MergeRulesSnapshot:
    """Every User account holding ``minimum_role`` on ``repo``, as one rule naming them in GitHub's exact case.

    Raises ``ValueError`` on an empty result, as ``merge_authz.resolve_merge_rules`` does on an empty
    union: an empty allowlist would silently blank every comment from the fingerprint.
    """
    constants.validate_repo(repo)
    permission = _listed_permission(minimum_role)
    collaborators = client.get_repo(repo).get_collaborators(affiliation="all", permission=permission)
    logins = frozenset(user.login for user in collaborators if user.type == _USER_TYPE and user.login)
    if not logins:
        raise ValueError(f"resolved no User account with {permission} access to {repo}")
    return merge_authz.MergeRulesSnapshot(
        authorized=frozenset(login.lower() for login in logins), rules=(_role_rule(logins),)
    )


def _permission_url(repo: str, author: str) -> str:
    if author in {".", ".."}:
        raise ValueError(f"invalid GitHub login: {author!r}")
    encoded = urllib.parse.quote(author, safe="")
    return f"/repos/{repo}/collaborators/{encoded}/permission"


def _fetch_permission(client: WritersClient, repo: str, author: str) -> dict[str, Any]:
    url = _permission_url(repo, author)
    _headers, data = client.requester.requestJsonAndCheck("GET", url)
    if not isinstance(data, dict):
        raise ValueError(f"GET {url} returned an unexpected shape")
    return data


def _holds_write(body: dict[str, Any], repo: str, author: str) -> bool:
    if isinstance(permission := body.get("permission"), str):
        return permission in _WRITE_PERMISSIONS
    raise ValueError(f"GET {_permission_url(repo, author)} returned an unexpected shape")


def _holds_maintain(body: dict[str, Any], repo: str, author: str) -> bool:
    """Whether a permission response shows the maintain or admin role.

    The legacy ``permission`` field reports maintain as write, so it cannot tell the two apart; GitHub's
    schema marks ``user.permissions`` optional, so ``role_name`` answers when it is absent. Raises
    ``ValueError`` on a response with neither.
    """
    user = body.get("user")
    permissions = user.get("permissions") if isinstance(user, dict) else None
    if isinstance(permissions, dict) and isinstance(maintain := permissions.get("maintain"), bool):
        return maintain
    if isinstance(role_name := body.get("role_name"), str):
        return role_name in _MAINTAIN_ROLE_NAMES
    raise ValueError(f"GET {_permission_url(repo, author)} returned an unexpected shape")


def _holds(client: WritersClient, repo: str, author: str, minimum_role: MinimumRole) -> bool:
    match minimum_role:
        case "write":
            check = _holds_write
        case "maintain":
            check = _holds_maintain
        case _:
            assert_never(minimum_role)
    body = _fetch_permission(client, repo, author)
    return check(body, repo, author)


def holds_write(client: WritersClient, repo: str, login: str) -> bool:
    """Whether ``login`` holds write access (write, maintain or admin) on ``repo`` now: one permission read."""
    return _holds(client, repo, login, "write")


def author_holds_role(
    client: WritersClient, repo: str, author: str | None, author_type: str | None, *, minimum_role: MinimumRole
) -> cohort.Eligibility:
    """Whether ``author``, a User account, holds ``minimum_role`` on ``repo`` now: a rule naming only them, or None.

    One read, of the author's permission; ``cohort.assess_rules`` then applies the bot and greenlight
    exclusions. The reason names no rule or team, only the role it requires.
    """
    constants.validate_repo(repo)
    if not author:
        return cohort.Eligibility(None, "no author")
    if author_type != _USER_TYPE:
        return cohort.Eligibility(None, f"account type {author_type!r} is not {_USER_TYPE!r}")
    if not _holds(client, repo, author, minimum_role):
        return cohort.Eligibility(None, f"no {minimum_role} permission")
    return cohort.assess_rules(author, (_role_rule(frozenset({author})),))
