import logging
import textwrap
from collections.abc import Iterable
from typing import Any

import pytest

from greenlight import constants, merge_authz


class _FakeContent:
    def __init__(self, text: str) -> None:
        self._text = text

    @property
    def decoded_content(self) -> bytes:
        return self._text.encode("utf-8")


class _FakeMember:
    def __init__(self, login: str | None) -> None:
        self.login = login


class _FakeTeam:
    def __init__(self, members: list[_FakeMember]) -> None:
        self._members = members

    def get_members(self) -> list[_FakeMember]:
        return self._members


class _FakeOrg:
    def __init__(self) -> None:
        self._teams: dict[str, _FakeTeam] = {}
        self.requested_slugs: list[str] = []

    def get_team_by_slug(self, slug: str) -> _FakeTeam:
        self.requested_slugs.append(slug)
        return self._teams[slug]


class _FakeMergeRulesRepo:
    def __init__(self, contents: object) -> None:
        self._contents = contents
        self.requested_paths: list[str] = []

    # Untyped so the fake can return a single content or a directory list (via ``self._contents``)
    # without annotating around the real Protocol's covariant return.
    def get_contents(self, path):
        self.requested_paths.append(path)
        return self._contents


class _FakeAuthzClient:
    def __init__(self, *, contents: object = None, orgs: dict[str, _FakeOrg] | None = None) -> None:
        self._repo = _FakeMergeRulesRepo(contents)
        self._orgs = orgs or {}
        self.get_repo_names: list[str] = []
        self.get_org_names: list[str] = []

    def get_repo(self, full_name_or_id: str) -> _FakeMergeRulesRepo:
        self.get_repo_names.append(full_name_or_id)
        return self._repo

    def get_organization(self, login: str) -> _FakeOrg:
        self.get_org_names.append(login)
        return self._orgs[login]


def _client(yaml_text: str, *, teams: dict[str, list[str | None]] | None = None) -> _FakeAuthzClient:
    orgs: dict[str, _FakeOrg] = {}
    for ref, logins in (teams or {}).items():
        org_name, slug = ref.split("/")
        org = orgs.setdefault(org_name, _FakeOrg())
        org._teams[slug] = _FakeTeam([_FakeMember(login) for login in logins])
    return _FakeAuthzClient(contents=_FakeContent(yaml_text), orgs=orgs)


def test_resolve_unions_plain_logins_lowercased():
    yaml_text = textwrap.dedent(
        """
        - name: A
          approved_by:
          - Alice
          - BOB
        - name: B
          approved_by:
          - bob
          - carol
        """
    )
    client = _client(yaml_text)

    result = merge_authz.resolve_authorized_logins(client)

    assert result == frozenset({"alice", "bob", "carol"})
    assert client.get_repo_names == [constants.TARGET_REPO]
    assert client._repo.requested_paths == [constants.MERGE_RULES_PATH]


def test_resolve_strips_and_lowercases_padded_plain_login():
    client = _client("- name: CI\n  approved_by: ['  Alice  ']\n")

    # Padded entries must resolve to the bare login, or a real author login never matches.
    assert merge_authz.resolve_authorized_logins(client) == frozenset({"alice"})


def test_resolve_expands_team_refs_to_lowercased_members():
    yaml_text = textwrap.dedent(
        """
        - name: CI
          approved_by:
          - alice
          - pytorch/pytorch-dev-infra
        """
    )
    client = _client(yaml_text, teams={"pytorch/pytorch-dev-infra": ["Dan", "erin"]})

    result = merge_authz.resolve_authorized_logins(client)

    assert result == frozenset({"alice", "dan", "erin"})
    assert client.get_org_names == ["pytorch"]
    assert client._orgs["pytorch"].requested_slugs == ["pytorch-dev-infra"]


def test_resolve_skips_team_members_with_falsy_login():
    client = _client("- {name: CI, approved_by: [pytorch/team]}", teams={"pytorch/team": ["alice", None, ""]})

    assert merge_authz.resolve_authorized_logins(client) == frozenset({"alice"})


