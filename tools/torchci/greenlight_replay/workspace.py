"""What one reviewer slot has to look like, and how it gets that way.

A pool slot is the reviewer's ``GITHUB_WORKSPACE``. ``WorktreePool`` lays out the
checkout half of it, at ``pytorch`` or the directory a repo-aware tree names; the
policy half has to be copied in beside that, and the checkout has to be stripped of
its own agent instructions before the reviewer is pointed at it. Both are done here,
per slot.

The policy half is the policy tree's ``.claude`` plus the review skill. Under a
repo-aware tree the skill is always the reviewed repo's main's, which the tree's
``stage-policy.py`` staged once per sweep, as the live workflow stages it over
whatever the tree carries. Under a legacy tree, a policy tree that carries the skill
keeps it; one that does not reviews under pytorch main's
``.github/greenlight/SKILL.md``, staged from the trusted checkout.

Getting either wrong is quiet rather than loud: the reviewer's reads are denied
one at a time and it answers anyway, from less than the pull request, or -- if
the skill is what went missing -- without anything telling it how to review at
all.
"""

from __future__ import annotations

import logging
import shutil
import subprocess
from pathlib import Path

from torchci.greenlight_replay.checkout import PYTORCH_CHECKOUT_DIRNAME, WorktreePool


# restrict-read.py's entire allowlist, relative to the workspace root. The pool
# supplies the checkout; the other two come from the policy tree.
PYTORCH_SUBDIR = PYTORCH_CHECKOUT_DIRNAME
POLICY_SUBDIR = ".claude"
POLICY_ROOTS = (".claude/skills", ".claude/hooks")
WORKSPACE_ROOTS = (PYTORCH_SUBDIR, *POLICY_ROOTS)
# Where the reviewer's prompt reads its policy, and where pytorch main keeps it.
POLICY_SKILL = ".claude/skills/greenlight-review/SKILL.md"
TRUSTED_POLICY_SKILL = ".github/greenlight/SKILL.md"

SANITIZE_TIMEOUT_S = 600

logger = logging.getLogger(__name__)


class WorkspaceLayoutError(RuntimeError):
    """A reviewer workspace is missing a root restrict-read.py allows, or its policy."""


def install_policy_half(
    policy_root: Path,
    worktree: Path,
    trusted: Path,
    *,
    staged_skill: Path | None = None,
    checkout_dirname: str = PYTORCH_SUBDIR,
) -> Path:
    """Copy the policy tree's ``.claude`` in beside the checkout, and check the result.

    Copied from the materialized tree rather than re-materialized, so every slot
    reviews under byte-identical policy, and copied per slot rather than shared
    because concurrent reviewers write into the workspace they are given.
    ``staged_skill``, a repo-aware sweep's staged policy, replaces any skill the tree
    carries. Without it, a policy tree without its own review skill gets the one in
    ``trusted``, the checkout of pytorch main.
    """
    workspace = WorktreePool.workspace_of(worktree)
    destination = workspace / POLICY_SUBDIR
    _clear_policy_half(destination)
    shutil.copytree(Path(policy_root) / POLICY_SUBDIR, destination)
    if staged_skill is not None:
        _copy_skill(Path(staged_skill), workspace / POLICY_SKILL)
    elif not carries_policy(workspace):
        _copy_skill(trusted_policy_source(Path(trusted)), workspace / POLICY_SKILL)
    check_workspace(workspace, checkout_dirname)
    return workspace


def carries_policy(root: Path) -> bool:
    """Whether ``root``, a policy tree or a slot, holds its own review skill."""
    skill = Path(root) / POLICY_SKILL
    return skill.exists() or skill.is_symlink()


def check_policy_source(policy_root: Path, trusted: Path) -> None:
    """Refuse, before any slot is built, a policy tree no slot could get a skill for.

    Every slot stages the same file, so a fault in it would otherwise fail each
    pull request in turn, after its inputs were fetched and its head checked out.
    """
    if not carries_policy(policy_root):
        trusted_policy_source(Path(trusted))


