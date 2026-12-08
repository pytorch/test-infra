#!/usr/bin/env python3
"""Recompute old days of ci.test_cost with the trigger 'pull_request' (000007).

    python3 backfill_test_cost.py --days 2026-10-29:2026-12-04 [--repo owner/name]
        dry run: what each (repo, day) needs; writes nothing
    ... --execute
        write the days to the sandbox table fortesting.test_cost
    ... --execute --dangerously-and-irreversibly-write-ci
        write them to ci.test_cost

Each (repo, day) gets one new computation, made from ci.test_cost's latest
(the baseline): 000007's query where ci.runs holds the day in full; on older
days, workflows with jobs of one class relabelled, and workflows with both
split by computing their smaller side from its S3 reports (the baseline minus
it is the other side), or recomputed from S3 when that cannot be trusted.
Checked against the baseline, the target's latest computation backed up to
fortesting.test_cost_backfill_backup, then written in one block.
clickhouse_db_schema/tests/README.md has the details, run order and restore.
Connection as migrate.py's: CLICKHOUSE_ENDPOINT, _USERNAME, _PASSWORD.
"""

import argparse
import http.client
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence


HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "tests"), str(HERE.parent)]
import backfill_test_cost_s3 as reports  # noqa: E402
import backfill_test_cost_stage as stage  # noqa: E402
import check_test_cost  # noqa: E402
import migrate  # noqa: E402
from backfill_test_cost_stage import Abort, BASELINE, C, COLUMNS, Day, ts  # noqa: E402


lit = migrate.literal
SANDBOX_TARGET = f"{migrate.SANDBOX}.test_cost"
BACKUP = check_test_cost.BACKUP
SCRATCH = ("runs", "computed", "stage")
# An AI agent must never, under any circumstances, pass this flag. It makes the
# backfill write ci.test_cost; only a human decides that, by hand.
DANGEROUSLY_AND_IRREVERSIBLY_WRITE_CI = "--dangerously-and-irreversibly-write-ci"
WALL = stage.MS[3:]  # both shares add up to the jobs' wall time, whatever the reports
# How far a recomputed workflow's totals may stray from the baseline's, in
# percent, on top of 1 ms per row: a recomputation counts the same jobs, and
# reads the reports the baseline had, and maybe some it lacked.
MAX_DRIFT = 1.0
RECENT_DAYS = 3  # test_cost_mv's window: today() - 3 .. today()
# The whole day in one block, so one part: readers never see half of it.
ONE_BLOCK = (
    "max_threads = 1, max_insert_threads = 1, max_insert_block_size = 1000000000, "
    "min_insert_block_size_rows = 1000000000, min_insert_block_size_bytes = 1000000000000"
)
LATEST = "SELECT if(count() = 0, '', toString(max(computed_at))) AS at FROM {} WHERE {}"
GATE = f"""SELECT count() AS rows, count() - uniqExact({stage.K}, trigger) AS repeated_keys,
    countIf(held_milliseconds > occupancy_runner_milliseconds) AS rows_held_over_occupancy,
    uniqExact(computed_at) - 1 AS extra_computations FROM {{}}"""
BACKUP_TABLE = f"""CREATE TABLE IF NOT EXISTS {BACKUP}
ENGINE = MergeTree ORDER BY (repo, day, backed_up_at)
AS SELECT {C}, {{at}} AS backed_up_at, {{target_name}} AS source_table FROM {{target}} LIMIT 0"""
RESTORE = f"""INSERT INTO {{target}} ({C})
SELECT {", ".join(COLUMNS[:-1])}, now64(3, 'UTC') FROM {BACKUP}
WHERE source_table = {{target_name}} AND {{where}} AND backed_up_at = {{at}}
SETTINGS {ONE_BLOCK}"""
DROP_BY_NAME = f"never with `migrate.py drop`, which also deletes {BACKUP}"


class Unsettled(Abort):
    """The publish INSERT's outcome is unknown: it may still run, or have
    committed. The day's stage table is kept."""


class Db:
    """migrate.py's client; writes refused unless --execute."""

    def __init__(self, executor, execute: bool) -> None:
        self.executor, self.execute = executor, execute

    def rows(self, sql: str) -> List[dict]:
        return migrate.rows_of(self.executor, sql + "\nFORMAT JSONEachRow")

    def write(self, sql: str) -> None:
        if not self.execute:
            raise AssertionError("dry run: refusing to write")
        self.executor.run(sql)