def test_resolve_raises_on_malformed_yaml():
    client = _client("- name: [unclosed")

    with pytest.raises(ValueError, match="failed to parse"):
        merge_authz.resolve_authorized_logins(client)


def test_resolve_raises_when_top_level_not_list():
    client = _client("name: not-a-list")

    with pytest.raises(ValueError, match="must be a list of rules"):
        merge_authz.resolve_authorized_logins(client)


def test_resolve_raises_when_rule_not_mapping():
    client = _client("- alice\n- bob\n")

    with pytest.raises(ValueError, match="merge rule must be a mapping"):
        merge_authz.resolve_authorized_logins(client)


def test_resolve_raises_when_approved_by_not_list():
    client = _client("- name: CI\n  approved_by: alice\n")

    with pytest.raises(ValueError, match="approved_by must be a list"):
        merge_authz.resolve_authorized_logins(client)


@pytest.mark.parametrize("entry", ["[123]", "['   ']", "[null]"])
def test_resolve_raises_on_non_string_or_blank_entry(entry: str) -> None:
    client = _client(f"- name: CI\n  approved_by: {entry}\n")

    with pytest.raises(ValueError, match="approved_by entry must be a non-empty string"):
        merge_authz.resolve_authorized_logins(client)


@pytest.mark.parametrize("bad_ref", ["org/team/extra", "/team", "org/"])
def test_resolve_raises_on_malformed_team_ref(bad_ref: str) -> None:
    client = _client(f"- name: CI\n  approved_by: ['{bad_ref}']\n")

    with pytest.raises(ValueError, match="team ref must be 'org/team-slug'"):
        merge_authz.resolve_authorized_logins(client)


@pytest.mark.parametrize("yaml_text", ["[]", "- name: CI\n  patterns: ['*']\n"])
def test_resolve_raises_on_empty_result(yaml_text: str) -> None:
    client = _client(yaml_text)

    with pytest.raises(ValueError, match="empty merge-authorized set"):
        merge_authz.resolve_authorized_logins(client)


def test_resolve_raises_when_contents_is_a_directory():
    client = _FakeAuthzClient(contents=[_FakeContent("- x")])

    with pytest.raises(ValueError, match="resolved to a directory"):
        merge_authz.resolve_authorized_logins(client)


def test_resolve_merge_rules_keeps_exact_case_approvers_beside_the_lowercased_flat_set():
    yaml_text = textwrap.dedent(
        """
        - name: Docs
          patterns: ['docs/**']
          approved_by:
          - AlbanD
        - name: CI
          patterns: ['*']
          approved_by:
          - pytorch/pytorch-dev-infra
        """
    )
    client = _client(yaml_text, teams={"pytorch/pytorch-dev-infra": ["Dan", "erin"]})

    snapshot = merge_authz.resolve_merge_rules(client, constants.TARGET_REPO)

    assert snapshot.authorized == frozenset({"alband", "dan", "erin"})
    docs, ci = snapshot.rules
    assert (docs.name, docs.approvers, docs.covers_all) == ("Docs", frozenset({"AlbanD"}), False)
    assert (ci.name, ci.approvers, ci.covers_all) == ("CI", frozenset({"Dan", "erin"}), True)
    assert docs.valid
    assert ci.valid


@pytest.mark.parametrize(
    "patterns",
    [
        pytest.param("['*', 'torch/(x)']", id="invalid-character"),
        pytest.param("['?torch']", id="does-not-compile"),
    ],
)
def test_resolve_merge_rules_turns_an_invalid_pattern_into_a_rule_that_covers_nothing(
    patterns: str, caplog: pytest.LogCaptureFixture
) -> None:
    yaml_text = f"- name: Broken\n  patterns: {patterns}\n  approved_by: [Alice]\n"

    with caplog.at_level(logging.ERROR, logger="greenlight"):
        snapshot = merge_authz.resolve_merge_rules(_client(yaml_text), constants.TARGET_REPO)

    assert snapshot.authorized == frozenset({"alice"})
    (rule,) = snapshot.rules
    assert rule.covers(["torch/x.py"]) is False
    assert rule.covers_all is False
    assert rule.valid is False
    assert any(record.levelno == logging.ERROR for record in caplog.records)


