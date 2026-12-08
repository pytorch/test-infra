"""How backfill_test_cost.py stages a (repo, day): the jobs as 000007 classes
them, each workflow's plan, and the SQL that writes the day's new computation
to a stage table (one INSERT), from the baseline and the reports read back.
"""

import re
import sys
import uuid
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Dict, Iterable, List, Tuple


HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "tests"), str(HERE.parent)]
import backfill_test_cost_s3 as reports  # noqa: E402
import migrate  # noqa: E402
import test_cost_harness as harness  # noqa: E402


lit = migrate.literal
BASELINE = "ci.test_cost"
PR, OTHER, MAIN = "pull_request", "other", "push:main"
KEY = ["workflow_path", "test_file", "test_module", "environments_id", "runner_labels"]
MS = ["executed_test", "skipped_test", "held", "occupancy_runner", "test_ratio_runner"]
MS = [f"{m}_milliseconds" for m in MS]
COLUMNS = ["day", "repo", *KEY, "trigger", "owners", *MS, "computed_at"]
VIEW_SETTINGS = re.search(
    r"\nSETTINGS (join_use_nulls[\s\S]*?);\s*$", harness.VIEW_SQL.read_text()
).group(1)
K, C = ", ".join(KEY), ", ".join(COLUMNS)
JOBS = """SELECT id, run_id, repository_full_name, labels, name, status, conclusion,
    runner_name, created_at, started_at, completed_at, _inserted_at
FROM default.workflow_job WHERE repository_full_name = {repo}
    AND started_at >= toDate({day}) AND started_at < toDate({day}) + 1"""
CLASSIFY = """
SELECT j.workflow_path AS path, j.trigger AS trigger, j.id AS job, w.run_id AS run
FROM jobs AS j INNER JOIN (SELECT id, any(run_id) AS run_id FROM ({jobs}) GROUP BY id) AS w
    ON w.id = j.id
WHERE j.trigger != '{main}'
SETTINGS {settings}"""
TOTALS = (
    "SELECT workflow_path, count() AS rows, {} FROM {{}} GROUP BY workflow_path".format(
        ", ".join(f"toInt64(sum({m})) AS {m}" for m in MS)
    )
)
# The baseline, its non-main rows summed by key ('other' and 'pull_request'
# together, so a day backfilled before sums back), each key's owners, and the
# computed rows of the subtracted workflows' small sides.
DAY_CTES = f"""WITH
    base AS (SELECT * FROM {BASELINE} WHERE {{where}} AND computed_at = {{base_at}}),
    summed AS (
        SELECT {K}, any(owners) AS b_owners, {", ".join(f"sum({m}) AS b_{m}" for m in MS)}
        FROM base WHERE trigger != '{MAIN}' GROUP BY {K}),
    owners_by_key AS (SELECT {K}, any(owners) AS b_owners, 1 AS found FROM base GROUP BY {K}),
    small AS (SELECT * FROM {{computed}} WHERE has({{small}}, (workflow_path, toString(trigger))))
"""
ON = " AND ".join(f"{{0}}.{k} = {{1}}.{k}" for k in KEY)
EXCESS = f"""{DAY_CTES}SELECT DISTINCT s.workflow_path AS path
FROM small AS s LEFT JOIN summed AS b ON {ON.format("s", "b")}
WHERE {" OR ".join(f"s.{m} > b.b_{m} + 1" for m in MS)}
SETTINGS join_use_nulls = 0"""
# A subtracted workflow's rest of each column: baseline minus small side. Each
# side rounds its columns on its own, so the rest's held time may come out 1 ms
# over its occupancy: it is capped there.
REST = {m: f"greatest(0, toInt64(b.b_{m}) - toInt64(s.{m}))" for m in MS}
HELD, OCCUPANCY = "held_milliseconds", "occupancy_runner_milliseconds"
REST[HELD] = f"least({REST[HELD]}, {REST[OCCUPANCY]})"
# push:main rows as they are; relabelled workflows' summed rows; computed rows
# (small sides, recomputed workflows) with the baseline's owners; and the
# subtracted workflows' rest, rows of zeros left out.
STAGE_EXPIRED = f"""INSERT INTO {{stage}} ({C})
{DAY_CTES}SELECT {{day}}, {{repo}}, {K}, label, owner_list, {", ".join(f"v_{m}" for m in MS)}, {{at}} FROM (
    SELECT {K}, toString(trigger) AS label, owners AS owner_list, {", ".join(f"{m} AS v_{m}" for m in MS)}
    FROM base WHERE trigger = '{MAIN}'
    UNION ALL
    SELECT {K}, if(has({{relabel_pr}}, workflow_path), '{PR}', '{OTHER}'), b_owners,
        {", ".join(f"b_{m}" for m in MS)}
    FROM summed WHERE has({{relabel}}, workflow_path)
    UNION ALL
    SELECT {", ".join(f"c.{k}" for k in KEY)}, toString(c.trigger), if(o.found = 1, o.b_owners, c.owners),
        {", ".join(f"c.{m}" for m in MS)}
    FROM (SELECT * FROM {{computed}} WHERE has({{computed_pairs}}, (workflow_path, toString(trigger)))) AS c
    LEFT JOIN owners_by_key AS o ON {ON.format("c", "o")}
    UNION ALL
    SELECT {K}, if(has({{large_pr}}, workflow_path), '{PR}', '{OTHER}'), b_owners,
        {", ".join(f"r_{m}" for m in MS)}
    FROM (
        SELECT b.*, {", ".join(f"toUInt64({REST[m]}) AS r_{m}" for m in MS)}
        FROM summed AS b LEFT JOIN small AS s ON {ON.format("b", "s")}
        WHERE has({{subtract}}, b.workflow_path))
    WHERE greatest({", ".join(f"r_{m}" for m in MS)}) > 0)
SETTINGS join_use_nulls = 0"""
STAGE_RETAINED = f"""INSERT INTO {{stage}} ({C})
SELECT {", ".join(COLUMNS[:-1])}, {{at}} FROM ({{view}}) SETTINGS {VIEW_SETTINGS}"""
COMPUTE = f"""INSERT INTO {{computed}} ({C}) SELECT {C} FROM ({{view}})
WHERE has({{sides}}, (workflow_path, toString(trigger))) SETTINGS {VIEW_SETTINGS}"""


