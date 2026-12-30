"""ci_cost: per-owner CI usage baselines, the growth allowed over them, and
the runner-label buckets (runner label -> capacity bucket) they are computed
under.

ci_cost/owner-growth.json and ci_cost/runner-label-buckets.json, at the
repository root, are the source of truth: this CLI writes them, and a PR
reviews each change (switching alerts.attribution is a one-line edit by hand).
The CLI reads ClickHouse (ci.test_cost, ci.owners, ci.environments,
default.push); only sync writes it, copying both files into
<database>.cost_config, where alerts read them.

Run from tools/ (python3 -m torchci.ci_cost <command> --help for more):

  propose OWNER... --from DAY --to DAY       rewrite those owners' baselines over a window
  propose --top N --from DAY --to DAY        the same, for the N owners with the most elastic hours
  propose --min-hours H --from DAY --to DAY  the same, for every owner at or above H
  set OWNER... [--growth PCT] [--note TEXT]  change the growth allowed or the note, keep the baselines
  remove OWNER...                            stop tracking owners
  show [OWNER...] [--ref REV] [--envs]       the file's entries (at a git revision, if given)
  check [--base REV]                         the file is valid and canonical; with --base, every
                                             owner re-baselined since REV names the current buckets
  buckets update --ci-infra PATH             rewrite the runner-label buckets from the runner definitions
  buckets check [--ci-infra PATH]            they are valid and canonical (and current, given ci-infra)
  buckets diff [--ref REV]                   label changes since REV (default: HEAD)
  sync --database fortesting [--execute]     copy both files into fortesting.cost_config
                                             (prints what it would insert unless --execute)
  alerts plan [OWNER...]                     the growth alert rules in Grafana: what apply would change
  alerts apply [OWNER...] [--execute]        create and delete rules to match the latest sync
  alerts pause|resume OWNER... [--execute]   pause or resume owners' rules (each resets their alerts)
  alerts teardown --all [--execute]          delete every growth alert rule

--file points every command at another copy, e.g. one in /tmp to try things
on; --ref and --base then read the checkout's file at REV
(ci_cost/owner-growth.json, or ci_cost/runner-label-buckets.json for buckets).

Owners are ranked and shown under the file's alerts.attribution; both
attributions are always written. Mutating commands print the diff and rewrite
the file. propose, show --envs, sync and alerts need ClickHouse credentials
(a writer's for sync --execute): CLICKHOUSE_ENDPOINT, CLICKHOUSE_USERNAME,
CLICKHOUSE_PASSWORD. alerts also needs Grafana's: GRAFANA_URL, GRAFANA_TOKEN.
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import json
import math
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, cast, Dict, List, Optional, Sequence, TextIO, Tuple
from urllib.parse import urlencode

from torchci.ci_cost import buckets, compute, config, grafana, mirror, settings, sources
from torchci.ci_cost.config import (
    ConfigError,
    Growth,
    OwnerEntry,
    OwnerGrowth,
    parse_growth_pct,
)


class CliError(Exception):
    """A problem to report to the user (exit 1)."""


# A growth flag left off; None means "none" (not alerted).
UNSET: Any = object()


@dataclass
class Context:
    client: sources.Client
    # To the second; now_ms to the millisecond (sync's synced_at).
    now: dt.datetime
    out: TextIO
    now_ms: dt.datetime
    grafana: grafana.Client

    def print(self, *parts: Any) -> None:
        print(*parts, file=self.out)


def main(
    argv: Optional[Sequence[str]] = None,
    client: Optional[sources.Client] = None,
    now: Optional[dt.datetime] = None,
    out: Optional[TextIO] = None,
    grafana_api: Optional[grafana.Client] = None,
) -> int:
    args = parser().parse_args(argv)
    now = (now or dt.datetime.now(dt.timezone.utc)).astimezone(dt.timezone.utc)
    ctx = Context(
        client or sources.ClickHouse(),
        now.replace(microsecond=0),
        out or sys.stdout,
        now.replace(microsecond=now.microsecond // 1000 * 1000),
        grafana_api or grafana.Http(),
    )
    try:
        return int(args.run(args, ctx))
    except (CliError, ValueError, OSError, grafana.GrafanaError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


def _day(text: str) -> dt.date:
    try:
        return dt.date.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"expected a UTC day like 2026-11-10, not {text!r}"
        )


def _hours(text: str) -> float:
    try:
        h = float(text)
    except ValueError:
        h = math.nan
    if not math.isfinite(h) or h < 0:
        raise argparse.ArgumentTypeError(f"expected h/commit >= 0, not {text!r}")
    return h


def _count(text: str) -> int:
    try:
        n = int(text)
    except ValueError:
        n = 0
    if n < 1:
        raise argparse.ArgumentTypeError(f"expected a whole number >= 1, not {text!r}")
    return n


def _growth_arg(text: str) -> Optional[int]:
    try:
        return parse_growth_pct(text)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e))


def _commit(text: str) -> str:
    if not re.fullmatch(r"[0-9a-fA-F]{40}", text):
        raise argparse.ArgumentTypeError(f"expected a full 40-hex commit, not {text!r}")
    return text.lower()


def parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--file",
        type=Path,
        metavar="PATH",
        default=settings.OWNER_GROWTH,
        help="the owner growth file (default: the checkout's ci_cost/owner-growth.json)",
    )
    runner_map = argparse.ArgumentParser(add_help=False)
    runner_map.add_argument(
        "--buckets-file",
        type=Path,
        metavar="PATH",
        default=settings.RUNNER_LABEL_BUCKETS,
        help=(
            "the runner-label buckets, runner label -> capacity bucket"
            " (default: the checkout's ci_cost/runner-label-buckets.json)"
        ),
    )
    growth_flags = argparse.ArgumentParser(add_help=False)
    growth_flags.add_argument(
        "--growth",
        type=_growth_arg,
        default=UNSET,
        metavar="PCT",
        help="growth allowed over the baseline, whole percent, for elastic CPU and GPU; none = not alerted",
    )
    for bucket, name in (("cpu", "elastic CPU"), ("gpu", "elastic GPU")):
        growth_flags.add_argument(
            f"--growth-{bucket}",
            type=_growth_arg,
            default=UNSET,
            metavar="PCT",
            help=f"growth allowed for {name} only",
        )
    growth_flags.add_argument(
        "--growth-fixed",
        type=_growth_arg,
        default=UNSET,
        metavar="PCT",
        help="growth allowed for fixed capacity (none, not alerted, by default)",
    )
    growth_flags.add_argument("--note", metavar="TEXT", help="the owner entry's note")

    p = argparse.ArgumentParser(
        prog="python3 -m torchci.ci_cost",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
    )
    sub = p.add_subparsers(dest="command", required=True)

    pr = sub.add_parser(
        "propose",
        parents=[common, runner_map, growth_flags],
        allow_abbrev=False,
        help="rewrite owners' baselines over a window",
        description=(
            "Compute push:main h/commit by capacity bucket over the window's whole days, "
            "under both attributions, and rewrite the owners' entries: the owners named, "
            "the --top N by elastic CPU + GPU h/commit over the window, or every owner at "
            "or above --min-hours over the window or the last "
            f"{settings.RECENT_DAYS} whole days (both ranked under the file's "
            "alerts.attribution). Growth and note not given are kept; a new owner gets "
            f"{settings.DEFAULT_GROWTH_PCT}% for elastic CPU and GPU, none for fixed."
        ),
    )
    pr.add_argument("owners", nargs="*", metavar="OWNER")
    pr.add_argument(
        "--top", type=_count, metavar="N", help="the N owners with the most hours"
    )
    pr.add_argument(
        "--min-hours",
        type=_hours,
        metavar="H",
        help=f"every owner at or above H (e.g. {settings.MIN_HOURS:g})",
    )
    pr.add_argument(
        "--from",
        dest="first",
        type=_day,
        required=True,
        metavar="DAY",
        help="first day of the baseline window (UTC)",
    )
    pr.add_argument(
        "--to",
        dest="last",
        type=_day,
        required=True,
        metavar="DAY",
        help="last day, included",
    )
    pr.set_defaults(run=cmd_propose)

    st = sub.add_parser(
        "set",
        parents=[common, growth_flags],
        allow_abbrev=False,
        help="change the growth allowed or the note, keep the baselines",
    )
    st.add_argument("owners", nargs="+", metavar="OWNER")
    st.set_defaults(run=cmd_set)

    rm = sub.add_parser(
        "remove", parents=[common], allow_abbrev=False, help="stop tracking owners"
    )
    rm.add_argument("owners", nargs="+", metavar="OWNER")
    rm.set_defaults(run=cmd_remove)

    s = sub.add_parser(
        "show", parents=[common], allow_abbrev=False, help="the file's entries"
    )
    s.add_argument("owners", nargs="*", metavar="OWNER")
    s.add_argument(
        "--ref",
        metavar="REV",
        help=(
            "read the file at this revision of the checkout (default: the working"
            " tree); a --file outside the checkout reads ci_cost/owner-growth.json"
        ),
    )
    s.add_argument(
        "--envs",
        action="store_true",
        help="push:main hours by environment over each owner's window, recomputed now",
    )
    s.set_defaults(run=cmd_show)

    c = sub.add_parser(
        "check",
        parents=[common, runner_map],
        allow_abbrev=False,
        help="the file is valid and in canonical form",
        description=(
            "Check the file's schema and canonical bytes. With --base, also check that "
            "every owner re-baselined since REV (or new there) names the current "
            "runner-label buckets' sha256; an untouched entry, or one changed only by set, "
            "may keep an older one."
        ),
    )
    c.add_argument(
        "--base",
        metavar="REV",
        help=(
            "the revision a PR is based on; a --file outside the checkout is"
            " compared against ci_cost/owner-growth.json there"
        ),
    )
    c.set_defaults(run=cmd_check)
    _buckets_parser(sub)

    sy = sub.add_parser(
        "sync",
        parents=[common, runner_map],
        allow_abbrev=False,
        help="copy both files into DATABASE.cost_config, where alerts read them",
        description=(
            "Copy the owner growth file and the runner-label buckets, byte for byte,"
            " into DATABASE.cost_config in one INSERT: a row per file under one"
            " synced_at, with the checkout's HEAD commit and the pull request its"
            " subject names. Prints which bytes aren't HEAD's (an edit, a file not in"
            " HEAD, or --file or --buckets-file). Refuses files that fail check, and an owner"
            " file without owners. Skips when the latest sync has both files with the"
            " same sha256, and reads the rows back after inserting. Without"
            " --execute, prints what it would insert and writes nothing."
        ),
    )
    sy.add_argument(
        "--database",
        required=True,
        metavar="DATABASE",
        help="fortesting (ci comes with the workflow that syncs main's commits)",
    )
    sy.add_argument(
        "--execute",
        action="store_true",
        help="insert (default: print what would be inserted)",
    )
    sy.set_defaults(run=cmd_sync)
    _alerts_parser(sub)
    return p


def _alerts_parser(sub: Any) -> None:
    # alerts imports this module (Context, CliError and the output helpers).
    from torchci.ci_cost import alerts

    a = sub.add_parser(
        "alerts",
        allow_abbrev=False,
        help=f"the growth alert rules in Grafana (reading {settings.ALERT_DATABASE}.cost_config)",
        description=alerts.__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    # No --database: the rules read settings.ALERT_DATABASE.
    asub = a.add_subparsers(dest="alerts_command", required=True)
    interval = argparse.ArgumentParser(add_help=False)
    interval.add_argument(
        "--interval",
        type=alerts.interval_arg,
        default=alerts.default_interval(),
        metavar="DURATION",
        help=f"how often the group evaluates, like 2m for a drill (default: {settings.ALERT_INTERVAL})",
    )
    execute = argparse.ArgumentParser(add_help=False)
    execute.add_argument(
        "--execute", action="store_true", help="write (default: print the plan)"
    )
    execute.add_argument(
        "--expect-plan",
        metavar="HASH",
        help="the plan hash the dry run printed: --execute refuses any other plan",
    )
    ap = asub.add_parser(
        "plan",
        parents=[interval],
        allow_abbrev=False,
        help="what apply would change, each bucket's growth used now, and a plan hash",
    )
    ap.add_argument("owners", nargs="*", metavar="OWNER")
    ap.set_defaults(run=alerts.cmd_plan)
    aa = asub.add_parser(
        "apply",
        parents=[interval, execute],
        allow_abbrev=False,
        help="create and delete rules to match the latest sync (dry run without --execute)",
    )
    aa.add_argument("owners", nargs="*", metavar="OWNER")
    aa.add_argument(
        "--allow-delete",
        action="store_true",
        help=f"delete more than {settings.ALERT_MAX_DELETES} rule",
    )
    aa.set_defaults(run=alerts.cmd_apply)
    for name, run, text in (
        ("pause", alerts.cmd_pause, "pause owners' rules: a reset; nothing evaluates"),
        ("resume", alerts.cmd_resume, "resume owners' rules: each starts fresh"),
    ):
        pr = asub.add_parser(name, parents=[execute], allow_abbrev=False, help=text)
        pr.add_argument("owners", nargs="+", metavar="OWNER")
        pr.set_defaults(run=run)
    at = asub.add_parser(
        "teardown",
        parents=[execute],
        allow_abbrev=False,
        help="delete the whole group",
    )
    at.add_argument(
        "--all", action="store_true", required=True, help="every rule: required"
    )
    at.set_defaults(run=alerts.cmd_teardown)


def _buckets_parser(sub: Any) -> None:
    map_file = argparse.ArgumentParser(add_help=False)
    map_file.add_argument(
        "--file",
        type=Path,
        metavar="PATH",
        default=settings.RUNNER_LABEL_BUCKETS,
        help="the runner-label buckets (default: the checkout's ci_cost/runner-label-buckets.json)",
    )
    test_infra = argparse.ArgumentParser(add_help=False)
    test_infra.add_argument(
        "--test-infra",
        type=Path,
        metavar="PATH",
        default=settings.REPO_ROOT,
        help="the test-infra checkout with the scale configs (default: this one)",
    )
    b = sub.add_parser(
        "buckets",
        allow_abbrev=False,
        help="the runner-label buckets: update, check, diff",
        description=buckets.__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    bsub = b.add_subparsers(dest="buckets_command", required=True)

    u = bsub.add_parser(
        "update",
        parents=[map_file, test_infra],
        allow_abbrev=False,
        help="rewrite the map from the runner definitions",
    )
    u.add_argument(
        "--ci-infra",
        type=Path,
        required=True,
        metavar="PATH",
        help="a pytorch/ci-infra checkout",
    )
    u.add_argument(
        "--ci-infra-sha",
        type=_commit,
        metavar="SHA",
        help=(
            "the full ci-infra commit to record, for a copy that isn't a git"
            " checkout (a checkout records its HEAD)"
        ),
    )
    u.add_argument(
        "--labels",
        type=Path,
        action="append",
        default=[],
        metavar="FILE",
        help="more labels to list (repeatable)",
    )
    u.add_argument(
        "--accept-bucket-changes",
        action="store_true",
        help="let labels already in the map change bucket (exit 2 otherwise)",
    )
    u.set_defaults(run=cmd_buckets_update)

    c = bsub.add_parser(
        "check",
        parents=[map_file, test_infra],
        allow_abbrev=False,
        help="the map is valid and canonical (and current, given --ci-infra)",
    )
    c.add_argument(
        "--ci-infra",
        type=Path,
        metavar="PATH",
        help=(
            "also exit 1 if the map is stale against this ci-infra checkout's runner"
            " definitions (labels, buckets, sources and reasons; not the recorded commit)"
        ),
    )
    c.set_defaults(run=cmd_buckets_check)

    d = bsub.add_parser(
        "diff",
        parents=[map_file],
        allow_abbrev=False,
        help="label changes since a revision",
    )
    d.add_argument(
        "--ref",
        metavar="REV",
        default="HEAD",
        help=(
            "the revision of the checkout to compare against (default: HEAD); a"
            " --file outside the checkout compares against ci_cost/runner-label-buckets.json"
        ),
    )
    d.set_defaults(run=cmd_buckets_diff)


# ----------------------------------------------------------------- output


def _h(v: Optional[float]) -> str:
    return "-" if v is None else f"{v:.4f}"


def _pct(v: Optional[int]) -> str:
    return "-" if v is None else str(v)


def _n(n: int, noun: str) -> str:
    return f"{n} {noun}{'' if n == 1 else 's'}"


# Bucket names in growth headings.
_SHORT = {"elastic_cpu": "cpu", "elastic_gpu": "gpu", "fixed": "fixed"}


def _table(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> str:
    widths = [max(len(str(c)) for c in col) for col in zip(headers, *rows)]
    lines = [headers, *rows]
    return "\n".join(
        "  ".join(str(c).ljust(w) for c, w in zip(line, widths)).rstrip()
        for line in lines
    )


def _in_repo(path: Path) -> Optional[str]:
    """The path relative to the repository root; None when outside it."""
    try:
        return str(path.resolve().relative_to(settings.REPO_ROOT.resolve()))
    except ValueError:
        return None


def _name(path: Path) -> str:
    """The file as shown: relative to the repository root when inside it."""
    return _in_repo(path) or str(path)


def _window(e: OwnerEntry) -> str:
    return f"{e.window[0]}..{e.window[1]}"


def hud_link(owner: str, e: OwnerEntry, attribution: str) -> str:
    """The Growth tab for the owner over its window. The tab has one growth
    for every bucket: passed only when elastic CPU and GPU agree."""
    params = {"owner": owner}
    if attribution != settings.GROWTH_TAB_ATTRIBUTION:
        params["attribution"] = attribution
    params.update({"from": e.window[0], "to": e.window[1]})
    cpu, gpu = e.growth_pct["elastic_cpu"], e.growth_pct["elastic_gpu"]
    if cpu is not None and cpu == gpu and cpu != settings.DEFAULT_GROWTH_PCT:
        params["growth"] = str(cpu)
    return f"{settings.HUD_GROWTH_URL}?{urlencode(params)}"


def _link_caveat(e: OwnerEntry) -> str:
    """What the link can't carry: the tab draws its default growth instead."""
    cpu, gpu = e.growth_pct["elastic_cpu"], e.growth_pct["elastic_gpu"]
    if cpu is not None and cpu == gpu:
        return ""
    tab = f"the tab draws {settings.DEFAULT_GROWTH_PCT}%"
    if cpu is None and gpu is None:
        return f"  (not alerted; {tab})"
    return f"  (CPU and GPU growth differ; {tab})"


