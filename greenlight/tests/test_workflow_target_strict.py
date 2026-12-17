"""Tests for ``greenlight target --strict`` on a repo other than pytorch/pytorch: the live admission.

The repo is read through a fake GitHub client that answers ``GET /repos/{repo}`` and the contents
read of ``.github/greenlight/config.yml`` as GitHub would, so the scan's own ``fetch_identity``,
``read_settings`` and ``identity_problem`` decide.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

import pytest
from github import GithubException

from greenlight import repo_config, workflow_target
from greenlight.constants import REPO_CONFIG_PATH
from greenlight.exit_codes import EXIT_OK
from greenlight.repo_config import RepoEntry, Settings
from tests.test_workflow_target import SHA, assert_refused, run_target, strict_argv

if TYPE_CHECKING:
    from github import Github

    from greenlight.workflow_target import BuildClient

_TOKEN = "read-only-token"
_ENV = {workflow_target.TOKEN_ENV: _TOKEN}
_SHADOW = "status_comment: greenlight\nsafety: gate\neligibility: merge_rules\nmode: shadow\n"


class _Content:
    type = "file"
    encoding = "base64"

    def __init__(self, text: str) -> None:
        self.decoded_content = text.encode()
        self.size = len(self.decoded_content)


class _Repo:
    def __init__(self, contents: object) -> None:
        self.contents = contents
        self.paths: list[str] = []

    def get_contents(self, path: str) -> object:
        self.paths.append(path)
        if isinstance(self.contents, BaseException):
            raise self.contents
        return self.contents


class _Requester:
    def __init__(self, identity: dict[str, object] | BaseException) -> None:
        self.identity = identity
        self.calls: list[tuple[str, str]] = []

    def requestJsonAndCheck(self, verb: str, url: str) -> tuple[dict[str, str], object]:
        self.calls.append((verb, url))
        if isinstance(self.identity, BaseException):
            raise self.identity
        return {}, self.identity


class _Client:
    def __init__(self, identity: dict[str, object] | BaseException, contents: object) -> None:
        self.requester = _Requester(identity)
        self.repo = _Repo(contents)
        self.names: list[str] = []
        self.closed = 0

    def get_repo(self, full_name_or_id: str) -> _Repo:
        self.names.append(full_name_or_id)
        return self.repo

    def close(self) -> None:
        self.closed += 1


def _identity(full_name: str = "pytorch/vision", *, private: bool = False, branch: str = "main") -> dict[str, object]:
    return {"full_name": full_name, "private": private, "default_branch": branch}


def _builder(client: _Client, tokens: list[str]) -> BuildClient:
    def build(token: str) -> Github:
        tokens.append(token)
        return cast("Github", client)

    return build


def _run(client: _Client, repo: str = "pytorch/vision", env: dict[str, str] | None = None) -> tuple[int, list[str]]:
    tokens: list[str] = []
    rc = run_target(strict_argv(repo), env=_ENV if env is None else env, build_client=_builder(client, tokens))
    return rc, tokens


def test_an_admitted_repo_prints_its_outputs(capsys):
    client = _Client(_identity(), _Content(_SHADOW))
    rc, tokens = _run(client)
    assert rc == EXIT_OK
    assert capsys.readouterr() == (
        "repo=pytorch/vision\nowner=pytorch\nname=vision\npr_number=12\n"
        f"head_sha={SHA}\ncheckout=target\ndrci_poke=false\n",
        "",
    )
    assert tokens == [_TOKEN]
    assert client.requester.calls == [("GET", "/repos/pytorch/vision")]
    assert (client.names, client.repo.paths) == (["pytorch/vision"], [REPO_CONFIG_PATH])
    assert client.closed == 1


@pytest.mark.parametrize("env", [{}, {workflow_target.TOKEN_ENV: ""}, {"GITHUB_TOKEN": _TOKEN}])
def test_no_token_is_refused_before_any_client(capsys, env):
    rc, tokens = _run(_Client(_identity(), _Content(_SHADOW)), env=env)
    assert_refused(capsys, rc, f"{workflow_target.TOKEN_ENV} is required")
    assert tokens == []


@pytest.mark.parametrize(
    ("identity", "needle"),
    [
        (_identity("pytorch/Vision"), "GitHub names it 'pytorch/Vision'"),
        (_identity(private=True), "it is private"),
        (_identity(branch="master"), "its default branch is 'master'"),
    ],
    ids=["renamed", "private", "not-main"],
)
def test_an_identity_problem_is_refused(capsys, identity, needle):
    client = _Client(identity, _Content(_SHADOW))
    assert_refused(capsys, _run(client)[0], needle)
    assert client.closed == 1


def test_a_failed_identity_read_is_refused_and_closes_the_client(capsys):
    client = _Client(GithubException(404, {"message": "Not Found"}, {}), _Content(_SHADOW))
    assert_refused(capsys, _run(client)[0], "GithubException")
    assert client.closed == 1


def test_an_unexpected_identity_shape_is_refused(capsys):
    assert_refused(capsys, _run(_Client({"full_name": "pytorch/vision"}, _Content(_SHADOW)))[0], "unexpected shape")


@pytest.mark.parametrize(
    ("contents", "needle"),
    [
        (GithubException(404, {"message": "Not Found"}, {}), "has no usable GreenLight config (absent)"),
        (RuntimeError("boom"), "has no usable GreenLight config (config unreadable"),
        (_Content("mode: [\n"), "has no usable GreenLight config (invalid config"),
        (_Content(_SHADOW.replace("shadow", "sideways")), "has no usable GreenLight config (invalid config"),
        (_Content(_SHADOW.replace("greenlight", "drci")), "status_comment: drci is only for"),
        (_Content(_SHADOW + "surprise: 1\n"), "is not served (safety-only: unknown key(s)"),
        (_Content(_SHADOW.replace("shadow", "off")), "has mode: off"),
    ],
    ids=["absent", "unreadable", "unparseable", "bad-enum", "drci-elsewhere", "safety-only", "off"],
)
def test_a_repo_the_scan_would_not_review_is_refused(capsys, contents, needle):
    client = _Client(_identity(), contents)
    assert_refused(capsys, _run(client)[0], needle)
    assert client.closed == 1


@pytest.mark.parametrize(("status_comment", "poke"), [("drci", "true"), ("greenlight", "false")])
def test_drci_poke_follows_the_entrys_status_comment(monkeypatch, capsys, status_comment, poke):
    entry = RepoEntry("pytorch/vision", status_comment, "gate", "merge_rules", "active")
    monkeypatch.setattr(repo_config, "read_settings", lambda client, repo: Settings(repo, "valid", entry, served=True))
    assert _run(_Client(_identity(), None))[0] == EXIT_OK
    assert capsys.readouterr().out.endswith(f"drci_poke={poke}\n")


def test_an_unreadable_kind_is_refused_even_with_an_entry(monkeypatch, capsys):
    entry = RepoEntry("pytorch/vision", "greenlight", "gate", "merge_rules", "shadow")
    settings = Settings("pytorch/vision", "unreadable", entry, served=True, problem="config unreadable, serving last")
    monkeypatch.setattr(repo_config, "read_settings", lambda client, repo: settings)
    assert_refused(capsys, _run(_Client(_identity(), None))[0], "config unreadable, serving last")
