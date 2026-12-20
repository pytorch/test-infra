"""Tests for ``greenlight target``: the offline checks, both modes' outputs and the command's plumbing.

The live admission of a repo other than pytorch/pytorch under ``--strict`` is covered in
test_workflow_target_strict.py.
"""

from __future__ import annotations

import subprocess
import sys
from typing import TYPE_CHECKING

import pytest

from greenlight import cli, workflow_target
from greenlight.exit_codes import EXIT_FAILURE, EXIT_OK
from tests.test_stage_policy import SCRIPT, load_stage_policy

if TYPE_CHECKING:
    from github import Github

    from greenlight.workflow_target import BuildClient

SHA = "0123456789abcdef0123456789abcdef01234567"
PRIMARY_OUTPUTS = (
    "repo=pytorch/pytorch\n"
    "owner=pytorch\n"
    "name=pytorch\n"
    "pr_number=12\n"
    f"head_sha={SHA}\n"
    "checkout=pytorch\n"
    "drci_poke=true\n"
)

_BAD_REPOS = [
    "pytorch",
    "pytorch/",
    "/pytorch",
    "pytorch/a/b",
    "pytorch/a b",
    "pytorch/.",
    "pytorch/..",
    "./vision",
    "facebook/react",
    "PyTorch/vision",
    "pytorchx/vision",
    " pytorch/vision",
    "pytorch/vision\n",
    "pytorch/vision\x00",
]
_BAD_PRS = ["", "0", "012", "+12", "-12", "1.0", " 12", "12 ", "12\n", "\uff11\uff12", "\u0661\u0662", "1_2", "0x1"]
_BAD_SHAS = ["", "a" * 39, "a" * 41, "g" * 40, f"{SHA}\n", f" {SHA}"]


def unreachable_client(token: str) -> Github:
    raise AssertionError(f"no GitHub client may be built here (token {token!r})")


def run_target(
    argv: list[str], env: dict[str, str] | None = None, build_client: BuildClient = unreachable_client
) -> int:
    args = cli.build_parser().parse_args(["target", *argv])
    return workflow_target.run(args, env={} if env is None else env, build_client=build_client)


def strict_argv(repo: str = "", pr: str = "12", head_sha: str = SHA) -> list[str]:
    return ["--strict", "--repo", repo, "--pr", pr, "--head-sha", head_sha]


def offline_argv(
    repo: str = "", review_repo: str = "pytorch/pytorch", poke: str = "true", pr: str = "12", head_sha: str = SHA
) -> list[str]:
    return [
        *("--offline", "--repo", repo, "--review-repo", review_repo, "--drci-poke", poke),
        *("--pr", pr, "--head-sha", head_sha),
    ]


def assert_refused(capsys: pytest.CaptureFixture[str], rc: int, needle: str) -> None:
    out, err = capsys.readouterr()
    assert rc == EXIT_FAILURE
    assert out == ""
    assert err.startswith("greenlight target: ")
    assert err.count("\n") == 1
    assert needle in err, err


@pytest.mark.parametrize("repo", ["", "pytorch/pytorch"])
def test_strict_primary_prints_its_outputs_in_order_with_no_read(capsys, repo):
    assert run_target(strict_argv(repo)) == EXIT_OK
    assert capsys.readouterr() == (PRIMARY_OUTPUTS, "")


def test_an_uppercase_head_sha_is_lowercased(capsys):
    assert run_target(strict_argv(head_sha=SHA.upper())) == EXIT_OK
    assert f"head_sha={SHA}\n" in capsys.readouterr().out


@pytest.mark.parametrize("repo", _BAD_REPOS)
@pytest.mark.parametrize("mode", ["strict", "offline"])
def test_a_bad_repo_is_refused_in_both_modes(capsys, repo, mode):
    argv = strict_argv(repo) if mode == "strict" else offline_argv(repo, review_repo=repo)
    assert_refused(capsys, run_target(argv), "ValueError")


@pytest.mark.parametrize("pr", _BAD_PRS)
def test_a_bad_pr_is_refused(capsys, pr):
    assert_refused(capsys, run_target(strict_argv(pr=pr)), "pr must be a positive decimal number")


@pytest.mark.parametrize("head_sha", _BAD_SHAS)
def test_a_bad_head_sha_is_refused(capsys, head_sha):
    assert_refused(capsys, run_target(strict_argv(head_sha=head_sha)), "head_sha must be")


def test_offline_primary_prints_its_outputs(capsys):
    assert run_target(offline_argv(head_sha=SHA.upper())) == EXIT_OK
    assert capsys.readouterr() == (PRIMARY_OUTPUTS, "")


