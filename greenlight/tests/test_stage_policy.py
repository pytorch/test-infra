"""Spec tests for stage-policy.py's ``checkout-dir`` and ``touches``, and the script's command line.

stage-policy.py is a standalone hook script outside the greenlight package: it is loaded through
importlib for its functions and run as a subprocess under the same interpreter for its command line,
the way the reviewer workflow and the replay harness run it. ``check-policy`` is covered in
test_stage_policy_check.py and ``stage`` in test_stage_policy_stage.py.
"""

from __future__ import annotations

import functools
import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from types import ModuleType

SCRIPT = Path(__file__).resolve().parents[2] / ".claude" / "hooks" / "greenlight" / "stage-policy.py"
_HEADER = "diff --git a/{0} b/{0}\nindex 1..2 100644\n--- a/{0}\n+++ b/{0}\n@@ -1 +1 @@\n-old\n+new\n"


@functools.cache
def load_stage_policy() -> ModuleType:
    spec = importlib.util.spec_from_file_location("stage_policy_hook", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run_script(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        [sys.executable, str(SCRIPT), *args], capture_output=True, text=True, check=False
    )


def _touches(diff: str | bytes) -> bool:
    data = diff.encode("utf-8", "surrogateescape") if isinstance(diff, str) else diff
    result: bool = load_stage_policy().touches(data)
    return result


def test_script_is_present_and_executable():
    assert SCRIPT.is_file()
    assert os.access(SCRIPT, os.X_OK)


@pytest.mark.parametrize(
    ("repo", "expected"),
    [("pytorch/pytorch", "pytorch"), ("pytorch/test-infra", "target"), ("PyTorch/PyTorch", "target"), ("", "target")],
)
def test_checkout_dir(repo, expected):
    result = run_script("checkout-dir", repo)
    assert (result.returncode, result.stdout, result.stderr) == (0, f"{expected}\n", "")


@pytest.mark.parametrize(
    "path",
    [
        ".github/greenlight",
        ".github/greenlight/SKILL.md",
        ".github/greenlight/config.yml",
        ".github/greenlight/a/b/c.md",
        ".github/greenlight/my notes.md",
    ],
)
def test_a_modified_guarded_path_touches(path):
    assert _touches(_HEADER.format(path))


@pytest.mark.parametrize(
    "path",
    [
        ".github/greenlight notes.md",
        ".github/greenlightx/a",
        ".github/greenlight.md",
        ".github/workflows/greenlight-pr-review.yml",
        ".github",
        "docs/.github/greenlight/SKILL.md",
        "greenlight/SKILL.md",
    ],
)
def test_a_sibling_or_nested_path_does_not_touch(path):
    assert not _touches(_HEADER.format(path))


def test_an_empty_diff_does_not_touch():
    assert not _touches("")


def test_a_new_guarded_file_touches_through_dev_null():
    diff = (
        "diff --git a/x b/x\nnew file mode 100644\n--- /dev/null\n+++ b/.github/greenlight/config.yml\n"
        "@@ -0,0 +1 @@\n+a\n"
    )
    assert load_stage_policy().diff_paths(diff) == ["x", "x", ".github/greenlight/config.yml"]
    assert _touches(diff)


def test_a_deleted_guarded_file_touches_through_dev_null():
    diff = "diff --git a/x b/x\ndeleted file mode 100644\n--- a/.github/greenlight/SKILL.md\n+++ /dev/null\n"
    assert load_stage_policy().diff_paths(diff) == ["x", "x", ".github/greenlight/SKILL.md"]


@pytest.mark.parametrize("keyword", ["rename from", "rename to", "copy from", "copy to"])
def test_rename_and_copy_lines_name_their_path(keyword):
    diff = f"diff --git a/x b/y\nsimilarity index 100%\n{keyword} .github/greenlight/SKILL.md\n"
    assert load_stage_policy().diff_paths(diff) == ["x", "y", ".github/greenlight/SKILL.md"]
    assert _touches(diff)


def test_a_quoted_rename_line_is_unquoted():
    diff = 'diff --git a/x b/y\nrename from x\nrename to ".github/greenlight/\\303\\251.md"\n'
    assert load_stage_policy().diff_paths(diff)[-1] == ".github/greenlight/é.md"


@pytest.mark.parametrize(
    "line",
    [
        'diff --git "a/.github/greenlight/\\303\\251t\\303\\251.md" "b/.github/greenlight/\\303\\251t\\303\\251.md"',
        'diff --git "a/.github/greenlight/tab\\there" "b/.github/greenlight/tab\\there"',
        'diff --git a/x "b/.github/greenlight/quo\\"te"',
        'diff --git "a/.github/greenlight/back\\\\slash" b/x',
    ],
    ids=["octal", "escape", "quoted-new", "quoted-old"],
)
def test_a_c_quoted_diff_git_line_touches(line):
    assert _touches(line + "\n")


def test_c_quoted_escapes_are_decoded():
    line = 'diff --git "a/q\\a\\b\\t\\n\\v\\f\\r\\"\\\\\\101" b/x\n'
    assert load_stage_policy().diff_paths(line) == ['q\a\b\t\n\v\f\r"\\A', "x"]


def test_a_quoted_sibling_does_not_touch():
    assert not _touches('diff --git "a/.github/greenlight\\tnotes" "b/.github/greenlight\\tnotes"\n')


def test_a_name_with_spaces_and_its_trailing_tab_are_read():
    path = ".github/greenlight notes.md"
    diff = f"diff --git a/{path} b/{path}\n--- a/{path}\t\n+++ b/{path}\t\n"
    assert load_stage_policy().diff_paths(diff) == [path, path, path, path]
    assert not _touches(diff)


def test_every_reading_of_an_ambiguous_diff_git_line_counts():
    line = "diff --git a/x b/.github/greenlight/y b/x b/.github/greenlight/y\n"
    assert _touches(line)


def test_hunk_lines_are_not_read_as_headers():
    diff = (
        "diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1,2 +1,2 @@\n"
        "--- a/.github/greenlight/z\n+++ b/.github/greenlight/z\n"
    )
    assert load_stage_policy().diff_paths(diff) == ["x", "x", "x", "x"]
    assert not _touches(diff)


def test_a_header_after_a_hunk_is_read():
    assert _touches(_HEADER.format("x") + _HEADER.format(".github/greenlight/SKILL.md"))


def test_crlf_line_endings_are_read():
    assert _touches(_HEADER.format(".github/greenlight/SKILL.md").replace("\n", "\r\n"))
    assert not _touches(_HEADER.format("README.md").replace("\n", "\r\n"))


def test_nul_and_non_utf8_bytes_never_crash():
    body = b"diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-\x00\xff\xfe\n+\x80\n"
    assert not _touches(body)
    assert _touches(b"diff --git a/.github/greenlight/\xff b/.github/greenlight/\xff\n")
    assert _touches(b'diff --git "a/.github/greenlight/\\377" b/y\n')


@pytest.mark.parametrize(
    "diff",
    [
        "diff --git garbage\n",
        'diff --git "a/x\\q" b/x\n',
        'diff --git "a/unterminated b/x\n',
        'diff --git "a/x"trailing b/x\n',
        "diff --git a/x b/x\n--- x\n",
        'diff --git a/x b/x\n+++ "b/x"tail\n',
    ],
    ids=["no-sides", "bad-escape", "unterminated", "after-quote", "no-prefix", "after-quote-header"],
)
def test_an_unreadable_header_counts_as_touching(diff, capsys):
    assert _touches(diff)
    assert "unreadable diff header" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("path", "expected"), [(".github/greenlight/SKILL.md", "true"), (".github/greenlight notes.md", "false")]
)
def test_touches_command_prints_one_flag(tmp_path, path, expected):
    diff = tmp_path / "pr.diff"
    diff.write_bytes(_HEADER.format(path).encode() + b"+\x00\xff\n")
    result = run_script("touches", str(diff))
    assert (result.returncode, result.stdout) == (0, f"{expected}\n")


def test_touches_command_fails_on_a_read_error(tmp_path):
    result = run_script("touches", str(tmp_path / "absent.diff"))
    assert result.returncode == 1
    assert result.stdout == ""
    assert "unexpected error: FileNotFoundError" in result.stderr


def test_an_unknown_command_is_a_usage_error():
    result = run_script("frobnicate")
    assert result.returncode == 2
    assert result.stdout == ""


def test_main_reads_the_process_arguments(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["stage-policy.py", "checkout-dir", "pytorch/vision"])
    assert load_stage_policy().main() == 0
    assert capsys.readouterr().out == "target\n"
