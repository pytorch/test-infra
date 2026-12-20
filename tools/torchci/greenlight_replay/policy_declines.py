"""What a repo-aware review workflow decides without a model, and where its replay lives.

A review workflow whose prompt interpolates ``steps.target.outputs.*`` reviews a pull
request of any configured repo rather than of pytorch/pytorch alone: it is *repo-aware*.
Such a tree ships ``stage-policy.py`` and ``no-policy-verdict.json`` beside its hooks, and
its review job declines three kinds of pull request before any model runs, in this order:

1. ``sizecheck``: a diff over the line, byte or file cap gets ``too-large-verdict.json``.
2. ``selfcheck``: a diff that ``stage-policy.py touches`` finds naming
   ``.github/greenlight`` gets the canned ``not_trivial`` verdict the step writes.
3. ``policycheck``: when ``stage-policy.py stage`` finds no valid policy on the reviewed
   repo's main, pytorch/pytorch fails its review job, and any other repo gets
   ``no-policy-verdict.json``.

The replay runs the materialized tree's own ``stage-policy.py`` for all of it, under the
system ``python3`` as CI does: the script is standard library only, and nothing of a
policy ref is imported into this process. ``-I`` keeps the script's directory and the
``PYTHON*`` variables off its import path, which a stdlib-only script never needs.

A tree without the script, a legacy ref, keeps the legacy replay whatever ``--repo``
says: pytorch/pytorch's checkout directory, the trusted policy staged from pytorch
main, ``restrict-read.py`` without an argument, and the size gate as the only decline.
Only its clone is keyed by ``--repo``, as a repo-aware ref's is.
"""

from __future__ import annotations

import json
import logging
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NamedTuple, TYPE_CHECKING

from torchci.greenlight_decisions.loc import _REPO_PATTERN
from torchci.greenlight_decisions.query import DEFAULT_REPO
from torchci.greenlight_replay.checkout import (
    PYTORCH_CHECKOUT_DIRNAME,
    PYTORCH_REPO_URL,
    require_dirname,
)
from torchci.greenlight_replay.verdict import verdict_violation
from torchci.greenlight_replay.workflow import SELFCHECK_STEP_ID, step_run


if TYPE_CHECKING:
    from torchci.greenlight_replay.policy import Policy


__all__ = [
    "NO_POLICY_FILENAME",
    "NO_POLICY_MESSAGE",
    "SELF_CHANGE_MESSAGE",
    "SELF_CHANGE_VERDICT",
    "STAGE_POLICY_FILENAME",
    "TARGET_OUTPUTS",
    "TRUSTED_SKILLS_DIRNAME",
    "Layout",
    "SizeGate",
    "canned_decline",
    "canned_verdict",
    "checkout_dirname",
    "diff_files",
    "is_repo_aware",
    "layout",
    "repo_aware_files",
    "require_file",
    "size_gate",
    "stage",
    "target_substitutions",
    "touches",
]

logger = logging.getLogger(__name__)

STAGE_POLICY_FILENAME = "stage-policy.py"
NO_POLICY_FILENAME = "no-policy-verdict.json"
STAGE_POLICY_TIMEOUT_S = 120

TARGET_OUTPUTS = "steps.target.outputs."

# pytorch/pytorch keeps the cache names it had before replays were keyed by repo, so a
# workdir that already holds its clone and trusted checkout reuses them.
PRIMARY_CACHE_STEM = "pytorch"
BARE_CLONE_SUFFIX = ".git"
TRUSTED_SKILLS_SUFFIX = "-main-skills"
# Outside both halves of a slug, so two repos never share a cache directory.
OWNER_NAME_SEPARATOR = "+"
TRUSTED_SKILLS_DIRNAME = PRIMARY_CACHE_STEM + TRUSTED_SKILLS_SUFFIX

POLICY_MISSING = "policy_missing=true"
POLICY_STAGED = "policy_missing=false"

# The verdict the workflow's selfcheck step writes with jq. Production rows carry it, so
# the frame matches it as written, and a tree whose step writes anything else is refused.
SELF_CHANGE_MESSAGE = (
    "- Scope\n"
    "  - The change edits GreenLight's own config or review policy under "
    ".github/greenlight/\n"
    "  - GreenLight declines its own config and policy before any review runs, so "
    "nothing in it was examined\n"
    "  - A human reviewer should assess this change"
)
SELF_CHANGE_VERDICT = {
    "status": "NO_LAND",
    "reason": "not_trivial",
    "message": SELF_CHANGE_MESSAGE,
}
# The message of .claude/hooks/greenlight/no-policy-verdict.json as production rows carry
# it. A replay emits whatever the materialized tree's copy says.
NO_POLICY_MESSAGE = (
    "- Policy\n"
    "  - The repository has no valid GreenLight review policy at "
    ".github/greenlight/SKILL.md on its default branch\n"
    "  - GreenLight declined before any review ran, so nothing in the change was "
    "examined\n"
    "  - A human reviewer should assess this change"
)

