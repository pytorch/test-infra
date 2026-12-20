from __future__ import annotations

import logging
from typing import TYPE_CHECKING, NoReturn

import pytest
from github import GithubException, UnknownObjectException

from greenlight import constants, github_client

# Imported rather than read off ``verdict``: conftest swaps ``verdict.has_eligible_author`` for a refusing
# guard in every test, while this name keeps the real function for the fake clients.
from greenlight.author_eligibility import has_eligible_author
from greenlight.stack_lookup import NativeStackResolver
from tests.eligibility_fakes import DOCS_FILES, REVIEWED, FakeRulesClient

if TYPE_CHECKING:
    from greenlight.repo_config import MinimumRole

_UNEXPECTED_PR_READ = AssertionError("the PR was read")


def _boom_build_github(*_args: object, **_kwargs: object) -> NoReturn:
    raise AssertionError("GitHub client was opened unexpectedly")


@pytest.fixture
def eligible(monkeypatch):
    def check(
        client: FakeRulesClient, author: str | None, *, repo: str = constants.TARGET_REPO, strict_base: bool = False
    ) -> bool:
        monkeypatch.setattr(github_client, "build_authz_client", lambda token: client)
        return has_eligible_author(
            "tok",
            repo,
            7,
            REVIEWED,
            author,
            eligibility="merge_rules",
            minimum_role="write",
            author_type="User",
            strict_base=strict_base,
        )

    return check


def test_has_eligible_author_passes_a_catch_all_author_with_one_pr_read_and_no_file_listing(eligible):
    client = FakeRulesClient()

    assert eligible(client, "CatchAll") is True
    assert client.pull_reads == 1
    assert client.files_reads == 0


@pytest.mark.parametrize("author", ["Scoped", "TeamMember"])
def test_has_eligible_author_passes_a_path_scoped_author_whose_rule_covers_every_file(eligible, author):
    client = FakeRulesClient(files=DOCS_FILES)

    assert eligible(client, author) is True
    # One read for the head and base, one listing, and one re-read after it.
    assert client.pull_reads == 2
    assert client.files_reads == 1


@pytest.mark.parametrize(
    ("files", "reason"),
    [
        pytest.param(
            ["docs/index.md", "setup.py"],
            "no single merge rule naming this login covers all changed files (2)",
            id="file-outside-every-rule",
        ),
        pytest.param(
            ["docs/index.md", "tools/build.py"],
            "no single merge rule naming this login covers all changed files (2)",
            id="covered-only-by-two-rules-together",
        ),
        pytest.param(
            [("docs/functional.py", "torch/functional.py")],
            "no single merge rule naming this login covers all changed files (2)",
            id="rename-out-of-another-path",
        ),
        pytest.param(
            [f"docs/page{index}.md" for index in range(constants.MAX_DIFF_FILES + 1)],
            "file listing unavailable",
            id="over-the-file-cap",
        ),
        pytest.param([], "file listing unavailable", id="empty-listing"),
    ],
)
def test_has_eligible_author_refuses_a_path_scoped_author_no_single_rule_covers(eligible, caplog, files, reason):
    with caplog.at_level(logging.INFO, logger="greenlight"):
        assert eligible(FakeRulesClient(files=files), "Scoped") is False

    assert f"author 'Scoped' is not eligible: {reason}" in caplog.text


def test_has_eligible_author_refuses_a_listing_whose_count_differs_from_the_prs(eligible, caplog):
    with caplog.at_level(logging.INFO, logger="greenlight"):
        assert eligible(FakeRulesClient(files=DOCS_FILES, changed_files=2), "Scoped") is False

    assert "author 'Scoped' is not eligible: file listing unavailable" in caplog.text


@pytest.mark.parametrize("author", ["mallory", "catchall", "OnlyBroken", None])
def test_has_eligible_author_refuses_an_author_no_valid_rule_names_without_reading_the_pr(eligible, author):
    client = FakeRulesClient(pull_error=_UNEXPECTED_PR_READ)

    assert eligible(client, author) is False
    assert client.pull_reads == 0


@pytest.mark.parametrize(
    "live",
    [
        pytest.param({"head_ref": "gh/scoped/1/head", "base_ref": "gh/scoped/1/base"}, id="ghstack-off-main"),
        pytest.param({"base_ref": "scoped/part-1", "trunk": constants.TARGET_BRANCH}, id="native-stack-on-main"),
        pytest.param({"trunk": "release/2.9"}, id="main-based-in-a-stack-off-main"),
    ],
)
@pytest.mark.parametrize("author", ["CatchAll", "Scoped"])
def test_has_eligible_author_passes_a_pr_on_any_base_trymerge_accepts(eligible, live, author):
    assert eligible(FakeRulesClient(files=DOCS_FILES, **live), author) is True