def test_resolve_merge_rules_never_reads_a_missing_pattern_list_as_a_catch_all():
    snapshot = merge_authz.resolve_merge_rules(_client("- name: Odd\n  approved_by: [Alice]\n"), constants.TARGET_REPO)

    (rule,) = snapshot.rules
    assert rule.covers([]) is False
    assert rule.valid is False


@pytest.mark.parametrize(
    ("patterns", "files", "uncovered"),
    [
        pytest.param(
            ["torch/*docs.py"],
            ["torch/_torch_docs.py", "torch/nn/_docs.py"],
            ["torch/nn/_docs.py"],
            id="star-stays-within-one-segment",
        ),
        pytest.param(
            ["aten/**Kernel.cpp"], ["aten/native/cpu/LinearAlgebraKernel.cpp"], [], id="double-star-spans-segments"
        ),
        pytest.param(
            ["third_party/onnx"], ["third_party/onnx-tensorrt/x.cc"], [], id="prefix-match-with-no-end-anchor"
        ),
        pytest.param(
            ["torch/**", "-torch/csrc/**"],
            ["torch/nn/linear.py", "torch/csrc/api/x.cpp"],
            ["torch/csrc/api/x.cpp"],
            id="exclusion-wins",
        ),
    ],
)
def test_patterns_follow_trymerge_semantics(patterns: list[str], files: list[str], uncovered: list[str]) -> None:
    rule = merge_authz.compile_rule("rule", patterns, frozenset())

    assert [path for path in files if not rule.covers([path])] == uncovered


class _FakePRFile:
    def __init__(self, filename: str, previous_filename: str | None = None) -> None:
        self.filename = filename
        self.previous_filename = previous_filename


class _FakeBaseRepo:
    def __init__(self, default_branch: str | None) -> None:
        self.default_branch: Any = default_branch


class _FakePRPart:
    def __init__(self, ref: str, sha: str = "0" * 40, default_branch: str | None = "main") -> None:
        self.ref = ref
        self.sha = sha
        self.repo = _FakeBaseRepo(default_branch)


class _FakeFilesPR:
    def __init__(
        self,
        files: Iterable[_FakePRFile],
        *,
        head_ref: str = "feature",
        base_ref: str = "main",
        changed_files: int | None = None,
        default_branch: str | None = "main",
    ) -> None:
        self.head = _FakePRPart(head_ref)
        self.base = _FakePRPart(base_ref, default_branch=default_branch)
        self.raw_data: dict[str, object] = {}
        if changed_files is None:
            files = list(files)
            changed_files = len(files)
        self.changed_files = changed_files
        self._files = files
        self.get_files_calls = 0

    def get_files(self) -> Iterable[_FakePRFile]:
        self.get_files_calls += 1
        return self._files


def _files_pr(
    *filenames: str, head_ref: str = "feature", base_ref: str = "main", default_branch: str | None = "main"
) -> _FakeFilesPR:
    return _FakeFilesPR(
        [_FakePRFile(name) for name in filenames], head_ref=head_ref, base_ref=base_ref, default_branch=default_branch
    )


def _stack(trunk: object) -> dict[str, object]:
    return {"base": {"ref": trunk, "sha": "1" * 40}, "id": 2533136, "number": 201848, "position": 2, "size": 5}


def _stacked_pr(stack: object, *filenames: str, head_ref: str = "feature", base_ref: str = "part-1") -> _FakeFilesPR:
    pr = _files_pr(*filenames, head_ref=head_ref, base_ref=base_ref)
    pr.raw_data["stack"] = stack
    return pr