def _read(path: Path) -> Tuple[str, OwnerGrowth]:
    try:
        return config.read(path)
    except FileNotFoundError:
        raise CliError(f"{path} doesn't exist") from None


def _apply(ctx: Context, path: Path, old: str, text: str) -> None:
    """Print the diff and rewrite the file with text (unless nothing changed)."""
    name = _name(path)
    if text == old:
        ctx.print(f"\n{name}: no change.")
        return
    ctx.print("")
    # git's a/ and b/ prefixes only for a path in the repository.
    rel = _in_repo(path)
    before, after = (f"a/{rel}", f"b/{rel}") if rel else (name, name)
    ctx.out.write("".join(config.unified_diff(old, text, before, after)))
    config.write(path, text)
    ctx.print(f"\nWrote {name}. Commit it in a PR: the review is the diff above.")


def _growth(args: argparse.Namespace, old: Optional[OwnerEntry]) -> Growth:
    """Each bucket's growth: its flag, else --growth (elastic only), else the
    entry's, else the new-owner default."""
    growth = dict(old.growth_pct if old else settings.NEW_OWNER_GROWTH)
    for bucket, specific, shared in (
        ("elastic_cpu", args.growth_cpu, args.growth),
        ("elastic_gpu", args.growth_gpu, args.growth),
        ("fixed", args.growth_fixed, UNSET),
    ):
        if specific is not UNSET:
            growth[bucket] = specific
        elif shared is not UNSET:
            growth[bucket] = shared
    return growth