class Abort(Exception):
    """The (repo, day) is left as it is."""


def ts(at: str) -> str:
    return f"toDateTime64({lit(at)}, 3, 'UTC')"


def paths(values: Iterable[str]) -> str:
    return f"CAST([{', '.join(lit(v) for v in values)}], 'Array(String)')"


def pairs(values: Iterable[Tuple[str, str]]) -> str:
    items = ", ".join(f"({lit(a)}, {lit(b)})" for a, b in values)
    return f"CAST([{items}], 'Array(Tuple(String, String))')"


def totals(db, source: str) -> Dict[str, dict]:
    """Rows and the five columns' sums by workflow."""
    found = db.rows(TOTALS.format(source))
    return {r.pop("workflow_path"): {k: int(v) for k, v in r.items()} for r in found}


@dataclass
class Workflow:
    """A workflow's counted non-main jobs that day: class -> job id -> run id."""

    path: str
    jobs: Dict[str, Dict[int, int]] = field(default_factory=lambda: {PR: {}, OTHER: {}})

    @property
    def plan(self) -> str:
        if self.jobs[PR] and self.jobs[OTHER]:
            return "mixed"
        return PR if self.jobs[PR] else OTHER

    @property
    def small(self) -> str:
        return PR if len(self.jobs[PR]) <= len(self.jobs[OTHER]) else OTHER

    @property
    def large(self) -> str:
        return OTHER if self.small == PR else PR


@dataclass
class Day:
    repo: str
    day: date
    base_at: str = ""  # the baseline's computed_at
    target_at: str = ""  # the target's latest computed_at when first read
    tag: str = field(default_factory=lambda: uuid.uuid4().hex[:12])

    @property
    def where(self) -> str:
        return f"repo = {lit(self.repo)} AND day = toDate({lit(str(self.day))})"

    def table(self, kind: str) -> str:
        return f"{migrate.SANDBOX}.backfill_test_cost_{kind}_{self.tag}"

    def computation(self, table: str, at: str) -> str:
        return f"(SELECT * FROM {table} WHERE {self.where} AND computed_at = {ts(at)})"

    @property
    def jobs(self) -> str:
        return JOBS.format(repo=lit(self.repo), day=lit(str(self.day)))

    def view(self, **params: str) -> str:
        """000007's query for the repository and day, sources as params say."""
        days = {"day_from": str(self.day), "day_to": str(self.day + timedelta(1))}
        return harness.rewritten_view(dict(params, workflow_job=self.jobs, **days))


def jobs_cte(view_sql: str) -> str:
    """The view's WITH clause up to its jobs CTE: the jobs it counts."""
    end = view_sql.index("\n    module_runs AS (")
    head = view_sql[: view_sql.rindex("\n    ),", 0, end) + len("\n    )")]
    if not head.startswith("WITH") or head.count("    jobs AS (") != 1:
        raise AssertionError(f"{harness.VIEW_SQL.name}: the jobs CTE moved")
    return head


