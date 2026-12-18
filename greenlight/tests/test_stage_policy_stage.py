"""Spec tests for stage-policy.py ``stage``: copy the trusted checkout's review policy into place.

A good policy is copied with mode 0644 (parents created) and ``policy_missing=false`` printed. A bad
one writes nothing: pytorch/pytorch fails (exit 1, its review job fails as before), any other repo
prints ``policy_missing=true`` and exits 0 so the workflow records the canned no-policy NO_LAND. A
trusted directory that is missing or not a plain directory always fails.
"""

from __future__ import annotations

import os
import stat
from typing import TYPE_CHECKING

import pytest

from tests.test_stage_policy import load_stage_policy, run_script
from tests.test_stage_policy_check import GOOD_POLICY

if TYPE_CHECKING:
    import subprocess
    from collections.abc import Callable
    from pathlib import Path

_OTHER = "pytorch/test-infra"
_PRIMARY = "pytorch/pytorch"


def _trusted(tmp_path: Path, content: bytes = GOOD_POLICY.encode()) -> Path:
    trusted = tmp_path / "trusted-main-skills"
    policy = trusted / ".github" / "greenlight" / "SKILL.md"
    policy.parent.mkdir(parents=True)
    policy.write_bytes(content)
    return trusted


def _stage(repo: str, trusted: Path, dest: Path) -> subprocess.CompletedProcess[str]:
    return run_script("stage", "--repo", repo, "--trusted", str(trusted), "--dest", str(dest))


def test_a_good_policy_is_copied_with_mode_0644(tmp_path):
    trusted = _trusted(tmp_path, GOOD_POLICY.encode() + "café\n".encode())
    dest = tmp_path / "ws" / ".claude" / "skills" / "greenlight-review" / "SKILL.md"
    old_umask = os.umask(0o077)
    try:
        result = _stage(_OTHER, trusted, dest)
    finally:
        os.umask(old_umask)
    assert (result.returncode, result.stdout, result.stderr) == (0, "policy_missing=false\n", "")
    assert dest.read_bytes() == (trusted / ".github" / "greenlight" / "SKILL.md").read_bytes()
    assert stat.S_IMODE(dest.stat().st_mode) == 0o644
    assert [path.name for path in dest.parent.iterdir()] == ["SKILL.md"]


def test_the_primary_stages_a_good_policy_too(tmp_path):
    dest = tmp_path / "SKILL.md"
    result = _stage(_PRIMARY, _trusted(tmp_path), dest)
    assert (result.returncode, result.stdout) == (0, "policy_missing=false\n")
    assert dest.read_text(encoding="utf-8") == GOOD_POLICY