def _growth_given(args: argparse.Namespace) -> bool:
    return any(
        v is not UNSET
        for v in (args.growth, args.growth_cpu, args.growth_gpu, args.growth_fixed)
    )


# ---------------------------------------------------------------- propose


def _recent(
    ctx: Context, owners_of: Dict[str, List[str]]
) -> Tuple[Optional[compute.Window], Dict[str, compute.Shares]]:
    """The last RECENT_DAYS whole days and each owner's push:main usage on
    them; (None, {}) when they aren't all whole yet."""
    end = ctx.now.date() - dt.timedelta(days=1)
    cal = sources.calendar(
        ctx.client, end - dt.timedelta(days=settings.RECENT_DAYS + 7), end
    )
    whole = [d.day for d in cal if d.whole]
    if not whole:
        return None, {}
    last = whole[-1]
    win = compute.window(last - dt.timedelta(days=settings.RECENT_DAYS - 1), last, cal)
    if len(win.days) < settings.RECENT_DAYS or not win.pushes:
        return None, {}
    usage = sources.usage(ctx.client, win.days, triggers=[settings.MAIN])
    return win, compute.by_owner(usage, owners_of)


def cmd_propose(args: argparse.Namespace, ctx: Context) -> int:
    picks = [bool(args.owners), args.top is not None, args.min_hours is not None]
    if sum(picks) != 1:
        raise CliError("name owners, or pass --top or --min-hours (one of them)")
    if args.first > args.last:
        raise CliError("--from is after --to")
    if args.last >= ctx.now.date():
        raise CliError(f"--to must be a day before today ({ctx.now.date()} UTC)")
    text, cfg = _read(args.file)
    attribution = cfg.alert_attribution
    cmap = buckets.read_map(args.buckets_file)
    cal = sources.calendar(ctx.client, args.first, args.last)
    # A recent day that isn't whole yet will be: pooling without it would
    # freeze a baseline the Growth tab stops showing once it is. Older days
    # that never became whole are left out, as the tab leaves them out.
    filling = [
        d.day.isoformat()
        for d in cal
        if not d.whole and d.day >= ctx.now.date() - dt.timedelta(days=2)
    ]
    if filling:
        raise CliError(
            f"still filling: {', '.join(filling)}. End --to before them, or wait until"
            f" they are whole ({settings.FILLING_HOURS} h after a day starts)"
        )
    win = compute.window(args.first, args.last, cal)
    if not win.days:
        raise CliError(
            f"no whole day in {args.first}..{args.last}: every day is still filling or has no data"
        )
    if not win.pushes:
        raise CliError(f"no pushes to main in {args.first}..{args.last}")

    owners_of = sources.file_owners(ctx.client)
    known = {o for names in owners_of.values() for o in names}
    # Tracked owners not picked, with their elastic h/commit.
    left: List[Tuple[str, float]] = []
    ranked_text = ""
    if args.owners:
        targets = sorted(set(args.owners))
        unknown = [o for o in targets if o not in known]
        if unknown:
            raise CliError(f"not an owner in ci.owners: {', '.join(unknown)}")
        shares = compute.by_owner(
            sources.usage(ctx.client, win.days, targets, triggers=[settings.MAIN]),
            owners_of,
            targets,
        )
    else:
        shares = compute.by_owner(
            sources.usage(ctx.client, win.days, triggers=[settings.MAIN]), owners_of
        )
        hours = {
            o: compute.elastic_per_push(
                shares.get(o, []), cmap, win.pushes, attribution
            )
            for o in sorted(known)
        }
        if args.top is not None:
            order = sorted((o for o in hours if hours[o] > 0), key=lambda o: -hours[o])
            targets = sorted(order[: args.top])
            if not targets:
                raise CliError("no owner has elastic hours in the window")
            ranked_text = (
                f"The top {_n(len(targets), 'owner')} by elastic CPU + GPU h/commit"
                f" ({attribution}) over the window: "
                + ", ".join(f"{o} ({hours[o]:.2f})" for o in order[: args.top])
            )
        else:
            recent_win, recent = _recent(ctx, owners_of)
            if recent_win:
                for o in hours:
                    hours[o] = max(
                        hours[o],
                        compute.elastic_per_push(
                            recent.get(o, []), cmap, recent_win.pushes, attribution
                        ),
                    )
            targets = [
                o for o in sorted(hours) if hours[o] > 0 and hours[o] >= args.min_hours
            ]
            if not targets:
                raise CliError(
                    f"no owner at or above {args.min_hours:g} elastic h/commit"
                )
            recent_text = (
                f"or {recent_win.first}..{recent_win.last}"
                if recent_win
                else f"(the last {settings.RECENT_DAYS} days aren't all whole yet, so the window only)"
            )
            ranked_text = (
                f"Owners at or above {args.min_hours:g} elastic CPU + GPU h/commit"
                f" ({attribution}) over the window {recent_text}: {len(targets)}"
            )
        left = [(o, hours.get(o, 0.0)) for o in sorted(cfg.owners) if o not in targets]

    entries: Dict[str, OwnerEntry] = {}
    for owner in targets:
        old = cfg.owners.get(owner)
        entries[owner] = OwnerEntry(
            window=(args.first.isoformat(), args.last.isoformat()),
            days=len(win.days),
            excluded_days=[d.isoformat() for d in win.excluded],
            main_pushes=win.pushes,
            runner_label_buckets=cmap.sha256,
            growth_pct=_growth(args, old),
            baseline=compute.baselines(shares.get(owner, []), cmap, win.pushes),
            note=args.note if args.note is not None else (old.note if old else ""),
        )

    ctx.print(
        f"Window {win.first}..{win.last}: {len(win.days)} whole days, {win.pushes} main pushes;"
        f" runner-label buckets sha256 {cmap.sha256} ({_name(args.buckets_file)})."
    )
    if win.excluded:
        ctx.print(
            f"Left out, still filling or without data: {', '.join(d.isoformat() for d in win.excluded)}"
        )
    if ranked_text:
        ctx.print(ranked_text)
    _print_proposal(ctx, cfg, entries)
    unmapped: Dict[str, float] = {}
    for owner in targets:
        for label, h in compute.unmapped(
            shares.get(owner, []), cmap, attribution
        ).items():
            unmapped[label] = unmapped.get(label, 0.0) + h
    if unmapped:
        ctx.print(
            f"\nLabels {_name(args.buckets_file)} lacks, counted as fixed ({sum(unmapped.values()):.1f} push:main hours): "
            f"{', '.join(sorted(unmapped))}. Run buckets update if one is an elastic runner."
        )
    if left:
        ctx.print(
            "\nTracked owners not picked, kept as they are (remove them, or set --growth none, to stop alerting): "
            + ", ".join(f"{o} ({h:.2f})" for o, h in left)
        )
    _apply(
        ctx,
        args.file,
        text,
        config.render(dataclasses.replace(cfg, owners={**cfg.owners, **entries})),
    )
    return 0