_DIFF_FILE_HEADER = b"diff --git "


@dataclass(frozen=True)
class Layout:
    """Where one sweep's checkout and caches live; ``trusted_repo_url`` is whose main."""

    checkout_dirname: str
    bare_clone_dirname: str
    trusted_skills_dirname: str
    trusted_repo_url: str


class SizeGate(NamedTuple):
    lines: int
    size: int
    files: int
    too_large: bool


def is_repo_aware(prompt_template: str) -> bool:
    return TARGET_OUTPUTS in prompt_template


def target_substitutions(
    repo: str, pr_number: int, head_sha: str, checkout: str
) -> dict[str, str]:
    """The values the ``target`` step outputs, keyed by the expression naming each."""
    return {
        TARGET_OUTPUTS + "repo": repo,
        TARGET_OUTPUTS + "pr_number": str(pr_number),
        TARGET_OUTPUTS + "head_sha": head_sha,
        TARGET_OUTPUTS + "checkout": checkout,
    }


def require_file(path: Path) -> Path:
    if not path.is_file():
        raise FileNotFoundError(f"policy tree has no {path}")
    return path


def canned_verdict(path: Path, schema: Mapping[str, Any]) -> dict[str, str]:
    """A canned decline, read from the tree and held to the tree's own schema.

    Validated rather than merely shape-checked because this verdict is emitted with no
    model ever running, so nothing downstream re-checks it. A policy PR that mistyped
    ``status`` would have every declined pull request land a blank ``new_decision`` --
    the emit layer drops a status outside LAND/NO_LAND -- and nothing would say why.

    The schema comes from the materialized tree, so a policy PR that widens the reason
    enum widens what its own canned verdicts may say.
    """
    require_file(path)
    verdict = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(verdict, dict):
        raise ValueError(f"{path} did not parse as an object")
    violation = verdict_violation(schema, verdict)
    if violation:
        raise ValueError(f"{path}: {violation}")
    return dict(verdict)


def repo_aware_files(
    document: dict[str, Any], path: Path, hooks_dir: Path, schema: Mapping[str, Any]
) -> tuple[Path, dict[str, str]]:
    """The tree's ``stage-policy.py`` and no-policy verdict, refusing a tree lacking either.

    The selfcheck step's verdict is the replay's constant, so the step must write exactly
    it, as a jq ``$'...'`` argument, and the tree's schema must accept it.
    """
    quoted = SELF_CHANGE_MESSAGE.replace("'", "\\'").replace("\n", "\\n")
    if f"$'{quoted}'" not in step_run(document, path, SELFCHECK_STEP_ID):
        raise ValueError(
            f"{path}: the {SELFCHECK_STEP_ID} step does not write the self-change "
            "verdict policy_declines.SELF_CHANGE_MESSAGE holds; port the change"
        )
    violation = verdict_violation(schema, SELF_CHANGE_VERDICT)
    if violation:
        raise ValueError(f"{path}: the self-change verdict: {violation}")
    return (
        require_file(hooks_dir / STAGE_POLICY_FILENAME),
        canned_verdict(hooks_dir / NO_POLICY_FILENAME, schema),
    )


def layout(policy: Policy, repo: str) -> Layout:
    """The clone of ``repo`` is keyed by it, so one workdir never mixes two repos.

    A legacy ref keeps pytorch/pytorch's checkout directory and trusted skills; a
    repo-aware one takes both from ``repo``.
    """
    # The repo names a cache directory and is the script's argv, where a leading "-"
    # would read as an option.
    if not _REPO_PATTERN.fullmatch(repo) or repo.startswith("-"):
        raise ValueError(f"refusing to lay a replay out for repo {repo!r}")
    stem = (
        PRIMARY_CACHE_STEM
        if repo == DEFAULT_REPO
        else repo.replace("/", OWNER_NAME_SEPARATOR)
    )
    if not policy.repo_aware:
        return Layout(
            PYTORCH_CHECKOUT_DIRNAME,
            stem + BARE_CLONE_SUFFIX,
            TRUSTED_SKILLS_DIRNAME,
            PYTORCH_REPO_URL,
        )
    return Layout(
        checkout_dirname(policy, repo),
        stem + BARE_CLONE_SUFFIX,
        stem + TRUSTED_SKILLS_SUFFIX,
        f"https://github.com/{repo}.git",
    )