def classify(db, ctx: Day) -> Dict[str, Workflow]:
    """The day's counted non-main jobs by workflow, as 000007 classes them."""
    sql = jobs_cte(ctx.view(retention_floor="1970-01-01")) + CLASSIFY.format(
        jobs=ctx.jobs, main=MAIN, settings=VIEW_SETTINGS
    )
    workflows: Dict[str, Workflow] = {}
    for row in db.rows(sql):
        workflow = workflows.setdefault(row["path"], Workflow(row["path"]))
        workflow.jobs[row["trigger"]][int(row["job"])] = int(row["run"])
    return workflows


def plan_day(db, ctx: Day, args) -> Tuple[Dict[str, Workflow], Dict[str, list], list]:
    """Each baseline workflow's plan: PR or OTHER to relabel it (OTHER also
    when it has no counted jobs), 'subtract' or 'fallback'; and the reports
    to load."""
    workflows, keys = classify(db, ctx), []
    plans: Dict[str, List[str]] = {PR: [], OTHER: [], "subtract": [], "fallback": []}
    base = ctx.computation(BASELINE, ctx.base_at)
    for path in sorted(totals(db, f"{base} WHERE trigger != '{MAIN}'")):
        flow = workflows.setdefault(path, Workflow(path))
        counts = f"{len(flow.jobs[PR])} {PR}, {len(flow.jobs[OTHER])} other jobs"
        line, plan = f"   {path}: {counts}", flow.plan
        if plan == "mixed":
            found = reports.reports_of(
                args.s3_base_url, ctx.repo, flow.jobs[flow.small]
            )
            plan = "fallback" if reports.late(found, ctx.base_at) else "subtract"
            line += f"; {len(found)} reports on the small side, {flow.small}"
            if plan == "fallback":
                if args.no_fallback:
                    raise Abort(f"{path}: a report may postdate the baseline")
                found += reports.reports_of(
                    args.s3_base_url, ctx.repo, flow.jobs[flow.large]
                )
                line += f", one may postdate the baseline: both sides, {len(found)}"
            keys += [key for key, _ in found]
        plans[plan].append(path)
        print(f"{line} -> {plan}")
    print(f"   {len(keys)} reports to read from S3")
    return workflows, plans, keys


def stage_expired(db, ctx: Day, args, at: str) -> List[str]:
    """Stage an expired day; returns the workflows recomputed from S3."""
    flows, plans, keys = plan_day(db, ctx, args)
    if not db.execute:
        return []
    runs, computed = ctx.table("runs"), ctx.table("computed")
    reports.create_scratch(db, runs)
    # The stage's types are the target's, whose trigger has 'pull_request'
    # (the baseline's may not have it yet).
    db.write(
        f"CREATE TABLE {computed} AS {ctx.table('stage')} "
        "ENGINE = MergeTree ORDER BY tuple()"
    )
    view = ctx.view(
        retention_floor="1970-01-01",
        runs=reports.RUNS_SOURCE.format(runs),
        tests=reports.TESTS_SOURCE.format(runs),
    )

    def compute(sides: List[Tuple[str, str]], load: List[str]) -> List[str]:
        skipped = reports.load(db, runs, args.s3_base_url, load)
        db.write(COMPUTE.format(computed=computed, view=view, sides=pairs(sides)))
        return skipped

    def small() -> List[Tuple[str, str]]:
        return [(p, flows[p].small) for p in plans["subtract"]]

    both = [(p, c) for p in plans["fallback"] for c in (PR, OTHER)]
    skipped = compute(small() + both, keys)
    common = {"where": ctx.where, "base_at": ts(ctx.base_at), "computed": computed}
    excess = [r["path"] for r in db.rows(EXCESS.format(small=pairs(small()), **common))]
    if excess and args.no_fallback:
        raise Abort(f"the small side exceeds the baseline in {', '.join(excess)}")
    large: List[str] = []
    for path in excess:
        print(f"   {path}: its small side exceeds the baseline: both sides from S3")
        plans["subtract"].remove(path)
        plans["fallback"].append(path)
        flow = flows[path]
        large += [
            k
            for k, _ in reports.reports_of(
                args.s3_base_url, ctx.repo, flow.jobs[flow.large]
            )
        ]
    if excess:
        skipped += compute([(p, flows[p].large) for p in excess], large)
    print(
        f"   {len(keys) + len(large) - len(skipped)} reports read, {len(skipped)} skipped"
    )
    both = [(p, c) for p in plans["fallback"] for c in (PR, OTHER)]
    db.write(
        STAGE_EXPIRED.format(
            stage=ctx.table("stage"),
            day=lit(str(ctx.day)),
            repo=lit(ctx.repo),
            at=ts(at),
            small=pairs(small()),
            relabel=paths(plans[PR] + plans[OTHER]),
            relabel_pr=paths(plans[PR]),
            computed_pairs=pairs(small() + both),
            large_pr=paths(p for p in plans["subtract"] if flows[p].large == PR),
            subtract=paths(plans["subtract"]),
            **common,
        )
    )
    return plans["fallback"]