def _print_proposal(
    ctx: Context, cfg: OwnerGrowth, entries: Dict[str, OwnerEntry]
) -> None:
    a = cfg.alert_attribution
    lines = []
    for owner, new in sorted(entries.items()):
        old = cfg.owners.get(owner)
        if old is None:
            status = "new"
        elif config.rebaselined(old, new):
            status = "re-baseline"
        else:
            status = "unchanged"
        for i, b in enumerate(settings.BUCKETS):
            before = _h(old.baseline[a][b]) if old else "-"
            pct_old = _pct(old.growth_pct[b]) if old else "-"
            pct_new = _pct(new.growth_pct[b])
            lines.append(
                [
                    owner if i == 0 else "",
                    status if i == 0 else "",
                    b,
                    f"{before} -> {_h(new.baseline[a][b])}",
                    pct_new if pct_old == pct_new else f"{pct_old} -> {pct_new}",
                ]
            )
    ctx.print(f"\npush:main h/commit ({a}; old -> new):")
    ctx.print(_table(["owner", "status", "bucket", "h/commit", "growth"], lines))


# ------------------------------------------------------- set and remove


def _tracked(cfg: OwnerGrowth, owners: Sequence[str], path: Path, hint: str) -> None:
    missing = sorted(set(owners) - set(cfg.owners))
    if missing:
        raise CliError(f"not in {_name(path)}: {', '.join(missing)}{hint}")