_NOT_A_STACK = [
    pytest.param(None, id="null"),
    pytest.param(constants.TARGET_BRANCH, id="a-string"),
    pytest.param([_stack(constants.TARGET_BRANCH)], id="a-list"),
    pytest.param({"id": 2533136}, id="no-base"),
    pytest.param({"base": constants.TARGET_BRANCH}, id="base-a-string"),
    pytest.param({"base": None}, id="base-null"),
    pytest.param({"base": {"sha": "1" * 40}}, id="no-ref"),
    pytest.param(_stack(None), id="ref-null"),
    pytest.param(_stack(7), id="ref-a-number"),
    pytest.param(_stack([constants.TARGET_BRANCH]), id="ref-a-list"),
]


@pytest.mark.parametrize("trunk", [constants.TARGET_BRANCH, "release/2.9"])
def test_native_stack_trunk_is_the_stack_base_ref(trunk: str) -> None:
    assert merge_authz.native_stack_trunk(_stacked_pr(_stack(trunk))) == trunk


def test_native_stack_trunk_of_a_pr_whose_response_has_no_stack_key_is_none():
    assert merge_authz.native_stack_trunk(_files_pr()) is None


@pytest.mark.parametrize("stack", _NOT_A_STACK)
def test_native_stack_trunk_of_a_stack_of_any_other_shape_is_none(stack: object) -> None:
    assert merge_authz.native_stack_trunk(_stacked_pr(stack)) is None


@pytest.mark.parametrize(
    ("pr", "accepted"),
    [
        pytest.param(_files_pr(), True, id="based-on-main"),
        pytest.param(
            _files_pr(head_ref="gh/jeanschmidt/12/head", base_ref="gh/jeanschmidt/12/base"), True, id="ghstack"
        ),
        pytest.param(_stacked_pr(_stack(constants.TARGET_BRANCH)), True, id="native-stack-on-main"),
        pytest.param(_stacked_pr(_stack("release/2.9")), False, id="native-stack-on-another-trunk"),
        pytest.param(_files_pr(base_ref="release/2.9"), False, id="in-no-stack-on-another-base"),
    ],
)
def test_accepts_base_is_main_a_ghstack_pr_or_a_native_stack_on_main(pr: _FakeFilesPR, accepted: bool) -> None:
    assert merge_authz.accepts_base(pr) is accepted


@pytest.mark.parametrize(
    ("ref", "default"),
    [("main", True), ("Main", False), ("main ", False), ("trunk", False), ("", False), (None, False)],
)
def test_is_target_branch_is_exactly_main(ref: str | None, default: bool) -> None:
    assert merge_authz.is_target_branch(ref) is default


@pytest.mark.parametrize(
    ("pr", "lenient", "strict"),
    [
        pytest.param(_files_pr(), True, True, id="based-on-main"),
        pytest.param(
            _files_pr(head_ref="gh/jeanschmidt/12/head", base_ref="gh/jeanschmidt/12/base"),
            True,
            False,
            id="ghstack",
        ),
        pytest.param(_stacked_pr(_stack(constants.TARGET_BRANCH)), True, True, id="native-stack-on-main"),
        pytest.param(_stacked_pr(_stack(constants.TARGET_BRANCH), base_ref="main"), True, True, id="stack-bottom"),
        pytest.param(_stacked_pr(_stack("release/2.9")), False, False, id="native-stack-on-another-trunk"),
        pytest.param(
            _stacked_pr(_stack(constants.TARGET_BRANCH), head_ref="gh/jeanschmidt/12/head"),
            True,
            True,
            id="ghstack-head-in-a-native-stack-on-main",
        ),
        pytest.param(_files_pr(base_ref="release/2.9"), False, False, id="in-no-stack-on-another-base"),
        pytest.param(_files_pr(default_branch="trunk"), True, False, id="main-is-not-the-default-branch"),
        pytest.param(_files_pr(default_branch=None), True, False, id="no-default-branch"),
    ],
)
def test_accepts_base_for_a_gate_repo_takes_main_or_a_native_stack_on_main_as_the_default_branch(
    pr: _FakeFilesPR, lenient: bool, strict: bool
) -> None:
    assert merge_authz.accepts_base_for(pr, strict=False) is lenient
    assert merge_authz.accepts_base_for(pr, strict=True) is strict


