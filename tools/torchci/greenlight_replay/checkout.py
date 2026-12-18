"""Worktree pool that materializes the reviewed repo's commits for replay.

A replay evaluates hundreds of historical PRs, each pinned to a different head SHA, and
runs several reviewers at once. The naive shape -- one shallow clone per PR -- pays the
whole clone cost per PR and keeps nothing between them. This module instead keeps ONE
shared bare blobless clone (``git clone --filter=blob:none --bare``, measured 2026-09-18
at 16 s and 256 MB against pytorch/pytorch) and hands out ``git worktree`` slots from it,
so every SHA already in the corpus is a local checkout rather than a network round trip.
Roughly 82% of the corpus head SHAs are reachable from that clone's refs; the remainder
are fetched on demand.

Two fetch shapes are needed because two kinds of SHA go missing. A commit that is simply
newer or on an unreferenced branch arrives via ``git fetch origin <sha>`` (~1.2 s). A
commit that lives only on a fork's branch is not fetchable by SHA at all -- GitHub serves
it only through the pull request ref -- so the fallback fetches ``refs/pull/<N>/head``.
Together they reached 363/363 of the sampled corpus.

Blobs are the cost that moves. A blobless clone carries commits and trees but downloads
file contents on demand, so the FIRST checkout into a fresh slot drags most of a pytorch
working tree over the network and is far slower than the ones that follow; subsequent
checkouts in the same pool reuse those blobs from the shared object store. Sizing the pool
to the parallelism and reusing slots is therefore what makes the replay affordable, not an
optimization to be tuned away later.

Reusing a slot is also the subtle hazard. ``sanitize-untrusted-checkout.sh`` deletes
tracked paths (every CLAUDE.md, AGENTS.md and .claude tree) and copies an untracked skills
tree back in, so a slot that has hosted one review is left dirty. Checking the next SHA
into it without resetting first either fails outright or, worse, silently carries the
previous PR's deletions forward -- the next PR then gets reviewed against a tree CI would
never have produced. Every acquisition therefore resets the slot before use.

Each slot is laid out as a reviewer workspace rather than as a bare checkout: the worktree
is ``<slot>/<checkout dir>`` -- ``pytorch`` unless the caller names another -- and ``<slot>``
is what the reviewer is given as ``GITHUB_WORKSPACE``. That is not cosmetic.
``restrict-read.py`` computes its allowed roots as ``<workspace>/<checkout dir>`` and
``<workspace>/.claude/{skills,hooks}``, and ``--restricted`` confines the file tools to the
``--add-dir`` roots after resolving symlinks -- so a shared workspace pointing at a per-run
checkout through a symlink would be denied, and a single shared checkout directory cannot
serve concurrent reviews at all. Giving every slot its own workspace parent satisfies both
with no indirection. The caller populates ``<slot>/.claude`` from the policy tree.

Git resolves a repository by walking UP from the working directory, so a subprocess
launched in a scratch slot acts on whatever repository encloses it -- on a machine where
``~`` is itself a repository that is a real hazard. Every git call here runs with the
repository-naming environment variables scrubbed and with ``GIT_CEILING_DIRECTORIES`` set
to the worktree's PARENT, because git stops strictly below a ceiling entry and ignores a
ceiling equal to the process working directory.
"""

from __future__ import annotations

import contextlib
import os
import re
import subprocess
import threading
from collections.abc import Iterator, Sequence
from pathlib import Path


__all__ = [
    "GitError",
    "PYTORCH_REPO_URL",
    "SCRUBBED_GIT_VARS",
    "WorktreePool",
    "git_env",
    "require_dirname",
]

PYTORCH_REPO_URL = "https://github.com/pytorch/pytorch.git"

# The checkout restrict-read.py serves reads from when it is given no directory.
PYTORCH_CHECKOUT_DIRNAME = "pytorch"

# What restrict-read.py refuses as its checkout directory, which must be one plain name.
_UNSAFE_DIRNAMES = frozenset({"", ".", "..", ".git"})
_UNSAFE_DIRNAME_CHARS = ("/", "\\", "\0")

_SHA_RE = re.compile(r"\A[0-9a-f]{40}\Z")
_OID_RE = re.compile(r"\A[0-9a-f]{40}(?:[0-9a-f]{24})?\Z")
_REGULAR_FILE_MODES = ("100644", "100755")

# Each of these names a repository outright and short-circuits the upward walk before any
# ceiling is consulted, so a ceiling alone does not confine a subprocess. Shared with
# policy.py, which applies the same list in its own confined environment rather than calling
# git_env: a plain shallow mirror has no promisor remote, so the lazy-fetch control below
# means nothing to it.
SCRUBBED_GIT_VARS = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_COMMON_DIR",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_NAMESPACE",
    "GIT_CEILING_DIRECTORIES",
)


class GitError(RuntimeError):
    """A git subprocess failed, or its result contradicts what was asked for."""