def cmd_set(args: argparse.Namespace, ctx: Context) -> int:
    if not _growth_given(args) and args.note is None:
        raise CliError(
            "nothing to change: pass --growth, --growth-cpu, --growth-gpu, --growth-fixed or --note"
        )
    text, cfg = _read(args.file)
    _tracked(cfg, args.owners, args.file, " (propose them first)")
    owners = dict(cfg.owners)
    for owner in sorted(set(args.owners)):
        old = owners[owner]
        owners[owner] = dataclasses.replace(
            old,
            growth_pct=_growth(args, old),
            note=old.note if args.note is None else args.note,
        )
    _apply(ctx, args.file, text, config.render(dataclasses.replace(cfg, owners=owners)))
    return 0


def cmd_remove(args: argparse.Namespace, ctx: Context) -> int:
    text, cfg = _read(args.file)
    _tracked(cfg, args.owners, args.file, "")
    gone = set(args.owners)
    owners = {o: e for o, e in cfg.owners.items() if o not in gone}
    _apply(ctx, args.file, text, config.render(dataclasses.replace(cfg, owners=owners)))
    return 0


# ------------------------------------------------------------------- show


def cmd_show(args: argparse.Namespace, ctx: Context) -> int:
    where = _name(args.file)
    if args.ref:
        where = config.rev_path(args.file)
        raw = config.at_rev(args.file, args.ref)
        if raw is None:
            raise CliError(f"{where} doesn't exist at {args.ref}")
        where += f" at {args.ref}"
        try:
            cfg = config.parse(raw.decode("utf-8"))
        except (ConfigError, UnicodeDecodeError) as err:
            raise CliError(f"{where}: {err}") from None
    else:
        cfg = _read(args.file)[1]
    missing = sorted(set(args.owners) - set(cfg.owners))
    if missing:
        ctx.print(f"Not in {where}: {', '.join(missing)}")
    shown = {
        o: e
        for o, e in sorted(cfg.owners.items())
        if not args.owners or o in args.owners
    }
    if not shown:
        ctx.print(f"No owners in {where}.")
        return 0
    a = cfg.alert_attribution
    ctx.print(
        f"{where}: push:main h/commit ({a}, the attribution alerts compare);"
        " growth allowed in percent, - = not alerted:"
    )
    ctx.print(
        _table(
            ["owner", "window", "days", "pushes", *settings.BUCKETS]
            + [f"growth {_SHORT[b]}" for b in settings.BUCKETS]
            + ["note"],
            [
                [
                    owner,
                    _window(e),
                    str(e.days),
                    str(e.main_pushes),
                    *(_h(e.baseline[a][b]) for b in settings.BUCKETS),
                    *(_pct(e.growth_pct[b]) for b in settings.BUCKETS),
                    e.note,
                ]
                for owner, e in shown.items()
            ],
        )
    )
    if args.envs:
        _print_envs(ctx, shown, a)
    ctx.print("\nOn the Growth tab:")
    for owner, e in shown.items():
        ctx.print(f"  {owner}: {hud_link(owner, e, a)}{_link_caveat(e)}")
    return 0