@pytest.mark.parametrize("poke", ["true", "false"])
def test_offline_other_repo_carries_the_reviews_drci_poke(capsys, poke):
    assert run_target(offline_argv("pytorch/vision", "pytorch/vision", poke)) == EXIT_OK
    assert capsys.readouterr().out == (
        "repo=pytorch/vision\nowner=pytorch\nname=vision\npr_number=12\n"
        f"head_sha={SHA}\ncheckout=target\ndrci_poke={poke}\n"
    )


@pytest.mark.parametrize(
    ("repo", "review_repo"),
    [("", ""), ("", "pytorch/vision"), ("pytorch/vision", "pytorch/Vision"), ("pytorch/vision", "pytorch/pytorch")],
)
def test_offline_refuses_a_review_repo_other_than_the_dispatchs(capsys, repo, review_repo):
    rc = run_target(offline_argv(repo, review_repo, "false"))
    assert_refused(capsys, rc, "is not the dispatch's")


@pytest.mark.parametrize("poke", ["", "True", "FALSE", "1", "yes", "true\n"])
def test_offline_refuses_a_drci_poke_that_is_not_a_flag(capsys, poke):
    rc = run_target(offline_argv("pytorch/vision", "pytorch/vision", poke))
    assert_refused(capsys, rc, "drci_poke must be true or false")


def test_offline_refuses_false_for_the_primary(capsys):
    assert_refused(capsys, run_target(offline_argv(poke="false")), "must be true for")


def test_offline_checks_the_pr_and_head_sha(capsys):
    assert_refused(capsys, run_target(offline_argv(pr="07")), "pr must be")
    assert_refused(capsys, run_target(offline_argv(head_sha="a" * 39)), "head_sha must be")


@pytest.mark.parametrize("missing", ["--review-repo", "--drci-poke"])
def test_offline_requires_the_reviews_outputs(capsys, missing):
    values = {"--review-repo": "pytorch/pytorch", "--drci-poke": "true"}
    extra = [part for flag, value in values.items() if flag != missing for part in (flag, value)]
    rc = run_target(["--offline", "--repo", "", *extra, "--pr", "12", "--head-sha", SHA])
    assert_refused(capsys, rc, "--offline requires --review-repo and --drci-poke")


@pytest.mark.parametrize("extra", [["--review-repo", "pytorch/pytorch"], ["--drci-poke", "true"]])
def test_strict_refuses_the_offline_only_flags(capsys, extra):
    assert_refused(capsys, run_target([*strict_argv(), *extra]), "only for --offline")


def test_github_output_is_appended_to(tmp_path, capsys):
    output = tmp_path / "github_output"
    output.write_text("earlier=1\n", encoding="utf-8")
    assert run_target([*strict_argv(), "--github-output", str(output)]) == EXIT_OK
    assert output.read_text(encoding="utf-8") == "earlier=1\n" + PRIMARY_OUTPUTS
    assert capsys.readouterr() == ("", "")


def test_a_refusal_leaves_the_github_output_untouched(tmp_path, capsys):
    output = tmp_path / "github_output"
    output.write_text("earlier=1\n", encoding="utf-8")
    assert_refused(capsys, run_target([*strict_argv(pr="0"), "--github-output", str(output)]), "pr must be")
    assert output.read_text(encoding="utf-8") == "earlier=1\n"


def test_an_unwritable_github_output_fails(tmp_path, capsys):
    assert_refused(capsys, run_target([*strict_argv(), "--github-output", str(tmp_path)]), "IsADirectoryError")


def test_run_reads_the_process_environment_by_default(monkeypatch, capsys):
    monkeypatch.delenv(workflow_target.TOKEN_ENV, raising=False)
    args = cli.build_parser().parse_args(["target", *strict_argv("pytorch/vision")])
    assert_refused(capsys, workflow_target.run(args), f"{workflow_target.TOKEN_ENV} is required")


@pytest.mark.parametrize(
    ("repo", "checkout"),
    [("pytorch/pytorch", "pytorch"), ("pytorch/test-infra", "target"), ("pytorch/vision", "target")],
)
def test_checkout_naming_matches_stage_policy(repo, checkout):
    assert workflow_target.checkout_dirname(repo) == checkout
    assert load_stage_policy().checkout_dir(repo) == checkout
    result = subprocess.run(  # noqa: S603
        [sys.executable, str(SCRIPT), "checkout-dir", repo], capture_output=True, text=True, check=True
    )
    assert result.stdout == f"{checkout}\n"