@pytest.mark.parametrize(
    "live",
    [
        pytest.param({"head_ref": "gh/scoped/1/head", "base_ref": "gh/scoped/1/base"}, id="ghstack-off-main"),
        pytest.param({"base_ref": "scoped/part-1", "trunk": "release/2.9"}, id="native-stack-on-another-trunk"),
        pytest.param({"base_ref": "release/2.9"}, id="another-base"),
        pytest.param({"default_branch": "trunk"}, id="main-no-longer-the-default"),
        pytest.param(
            {"base_ref": "scoped/part-1", "trunk": constants.TARGET_BRANCH, "default_branch": "trunk"},
            id="native-stack-on-main-no-longer-the-default",
        ),
    ],
)
@pytest.mark.parametrize("author", ["CatchAll", "Scoped"])
def test_has_eligible_author_on_a_gate_repo_refuses_any_base_but_main_or_a_stack_on_main_as_the_default(
    eligible, caplog, live, author
):
    # files=None: a refusal before the listing never lists the files.
    with caplog.at_level(logging.INFO, logger="greenlight"):
        assert eligible(FakeRulesClient(**live), author, strict_base=True) is False

    assert f"author {author!r} is not eligible: base not accepted" in caplog.text


def test_has_eligible_author_on_a_gate_repo_passes_a_pr_on_main(eligible):
    assert eligible(FakeRulesClient(files=DOCS_FILES), "Scoped", strict_base=True) is True


@pytest.mark.parametrize("rest_stack", [True, False])
@pytest.mark.parametrize("author", ["CatchAll", "Scoped"])
def test_has_eligible_author_on_a_gate_repo_passes_a_pr_in_a_native_stack_on_main(eligible, author, rest_stack):
    client = FakeRulesClient(
        files=DOCS_FILES, base_ref="scoped/part-1", trunk=constants.TARGET_BRANCH, rest_stack=rest_stack
    )

    assert eligible(client, author, strict_base=True) is True


@pytest.mark.parametrize(
    "then",
    [
        pytest.param({"default_branch": "trunk"}, id="default-branch-changed"),
        pytest.param({"base_ref": "release/2.9"}, id="base-moved"),
    ],
)
def test_has_eligible_author_on_a_gate_repo_refuses_a_base_its_rule_refuses_by_the_re_read(eligible, caplog, then):
    with caplog.at_level(logging.INFO, logger="greenlight"):
        assert eligible(FakeRulesClient(files=DOCS_FILES, then=then), "Scoped", strict_base=True) is False

    assert "not eligible: head or base moved" in caplog.text


@pytest.mark.parametrize(
    "live",
    [
        {"base_ref": "scoped/part-1", "trunk": "release/2.9"},
        {"head_ref": "gh/scoped/1/head", "base_ref": "gh/scoped/1/base"},
        {"default_branch": "trunk"},
    ],
)
def test_a_write_permission_author_on_a_gate_repo_refuses_any_base_but_main_or_a_stack_on_main_as_the_default(
    writer_eligible, caplog, live
):
    with caplog.at_level(logging.INFO, logger="greenlight"):
        assert writer_eligible(FakeRulesClient(**live), "Writer", strict_base=True) is False

    assert "author 'Writer' is not eligible: base not accepted" in caplog.text


@pytest.mark.parametrize(
    ("live", "reason"),
    [
        pytest.param({"live_head": "c" * 40}, "head moved", id="head-moved"),
        pytest.param({"base_ref": "release/2.9"}, "base not accepted", id="release-base"),
        pytest.param({"base_ref": "scoped/part-1", "trunk": "release/2.9"}, "base not accepted", id="stack-off-main"),
        pytest.param({"base_ref": "scoped/part-1"}, "base not accepted", id="stack-left"),
    ],
)
@pytest.mark.parametrize("author", ["CatchAll", "Scoped"])
def test_has_eligible_author_refuses_any_author_off_the_reviewed_head_or_on_a_refused_base(
    eligible, caplog, live, reason, author
):
    # files=None: a refusal before the listing never lists the files.
    with caplog.at_level(logging.INFO, logger="greenlight"):
        assert eligible(FakeRulesClient(**live), author) is False

    assert f"author {author!r} is not eligible: {reason}" in caplog.text