def test_a_gate_repo_refuses_a_native_stack_on_main_when_main_is_not_the_default_branch() -> None:
    pr = _files_pr(base_ref="part-1", default_branch="trunk")
    pr.raw_data["stack"] = _stack(constants.TARGET_BRANCH)

    assert merge_authz.accepts_base_for(pr, strict=False) is True
    assert merge_authz.accepts_base_for(pr, strict=True) is False
    assert merge_authz.accepts_base_for(pr, strict=True, resolve_trunk=lambda _pr: constants.TARGET_BRANCH) is False


@pytest.mark.parametrize(
    ("trunk", "accepted"), [(constants.TARGET_BRANCH, True), ("release/2.9", False), (None, False)]
)
def test_a_gate_repo_asks_resolve_trunk_instead_of_the_payload_for_a_pr_off_main(
    trunk: str | None, accepted: bool
) -> None:
    pr = _stacked_pr(_stack("ignored"))
    asked: list[object] = []

    def resolve(seen: object) -> str | None:
        asked.append(seen)
        return trunk

    assert merge_authz.accepts_base_for(pr, strict=True, resolve_trunk=resolve) is accepted
    assert asked == [pr]


def test_a_gate_repo_never_asks_resolve_trunk_for_a_pr_on_main() -> None:
    def resolve(_pr: object) -> str | None:
        raise AssertionError("resolver asked")

    assert merge_authz.accepts_base_for(_files_pr(), strict=True, resolve_trunk=resolve) is True


def test_a_ghstack_pr_is_accepted_only_off_a_gate_repo() -> None:
    def resolve(_pr: object) -> str | None:
        return None

    pr = _files_pr(head_ref="gh/jeanschmidt/12/head", base_ref="gh/jeanschmidt/12/base")

    assert merge_authz.accepts_base_for(pr, strict=False, resolve_trunk=resolve) is True
    assert merge_authz.accepts_base_for(pr, strict=True, resolve_trunk=resolve) is False


def test_strict_changed_files_lists_a_pr_in_a_native_stack_on_main() -> None:
    pr = _stacked_pr(_stack(constants.TARGET_BRANCH), "a.py", base_ref="part-1")

    assert merge_authz.changed_files(pr, strict=True) == ("a.py",)


def test_strict_changed_files_lists_a_pr_whose_resolved_trunk_is_main() -> None:
    pr = _files_pr("a.py", base_ref="part-1")

    assert merge_authz.changed_files(pr, lambda _pr: constants.TARGET_BRANCH, strict=True) == ("a.py",)


@pytest.mark.parametrize(
    "pr",
    [
        pytest.param(_files_pr("a.py", head_ref="gh/jeanschmidt/12/head", base_ref="gh/jeanschmidt/12/base"), id="gh"),
        pytest.param(_stacked_pr(_stack("release/2.9"), "a.py"), id="native-stack-on-another-trunk"),
        pytest.param(_files_pr("a.py", default_branch="trunk"), id="main-is-not-the-default-branch"),
    ],
)
def test_strict_changed_files_of_a_refused_base_is_none_without_listing(
    pr: _FakeFilesPR, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="greenlight"):
        assert merge_authz.changed_files(pr, strict=True) is None

    assert pr.get_files_calls == 0
    assert f"PR base {pr.base.ref!r} on default branch {pr.base.repo.default_branch!r}" in caplog.text


@pytest.mark.parametrize("base_ref", ["gh/jeanschmidt/12/base", constants.TARGET_BRANCH])
def test_changed_files_lists_the_filenames_of_a_ghstack_head_on_any_base(base_ref: str) -> None:
    pr = _files_pr("a.py", "b.py", head_ref="gh/jeanschmidt/12/head", base_ref=base_ref)

    assert merge_authz.changed_files(pr) == ("a.py", "b.py")