def test_a_symlink_at_dest_is_replaced_not_followed(tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("keep", encoding="utf-8")
    dest = tmp_path / "SKILL.md"
    dest.symlink_to(outside)
    assert _stage(_OTHER, _trusted(tmp_path), dest).returncode == 0
    assert not dest.is_symlink()
    assert outside.read_text(encoding="utf-8") == "keep"


def _no_github(trusted: Path) -> None:
    (trusted / ".github" / "greenlight" / "SKILL.md").unlink()
    (trusted / ".github" / "greenlight").rmdir()
    (trusted / ".github").rmdir()


def _no_skill(trusted: Path) -> None:
    (trusted / ".github" / "greenlight" / "SKILL.md").unlink()


def _github_is_a_file(trusted: Path) -> None:
    _no_github(trusted)
    (trusted / ".github").write_text("x", encoding="utf-8")


def _link_github(trusted: Path) -> None:
    real = trusted.parent / "elsewhere"
    (trusted / ".github").rename(real)
    (trusted / ".github").symlink_to(real)


def _link_greenlight(trusted: Path) -> None:
    real = trusted / "elsewhere"
    (trusted / ".github" / "greenlight").rename(real)
    (trusted / ".github" / "greenlight").symlink_to(real)


def _link_skill(trusted: Path) -> None:
    skill = trusted / ".github" / "greenlight" / "SKILL.md"
    real = trusted / "README.md"
    skill.rename(real)
    skill.symlink_to(real)


def _skill_is_a_dir(trusted: Path) -> None:
    _no_skill(trusted)
    (trusted / ".github" / "greenlight" / "SKILL.md").mkdir()


def _content(data: bytes) -> Callable[[Path], None]:
    def write(trusted: Path) -> None:
        (trusted / ".github" / "greenlight" / "SKILL.md").write_bytes(data)

    return write


_BAD = {
    "no-github": (_no_github, "is missing from"),
    "no-skill": (_no_skill, "is missing from"),
    "github-is-a-file": (_github_is_a_file, "is missing from"),
    "github-symlink": (_link_github, ".github is a symlink"),
    "greenlight-symlink": (_link_greenlight, "greenlight is a symlink"),
    "skill-symlink": (_link_skill, "SKILL.md is a symlink"),
    "skill-is-a-dir": (_skill_is_a_dir, "is not a regular file"),
    "empty": (_content(b""), "is empty"),
    "not-utf8": (_content(GOOD_POLICY.encode() + b"\xff\xfe"), "is not UTF-8"),
    "nul-and-not-utf8": (_content(b"\x00\x80"), "is not UTF-8"),
    "policy-problem": (_content(b"- LAND: `security_risk`\n"), "the '- LAND:' bullet offers"),
}


@pytest.mark.parametrize("case", list(_BAD))
def test_a_bad_policy_fails_the_primary(tmp_path, case):
    breaks, needle = _BAD[case]
    trusted = _trusted(tmp_path)
    breaks(trusted)
    dest = tmp_path / "out" / "SKILL.md"
    result = _stage(_PRIMARY, trusted, dest)
    assert result.returncode == 1
    assert result.stdout == ""
    assert f"no valid review policy for {_PRIMARY}: " in result.stderr
    assert needle in result.stderr
    assert not dest.parent.exists()


@pytest.mark.parametrize("case", list(_BAD))
def test_a_bad_policy_is_missing_for_another_repo(tmp_path, case):
    breaks, needle = _BAD[case]
    trusted = _trusted(tmp_path)
    breaks(trusted)
    dest = tmp_path / "SKILL.md"
    dest.write_text("earlier", encoding="utf-8")
    result = _stage(_OTHER, trusted, dest)
    assert (result.returncode, result.stdout) == (0, "policy_missing=true\n")
    assert needle in result.stderr
    assert dest.read_text(encoding="utf-8") == "earlier"


def test_a_policy_resolving_outside_the_trusted_dir_is_bad(tmp_path, monkeypatch, capsys):
    module = load_stage_policy()
    trusted = _trusted(tmp_path)
    real = os.path.realpath

    def escaping(path: str) -> str:
        return "/elsewhere/SKILL.md" if path.endswith("SKILL.md") else real(path)

    monkeypatch.setattr(module.os.path, "realpath", escaping)
    dest = tmp_path / "SKILL.md"
    assert module.main(["stage", "--repo", _OTHER, "--trusted", str(trusted), "--dest", str(dest)]) == 0
    out, err = capsys.readouterr()
    assert out == "policy_missing=true\n"
    assert "resolves outside" in err
    assert not dest.exists()


def _missing(tmp_path: Path) -> Path:
    return tmp_path / "absent"


def _a_file(tmp_path: Path) -> Path:
    path = tmp_path / "file"
    path.write_text("x", encoding="utf-8")
    return path


def _a_symlink(tmp_path: Path) -> Path:
    link = tmp_path / "link"
    link.symlink_to(_trusted(tmp_path))
    return link


@pytest.mark.parametrize("repo", [_PRIMARY, _OTHER])
@pytest.mark.parametrize("make", [_missing, _a_file, _a_symlink], ids=["missing", "file", "symlink"])
def test_an_unusable_trusted_dir_always_fails(tmp_path, repo, make):
    dest = tmp_path / "out" / "SKILL.md"
    result = _stage(repo, make(tmp_path), dest)
    assert result.returncode == 1
    assert result.stdout == ""
    assert "is not an existing, non-symlink directory" in result.stderr
    assert not dest.parent.exists()


def test_a_failed_write_fails_and_leaves_no_temp_file(tmp_path, monkeypatch, capsys):
    module = load_stage_policy()

    def failing(fd: int, mode: int) -> None:
        raise PermissionError("chmod refused")

    monkeypatch.setattr(module.os, "fchmod", failing)
    dest = tmp_path / "out" / "SKILL.md"
    argv = ["stage", "--repo", _OTHER, "--trusted", str(_trusted(tmp_path)), "--dest", str(dest)]
    assert module.main(argv) == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert "unexpected error: PermissionError: chmod refused" in err
    assert list(dest.parent.iterdir()) == []


def test_stage_requires_every_option(tmp_path):
    result = run_script("stage", "--repo", _OTHER, "--trusted", str(_trusted(tmp_path)))
    assert result.returncode == 2
    assert result.stdout == ""