@pytest.mark.parametrize(
    ("live", "then"),
    [
        pytest.param({}, {"live_head": "c" * 40}, id="head-moved"),
        pytest.param({}, {"base_ref": "release/2.9"}, id="base-moved"),
        pytest.param(
            {"head_ref": "gh/scoped/1/head", "base_ref": "gh/scoped/1/base"},
            {"base_ref": "gh/scoped/2/base"},
            id="ghstack-base-renamed",
        ),
        pytest.param(
            {"base_ref": "scoped/part-1", "trunk": constants.TARGET_BRANCH},
            {"base_ref": "scoped/part-2"},
            id="native-stack-base-renamed",
        ),
        pytest.param(
            {"base_ref": "scoped/part-1", "trunk": constants.TARGET_BRANCH}, {"trunk": None}, id="stack-unstacked"
        ),
        pytest.param(
            {"base_ref": "scoped/part-1", "trunk": constants.TARGET_BRANCH},
            {"trunk": "release/2.9"},
            id="stack-trunk-changed",
        ),
    ],
)
def test_has_eligible_author_refuses_a_path_scoped_author_whose_head_or_base_moved_during_the_listing(
    eligible, caplog, live, then
):
    client = FakeRulesClient(files=DOCS_FILES, then=then, **live)

    with caplog.at_level(logging.INFO, logger="greenlight"):
        assert eligible(client, "Scoped") is False

    assert client.pull_reads == 2
    assert "author 'Scoped' is not eligible: head or base moved" in caplog.text


@pytest.mark.parametrize(
    ("head_ref", "base", "trunks"),
    [
        pytest.param("feature", constants.TARGET_BRANCH, (None, constants.TARGET_BRANCH), id="main-based-stacked"),
        pytest.param("feature", constants.TARGET_BRANCH, (constants.TARGET_BRANCH, None), id="main-based-unstacked"),
        pytest.param("gh/scoped/1/head", "gh/scoped/1/base", (None, constants.TARGET_BRANCH), id="ghstack-stacked"),
        pytest.param("gh/scoped/1/head", "gh/scoped/1/base", ("release/2.9", None), id="ghstack-unstacked"),
    ],
)
def test_has_eligible_author_ignores_a_stack_trunk_change_on_a_main_based_or_ghstack_pr(
    eligible, head_ref, base, trunks
):
    first, then = trunks
    client = FakeRulesClient(files=DOCS_FILES, head_ref=head_ref, base_ref=base, trunk=first, then={"trunk": then})

    assert eligible(client, "Scoped") is True


@pytest.mark.parametrize(
    "client",
    [
        pytest.param(FakeRulesClient(merge_rules=UnknownObjectException(404)), id="merge-rules"),
        pytest.param(FakeRulesClient(pull_error=GithubException(502)), id="pull"),
    ],
)
def test_has_eligible_author_raises_a_read_failure(eligible, client):
    with pytest.raises(GithubException):
        eligible(client, "CatchAll")


@pytest.mark.parametrize(
    "client",
    [
        pytest.param(FakeRulesClient(files=GithubException(502)), id="file-listing"),
        pytest.param(FakeRulesClient(files=DOCS_FILES, reread_error=GithubException(502)), id="re-read"),
    ],
)
def test_has_eligible_author_raises_a_read_failure_of_a_path_scoped_author(eligible, client):
    with pytest.raises(GithubException):
        eligible(client, "Scoped")


def test_has_eligible_author_logs_its_decision_without_naming_a_rule_a_team_member_or_a_file(eligible, caplog):
    with caplog.at_level(logging.DEBUG, logger="greenlight"):
        assert eligible(FakeRulesClient(files=DOCS_FILES), "TeamMember") is True
        assert eligible(FakeRulesClient(base_ref="release/2.9"), "Concealed") is False
        assert eligible(FakeRulesClient(files=["docs/index.md", "secret/plan.py"]), "Concealed") is False

    # The record job's log is public: a rule name can imply a team membership, and Concealed reaches
    # greenlight through the team alone, so only its login, never the team, rule or a file, may appear.
    assert "merge-rule eligibility" in caplog.text
    assert not [
        word
        for word in ("Superusers", "Docs Maintainers", "Tools Maintainers", "doc-writers", "secret/plan.py")
        if word in caplog.text
    ]