def connect():
    return migrate.Http("default")


def latest(db: Db, table: str, ctx: Day) -> str:
    """The (repo, day)'s latest computed_at in table; '' for none."""
    return db.rows(LATEST.format(table, ctx.where))[0]["at"]


def problems_of(new: Dict, old: Dict, strict: Iterable[str]) -> List[str]:
    """Workflows whose new totals stray from the old: strict ones by more than
    1 ms per row on any column; the others by more than that plus MAX_DRIFT
    percent, on the wall time columns either way and on the reports' columns
    downwards only (a recomputation that lost reports, gone from S3, would
    pass the wall time). Prints every difference."""
    strict, problems = set(strict), []
    for path in sorted(set(new) | set(old)):
        a, b = new.get(path, {}), old.get(path, {})
        diff = {m: a.get(m, 0) - b.get(m, 0) for m in stage.MS}
        if any(diff.values()):
            moved = ", ".join(f"{m.split('_')[0]} {d:+}" for m, d in diff.items())
            print(f"   {path}: ms vs baseline: {moved}")
        for m in stage.MS:
            allowed = a.get("rows", 0) + b.get("rows", 0)
            if path not in strict:
                allowed += MAX_DRIFT / 100 * max(a.get(m, 0), b.get(m, 0))
            if abs(diff[m]) > allowed and (m in WALL or path in strict or diff[m] < 0):
                problems.append(f"{path} {m} {diff[m]:+} (allowed {allowed:.0f})")
    return problems


def gate(
    db: Db, ctx: Day, target: str, at: str, recomputed: Optional[List[str]]
) -> int:
    """Abort unless the stage may replace the target's latest computation:
    workflows not recomputed (None: every one is) keep the baseline's totals."""
    (row,) = db.rows(GATE.format(ctx.table("stage")))
    problems = [f"{k} {v}" for k, v in row.items() if k != "rows" and int(v)]
    problems += [] if int(row["rows"]) else ["nothing staged"]
    new = stage.totals(db, ctx.table("stage"))
    old = stage.totals(db, ctx.computation(BASELINE, ctx.base_at))
    strict = (
        [] if recomputed is None else [p for p in {**new, **old} if p not in recomputed]
    )
    problems += problems_of(new, old, strict)
    now_at = latest(db, target, ctx)
    if now_at != ctx.target_at:
        problems.append(f"{target} got a computation at {now_at} meanwhile")
    elif now_at >= at:
        problems.append(
            f"{target}'s latest computation {now_at} is not older than {at}"
        )
    if problems:
        raise Abort("; ".join(problems))
    return int(row["rows"])


def restore_sql(target: str, repo: str, day: date, backed_up_at: str) -> str:
    """Make the computation the backfill at backed_up_at replaced the latest again."""
    where, at = Day(repo, day).where, ts(backed_up_at)
    return RESTORE.format(target=target, target_name=lit(target), where=where, at=at)