def _print_envs(ctx: Context, shown: Dict[str, OwnerEntry], attribution: str) -> None:
    """Each owner's push:main hours over its window's days by environment,
    recomputed now from ci.test_cost and today's ci.owners."""
    owners_of = sources.file_owners(ctx.client)
    by_days: Dict[Tuple[dt.date, ...], List[str]] = {}
    for owner, e in shown.items():
        first, last = (dt.date.fromisoformat(d) for d in e.window)
        days = tuple(
            first + dt.timedelta(days=i)
            for i in range((last - first).days + 1)
            if (first + dt.timedelta(days=i)).isoformat() not in e.excluded_days
        )
        by_days.setdefault(days, []).append(owner)
    hours: Dict[str, Dict[str, Dict[str, float]]] = {}
    for days, owners in by_days.items():
        usage = sources.usage(ctx.client, days, owners, triggers=[settings.MAIN])
        shares = compute.by_owner(usage, owners_of, owners)
        for owner in owners:
            hours[owner] = compute.by_environment(shares.get(owner, []), attribution)
    ids = {env for by_env in hours.values() for env in by_env}
    names = sources.environment_names(ctx.client, sorted(ids))
    for owner, e in shown.items():
        rows = sorted(
            (
                (sum(labels.values()), env, ", ".join(sorted(labels)))
                for env, labels in hours[owner].items()
            ),
            reverse=True,
        )
        total = sum(h for h, _, _ in rows) or 1.0
        ctx.print(
            f"\n{owner}: push:main hours by environment over {_window(e)} ({attribution}), recomputed now"
        )
        ctx.print(
            _table(
                ["hours", "share", "environment", "id", "runner labels"],
                [
                    [
                        f"{h:.1f}",
                        f"{100 * h / total:.0f}%",
                        names.get(env, "(unknown)"),
                        env,
                        labels,
                    ]
                    for h, env, labels in rows
                ],
            )
        )


# ------------------------------------------------------------------ check


def cmd_check(args: argparse.Namespace, ctx: Context) -> int:
    name = _name(args.file)
    try:
        raw = args.file.read_bytes()
    except FileNotFoundError:
        raise CliError(f"{args.file} doesn't exist") from None
    found = config.problems(raw)
    if found:
        raise CliError(f"{name}:\n" + "\n".join(f"  {p}" for p in found))
    cfg = config.parse(raw.decode("utf-8"))
    if args.base is None:
        ctx.print(f"{name}: valid and canonical, {_n(len(cfg.owners), 'owner')}.")
        return 0

    before = config.at_rev(args.file, args.base)
    at = config.rev_path(args.file)
    base: Optional[OwnerGrowth] = None
    if before is None:
        ctx.print(f"{at} is new since {args.base}: every owner counts as re-baselined.")
    else:
        try:
            base = config.parse(before.decode("utf-8"))
        except (ConfigError, UnicodeDecodeError):
            ctx.print(
                f"{at} doesn't parse at {args.base}: every owner counts as re-baselined."
            )
    map_sha256 = buckets.read_map(args.buckets_file).sha256
    found = config.map_problems(cfg, base, map_sha256)
    if found:
        raise CliError(f"{name}:\n" + "\n".join(f"  {p}" for p in found))
    old = base.owners if base else {}
    changes = {
        "new": [o for o in cfg.owners if o not in old],
        "re-baselined": [
            o
            for o, e in cfg.owners.items()
            if o in old and config.rebaselined(old[o], e)
        ],
        "growth or note only": [
            o
            for o, e in cfg.owners.items()
            if o in old and not config.rebaselined(old[o], e) and old[o] != e
        ],
        "removed": [o for o in old if o not in cfg.owners],
    }
    summary = [
        f"{kind} {', '.join(sorted(owners))}"
        for kind, owners in changes.items()
        if owners
    ] or ["no owner changed"]
    if base and base.alert_attribution != cfg.alert_attribution:
        summary.insert(
            0, f"alerts.attribution {base.alert_attribution} -> {cfg.alert_attribution}"
        )
    ctx.print(
        f"{name}: valid and canonical, {_n(len(cfg.owners), 'owner')}."
        f" Since {args.base}: {'; '.join(summary)}."
    )
    if changes["new"] or changes["re-baselined"]:
        ctx.print(
            f"Each new or re-baselined owner names the current"
            f" {_name(args.buckets_file)} ({map_sha256})."
        )
    return 0


# ---------------------------------------------------------------- buckets


def _older_checkout(ci_infra: Path, recorded: Optional[str]) -> str:
    """A hint for a refusal when the checkout isn't at the commit the map
    records: an older checkout would undo the map's newer runners."""
    head = buckets.git_sha(ci_infra)
    if not recorded or not head or head.startswith(recorded):
        return ""
    return (
        f"\nThe map records ci-infra {recorded[:8]}; {ci_infra} is at {head[:8]}."
        " If that checkout is older, update it (git pull) instead."
    )