def test_has_eligible_author_reads_merge_rules_and_pr_from_the_named_repo(eligible):
    client = FakeRulesClient(files=DOCS_FILES)

    assert eligible(client, "Scoped", repo="pytorch/vision") is True
    assert client.repos_read == ["pytorch/vision", "pytorch/vision", "pytorch/vision"]


@pytest.fixture
def writer_eligible(monkeypatch):
    def check(
        client: FakeRulesClient,
        author: str | None,
        author_type: str | None = "User",
        minimum_role: MinimumRole = "write",
        strict_base: bool = False,
    ) -> bool:
        monkeypatch.setattr(github_client, "build_authz_client", lambda token: client)
        return has_eligible_author(
            "tok",
            "pytorch/vision",
            7,
            REVIEWED,
            author,
            eligibility="write_permission",
            minimum_role=minimum_role,
            author_type=author_type,
            strict_base=strict_base,
        )

    return check


@pytest.mark.parametrize("permission", ["admin", "write"])
def test_a_write_permission_author_with_write_access_is_eligible_with_one_permission_and_one_pr_read(
    writer_eligible, permission
):
    # files=None: write_permission never lists the PR's files.
    client = FakeRulesClient(permission=permission)

    assert writer_eligible(client, "Writer") is True
    assert client.requester.urls == ["/repos/pytorch/vision/collaborators/Writer/permission"]
    assert client.pull_reads == 1
    assert client.files_reads == 0
    assert client.contents_reads == 0


def test_a_maintain_role_author_is_eligible_with_one_raw_permission_read_and_one_pr_read(writer_eligible, caplog):
    client = FakeRulesClient(maintain=True, permission="write")

    with caplog.at_level(logging.INFO, logger="greenlight"):
        assert writer_eligible(client, "Maintainer", minimum_role="maintain") is True

    assert client.requester.urls == ["/repos/pytorch/vision/collaborators/Maintainer/permission"]
    assert client.pull_reads == 1
    assert client.files_reads == 0
    assert "maintain-permission eligibility on pytorch/vision#7: author 'Maintainer' is eligible" in caplog.text


def test_a_writer_without_the_maintain_role_is_refused_on_a_maintain_repo_without_reading_the_pr(
    writer_eligible, caplog
):
    client = FakeRulesClient(maintain=False, permission="write", pull_error=_UNEXPECTED_PR_READ)

    with caplog.at_level(logging.INFO, logger="greenlight"):
        assert writer_eligible(client, "Writer", minimum_role="maintain") is False

    assert "author 'Writer' is not eligible: no maintain permission" in caplog.text


@pytest.mark.parametrize("permission", ["read", "none"])
def test_a_write_permission_author_without_write_access_is_refused_without_reading_the_pr(
    writer_eligible, caplog, permission
):
    client = FakeRulesClient(permission=permission, pull_error=_UNEXPECTED_PR_READ)

    with caplog.at_level(logging.INFO, logger="greenlight"):
        assert writer_eligible(client, "Reader") is False

    assert "write-permission eligibility on pytorch/vision#7: author 'Reader' is not eligible: no write permission" in (
        caplog.text
    )


@pytest.mark.parametrize(
    ("author", "author_type", "urls"),
    [
        pytest.param("renovate", "Bot", [], id="bot-typed"),
        pytest.param("someone", None, [], id="no-type"),
        pytest.param(None, "User", [], id="no-author"),
        pytest.param(
            "pytorchgreenlight",
            "User",
            ["/repos/pytorch/vision/collaborators/pytorchgreenlight/permission"],
            id="greenlight-itself",
        ),
    ],
)
def test_a_write_permission_author_greenlight_excludes_is_refused_without_reading_the_pr(
    writer_eligible, author, author_type, urls
):
    client = FakeRulesClient(pull_error=_UNEXPECTED_PR_READ)

    assert writer_eligible(client, author, author_type) is False
    assert client.requester.urls == urls


@pytest.mark.parametrize(
    ("live", "reason"),
    [
        pytest.param({"live_head": "c" * 40}, "head moved", id="head-moved"),
        pytest.param({"base_ref": "release/2.9"}, "base not accepted", id="release-base"),
    ],
)
def test_a_write_permission_author_off_the_reviewed_head_or_on_a_refused_base_is_refused(
    writer_eligible, caplog, live, reason
):
    with caplog.at_level(logging.INFO, logger="greenlight"):
        assert writer_eligible(FakeRulesClient(**live), "Writer") is False

    assert f"author 'Writer' is not eligible: {reason}" in caplog.text


