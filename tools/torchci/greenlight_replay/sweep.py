"""Running the sampled pull requests: the slot pool, the workspaces, the fan-out.

Everything one sweep needs that does not depend on argv. ``open_sweep`` builds
the state a run draws on -- the policy tree, the shared clone, the trusted
skills -- and ``run_sweep`` drives the sampled rows through it, recording each
finished pull request in the checkpoint as it goes.

A pool slot is the reviewer's ``GITHUB_WORKSPACE``, and what one has to hold for
the reviewer to read anything is ``workspace``'s subject rather than this
module's. What is decided here is the order: which checks are worth making
before the network is touched, and when a fault on one pull request means the
remaining ones are not worth paying for.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Mapping, Sequence
from concurrent.futures import as_completed, ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from torchci.greenlight_decisions.__main__ import parse_as_of
from torchci.greenlight_replay.checkout import PYTORCH_CHECKOUT_DIRNAME, WorktreePool
from torchci.greenlight_replay.emit import append_checkpoint
from torchci.greenlight_replay.inputs import build_inputs, ReplayInputs
from torchci.greenlight_replay.policy import materialize as materialize_policy, Policy
from torchci.greenlight_replay.policy_declines import layout, stage
from torchci.greenlight_replay.preflight import preflight
from torchci.greenlight_replay.runner import (
    bedrock_enabled,
    DEFAULT_MODEL,
    Outcome,
    run_review,
    RunResult,
    schema_support_violation,
)
from torchci.greenlight_replay.settings import assert_hooks_present
from torchci.greenlight_replay.trusted_skills import materialize_trusted_skills
from torchci.greenlight_replay.workspace import (
    check_policy_source,
    install_policy_half,
    sanitize_checkout,
)


# A run directory is passed to the reviewer as its own ``--add-dir``, and
# ``--restricted`` confines the file tools to those roots. That only isolates one
# run from another while the run directory is a SIBLING of the workspace rather
# than a child -- adding the workspace would otherwise cover every run directory
# beneath it at once. restrict-read.py does not help: it allows anything under
# the /tmp/greenlight- prefix, other pull requests' run directories included.
POLICY_DIRNAME = "policy"
RUNS_DIRNAME = "runs"
# Where a repo-aware sweep stages the reviewed repo's policy once, for every slot to copy.
STAGED_SKILL_RELPATH = "staged-policy/SKILL.md"

# The workflow names a Bedrock inference profile and a CLI off Bedrock names a
# model, so off Bedrock the profile is translated into a model. Mapped rather than
# defaulted: a policy pull request that switches models would otherwise replay
# silently on the model it replaced and read as a clean sweep of the new policy.
LOCAL_MODELS = {"global.anthropic.claude-opus-5": DEFAULT_MODEL}

# Outcomes the warm-up cannot recover from, because none of them depends on
# which pull request was reviewed: the model the gateway resolved, the schema the
# policy ships, the prompt the CLI parsed. Seeing one on the first run means
# seeing it on every run, so the sweep stops rather than paying for the rest.
# Deliberately wider than the runner's own RETRYABLE, which asks whether one more
# attempt on THIS pull request could help; this asks whether the next thirty
# could.
FATAL_OUTCOMES = frozenset(
    {Outcome.API_ERROR, Outcome.SCHEMA_INVALID, Outcome.EMPTY_RUN}
)

# Measured over 872 real CI reviewer runs: 9-11 minutes and $1.33 apiece.
ESTIMATED_COST_USD = 1.33
ESTIMATED_MINUTES = 10.0

logger = logging.getLogger(__name__)


class SweepAborted(RuntimeError):
    """The warm-up run failed in a way every remaining run would repeat."""


@dataclass(frozen=True)
class Sweep:
    """Everything one re-review needs that does not vary between pull requests.

    ``staged_skill`` and ``policy_missing`` are a repo-aware tree's staging result.
    """

    policy: Policy
    pool: WorktreePool
    trusted_skills: Path
    model: str
    context_window: int
    workdir: Path
    checkpoint_path: Path
    repo: str
    timeout_s: int
    interrupted: threading.Event
    checkout_dirname: str = PYTORCH_CHECKOUT_DIRNAME
    staged_skill: Path | None = None
    policy_missing: bool = False
    checkpoint_lock: threading.Lock = field(default_factory=threading.Lock)
    workspace_lock: threading.Lock = field(default_factory=threading.Lock)
    prepared: set[Path] = field(default_factory=set)
    # A list, not a mapping by number: a row whose number cell will not parse is
    # itself one of the failures here, so there is no key and two must not merge.
    errors: list[tuple[str, str]] = field(default_factory=list)


def open_sweep(
    *,
    policy_ref: str,
    workdir: Path,
    checkpoint_path: Path,
    repo: str,
    parallelism: int,
    timeout_s: int,
    model: str | None,
    context_window: int,
    interrupted: threading.Event,
) -> Sweep:
    """Materialize the policy, the trusted skills tree and the shared clone.

    ``model`` overrides what the policy's own inference profile maps to; without
    one an unrecognised profile stops a sweep off Bedrock here, before the clone
    and before anything is spent. So does a review skill no slot could get, and
    a repo-aware tree failing to stage pytorch/pytorch's. A sweep whose repo has no
    policy clones nothing: every pull request in it is a canned decline.
    """
    preflight(workdir, policy_ref)
    policy, model = prepare_policy(policy_ref, workdir, model)
    paths = layout(policy, repo)
    trusted_skills = materialize_trusted_skills(
        workdir / paths.trusted_skills_dirname, repo_url=paths.trusted_repo_url
    )
    staged_skill, policy_missing = None, False
    if policy.repo_aware:
        staged_skill = workdir / STAGED_SKILL_RELPATH
        policy_missing = stage(policy, repo, trusted_skills, staged_skill)
    else:
        check_policy_source(policy.root, trusted_skills)
    pool = WorktreePool(
        workdir / paths.bare_clone_dirname,
        parallelism,
        repo_url=f"https://github.com/{repo}.git",
        checkout_dirname=paths.checkout_dirname,
    )
    if not policy_missing:
        pool.ensure_clone()
    return Sweep(
        policy=policy,
        pool=pool,
        trusted_skills=trusted_skills,
        model=model,
        context_window=context_window,
        workdir=workdir,
        checkpoint_path=checkpoint_path,
        repo=repo,
        timeout_s=timeout_s,
        interrupted=interrupted,
        checkout_dirname=paths.checkout_dirname,
        staged_skill=staged_skill,
        policy_missing=policy_missing,
    )


def prepare_policy(
    policy_ref: str, workdir: Path, model: str | None
) -> tuple[Policy, str]:
    """Materialize the policy and refuse anything about it a sweep cannot survive.

    Every fault found here is a property of the policy rather than of any pull
    request, so each would otherwise fail every review in the sweep identically.
    Safe to run twice: ``materialize`` clears its destination and re-extracts, so
    a dry run doing this does not spoil the real run that follows it.
    """
    policy = materialize_policy(policy_ref, workdir / POLICY_DIRNAME)
    check_schema(policy)
    # A hook that cannot exec does not deny, it silently does not run.
    assert_hooks_present(policy)
    model = model or local_model(policy.model)
    logger.info(
        "policy %s asks for %s; running %s locally", policy_ref, policy.model, model
    )
    return policy, model


def local_model(profile: str) -> str:
    """The local CLI's name for the Bedrock inference profile the policy asks for.

    On Claude Code's Bedrock provider (``runner.bedrock_enabled``) the profile is
    itself the model id the CLI takes, so it passes through unchanged. Anywhere
    else it is mapped, and raises rather than falling back. The runner asserts
    that the model which answered is the one it asked for, so a profile passed
    through to another backend fails every run; a profile quietly replaced by
    the default reviews the new policy on the old policy's model and reads as a
    clean sweep, which is worse.
    """
    if bedrock_enabled():
        return profile
    try:
        return LOCAL_MODELS[profile]
    except KeyError:
        raise ValueError(
            f"the policy asks for {profile!r}; this harness maps only "
            f"{', '.join(sorted(LOCAL_MODELS))}. Pass --model to name one"
        ) from None


def check_schema(policy: Policy) -> None:
    """Refuse a verdict schema the runner could not read or could not interpret.

    Both are properties of the policy rather than of any pull request, so either
    fails every review in the sweep identically -- and a keyword the validator
    does not implement fails them twice, since each gets retried first. Checked
    once here instead, before anything is spent.
    """
    try:
        schema = json.loads(Path(policy.schema_path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"{policy.schema_path} is not readable JSON: {exc}") from exc
    unsupported = schema_support_violation(schema)
    if unsupported is not None:
        raise ValueError(f"{policy.schema_path} cannot be interpreted: {unsupported}")


def run_sweep(
    sweep: Sweep, pending: Sequence[Mapping[str, str]], parallelism: int
) -> None:
    """Warm the prompt cache with one serial run, then fan the rest out.

    Concurrent cold starts each pay the whole prompt in; one run first puts it in
    the cache and every later slot reads it back at a fraction of the price.
    """
    if not pending:
        logger.info("nothing to run")
        return
    logger.info("warming the prompt cache on PR %s", pending[0].get("pr_number"))
    outcome = run_one(sweep, pending[0])
    rest = pending[1:]
    if outcome is not None and outcome in FATAL_OUTCOMES:
        raise SweepAborted(
            f"the warm-up run on PR {pending[0].get('pr_number')} ended in "
            f"{outcome.value}, which does not depend on which pull request was "
            f"reviewed; stopping before the remaining {len(rest)} runs bill "
            f"about ${len(rest) * ESTIMATED_COST_USD:.0f}"
        )
    if not rest:
        return
    logger.info(
        "re-reviewing %d pull requests at parallelism %d", len(rest), parallelism
    )
    with ThreadPoolExecutor(max_workers=parallelism) as executor:
        futures = [executor.submit(run_one, sweep, row) for row in rest]
        try:
            for done, future in enumerate(as_completed(futures), start=1):
                future.result()
                logger.info("%d/%d complete", done, len(rest))
        except BaseException:
            # Leaving this block runs shutdown(wait=True), which would otherwise
            # let every queued review start and bill in full on the way out,
            # after the reason to stop was known. Cancelling is not enough on its
            # own: a review already running has to be told as well.
            sweep.interrupted.set()
            for queued in futures:
                queued.cancel()
            raise


def run_one(sweep: Sweep, row: Mapping[str, str]) -> Outcome | None:
    """Re-review one pull request, returning how it ended.

    Never raises, and that is load-bearing: this runs on a thread pool whose
    executor bills every queued review on its way out, so an escape here costs
    money. Everything from reading the row's number to appending the checkpoint
    is inside the guard; a failure is recorded and reported as ``None``, which is
    distinct from every outcome a run can reach.
    """
    if sweep.interrupted.is_set():
        return None
    label = str(row.get("pr_number"))
    try:
        number = pr_number(row)
        head_sha = row["decision_head_sha"]
        run_dir = sweep.workdir / RUNS_DIRNAME / str(number)
        run_dir.mkdir(parents=True, exist_ok=True)
        replay_inputs = row_inputs(
            sweep.repo,
            row,
            run_dir,
            sweep.policy,
            tree_declines=True,
            policy_missing=sweep.policy_missing,
        )

        def review(workspace: Path) -> RunResult:
            return run_review(
                sweep.policy,
                workspace,
                replay_inputs,
                run_dir,
                pr_number=number,
                head_sha=head_sha,
                timeout_s=sweep.timeout_s,
                model=sweep.model,
                context_window=sweep.context_window,
                repo=sweep.repo,
                checkout_dirname=sweep.checkout_dirname,
            )

        if replay_inputs.too_large or replay_inputs.canned_verdict is not None:
            # A gate declined: no reviewer runs, so no slot, blob fetch or clean walk
            # is spent reaching the canned verdict. run_review returns before reading
            # the workspace here, so one never acquired can be named.
            result = review(sweep.policy.root)
        else:
            with sweep.pool.checkout(head_sha, pr_number=number) as worktree:
                # Refusing a bad layout is free; sanitize is a subprocess.
                workspace = prepare_workspace(sweep, worktree)
                sanitize_checkout(
                    sweep.policy.sanitize_script, worktree, sweep.trusted_skills
                )
                result = review(workspace)
        with sweep.checkpoint_lock:
            append_checkpoint(sweep.checkpoint_path, row, result)
    except Exception as exc:
        logger.error("PR %s never reached a verdict: %s", label, exc, exc_info=True)
        sweep.errors.append((label, type(exc).__name__))
        return None
    return result.outcome


def row_inputs(
    repo: str,
    row: Mapping[str, str],
    run_dir: Path,
    policy: Policy,
    *,
    tree_declines: bool,
    policy_missing: bool = False,
) -> ReplayInputs:
    """Build one sampled row's reviewer inputs into ``run_dir``.

    The collect job records the GitHub calls this makes and every replay job is
    answered from that record, so both ask through here: a call made any other way
    is one the record does not hold. ``tree_declines`` is :func:`.build_inputs`'.
    """
    return build_inputs(
        repo,
        pr_number(row),
        row["base_ref"],
        row["decision_head_sha"],
        parse_as_of(row["decision_version"]),
        run_dir,
        policy,
        tree_declines=tree_declines,
        policy_missing=policy_missing,
    )


def prepare_workspace(sweep: Sweep, worktree: Path) -> Path:
    """The reviewer's workspace for one worktree, built once per slot.

    Slots are reused across pull requests, so the policy half is installed the
    first time a slot is seen and left alone afterwards; the pool's own reset
    cleans the checkout beside it without touching this.
    """
    workspace = WorktreePool.workspace_of(worktree)
    with sweep.workspace_lock:
        if workspace not in sweep.prepared:
            install_policy_half(
                sweep.policy.root,
                worktree,
                sweep.trusted_skills,
                staged_skill=sweep.staged_skill,
                checkout_dirname=sweep.checkout_dirname,
            )
            sweep.prepared.add(workspace)
    return workspace


def pr_number(row: Mapping[str, Any]) -> int:
    return int(row["pr_number"])