def cmd_buckets_update(args: argparse.Namespace, ctx: Context) -> int:
    head = buckets.git_sha(args.ci_infra)
    if args.ci_infra_sha and head and args.ci_infra_sha != head:
        raise CliError(
            f"--ci-infra-sha {args.ci_infra_sha} isn't the commit {args.ci_infra} is at"
            f" ({head}): check that commit out instead. --ci-infra-sha is for a copy"
            " of ci-infra that isn't a git checkout."
        )
    if head:
        try:
            dirty = buckets.uncommitted_definitions(args.ci_infra)
        except buckets.SourceError as e:
            raise CliError(str(e)) from None
        if dirty:
            raise CliError(
                f"{args.ci_infra} has runner definitions that aren't in its commit"
                f" {head[:8]}, which update records: {', '.join(dirty[:10])}"
                f"{', ...' if len(dirty) > 10 else ''}. Commit or stash them first."
            )
    sha = args.ci_infra_sha or head
    if sha is None:
        raise CliError(
            f"{args.ci_infra} isn't a git checkout: pass --ci-infra-sha, the full"
            " commit its runner definitions are from"
        )
    try:
        src = buckets.Sources.read(args.ci_infra, args.test_infra)
    except buckets.SourceError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    # Bytes, not read_text: newline translation would hide CRLF, which
    # update must rewrite.
    old_text = args.file.read_bytes().decode("utf-8") if args.file.exists() else ""
    old = buckets.committed(args.file)
    labels = set((old or {}).get("labels") or {})
    for path in args.labels:
        labels.update(buckets.read_labels(path))
    new = buckets.build_map(src, labels, sha)
    # A fixed runner turning elastic (or back) must be a reviewed change.
    moves = buckets.bucket_moves(old, new)
    if moves and not args.accept_bucket_changes:
        print(
            f"error: {_n(len(moves), 'label')} in {_name(args.file)} would change bucket:\n  "
            + "\n  ".join(moves)
            + "\nIf the runner definitions mean it, rerun with --accept-bucket-changes."
            + _older_checkout(
                args.ci_infra, (old or {}).get("source", {}).get("ci_infra_sha")
            ),
            file=sys.stderr,
        )
        return 2
    changed = buckets.stale_labels(old, new)
    counts: Dict[str, int] = {}
    for entry in new["labels"].values():
        key = f"{entry['bucket']}/{entry['source']}"
        counts[key] = counts.get(key, 0) + 1
    ctx.print(
        f"{_n(len(new['labels']), 'label')} from ci-infra {sha}, {len(changed)} changed:"
    )
    for key in sorted(counts):
        ctx.print(f"  {key}: {counts[key]}")
    for move in moves:
        ctx.print(f"  changed bucket: {move}")
    unread = sorted(label for label in labels if buckets.runner_label(label) is None)
    if unread:
        ctx.print(f"  left out, not one runner label: {', '.join(unread)}")
    _apply(ctx, args.file, old_text, buckets.render(new))
    return 0


def cmd_buckets_check(args: argparse.Namespace, ctx: Context) -> int:
    name = _name(args.file)
    try:
        raw = args.file.read_bytes()
    except FileNotFoundError:
        raise CliError(f"{args.file} doesn't exist") from None
    found = buckets.problems(raw)
    if found:
        raise CliError(f"{name}:\n" + "\n".join(f"  {p}" for p in found))
    data = json.loads(raw)
    ctx.print(f"{name}: valid and canonical, {_n(len(data['labels']), 'label')}.")
    if args.ci_infra is None:
        return 0
    try:
        src = buckets.Sources.read(args.ci_infra, args.test_infra)
    except buckets.SourceError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    new = buckets.build_map(src, data["labels"], data["source"]["ci_infra_sha"])
    changed = buckets.stale_labels(data, new)
    if changed:
        moves = buckets.bucket_moves(data, new)
        raise CliError(
            f"{name} is stale against {args.ci_infra}: {_n(len(changed), 'label')} differ"
            f" ({', '.join(changed[:10])}{', ...' if len(changed) > 10 else ''})."
            + "".join(f"\n  changed bucket: {m}" for m in moves)
            + "\nRun buckets update"
            + (" --accept-bucket-changes" if moves else "")
            + "."
            + _older_checkout(args.ci_infra, data["source"]["ci_infra_sha"])
        )
    ctx.print(f"{name}: up to date with the runner definitions in {args.ci_infra}.")
    return 0


def _map(raw: bytes, where: str) -> Dict[str, Any]:
    """A valid map (canonical or not) from its bytes."""
    try:
        data = json.loads(raw)
    except ValueError as e:
        raise CliError(f"{where}: not JSON ({e})") from None
    found = buckets.schema_problems(data)
    if found:
        raise CliError(f"{where}:\n" + "\n".join(f"  {p}" for p in found))
    return data


def cmd_buckets_diff(args: argparse.Namespace, ctx: Context) -> int:
    at = config.rev_path(args.file, settings.RUNNER_LABEL_BUCKETS)
    raw = config.at_rev(args.file, args.ref, settings.RUNNER_LABEL_BUCKETS)
    if raw is None:
        raise CliError(f"{at} doesn't exist at {args.ref}")
    try:
        now = args.file.read_bytes()
    except FileNotFoundError:
        raise CliError(f"{args.file} doesn't exist") from None
    name = _name(args.file)
    old, new = _map(raw, f"{at} at {args.ref}"), _map(now, name)
    before, after = old["labels"], new["labels"]
    both = set(before) & set(after)
    changes = {
        "added": sorted(set(after) - set(before)),
        "removed": sorted(set(before) - set(after)),
        "moved": sorted(buckets.bucket_moves(old, new)),
        "source or reason only": sorted(
            k
            for k in both
            if before[k] != after[k] and before[k]["bucket"] == after[k]["bucket"]
        ),
    }
    shas = [m["source"]["ci_infra_sha"] for m in (old, new)]
    ctx.print(
        f"{at} at {args.ref} -> {name}"
        + (f" (ci-infra {shas[0]} -> {shas[1]})" if shas[0] != shas[1] else "")
        + ":"
    )
    if old["prefixes"] != new["prefixes"]:
        ctx.print(f"prefixes: {old['prefixes']} -> {new['prefixes']}")
    if not any(changes.values()):
        ctx.print("no label changed")
    for kind, labels in changes.items():
        if labels:
            ctx.print(f"{kind} ({len(labels)}):")
            for label in labels:
                ctx.print(f"  {label}")
    return 0