def _require_sha(head_sha: str) -> str:
    """Reject anything that is not a full lowercase hex SHA.

    The SHA arrives from a CSV column and is interpolated into a git command line, where a
    leading dash would be read as an option (``--upload-pack=`` executes a command).
    """
    if not _SHA_RE.match(head_sha or ""):
        raise GitError(f"not a full 40-character lowercase hex SHA: {head_sha!r}")
    return head_sha


def require_dirname(name: str) -> str:
    """Return ``name`` when it is one directory name ``restrict-read.py`` accepts."""
    if (
        name.lower() in _UNSAFE_DIRNAMES
        or name.startswith("-")
        or any(char in name for char in _UNSAFE_DIRNAME_CHARS)
    ):
        raise ValueError(f"not a single safe checkout directory name: {name!r}")
    return name


def _require_url(repo_url: str) -> str:
    if not repo_url or repo_url.startswith("-"):
        raise GitError(
            f"refusing a repository URL that parses as an option: {repo_url!r}"
        )
    return repo_url


def git_env(ceiling: Path, *, lazy_fetch: bool) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in SCRUBBED_GIT_VARS}
    env["GIT_CEILING_DIRECTORIES"] = str(ceiling)
    if not lazy_fetch:
        env["GIT_NO_LAZY_FETCH"] = "1"
    return env


def _git(
    args: Sequence[str],
    *,
    cwd: Path,
    ceiling: Path,
    check: bool = True,
    timeout_s: int = 1800,
    lazy_fetch: bool = True,
) -> subprocess.CompletedProcess[str]:
    """Run one git command, confined to ``ceiling`` and below.

    ``lazy_fetch=False`` sets ``GIT_NO_LAZY_FETCH`` and belongs to exactly one caller, the
    presence probe, where a miss must stay a miss rather than become a slow promisor fetch.
    It is NOT safe as a default: this pool's whole point is a blobless clone, which holds no
    file contents at all, so ``clone``, ``worktree add`` and ``checkout`` all depend on the
    promisor fetch it disables and die with "could not fetch <oid> from promisor remote".
    """
    completed = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        env=git_env(ceiling, lazy_fetch=lazy_fetch),
        capture_output=True,
        text=True,
        timeout=timeout_s,
        check=False,
    )
    if check and completed.returncode != 0:
        raise GitError(
            f"git {' '.join(args)} failed in {cwd} (exit {completed.returncode}): "
            f"{completed.stderr.strip()}"
        )
    return completed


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