def test_a_write_permission_read_failure_raises(writer_eligible):
    with pytest.raises(GithubException):
        writer_eligible(FakeRulesClient(permission=GithubException(502)), "Writer")


@pytest.mark.parametrize("eligibility", ["write", "Merge_Rules", ""])
def test_an_unknown_eligibility_fails_closed_before_any_read(monkeypatch, eligibility):
    client = FakeRulesClient(pull_error=_UNEXPECTED_PR_READ)
    monkeypatch.setattr(github_client, "build_authz_client", lambda token: client)

    with pytest.raises(AssertionError, match="Expected code to be unreachable"):
        has_eligible_author(
            "tok",
            "pytorch/vision",
            7,
            REVIEWED,
            "Writer",
            eligibility=eligibility,
            minimum_role="write",
            author_type="User",
            strict_base=False,
        )

    assert (client.contents_reads, client.requester.urls) == (0, [])


@pytest.mark.parametrize("bad_repo", ["", "pytorch", "../evil", "pytorch/vision?x=1"])
def test_has_eligible_author_rejects_invalid_repo_before_opening_client(monkeypatch, bad_repo):
    monkeypatch.setattr(github_client, "build_authz_client", _boom_build_github)

    with pytest.raises(ValueError, match="owner/name"):
        has_eligible_author("tok", bad_repo, 7, REVIEWED, "Writer", eligibility="write_permission", strict_base=False)


def _eligible_with(
    monkeypatch: pytest.MonkeyPatch,
    client: FakeRulesClient,
    author: str,
    resolver: NativeStackResolver,
    *,
    strict_base: bool = False,
) -> bool:
    monkeypatch.setattr(github_client, "build_authz_client", lambda token: client)
    return has_eligible_author(
        "tok",
        constants.TARGET_REPO,
        7,
        REVIEWED,
        author,
        eligibility="merge_rules",
        strict_base=strict_base,
        stack_resolver=resolver,
    )


@pytest.mark.parametrize(("author", "lookups"), [("CatchAll", 1), ("Scoped", 2)])
def test_a_native_stack_pr_whose_payload_lacks_the_stack_is_eligible_through_the_fallback(monkeypatch, author, lookups):
    client = FakeRulesClient(
        files=DOCS_FILES, base_ref="scoped/part-1", trunk=constants.TARGET_BRANCH, rest_stack=False
    )

    assert _eligible_with(monkeypatch, client, author, NativeStackResolver()) is True
    # One lookup per PR read: a path-scoped author's files are confirmed on a second, fresh read.
    assert client.requester.graphql_queries == lookups


def test_a_native_stack_lookup_that_fails_on_every_method_fails_the_check(monkeypatch):
    client = FakeRulesClient(
        files=DOCS_FILES, base_ref="scoped/part-1", trunk=constants.TARGET_BRANCH, rest_stack=False
    )

    def down(*_args: object, **_kwargs: object) -> NoReturn:
        raise GithubException(502)

    monkeypatch.setattr(client.requester, "graphql_query", down)
    monkeypatch.setattr(client.requester, "requestJsonAndCheck", down)

    with pytest.raises(GithubException):
        _eligible_with(monkeypatch, client, "CatchAll", NativeStackResolver())


def test_a_gate_repo_looks_up_through_the_confirmed_child_and_never_touches_the_parents_window(monkeypatch):
    client = FakeRulesClient(files=DOCS_FILES, base_ref="scoped/part-1", trunk=None, rest_stack=False)

    def no_stack_field(_query: str, _variables: dict[str, object]) -> tuple[dict[str, str], dict[str, object]]:
        return {}, {"data": {"repository": {"pullRequest": {}}}}

    def no_listing(*_args: object, **_kwargs: object) -> NoReturn:
        raise GithubException(503)

    monkeypatch.setattr(client.requester, "graphql_query", no_stack_field)
    monkeypatch.setattr(client.requester, "requestJsonAndCheck", no_listing)
    resolver = NativeStackResolver()

    # The parent reads a missing GraphQL stack as "in no stack"; the gate child cannot confirm it and raises.
    assert _eligible_with(monkeypatch, client, "CatchAll", resolver) is False
    with pytest.raises(GithubException):
        _eligible_with(monkeypatch, client, "CatchAll", resolver, strict_base=True)
