"""Check out the trusted tree of the reviewed repo's ``main`` the reviewer slots draw on.

``materialize_trusted_skills`` makes a sparse checkout of a repo's ``main`` (pytorch's by
default) whose cone is ``.claude/skills`` and ``.github/greenlight``. It is the second argument of
``sanitize-untrusted-checkout.sh``, and the source ``workspace`` stages the review policy
from when the policy tree carries none. Its git calls go through ``checkout``'s confined
helpers.
"""

from __future__ import annotations

from pathlib import Path

from torchci.greenlight_replay.checkout import (
    _git,
    _require_url,
    GitError,
    PYTORCH_REPO_URL,
)


__all__ = ["materialize_trusted_skills"]

TRUSTED_SKILLS_SUBPATH = ".claude/skills"
TRUSTED_POLICY_SUBPATH = ".github/greenlight"
TRUSTED_CONE = (TRUSTED_SKILLS_SUBPATH, TRUSTED_POLICY_SUBPATH)


def materialize_trusted_skills(
    dest: Path,
    *,
    repo_url: str = PYTORCH_REPO_URL,
    ref: str = "main",
) -> Path:
    """Check out ``repo_url``'s ``main``'s ``.claude/skills`` and ``.github/greenlight`` once.

    ``sanitize-untrusted-checkout.sh`` takes TWO required arguments -- the untrusted
    checkout and a directory to restore trusted skills FROM -- and exits 1 when given one.
    CI supplies the second from a separate sparse checkout of the reviewed repo's main, and
    this is the local equivalent, cone included. The second argument must never point at the policy
    tree: that would copy greenlight's own reviewer skill into the tree being reviewed.

    ``.claude/skills`` can be a symlink whose target lies outside the cone. CI's checkout
    sets the cone before anything is checked out, so git never vets that path and the link
    arrives dangling, which the sanitize step reads as no skills to restore. Cone mode
    refuses a path the index already holds as a file, so ``--skip-checks`` is what gives
    the same result here. CI's checkout succeeds whatever main holds at either cone path
    -- a directory, a link, a file or nothing -- and so does this one; whether the policy
    file is usable is decided where it is staged. A later call recognizes a checkout by
    its cone, which a half-finished clone or one with another cone never got, and by a
    tree still matching its commit. A tree without a ``.git`` that already holds
    ``.claude/skills`` is taken as given.

    Returns ``dest``, the directory to pass as the sanitize script's second argument.
    """
    _require_url(repo_url)
    dest = dest.resolve()
    skills = dest / TRUSTED_SKILLS_SUBPATH
    has_git = (dest / ".git").exists()
    if not has_git and (skills.is_dir() or skills.is_symlink()):
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    # The PARENT of the directory git is asked to work in. A ceiling equal to the process
    # working directory is ignored outright, so `ceiling=dest.parent` while cloning FROM
    # dest.parent confines nothing.
    ceiling = dest.parent.parent
    if has_git:
        if _finished(dest, ceiling):
            return dest
        # Loud rather than silent, and deliberately the same stance policy._clear_destination
        # takes: any other .git here is a half-finished clone whose cone was never set --
        # which a silent skip would make permanent, since the guard would keep seeing .git
        # and never re-clone -- a checkout with another cone, one changed since, or
        # somebody's real checkout, which must not be written into either way.
        raise GitError(
            f"{dest} already holds a .git that is not a finished checkout of "
            f"{' and '.join(TRUSTED_CONE)}; it is a half-finished clone, a checkout with "
            "another cone, a changed checkout or a real one. Remove it and re-run."
        )
    _git(
        [
            "clone",
            "--filter=blob:none",
            "--sparse",
            "--depth=1",
            "--no-tags",
            "--branch",
            ref,
            repo_url,
            str(dest),
        ],
        cwd=dest.parent,
        ceiling=ceiling,
    )
    _git(
        ["sparse-checkout", "set", "--skip-checks", *TRUSTED_CONE],
        cwd=dest,
        ceiling=ceiling,
    )
    return dest


def _finished(dest: Path, ceiling: Path) -> bool:
    cone = _git(["sparse-checkout", "list"], cwd=dest, ceiling=ceiling, check=False)
    # Cone mode lists its directories sorted, not in the order they were set.
    if cone.returncode != 0 or cone.stdout.split() != sorted(TRUSTED_CONE):
        return False
    status = _git(["status", "--porcelain"], cwd=dest, ceiling=ceiling, check=False)
    return status.returncode == 0 and not status.stdout