class WorktreePool:
    """A fixed set of reviewer workspaces, each holding a worktree of one shared clone.

    Safe to use from a thread pool: ``acquire`` blocks until a slot is free, and the
    operations that mutate the shared object store or the shared worktree registry are
    serialized, while the per-slot checkout -- the slow part -- runs concurrently.
    """

    def __init__(
        self,
        bare_clone: Path,
        slots: int,
        repo_url: str = PYTORCH_REPO_URL,
        checkout_dirname: str = PYTORCH_CHECKOUT_DIRNAME,
    ) -> None:
        if slots < 1:
            raise ValueError(f"slots must be at least 1, got {slots}")
        self.bare_clone = Path(bare_clone).resolve()
        self.repo_url = _require_url(repo_url)
        self.slots = slots
        self.slot_root = self.bare_clone.parent / f"{self.bare_clone.name}-slots"
        dirname = require_dirname(checkout_dirname)
        self._free = [
            self.slot_root / f"slot-{index}" / dirname for index in range(slots)
        ]
        self._in_use: set[Path] = set()
        self._pool_lock = threading.Lock()
        self._repo_lock = threading.Lock()
        self._available = threading.Semaphore(slots)

    @staticmethod
    def workspace_of(worktree: Path) -> Path:
        """The ``GITHUB_WORKSPACE`` root that holds ``worktree`` as its checkout dir."""
        return Path(worktree).parent

    def ensure_clone(self) -> None:
        """Create the shared bare blobless clone if it is not already there."""
        with self._repo_lock:
            if (self.bare_clone / "HEAD").is_file():
                return
            self.bare_clone.parent.mkdir(parents=True, exist_ok=True)
            self.slot_root.mkdir(parents=True, exist_ok=True)
            _git(
                [
                    "clone",
                    "--filter=blob:none",
                    "--bare",
                    "--no-tags",
                    self.repo_url,
                    str(self.bare_clone),
                ],
                cwd=self.bare_clone.parent,
                # The PARENT of the working directory: a ceiling equal to cwd is ignored.
                ceiling=self.bare_clone.parent.parent,
            )

    def acquire(self, head_sha: str, *, pr_number: int | None = None) -> Path:
        """Block for a free slot, reset it, check ``head_sha`` out, and return the worktree.

        The reviewer's workspace is the returned path's parent; see ``workspace_of``.

        ``pr_number`` is what makes a fork commit reachable; without it a SHA that exists
        only on a fork branch cannot be fetched at all and the call raises.
        """
        _require_sha(head_sha)
        self._available.acquire()
        try:
            with self._pool_lock:
                slot = self._free.pop()
                self._in_use.add(slot)
        except BaseException:
            self._available.release()
            raise
        try:
            self._ensure_commit(head_sha, pr_number)
            self._checkout(slot, head_sha)
        except BaseException:
            self.release(slot)
            raise
        return slot

    def release(self, path: Path) -> None:
        """Return a slot to the pool. The slot is reset on its next acquisition."""
        slot = Path(path)
        with self._pool_lock:
            if slot not in self._in_use:
                raise ValueError(f"{slot} is not an acquired slot of this pool")
            self._in_use.discard(slot)
            self._free.append(slot)
        self._available.release()

    @contextlib.contextmanager
    def checkout(
        self, head_sha: str, *, pr_number: int | None = None
    ) -> Iterator[Path]:
        slot = self.acquire(head_sha, pr_number=pr_number)
        try:
            yield slot
        finally:
            self.release(slot)

    def has_commit(self, head_sha: str) -> bool:
        """Whether the commit is already local. The one place lazy fetching is disabled.

        Without that, a miss answers itself by fetching the object, so the probe reports
        every SHA as present and takes seconds to say so.
        """
        completed = _git(
            ["cat-file", "-e", f"{_require_sha(head_sha)}^{{commit}}"],
            cwd=self.bare_clone,
            ceiling=self.bare_clone.parent,
            check=False,
            timeout_s=120,
            lazy_fetch=False,
        )
        return completed.returncode == 0

    def read_file(
        self, commit: str, path: str, *, pr_number: int | None = None
    ) -> bytes:
        """The bytes of the regular file at ``path`` in ``commit``, fetched if absent.

        ``pr_number`` reaches a commit only a pull request ref serves, as for
        ``acquire``. Refuses a missing or empty file and anything that is not a
        regular file: a symlink holds its target's name, not the content, and a
        submodule or a directory holds no content at all.
        """
        _require_sha(commit)
        if not path or path.startswith(("-", "/")):
            raise GitError(f"refusing a path that is not repository-relative: {path!r}")
        self._ensure_commit(commit, pr_number)
        listed = _git(
            ["ls-tree", "--full-tree", "-z", commit, "--", path],
            cwd=self.bare_clone,
            ceiling=self.bare_clone.parent,
            timeout_s=120,
        )
        entries = [entry for entry in listed.stdout.split("\0") if entry]
        meta, _, name = (
            entries[0].partition("\t") if len(entries) == 1 else ("", "", "")
        )
        fields = meta.split()
        if name != path or len(fields) != 3:
            raise GitError(f"{commit} has no {path}")
        mode, kind, oid = fields
        if kind != "blob" or mode not in _REGULAR_FILE_MODES or not _OID_RE.match(oid):
            raise GitError(
                f"{path} at {commit} is not a regular file (mode {mode}, {kind})"
            )
        content = _git_bytes(
            ["cat-file", "blob", oid],
            cwd=self.bare_clone,
            ceiling=self.bare_clone.parent,
        )
        if not content:
            raise GitError(f"{path} at {commit} is empty")
        return content

    def _ensure_commit(self, head_sha: str, pr_number: int | None) -> None:
        if self.has_commit(head_sha):
            return
        with self._repo_lock:
            if self.has_commit(head_sha):
                return
            # No --depth here. The clone already carries full commit history, so a depth
            # bound saves no transfer, and it marks the SHARED clone shallow -- one grafted
            # boundary per fetched SHA, for roughly one corpus pull request in five.
            by_sha = _git(
                ["fetch", "--filter=blob:none", "--no-tags", "origin", head_sha],
                cwd=self.bare_clone,
                ceiling=self.bare_clone.parent,
                check=False,
            )
            if by_sha.returncode != 0:
                if pr_number is None:
                    raise GitError(
                        f"{head_sha} is not fetchable by SHA and no PR number was given to "
                        f"try refs/pull/<N>/head: {by_sha.stderr.strip()}"
                    )
                _git(
                    [
                        "fetch",
                        "--filter=blob:none",
                        "--no-tags",
                        "origin",
                        f"refs/pull/{int(pr_number)}/head",
                    ],
                    cwd=self.bare_clone,
                    ceiling=self.bare_clone.parent,
                )
            if not self.has_commit(head_sha):
                raise GitError(
                    f"{head_sha} is still absent after fetching from {self.repo_url}"
                )

    def _checkout(self, worktree: Path, head_sha: str) -> None:
        if (worktree / ".git").exists():
            # Resetting is not housekeeping: the previous review's sanitize pass deleted
            # tracked paths and left an untracked skills tree behind, and checking out over
            # that either fails or carries those deletions into the next PR's review.
            ceiling = worktree.parent
            _git(
                ["checkout", "-f", "--detach", head_sha], cwd=worktree, ceiling=ceiling
            )
            _git(["clean", "-xdff"], cwd=worktree, ceiling=ceiling)
            return
        worktree.parent.mkdir(parents=True, exist_ok=True)
        with self._repo_lock:
            _git(
                ["worktree", "add", "--detach", "--force", str(worktree), head_sha],
                cwd=self.bare_clone,
                ceiling=self.bare_clone.parent,
            )
