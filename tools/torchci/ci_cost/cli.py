"""ci_cost: per-owner CI usage baselines and the growth allowed over them.

ci_cost/owner-growth.json, at the repository root, is the source of truth:
this CLI writes its owner entries, and a PR reviews each change (switching
alerts.attribution is a one-line edit by hand). The CLI reads ClickHouse
(ci.test_cost, ci.owners, ci.environments, default.push) and never writes it.

Run from tools/ (python3 -m torchci.ci_cost <command> --help for more):

  propose OWNER... --from DAY --to DAY       rewrite those owners' baselines over a window
  propose --top N --from DAY --to DAY        the same, for the N owners with the most elastic hours
  propose --min-hours H --from DAY --to DAY  the same, for every owner at or above H
  set OWNER... [--growth PCT] [--note TEXT]  change the growth allowed or the note, keep the baselines
  remove OWNER...                            stop tracking owners
  show [OWNER...] [--ref REV] [--envs]       the file's entries (at a git revision, if given)
  check [--base REV]                         the file is valid and canonical; with --base, every
                                             owner re-baselined since REV names the current map

--file points every command at another copy, e.g. one in /tmp to try things
on; --ref and --base then read ci_cost/owner-growth.json at REV.

Owners are ranked and shown under the file's alerts.attribution; both
attributions are always written. Mutating commands print the diff and rewrite
the file. propose and show --envs need ClickHouse credentials:
CLICKHOUSE_ENDPOINT, CLICKHOUSE_USERNAME, CLICKHOUSE_PASSWORD.
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import math
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, TextIO, Tuple
from urllib.parse import urlencode

from torchci.capacity_map import DEFAULT_OUT, read_map
from torchci.ci_cost import compute, config, settings, sources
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
    now: dt.datetime
    out: TextIO

    def print(self, *parts: Any) -> None:
        print(*parts, file=self.out)


def main(
    argv: Optional[Sequence[str]] = None,
    client: Optional[sources.Client] = None,
    now: Optional[dt.datetime] = None,
    out: Optional[TextIO] = None,
) -> int:
    args = parser().parse_args(argv)
    now = (
        (now or dt.datetime.now(dt.timezone.utc))
        .astimezone(dt.timezone.utc)
        .replace(microsecond=0)
    )
    ctx = Context(client or sources.ClickHouse(), now, out or sys.stdout)
    try:
        return int(args.run(args, ctx))
    except (CliError, ValueError, OSError) as e:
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
        "--capacity-map",
        type=Path,
        metavar="PATH",
        default=DEFAULT_OUT,
        help="runner label -> capacity bucket map (default: the checkout's)",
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
            "runner-label map's sha256; an untouched entry, or one changed only by set, "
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
    return p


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


def _apply(ctx: Context, path: Path, old: str, new: OwnerGrowth) -> None:
    """Print the diff and rewrite the file (unless nothing changed)."""
    text = config.render(new)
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
    cmap = read_map(args.capacity_map)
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
        f" runner-label map sha256 {cmap.sha256} ({args.capacity_map})."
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
            f"\nLabels the runner-label map lacks, counted as fixed ({sum(unmapped.values()):.1f} push:main hours): "
            f"{', '.join(sorted(unmapped))}. Regenerate the map if one is an elastic runner."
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
        dataclasses.replace(cfg, owners={**cfg.owners, **entries}),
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
    _apply(ctx, args.file, text, dataclasses.replace(cfg, owners=owners))
    return 0


def cmd_remove(args: argparse.Namespace, ctx: Context) -> int:
    text, cfg = _read(args.file)
    _tracked(cfg, args.owners, args.file, "")
    gone = set(args.owners)
    owners = {o: e for o, e in cfg.owners.items() if o not in gone}
    _apply(ctx, args.file, text, dataclasses.replace(cfg, owners=owners))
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
    map_sha256 = read_map(args.capacity_map).sha256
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
            f"Each new or re-baselined owner names the current map ({map_sha256})."
        )
    return 0
