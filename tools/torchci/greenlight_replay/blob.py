"""Read one file's exact bytes out of a commit of the sweep's bare clone.

``read_regular_file`` lists the path with ``ls-tree`` and reads the blob with
``cat-file``, so neither a checkout nor ``.gitattributes`` filters touch the bytes.
Its git calls go through ``checkout``'s confined helpers.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Sequence
from pathlib import Path

from torchci.greenlight_replay.checkout import _git, git_env, GitError


__all__ = ["read_regular_file"]

_OID_RE = re.compile(r"\A[0-9a-f]{40}(?:[0-9a-f]{24})?\Z")
_REGULAR_FILE_MODES = ("100644", "100755")


def read_regular_file(bare_clone: Path, commit: str, path: str) -> bytes:
    """The bytes of the regular file at ``path`` in ``commit`` of ``bare_clone``.

    Refuses a missing or empty file and anything that is not a regular file: a
    symlink holds its target's name, not the content, and a submodule or a
    directory holds no content at all.
    """
    if not path or path.startswith(("-", "/")):
        raise GitError(f"refusing a path that is not repository-relative: {path!r}")
    listed = _git(
        ["ls-tree", "--full-tree", "-z", commit, "--", path],
        cwd=bare_clone,
        ceiling=bare_clone.parent,
        timeout_s=120,
    )
    entries = [entry for entry in listed.stdout.split("\0") if entry]
    meta, _, name = entries[0].partition("\t") if len(entries) == 1 else ("", "", "")
    fields = meta.split()
    if name != path or len(fields) != 3:
        raise GitError(f"{commit} has no {path}")
    mode, kind, oid = fields
    if kind != "blob" or mode not in _REGULAR_FILE_MODES or not _OID_RE.match(oid):
        raise GitError(
            f"{path} at {commit} is not a regular file (mode {mode}, {kind})"
        )
    content = _git_bytes(
        ["cat-file", "blob", oid], cwd=bare_clone, ceiling=bare_clone.parent
    )
    if not content:
        raise GitError(f"{path} at {commit} is empty")
    return content


def _git_bytes(
    args: Sequence[str], *, cwd: Path, ceiling: Path, timeout_s: int = 600
) -> bytes:
    """``_git`` for output that has to arrive as the exact bytes git wrote."""
    completed = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        env=git_env(ceiling, lazy_fetch=True),
        capture_output=True,
        timeout=timeout_s,
        check=False,
    )
    if completed.returncode != 0:
        stderr = completed.stderr.decode("utf-8", "replace").strip()
        raise GitError(
            f"git {' '.join(args)} failed in {cwd} (exit {completed.returncode}): "
            f"{stderr}"
        )
    return completed.stdout