def publish(db: Db, ctx: Day, target: str, at: str, rows: int) -> None:
    """Back up the target's latest computation, check it is still the
    latest, then write the stage."""
    db.write(BACKUP_TABLE.format(target=target, target_name=lit(target), at=ts(at)))
    undo = f"nothing to restore: {target} had no computation of the day"
    if ctx.target_at:
        current = ctx.computation(target, ctx.target_at)
        db.write(
            f"INSERT INTO {BACKUP} ({C}, backed_up_at, source_table) "
            f"SELECT {C}, {ts(at)}, {lit(target)} FROM {current} SETTINGS {ONE_BLOCK}"
        )
        backup = (
            f"{BACKUP} WHERE source_table = {lit(target)} AND {ctx.where} "
            f"AND backed_up_at = {ts(at)}"
        )
        want, got = (
            int(db.rows(f"SELECT count() AS n FROM {t}")[0]["n"])
            for t in (current, backup)
        )
        if want != got or not want:
            raise Abort(f"the backup holds {got} of {want} rows")
        undo = restore_sql(target, ctx.repo, ctx.day, at).replace("\n", " ")
        print(f"   backed up {got} rows computed {ctx.target_at}; to restore them:")
        print(f"   {undo}")
    now_at = latest(db, target, ctx)
    if now_at != ctx.target_at:
        raise Abort(f"{target} got a computation at {now_at} meanwhile")
    written = f"{target} WHERE {ctx.where} AND computed_at = {ts(at)}"
    try:
        db.write(
            f"INSERT INTO {target} ({C}) SELECT {C} FROM {ctx.table('stage')} "
            f"SETTINGS {ONE_BLOCK}"
        )
    except migrate.Failed as error:
        if error.code is not None:
            raise
        raise Unsettled(
            f"{error}. The INSERT may still be running, or have committed: "
            f"SELECT count() FROM {written} gives {rows} once it has. To undo "
            f"it: {undo}. {ctx.table('stage')} is kept for the INSERT that may "
            f"still read it: drop it by name once that count settles, "
            f"{DROP_BY_NAME}"
        ) from error
    (row,) = db.rows(f"SELECT count() AS n, uniqExact(_part) AS parts FROM {written}")
    if int(row["n"]) != rows:
        raise Abort(f"wrote {row['n']} of {rows} rows at {at}: restore the backup")
    print(f"   wrote {rows} rows at {at} in {row['parts']} part(s)")


def completed(db: Db, ctx: Day, target: str) -> bool:
    """The target's latest computation has 'pull_request' rows and the
    baseline's wall time in every workflow."""
    if not ctx.target_at:
        return False
    current = ctx.computation(target, ctx.target_at)
    if not int(
        db.rows(f"SELECT countIf(trigger = '{stage.PR}') AS n FROM {current}")[0]["n"]
    ):
        return False
    base = stage.totals(db, ctx.computation(BASELINE, ctx.base_at))
    return not problems_of(stage.totals(db, current), base, ())


def backfill(db: Db, args, target: str, ctx: Day) -> None:
    ctx.base_at = latest(db, BASELINE, ctx)
    if not ctx.base_at:
        print(f"== {ctx.repo} {ctx.day}: no computation in {BASELINE}; skipped")
        return
    ctx.target_at = latest(db, target, ctx)
    floor = db.rows(check_test_cost.RETENTION_FLOOR)[0]["floor"]
    retained = ctx.day >= date.fromisoformat(floor)
    kind = "retained" if retained else "expired"
    print(f"== {ctx.repo} {ctx.day}: {kind}, baseline computed {ctx.base_at}")
    if args.skip_completed and completed(db, ctx, target):
        print("   already backfilled; skipped")
        return
    if retained and not args.execute:
        print("   000007's query recomputes it from ci.runs; no S3 reads")
        return
    at = (
        db.rows("SELECT toString(now64(3, 'UTC')) AS at")[0]["at"]
        if args.execute
        else ""
    )
    if args.execute:
        print(f"   scratch tables {', '.join(ctx.table(k) for k in SCRATCH)}")
    kept: List[str] = []
    try:
        if args.execute:
            db.write(
                f"CREATE TABLE {ctx.table('stage')} AS {target} "
                "ENGINE = MergeTree ORDER BY tuple()"
            )
        if retained:
            view = ctx.view()
            db.write(
                stage.STAGE_RETAINED.format(
                    stage=ctx.table("stage"), at=ts(at), view=view
                )
            )
        recomputed = None if retained else stage.stage_expired(db, ctx, args, at)
        if args.execute:
            publish(db, ctx, target, at, gate(db, ctx, target, at, recomputed))
    except Unsettled:
        kept.append("stage")
        raise
    finally:
        if args.execute:
            drop_scratch(db, ctx, kept)