# ------------------------------------------------------------------- sync


def _config_bytes(path: Path, problems: Callable[[bytes], List[str]]) -> bytes:
    """The file's bytes, refused unless they pass check."""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        raise CliError(f"{path} doesn't exist") from None
    found = problems(raw)
    if found:
        raise CliError(
            f"{_name(path)} fails check, so sync refuses it:\n"
            + "\n".join(f"  {p}" for p in found)
        )
    return raw


def _sync(args: argparse.Namespace) -> mirror.Sync:
    """What sync would insert, refused unless both files pass check, the
    owner file has owners, and they fit one block (mirror.MAX_SYNC_BYTES)."""
    owner_raw = _config_bytes(args.file, config.problems)
    owners = config.parse(owner_raw.decode("utf-8")).owners
    if not owners:
        raise CliError(
            f"{_name(args.file)} has no owners, so alerts would have nothing to compare."
            " The committed file has none until the first owners are proposed in"
            " their own PR; to sync to fortesting before then, pass --file with a"
            " seeded copy (one that propose --file /tmp/owner-growth.json wrote, say)."
        )
    # buckets.problems refuses an empty map too.
    map_raw = _config_bytes(args.buckets_file, buckets.problems)
    labels = json.loads(map_raw)["labels"]
    sha, pull_request = mirror.head()
    sync = mirror.Sync(
        args.database,
        sha,
        pull_request,
        [
            mirror.File(
                mirror.OWNER_GROWTH,
                args.file,
                owner_raw,
                _n(len(owners), "owner"),
                mirror.uncommitted(
                    args.file, settings.OWNER_GROWTH, owner_raw, sha, "--file"
                ),
            ),
            mirror.File(
                mirror.RUNNER_LABEL_BUCKETS,
                args.buckets_file,
                map_raw,
                _n(len(labels), "label"),
                mirror.uncommitted(
                    args.buckets_file,
                    settings.RUNNER_LABEL_BUCKETS,
                    map_raw,
                    sha,
                    "--buckets-file",
                ),
            ),
        ],
    )
    problem = sync.too_big()
    if problem:
        raise CliError(f"sync refuses this: {problem}")
    return sync


def _print_sync(ctx: Context, sync: mirror.Sync) -> None:
    reasons = "; ".join(
        f"{f.name}: {f.uncommitted}" for f in sync.files if f.uncommitted
    )
    pull_request = "NULL" if sync.pull_request is None else sync.pull_request
    ctx.print(f"{sync.database}.{mirror.TABLE}, one sync of {len(sync.files)} files:")
    ctx.print("  synced_at     the time of the insert, to the millisecond (UTC)")
    ctx.print(f"  git_sha       {sync.git_sha}")
    ctx.print(f"  pull_request  {pull_request}")
    ctx.print(f"  uncommitted   {reasons or 'no'}")
    table = _table(
        ["file", "sha256", "bytes", "entries"],
        [[f.name, f.sha256, str(len(f.raw)), f.entries] for f in sync.files],
    )
    ctx.print("\n".join("  " + line for line in table.splitlines()))


def cmd_sync(args: argparse.Namespace, ctx: Context) -> int:
    if args.database not in mirror.DATABASES:
        raise CliError(
            f"sync writes only --database fortesting, not {args.database}: ci comes"
            " with the workflow that syncs main's commits"
        )
    sync = _sync(args)
    _print_sync(ctx, sync)
    where = f"{sync.database}.{mirror.TABLE}"
    try:
        last = mirror.latest(ctx.client, sync.database, consistent=args.execute)
    except ValueError as e:
        # 60: UNKNOWN_TABLE.
        if str(e).endswith("(error code 60)"):
            raise CliError(
                f"{e}. Is there a {where}? clickhouse_db_schema/ci/000010-cost-config.sql"
                " creates it."
            ) from None
        raise
    if last is None:
        ctx.print(f"\nNo sync in {where} yet.")
    else:
        changes = last.changes(sync)
        if not changes:
            ctx.print(f"\n{where}: unchanged since {last.label}; nothing to insert.")
            return 0
        ctx.print(f"\nLatest sync: {last.label}: {', '.join(changes)}.")
        if mirror.millis(ctx.now_ms) <= last.synced_ms:
            raise CliError(
                f"the latest sync, at {last.synced_at}, isn't before now"
                f" ({mirror.stamp(ctx.now_ms)}): is this machine's clock behind? Alerts"
                " read the latest synced_at, so an older one would never be read."
            )
    if not args.execute:
        ctx.print(
            f"Dry run: would insert {_n(len(sync.files), 'row')}; pass --execute to insert."
        )
        return 0
    at = mirror.stamp(ctx.now_ms)
    again = (
        "\nThe rows stay: alert rules read a bad latest sync as no data. Run sync"
        " again, which skips a good one."
    )
    try:
        mirror.insert(cast(sources.Writer, ctx.client), sync, ctx.now_ms)
    except ValueError as e:
        raise CliError(
            f"the insert into {where} at {at} failed: {e}. It may still have"
            " landed; run sync again, which skips it if so."
        ) from None
    try:
        found = mirror.read_back(ctx.client, sync, ctx.now_ms)
    except ValueError as e:
        raise CliError(
            f"inserted into {where} at {at}, but the read back failed: {e}.{again}"
        ) from None
    if found:
        raise CliError(
            f"inserted into {where} at {at}, but the read back found:\n"
            + "\n".join(f"  {p}" for p in found)
            + again
        )
    ctx.print(
        f"Inserted {_n(len(sync.files), 'row')} into {where} at {at}, and read them"
        " back: every file, json hashing to its sha256 in ClickHouse."
    )
    return 0