def trusted_policy_source(trusted: Path) -> Path:
    """Pytorch main's policy in ``trusted``, refusing what the workflow refuses.

    Never a reviewer without a policy, and never one read through a link: the
    file has to be a non-empty regular file at exactly its own path inside the
    trusted checkout.
    """
    source = trusted / TRUSTED_POLICY_SKILL
    expected = trusted.resolve() / TRUSTED_POLICY_SKILL
    if (
        source.is_symlink()
        or not source.is_file()
        or source.stat().st_size == 0
        or source.resolve() != expected
    ):
        raise WorkspaceLayoutError(
            f"{source} is missing, empty, a symlink, or resolves outside {trusted}; "
            f"there is no policy to stage at {POLICY_SKILL}. If pytorch main has one, "
            f"remove {trusted} and re-run so it is checked out afresh"
        )
    return source


def _copy_skill(source: Path, skill: Path) -> None:
    skill.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, skill)
    skill.chmod(0o644)


def _clear_policy_half(destination: Path) -> None:
    """Remove a previous sweep's copy so a file the new policy deleted cannot survive.

    Overlaying instead would leave exactly what this harness exists to catch: a
    hook or skill the policy under test removed, still being read. The removal is
    narrow rather than trusting -- it takes only a real directory named
    ``.claude`` that holds no ``.git``, since a ``.git`` means the path is
    somebody's checkout rather than a copy this module made, and a symlink could
    aim the removal somewhere else entirely.
    """
    if destination.is_symlink():
        raise ValueError(f"refusing to remove {destination}: it is a symlink")
    if not destination.exists():
        return
    if destination.name != POLICY_SUBDIR or not destination.is_dir():
        raise ValueError(
            f"refusing to remove {destination}: not a {POLICY_SUBDIR} tree"
        )
    if (destination / ".git").exists():
        raise ValueError(f"refusing to remove {destination}: it holds a .git")
    shutil.rmtree(destination)


def check_workspace(workspace: Path, checkout_dirname: str = PYTORCH_SUBDIR) -> None:
    """Refuse a workspace whose layout would silently starve the reviewer.

    Handed the checkout the other way round -- the reviewed tree at the root, or
    the policy half missing -- the reads the prompt depends on are denied one by
    one, and the run still exits clean with a verdict formed from no code.
    """
    roots = (checkout_dirname, *POLICY_ROOTS)
    missing = [root for root in roots if not (workspace / root).is_dir()]
    if missing:
        raise WorkspaceLayoutError(
            f"{workspace} is missing {', '.join(missing)}; a reviewer workspace "
            f"holds the checkout at {checkout_dirname} and the policy's .claude "
            "beside it"
        )
    if not (workspace / POLICY_SKILL).is_file():
        raise WorkspaceLayoutError(
            f"{workspace} is missing {POLICY_SKILL}, the policy the reviewer reads"
        )


def sanitize_checkout(script: Path, worktree: Path, trusted_skills: Path) -> None:
    """Strip the reviewed checkout's own agent instructions before the model sees it.

    A pull request can carry a CLAUDE.md or a .claude tree of its own, and the
    reviewer would read them as instructions about the review. The script takes
    two arguments and exits 1 given one; the second is the trusted checkout of a
    repo's main (pytorch's under a legacy tree) rather than the policy tree, which
    would plant greenlight's own reviewer skill inside the code under review.
    """
    completed = subprocess.run(
        [str(script), str(worktree), str(trusted_skills)],
        capture_output=True,
        check=False,
        timeout=SANITIZE_TIMEOUT_S,
    )
    if completed.returncode != 0:
        stderr = completed.stderr.decode("utf-8", "replace").strip()
        raise RuntimeError(
            f"sanitizing {worktree} exited {completed.returncode}: {stderr[:400]}"
        )