def checkout_dirname(policy: Policy, repo: str) -> str:
    """The directory the tree's own workflow checks ``repo`` out into."""
    return require_dirname(_run(policy, ["checkout-dir", repo]))


def diff_files(diff: bytes) -> int:
    """The workflow's ``grep -a -c '^diff --git '``: the lines opening a file's diff."""
    return sum(1 for line in diff.split(b"\n") if line.startswith(_DIFF_FILE_HEADER))


def size_gate(policy: Policy, repo: str, pr_number: int, diff: bytes) -> SizeGate:
    """The workflow's ``sizecheck``, its file cap applied only where the policy has one.

    ``wc -l`` counts newlines rather than lines, so a diff whose final line is
    unterminated counts one lower than it reads. The gate has to agree with CI on that,
    not merely on the caps.
    """
    lines, size, files = diff.count(b"\n"), len(diff), diff_files(diff)
    file_cap = policy.max_diff_files
    too_large = (
        lines > policy.max_diff_lines
        or size > policy.max_diff_bytes
        or (file_cap is not None and files > file_cap)
    )
    logger.info(
        "%s#%s diff is %d lines / %d bytes / %d files "
        "(caps: %d lines, %d bytes, %s files); %s",
        repo,
        pr_number,
        lines,
        size,
        files,
        policy.max_diff_lines,
        policy.max_diff_bytes,
        "no cap on" if file_cap is None else file_cap,
        "declining automatically" if too_large else "proceeding with review",
    )
    return SizeGate(lines, size, files, too_large)


def touches(policy: Policy, diff_path: Path) -> bool:
    """Whether the tree's ``stage-policy.py touches`` finds the diff naming its guard."""
    answer = _run(policy, ["touches", str(diff_path)])
    if answer not in ("true", "false"):
        raise RuntimeError(f"{STAGE_POLICY_FILENAME} touches printed {answer!r}")
    return answer == "true"


def stage(policy: Policy, repo: str, trusted: Path, dest: Path) -> bool:
    """Stage ``repo``'s policy from ``trusted`` at ``dest``; True when it has none.

    The script writes nothing when there is no valid policy, so an earlier sweep's copy
    is removed first. It exits non-zero for pytorch/pytorch then, as it fails that review
    job in CI, and that raises here before anything is spent.
    """
    dest.unlink(missing_ok=True)
    answer = _run(
        policy,
        ["stage", "--repo", repo, "--trusted", str(trusted), "--dest", str(dest)],
    )
    if answer == POLICY_MISSING:
        logger.warning(
            "%s has no valid review policy on main, so every pull request no other "
            "gate declines gets the tree's canned no-policy verdict and no model runs",
            repo,
        )
        return True
    if answer != POLICY_STAGED or not dest.is_file():
        raise RuntimeError(f"{STAGE_POLICY_FILENAME} stage printed {answer!r}")
    return False


def canned_decline(
    policy: Policy, diff_path: Path, *, policy_missing: bool
) -> dict[str, str] | None:
    """The selfcheck or policycheck verdict for a diff the size gate let through."""
    if not policy.repo_aware:
        return None
    if touches(policy, diff_path):
        return dict(SELF_CHANGE_VERDICT)
    if not policy_missing:
        return None
    if policy.no_policy_verdict is None:
        raise ValueError(f"the policy at {policy.root} has no {NO_POLICY_FILENAME}")
    return dict(policy.no_policy_verdict)


def _run(policy: Policy, args: list[str]) -> str:
    """Run the tree's ``stage-policy.py`` with ``args``; its one line of output."""
    script = policy.stage_policy_script
    if script is None:
        raise ValueError(f"the policy at {policy.root} has no {STAGE_POLICY_FILENAME}")
    completed = subprocess.run(
        ["python3", "-I", str(script), *args],
        capture_output=True,
        check=False,
        cwd=str(policy.root),
        text=True,
        timeout=STAGE_POLICY_TIMEOUT_S,
    )
    stderr = completed.stderr.strip()
    if completed.returncode != 0:
        raise RuntimeError(
            f"{STAGE_POLICY_FILENAME} {args[0]} exited {completed.returncode}: "
            f"{stderr[:400]}"
        )
    if stderr:
        logger.info("%s %s: %s", STAGE_POLICY_FILENAME, args[0], stderr[:400])
    lines = completed.stdout.splitlines()
    if len(lines) != 1:
        raise RuntimeError(
            f"{STAGE_POLICY_FILENAME} {args[0]} printed {completed.stdout!r}, "
            "expected one line"
        )
    return lines[0]
