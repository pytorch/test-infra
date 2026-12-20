"""Re-run the greenlight reviewer over historical decisions under a new policy.

Takes the CSV that ``python3 -m torchci.greenlight_decisions`` writes, keeps the
rows whose verdict can be held against something that actually landed, samples
them, and re-reviews each sampled pull request under the policy carried by a
pytorch/test-infra pull request or ref. The output is that CSV plus four columns
holding the new verdict.

One arm, one judgement per pull request. The stored ``decision`` came from a
different policy version at a different time, and the reviewer does not always
repeat itself on the same head, so a row where ``decision`` and ``new_decision``
disagree is a pull request to go read rather than a measured policy effect.
README.md says what the output does and does not support.

A sweep spends real money -- roughly $1.33 and ten minutes per sampled pull
request -- so ``--dry-run`` resolves the frame and the sample and prints the
bill without invoking a model.

This module owns the shape of a run: which sampled pull requests to replay, in
what order, and what the exit status says about it. ``options`` holds the flags,
``collect`` draws the sample and ``sweep`` holds the machinery each pull request
goes through.
"""

from __future__ import annotations

import argparse
import logging
import re
import sys
import time
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from torchci.greenlight_decisions.query import DEFAULT_REPO
from torchci.greenlight_decisions.rows import format_timestamp
from torchci.greenlight_replay.collect import _format_counts, draw_sample
from torchci.greenlight_replay.emit import (
    build_replay_row,
    HARNESS_REASON_PREFIX,
    load_checkpoint,
    matching_entries,
    write_replay_csv,
)
from torchci.greenlight_replay.options import build_parser
from torchci.greenlight_replay.policy_prep import prepare_policy
from torchci.greenlight_replay.preflight import preflight
from torchci.greenlight_replay.stopping import interrupt_guard, runs_are_trustworthy
from torchci.greenlight_replay.sweep import (
    ESTIMATED_COST_USD,
    ESTIMATED_MINUTES,
    open_sweep,
    pr_number,
    run_sweep,
    Sweep,
    trusted_checkout_repo,
)
from torchci.greenlight_replay.workspace import TRUSTED_POLICY_SKILL


LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_DEGRADED = 3

CHECKPOINT_FILENAME = "checkpoint.jsonl"

MAX_LISTED_PRS = 40

logger = logging.getLogger(__name__)

_SLUG_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")


def default_output_path(now: datetime) -> str:
    stamp = format_timestamp(now).replace("-", "").replace(":", "")
    return f"greenlight_replay_{stamp}.csv"


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser(__doc__).parse_args(argv)
    logging.basicConfig(level=logging.INFO, format=LOG_FORMAT, stream=sys.stdout)

    policy_ref = args.policy_ref or str(args.policy_pr)
    label = f"pr-{args.policy_pr}" if args.policy_pr else args.policy_ref
    workdir = Path(args.workdir).expanduser() / _slug(run_label(label, args))
    checkpoint_path = workdir / CHECKPOINT_FILENAME
    output = args.output or default_output_path(datetime.now(timezone.utc))

    sample = draw_sample(args)
    if sample is None:
        return EXIT_FAILED

    pending = list(sample)
    if args.resume:
        already = matching_entries(sample, load_checkpoint(checkpoint_path))
        # Skips only what reached a verdict. A row the harness spoiled -- a
        # timeout, a budget trip, an outage -- is the usual reason to resume at
        # all, so re-running it is the point rather than a waste.
        pending = [
            row
            for row in sample
            if not (already.get(pr_number(row)) or {}).get("new_decision")
        ]
        logger.info(
            "resume: skipping %d of %d already judged",
            len(sample) - len(pending),
            len(sample),
        )

    if args.dry_run:
        workdir.mkdir(parents=True, exist_ok=True)
        try:
            preflight(workdir, policy_ref)
            policy, _ = prepare_policy(policy_ref, workdir, args.model)
            trusted_repo = trusted_checkout_repo(
                policy, args.repo, args.trusted_skills_ref
            )
        except Exception as exc:
            logger.error(
                "a real sweep would not start: %s",
                exc,
                exc_info=logger.isEnabledFor(logging.DEBUG),
            )
            return EXIT_FAILED
        log_plan(sample, pending, policy_ref, args, trusted_repo)
        return EXIT_OK

    workdir.mkdir(parents=True, exist_ok=True)
    if not args.resume:
        _rotate_checkpoint(checkpoint_path)

    started = time.monotonic()
    aborted = False
    with interrupt_guard() as interrupted:
        try:
            sweep = open_sweep(
                policy_ref=policy_ref,
                workdir=workdir,
                checkpoint_path=checkpoint_path,
                repo=args.repo,
                parallelism=args.parallelism,
                timeout_s=args.timeout_minutes * 60,
                model=args.model,
                context_window=args.context_window,
                interrupted=interrupted,
                skill_ref=args.skill_ref,
                skill_pr=args.skill_pr,
                trusted_skills_ref=args.trusted_skills_ref,
            )
        except Exception as exc:
            logger.error(
                "could not prepare the sweep: %s",
                exc,
                exc_info=logger.isEnabledFor(logging.DEBUG),
            )
            return EXIT_FAILED
        try:
            run_sweep(sweep, pending, args.parallelism)
        except Exception as exc:
            logger.error("the sweep aborted: %s", exc, exc_info=True)
            aborted = True

    # The checkpoint, not the in-memory results, is what the CSV is built from,
    # so an interrupted or half-crashed sweep still emits every verdict it paid
    # for and a resumed one re-emits the runs it skipped. matching_entries keeps
    # only the entries whose recorded input is this row's input, so a corpus
    # re-exported mid-sweep cannot pair a verdict with a head it never judged.
    results = matching_entries(sample, load_checkpoint(checkpoint_path))
    rows = [
        build_replay_row(row, results[pr_number(row)])
        for row in sample
        if pr_number(row) in results
    ]
    try:
        written = write_replay_csv(output, rows)
    except Exception as exc:
        logger.error(
            "could not write %s: %s",
            output,
            exc,
            exc_info=logger.isEnabledFor(logging.DEBUG),
        )
        return EXIT_FAILED

    log_summary(output, written, sample, results, sweep, time.monotonic() - started)
    if aborted or interrupted.is_set() or not written:
        return EXIT_FAILED
    return EXIT_OK if runs_are_trustworthy(results, sweep.errors) else EXIT_DEGRADED