def test_changed_files_lists_the_filenames_of_a_ghstack_head_whatever_its_native_stack():
    pr = _stacked_pr(
        _stack("release/2.9"), "a.py", head_ref="gh/jeanschmidt/12/head", base_ref="gh/jeanschmidt/12/base"
    )

    assert merge_authz.changed_files(pr) == ("a.py",)


@pytest.mark.parametrize("head_ref", ["feature", "gh/jeanschmidt/12/orig"])
def test_changed_files_of_a_non_ghstack_head_on_a_base_other_than_main_is_none_without_listing(head_ref: str) -> None:
    pr = _files_pr("a.py", head_ref=head_ref, base_ref="release/2.9")

    assert merge_authz.changed_files(pr) is None
    assert pr.get_files_calls == 0


@pytest.mark.parametrize("base_ref", ["part-1", constants.TARGET_BRANCH])
def test_changed_files_lists_the_filenames_of_a_pr_in_a_native_stack_on_main_on_any_base(base_ref: str) -> None:
    pr = _stacked_pr(_stack(constants.TARGET_BRANCH), "a.py", "b.py", base_ref=base_ref)

    assert merge_authz.changed_files(pr) == ("a.py", "b.py")


def test_changed_files_of_a_pr_in_a_native_stack_on_another_trunk_is_none_without_listing(caplog):
    pr = _stacked_pr(_stack("release/2.9"), "a.py")

    with caplog.at_level(logging.WARNING, logger="greenlight"):
        assert merge_authz.changed_files(pr) is None

    assert pr.get_files_calls == 0
    assert "its native stack trunk is 'release/2.9'" in caplog.text


@pytest.mark.parametrize("stack", _NOT_A_STACK)
def test_changed_files_of_a_pr_on_another_base_with_a_stack_of_any_other_shape_is_none_without_listing(
    stack: object,
) -> None:
    pr = _stacked_pr(stack, "a.py")

    assert merge_authz.changed_files(pr) is None
    assert pr.get_files_calls == 0


@pytest.mark.parametrize(
    ("trunk", "accepted"), [(constants.TARGET_BRANCH, True), ("release/2.9", False), (None, False)]
)
def test_accepts_base_asks_resolve_trunk_instead_of_the_payload(trunk: str | None, accepted: bool) -> None:
    pr = _stacked_pr(_stack("ignored"))
    asked: list[object] = []

    def resolve(seen: object) -> str | None:
        asked.append(seen)
        return trunk

    assert merge_authz.accepts_base(pr, resolve) is accepted
    assert asked == [pr]


def test_changed_files_lists_a_pr_whose_resolved_trunk_is_main_though_its_payload_has_no_stack():
    pr = _files_pr("a.py", base_ref="part-1")

    assert merge_authz.changed_files(pr, lambda _pr: constants.TARGET_BRANCH) == ("a.py",)


def test_changed_files_logs_the_resolved_trunk_of_a_refused_base(caplog):
    pr = _files_pr("a.py", base_ref="part-1")

    with caplog.at_level(logging.WARNING, logger="greenlight"):
        assert merge_authz.changed_files(pr, lambda _pr: "release/2.9") is None

    assert pr.get_files_calls == 0
    assert "its native stack trunk is 'release/2.9'" in caplog.text


def test_a_failing_resolve_trunk_propagates_from_changed_files():
    def resolve(_pr: object) -> str | None:
        raise OSError("lookup down")

    with pytest.raises(OSError, match="lookup down"):
        merge_authz.changed_files(_files_pr("a.py", base_ref="part-1"), resolve)


def test_changed_files_lists_the_filenames_of_a_branch_based_on_main():
    assert merge_authz.changed_files(_files_pr("a.py", "b.py")) == ("a.py", "b.py")


def test_changed_files_lists_the_filenames_of_a_branch_based_on_main_whatever_its_native_stack():
    pr = _stacked_pr(_stack("release/2.9"), "a.py", base_ref=constants.TARGET_BRANCH)

    assert merge_authz.changed_files(pr) == ("a.py",)


def test_changed_files_lists_every_filename_of_a_listing_at_the_file_cap():
    filenames = [f"f{index}.py" for index in range(constants.MAX_DIFF_FILES)]

    assert merge_authz.changed_files(_files_pr(*filenames)) == tuple(filenames)


