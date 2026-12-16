"""Offline GitHub fakes for the record job's eligibility check, shared by its tests and the verdict's."""

from __future__ import annotations

import textwrap
from collections.abc import Callable, Sequence
from types import SimpleNamespace

from greenlight import constants

REVIEWED = "b" * 40
DOCS_FILES = ["docs/index.md"]
_MERGE_RULES = textwrap.dedent(
    """
    - name: Superusers
      patterns: ["*"]
      approved_by: [CatchAll]
    - name: Docs Maintainers
      patterns: ["docs/**"]
      approved_by: [Scoped, pytorch/doc-writers]
    - name: Tools Maintainers
      patterns: ["tools/**"]
      approved_by: [Scoped]
    - name: Broken
      patterns: ["docs/{a,b}/**"]
      approved_by: [OnlyBroken]
    """
)


def permission_data(*, permission: str = "write", maintain: bool = False) -> dict[str, object]:
    """GET /repos/{repo}/collaborators/{user}/permission as GitHub answers it."""
    role = "admin" if maintain else permission
    flags = {
        "admin": maintain or permission == "admin",
        "maintain": maintain or permission == "admin",
        "push": maintain or permission in {"admin", "write"},
        "triage": maintain or permission in {"admin", "write", "triage"},
        "pull": maintain or permission != "none",
    }
    return {"permission": role, "role_name": role, "user": {"login": "Alice", "permissions": flags}}


class FakeRequester:
    """Answers GET /repos/{repo}/collaborators/{user}/permission with ``data`` (raised when an exception),
    recording each URL, and the native-stack GraphQL query with ``stack_trunk()``, counting each."""

    def __init__(self, data: object, stack_trunk: Callable[[], str | None] = lambda: None) -> None:
        self.data = data
        self.urls: list[str] = []
        self.stack_trunk = stack_trunk
        self.graphql_queries = 0

    def graphql_query(self, query: str, variables: dict[str, object]) -> tuple[dict[str, str], dict[str, object]]:
        self.graphql_queries += 1
        trunk = self.stack_trunk()
        stack = None if trunk is None else {"baseRefName": trunk}
        return {}, {"data": {"repository": {"pullRequest": {"stack": stack}}}}

    def requestJsonAndCheck(self, verb: str, url: str) -> tuple[dict[str, str], object]:
        assert verb == "GET"
        self.urls.append(url)
        if isinstance(self.data, Exception):
            raise self.data
        return {}, self.data


class _FakeContent:
    def __init__(self, text: str) -> None:
        self.decoded_content = text.encode("utf-8")


class _FakeMember:
    def __init__(self, login: str) -> None:
        self.login = login


class _FakeTeam:
    def get_members(self) -> list[_FakeMember]:
        return [_FakeMember("TeamMember"), _FakeMember("Concealed")]


class _FakeOrg:
    def get_team_by_slug(self, slug: str) -> _FakeTeam:
        return _FakeTeam()


class _FakeFile:
    def __init__(self, filename: str, previous_filename: str | None = None) -> None:
        self.filename = filename
        self.previous_filename = previous_filename


class _FakeLivePR:
    def __init__(
        self,
        client: FakeRulesClient,
        *,
        live_head: str,
        head_ref: str,
        base_ref: str,
        trunk: str | None,
        default_branch: str,
        rest_stack: bool = True,
    ) -> None:
        self._client = client
        listed = client.files if isinstance(client.files, Sequence) else ()
        self.changed_files = len(listed) if client.changed_files is None else client.changed_files
        self.head = SimpleNamespace(sha=live_head, ref=head_ref)
        self.base = SimpleNamespace(ref=base_ref, repo=SimpleNamespace(default_branch=default_branch))
        self.raw_data: dict[str, object] = {"head": {"label": f"pytorch:{head_ref}", "ref": head_ref}}
        if trunk is not None and rest_stack:
            self.raw_data["stack"] = {"base": {"ref": trunk}}

    def get_files(self) -> list[_FakeFile]:
        files = self._client.files
        if files is None:
            raise AssertionError("the PR's files were listed")
        self._client.files_reads += 1
        if isinstance(files, Exception):
            raise files
        return [_FakeFile(*entry) if isinstance(entry, tuple) else _FakeFile(entry) for entry in files]


class FakeRulesClient:
    """Serves merge_rules.yaml, one team, every author's ``permission`` and maintain flag, and PR #7 live.

    A ``None`` trunk is a PR in no native stack. ``then`` overrides that state for every read after the
    first, and ``reread_error`` fails them; ``pull_error`` fails every PR read. ``files`` is what a file
    listing returns or raises, a ``(path, previous path)`` pair being a rename; ``None`` makes any
    listing fail the test. ``changed_files`` overrides the PR's reported count, which defaults to the
    listing's length. ``rest_stack=False`` drops ``stack`` from every PR payload, as GitHub's single-PR
    endpoint does for some callers, while the GraphQL query still answers the trunk.
    """

    def __init__(
        self,
        *,
        merge_rules: str | Exception = _MERGE_RULES,
        pull_error: Exception | None = None,
        reread_error: Exception | None = None,
        files: Sequence[str | tuple[str, str]] | Exception | None = None,
        changed_files: int | None = None,
        live_head: str = REVIEWED,
        head_ref: str = "feature",
        base_ref: str = constants.TARGET_BRANCH,
        trunk: str | None = None,
        default_branch: str = constants.TARGET_BRANCH,
        then: dict[str, str | None] | None = None,
        permission: str | Exception = "write",
        maintain: bool = False,
        rest_stack: bool = True,
    ) -> None:
        self.merge_rules = merge_rules
        self.rest_stack = rest_stack
        self.pull_error = pull_error
        self.reread_error = reread_error
        self.files = files
        self.changed_files = changed_files
        self.first: dict[str, str | None] = {
            "live_head": live_head,
            "head_ref": head_ref,
            "base_ref": base_ref,
            "trunk": trunk,
            "default_branch": default_branch,
        }
        self.then = then or {}
        data: object = (
            permission
            if isinstance(permission, Exception)
            else permission_data(permission=permission, maintain=maintain)
        )
        self.last: dict[str, str | None] = self.first
        self.requester = FakeRequester(data, lambda: self.last["trunk"])
        self.repos_read: list[str] = []
        self.pull_reads = 0
        self.files_reads = 0
        self.contents_reads = 0

    def get_repo(self, full_name_or_id: str) -> FakeRulesClient:
        self.repos_read.append(full_name_or_id)
        return self

    def get_contents(self, path: str) -> _FakeContent:
        self.contents_reads += 1
        if isinstance(self.merge_rules, Exception):
            raise self.merge_rules
        return _FakeContent(self.merge_rules)

    def get_pull(self, number: int) -> _FakeLivePR:
        self.pull_reads += 1
        if self.pull_error is not None:
            raise self.pull_error
        if self.pull_reads == 1:
            state = self.first
        elif self.reread_error is not None:
            raise self.reread_error
        else:
            state = {**self.first, **self.then}
        self.last = state
        return _FakeLivePR(
            self,
            live_head=str(state["live_head"]),
            head_ref=str(state["head_ref"]),
            base_ref=str(state["base_ref"]),
            trunk=state["trunk"],
            default_branch=str(state["default_branch"]),
            rest_stack=self.rest_stack,
        )

    def get_organization(self, login: str) -> _FakeOrg:
        return _FakeOrg()