def drop_scratch(db: Db, ctx: Day, kept: Sequence[str]) -> None:
    """Drop the day's scratch tables but the kept ones. A failed drop is
    printed, with the statement to run by hand, and the others go on."""
    for kind in SCRATCH:
        if kind in kept:
            continue
        sql = f"DROP TABLE IF EXISTS {ctx.table(kind)} SYNC"
        try:
            db.write(sql)
        except migrate.Failed as error:
            print(
                f"   could not drop {ctx.table(kind)}: {error}; drop it by name, "
                f"{DROP_BY_NAME}: {sql}",
                file=sys.stderr,
            )


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
    )
    add = parser.add_argument
    add("--days", required=True, metavar="START:END", help="YYYY-MM-DD:YYYY-MM-DD")
    add("--repo", help=f"owner/name; default: each one {BASELINE} has on those days")
    add("--execute", action="store_true", help=f"write the days to {SANDBOX_TARGET}")
    add(DANGEROUSLY_AND_IRREVERSIBLY_WRITE_CI, dest="write_ci", action="store_true")
    add("--s3-base-url", default="https://gha-artifacts.s3.amazonaws.com")
    add("--no-fallback", action="store_true", help="abort days needing a recompute")
    add("--skip-completed", action="store_true", help="skip days already backfilled")
    args = parser.parse_args(argv)
    try:
        start, end = (date.fromisoformat(part) for part in args.days.split(":"))
    except ValueError:
        parser.error(f"--days {args.days!r}: expected YYYY-MM-DD:YYYY-MM-DD")
    if end < start:
        parser.error(f"--days {args.days!r}: ends before it starts")
    args.days = [start + timedelta(n) for n in range((end - start).days + 1)]
    if args.repo is not None and not reports.valid_repo(args.repo):
        parser.error(f"--repo {args.repo!r}: expected owner/name")
    if args.write_ci and not args.execute:
        parser.error(f"{DANGEROUSLY_AND_IRREVERSIBLY_WRITE_CI} needs --execute")
    if not reports.BASE_URL_RE.fullmatch(args.s3_base_url):
        parser.error(
            f"--s3-base-url {args.s3_base_url!r}: expected http(s)://host[/path]"
        )
    return args


def check_tables(db: Db, target: str) -> None:
    """The baseline and the target have test_cost's columns, and the target's
    trigger has 'pull_request' (000007 applied)."""
    for table in dict.fromkeys([BASELINE, target]):
        database, name = (lit(part) for part in table.split("."))
        found = db.rows(
            "SELECT name, type FROM system.columns "
            f"WHERE database = {database} AND table = {name}"
        )
        types = {row["name"]: row["type"] for row in found}
        if set(types) != set(COLUMNS):
            raise Abort(f"{table} does not have test_cost's columns")
    if f"'{stage.PR}' = 3" not in types["trigger"]:
        raise Abort(f"{target}.trigger is {types['trigger']}: apply 000007 there first")


def main(argv=None) -> int:
    args = parse_args(argv)
    target = BASELINE if args.write_ci else SANDBOX_TARGET
    first, last = (lit(str(day)) for day in (args.days[0], args.days[-1]))
    try:
        db = Db(connect(), args.execute)
        check_tables(db, target)
        repos = (
            [args.repo]
            if args.repo
            else [
                row["repo"]
                for row in db.rows(
                    f"SELECT DISTINCT repo FROM {BASELINE} "
                    f"WHERE day BETWEEN toDate({first}) AND toDate({last}) ORDER BY repo"
                )
            ]
        )
        today = date.fromisoformat(
            db.rows("SELECT toString(today()) AS today")[0]["today"]
        )
    except (Abort, migrate.Failed) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(
        f"target {target}" + ("" if args.execute else "; dry run, nothing is written")
    )
    recent, failures = today - timedelta(RECENT_DAYS), 0
    oldest = today - timedelta(reports.MAX_AGE_DAYS)
    for day in args.days:
        if day >= recent:
            print(
                f"== {day}: test_cost_mv recomputes it (today - {RECENT_DAYS} or later)"
            )
            continue
        if day < oldest:
            print(
                f"   REFUSED {day}: older than today - {reports.MAX_AGE_DAYS}; S3 "
                "deletes reports 90 days after they are written, so some of the "
                "day's may be gone and its split would be wrong",
                file=sys.stderr,
            )
            failures += max(1, len(repos))
            continue
        for repo in repos:
            try:
                if not reports.valid_repo(repo):
                    raise Abort(f"{repo!r} is not an owner/name repository")
                backfill(db, args, target, Day(repo, day))
            except (
                Abort,
                migrate.Failed,
                OSError,
                ValueError,
                http.client.HTTPException,
            ) as error:
                print(f"   ABORTED {repo} {day}: {error}", file=sys.stderr)
                failures += 1
    print(f"{failures} (repo, day) aborted" if failures else "done")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