def log_plan(
    sample: Sequence[Mapping[str, str]],
    pending: Sequence[Mapping[str, str]],
    policy_ref: str,
    args: argparse.Namespace,
    trusted_repo: str,
) -> None:
    logger.info("dry run: no model is invoked and no output is written")
    logger.info(
        "  checked: scratch root, reviewer binaries, policy ref, workflow, diff "
        "caps, verdict schema, hook scripts, model mapping"
    )
    logger.info(
        "  not checked: the pytorch clone and each pull request's diff and "
        "metadata, which are per-run work this deliberately does not do"
    )
    logger.info(
        "policy %s, model %s",
        policy_ref,
        args.model or "resolved from the policy at run time",
    )
    if args.skill_ref:
        logger.info(
            "skill: %s's %s at %s%s",
            args.repo,
            TRUSTED_POLICY_SKILL,
            args.skill_ref,
            f" (PR {args.skill_pr})" if args.skill_pr else "",
        )
    if args.trusted_skills_ref:
        logger.info("trusted checkout: %s at %s", trusted_repo, args.trusted_skills_ref)
    logger.info(
        "%d sampled, %d to run: %s", len(sample), len(pending), _pr_list(pending)
    )
    logger.info(
        "estimated $%.2f and %.0f min of wall clock at parallelism %d",
        len(pending) * ESTIMATED_COST_USD,
        len(pending) * ESTIMATED_MINUTES / args.parallelism,
        args.parallelism,
    )


def log_summary(
    output: str,
    written: int,
    sample: Sequence[Mapping[str, str]],
    results: Mapping[int, Mapping[str, Any]],
    sweep: Sweep,
    elapsed_s: float,
) -> None:
    logger.info("wrote %d rows to %s in %.1f min", written, output, elapsed_s / 60)
    verdicts = Counter(
        entry.get("new_decision") or "(none)" for entry in results.values()
    )
    logger.info("new_decision: %s", _format_counts(verdicts))
    spoiled = Counter(
        entry["new_decision_reason"]
        for entry in results.values()
        if entry.get("new_decision_reason", "").startswith(HARNESS_REASON_PREFIX)
    )
    if spoiled:
        logger.warning("runs the harness spoiled: %s", _format_counts(spoiled))
    if sweep.errors:
        logger.warning(
            "%d pull requests never reached the reviewer and carry no row: %s",
            len(sweep.errors),
            _format_counts(Counter(name for _, name in sweep.errors)),
        )
    unrun = len(sample) - len(results) - len(sweep.errors)
    if unrun > 0:
        logger.warning("%d sampled pull requests were never started", unrun)
    # Read back out of the checkpoint rather than tallied in memory, so a resumed
    # sweep reports what the whole sample cost and not only what this run added.
    costs = [
        entry["cost_usd"]
        for entry in results.values()
        if isinstance(entry.get("cost_usd"), (int, float))
    ]
    logger.info("$%.2f over %d of %d runs", sum(costs), len(costs), len(results))
    if not runs_are_trustworthy(results, sweep.errors):
        logger.error(
            "more than half the attempted runs reached no verdict; the "
            "new_decision columns describe the harness, not the policy"
        )


def _rotate_checkpoint(path: Path) -> None:
    """Move a previous sweep's checkpoint aside so its verdicts are not reused.

    Named to the nanosecond: ``rename`` overwrites silently, and two sweeps
    started in the same second would otherwise cost one of them its record.
    """
    if not path.exists():
        return
    rotated = path.with_name(f"{path.name}.{time.time_ns()}")
    path.rename(rotated)
    logger.info("moved the existing checkpoint aside to %s", rotated)


def _pr_list(rows: Sequence[Mapping[str, str]]) -> str:
    numbers = [str(row.get("pr_number")) for row in rows]
    if len(numbers) <= MAX_LISTED_PRS:
        return ", ".join(numbers) or "(none)"
    head = ", ".join(numbers[:MAX_LISTED_PRS])
    return f"{head}, and {len(numbers) - MAX_LISTED_PRS} more"


def run_label(policy_label: str, args: argparse.Namespace) -> str:
    """What names the run's workdir, and with it the checkpoint ``--resume`` reads.

    The repo, the skill and the trusted checkout decide what the reviewer reads as
    much as the policy does, so a run under another of any must not reuse this
    one's clones or resume its checkpoint.
    """
    parts = [policy_label]
    if args.repo != DEFAULT_REPO:
        # GitHub logins never hold "--", so this keeps owner/name pairs apart once
        # the slug turns "/" into "-".
        owner, _, name = args.repo.partition("/")
        parts.append(f"repo-{owner}--{name}")
    if args.skill_ref:
        parts.append(f"skill-{args.skill_ref}")
    if args.trusted_skills_ref:
        parts.append(f"trusted-{args.trusted_skills_ref}")
    return "-".join(parts)


def _slug(ref: str) -> str:
    return _SLUG_UNSAFE.sub("-", ref).strip("-") or "policy"


if __name__ == "__main__":
    sys.exit(main())
