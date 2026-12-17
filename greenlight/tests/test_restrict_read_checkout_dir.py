"""Spec tests for restrict-read.py's optional checkout directory argument.

``restrict-read.py [<checkout_dir>]`` confines reads to $GITHUB_WORKSPACE/<checkout_dir> (default
``pytorch``) instead of a hardcoded ./pytorch. A value that is not one plain directory name, or a
second argument, must make every invocation block (exit 2): a misconfigured hook may only deny.
"""

import importlib.util
import json
import os
from pathlib import Path
from types import ModuleType

import pytest

from tests.test_restrict_read import _SCRIPT, _event, _run

_INVALID_NAMES = ["", "a/b", "/abs", "a\\b", ".", "..", ".git", ".GIT", "-x", "--help"]


def _workspace(tmp_path: Path, *checkouts: str) -> Path:
    ws = tmp_path / "ws"
    for checkout in checkouts:
        (ws / checkout).mkdir(parents=True)
    return ws


def _file(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x", encoding="utf-8")
    return path


def _load_hook() -> ModuleType:
    spec = importlib.util.spec_from_file_location("restrict_read_hook", _SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_explicit_default_matches_no_argument(tmp_path):
    ws = _workspace(tmp_path, "pytorch")
    target = _file(ws / "pytorch" / "a.py")
    for args in [(), ("pytorch",)]:
        assert _run(_event("Read", file_path=str(target)), workspace=ws, args=args).returncode == 0


def test_default_does_not_read_the_target_checkout(tmp_path):
    ws = _workspace(tmp_path, "pytorch", "target")
    result = _run(_event("Read", file_path=str(_file(ws / "target" / "a.py"))), workspace=ws)
    assert result.returncode == 2
    assert "./pytorch, " in result.stderr


def test_target_reads_its_checkout(tmp_path):
    ws = _workspace(tmp_path, "target")
    target = _file(ws / "target" / "src" / "a.py")
    assert _run(_event("Read", file_path=str(target)), workspace=ws, args=("target",)).returncode == 0
    glob = _event("Glob", path=str(ws / "target"), pattern="**/*.py")
    assert _run(glob, workspace=ws, args=("target",)).returncode == 0


def test_target_still_allows_the_trusted_claude_dirs(tmp_path):
    ws = _workspace(tmp_path, "target")
    skill = _file(ws / ".claude" / "skills" / "greenlight-review" / "SKILL.md")
    assert _run(_event("Read", file_path=str(skill)), workspace=ws, args=("target",)).returncode == 0


def test_target_does_not_read_the_pytorch_checkout(tmp_path):
    ws = _workspace(tmp_path, "pytorch", "target")
    result = _run(_event("Read", file_path=str(_file(ws / "pytorch" / "a.py"))), workspace=ws, args=("target",))
    assert result.returncode == 2
    assert "outside the allowed roots (./target, " in result.stderr


def test_target_blocks_its_git_dir(tmp_path):
    ws = _workspace(tmp_path, "target")
    result = _run(_event("Read", file_path=str(ws / "target" / ".git" / "config")), workspace=ws, args=("target",))
    assert result.returncode == 2
    assert ".git" in result.stderr


def test_target_blocks_a_sibling_sharing_its_prefix(tmp_path):
    ws = _workspace(tmp_path, "target")
    result = _run(_event("Read", file_path=str(_file(ws / "target-evil" / "a.py"))), workspace=ws, args=("target",))
    assert result.returncode == 2


@pytest.mark.parametrize("tool", ["Glob", "Grep"])
def test_target_rewrites_a_pathless_search_to_its_checkout(tmp_path, tool):
    ws = _workspace(tmp_path, "target")
    result = _run(_event(tool, pattern="x"), workspace=ws, args=("target",))
    assert result.returncode == 0, result.stderr
    output = json.loads(result.stdout)["hookSpecificOutput"]
    assert output["updatedInput"]["path"] == os.path.join(str(ws), "target")
    assert output["permissionDecisionReason"] == "path-less Glob/Grep defaulted to ./target"


def test_target_names_its_checkout_in_refusals(tmp_path):
    ws = _workspace(tmp_path, "target")
    absolute = _run(_event("Glob", pattern="/etc/*"), workspace=ws, args=("target",))
    assert absolute.returncode == 2
    assert "relative glob under ./target." in absolute.stderr
    missing = _run({"tool_name": "Read", "tool_input": {}}, workspace=ws, args=("target",))
    assert missing.returncode == 2
    assert "file_path under ./target." in missing.stderr


@pytest.mark.parametrize("name", _INVALID_NAMES)
def test_an_unsafe_checkout_dir_blocks_every_invocation(tmp_path, name):
    ws = _workspace(tmp_path, "pytorch")
    target = _file(ws / "pytorch" / "a.py")
    for event in [_event("Read", file_path=str(target)), _event("Grep", pattern="x")]:
        result = _run(event, workspace=ws, args=(name,))
        assert result.returncode == 2
        assert "is not a plain directory name" in result.stderr
        assert result.stdout == ""


def test_two_arguments_block_every_invocation(tmp_path):
    ws = _workspace(tmp_path, "pytorch", "target")
    target = _file(ws / "pytorch" / "a.py")
    result = _run(_event("Read", file_path=str(target)), workspace=ws, args=("pytorch", "target"))
    assert result.returncode == 2
    assert "at most one checkout directory argument, got 2" in result.stderr


def test_a_nul_in_the_checkout_dir_blocks(capsys):
    assert _load_hook().main(["tar\0get"]) == 2
    assert "is not a plain directory name" in capsys.readouterr().err


def test_main_reads_the_process_arguments(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["restrict-read.py", "a", "b"])
    assert _load_hook().main() == 2
    assert "got 2" in capsys.readouterr().err