def test_changed_files_of_a_listing_over_the_file_cap_is_none_after_reading_one_entry_past_it():
    listing = iter([_FakePRFile(f"f{index}.py") for index in range(3000)])

    assert merge_authz.changed_files(_FakeFilesPR(listing, changed_files=3000)) is None
    assert len(list(listing)) == 3000 - constants.MAX_DIFF_FILES - 1


def test_changed_files_counts_a_repeated_path_toward_the_file_cap():
    filenames = [f"f{index}.py" for index in range(constants.MAX_DIFF_FILES)]

    assert merge_authz.changed_files(_files_pr(*filenames, filenames[-1], "a.py")) is None


def test_changed_files_includes_the_previous_path_of_a_rename():
    pr = _FakeFilesPR([_FakePRFile("docs/foo.py", previous_filename="torch/foo.py"), _FakePRFile("docs/a.md")])

    # A rename deletes its previous path, so a docs-only rule must not cover a move out of torch/.
    assert merge_authz.changed_files(pr) == ("docs/foo.py", "torch/foo.py", "docs/a.md")
    rule = merge_authz.compile_rule("docs", ["docs/**"], frozenset())
    assert not rule.covers(merge_authz.changed_files(pr) or ())


def test_changed_files_caps_listed_entries_not_the_paths_renames_expand_to():
    entries = [
        _FakePRFile(f"new{index}.py", previous_filename=f"old{index}.py") for index in range(constants.MAX_DIFF_FILES)
    ]

    paths = merge_authz.changed_files(_FakeFilesPR(entries))

    assert paths is not None
    assert len(paths) == 2 * constants.MAX_DIFF_FILES


def test_changed_files_of_an_empty_listing_is_none(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="greenlight"):
        assert merge_authz.changed_files(_files_pr()) is None

    assert "PR lists no changed files" in caplog.text


@pytest.mark.parametrize("reported", [1, 3, 0])
def test_changed_files_of_a_listing_whose_count_differs_from_the_prs_is_none(
    caplog: pytest.LogCaptureFixture, reported: int
) -> None:
    pr = _FakeFilesPR([_FakePRFile("a.py"), _FakePRFile("b.py")], changed_files=reported)

    with caplog.at_level(logging.WARNING, logger="greenlight"):
        assert merge_authz.changed_files(pr) is None

    assert f"PR lists 2 files but reports {reported} changed" in caplog.text


def test_changed_files_counts_a_filename_listed_twice_once_against_the_prs_count() -> None:
    # A file replaced by a symlink is listed as removed and added, but GitHub counts it once.
    pr = _FakeFilesPR([_FakePRFile("pin.txt"), _FakePRFile("pin.txt"), _FakePRFile("b.py")], changed_files=2)

    assert merge_authz.changed_files(pr) == ("pin.txt", "pin.txt", "b.py")


def test_resolve_merge_rules_reads_the_named_repo_and_names_it_in_errors():
    client = _client("- name: CI\n  approved_by: [Alice]\n")

    assert merge_authz.resolve_merge_rules(client, "pytorch/vision").authorized == frozenset({"alice"})
    assert client.get_repo_names == ["pytorch/vision"]
    with pytest.raises(ValueError, match=r"pytorch/vision/\.github/merge_rules\.yaml must be a list"):
        merge_authz.resolve_merge_rules(_client("a: 1\n"), "pytorch/vision")
    with pytest.raises(ValueError, match=r"pytorch/vision/\.github/merge_rules\.yaml: merge rule must be a mapping"):
        merge_authz.resolve_merge_rules(_client("- 1\n"), "pytorch/vision")


def test_resolve_authorized_logins_defaults_to_the_target_repo():
    client = _client("- name: CI\n  approved_by: [Alice]\n")

    assert merge_authz.resolve_authorized_logins(client) == frozenset({"alice"})
    assert client.get_repo_names == [constants.TARGET_REPO]
