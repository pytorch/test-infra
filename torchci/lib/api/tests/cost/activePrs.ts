import {
  IN_RANGE,
  IN_SIDES,
  IN_WINDOW,
  TEST_COST,
} from "lib/api/tests/cost/query";

// How an endpoint binds its days: the trend's window (start, end as
// DateTime64(3), end excluded), the two sides of /scope (a_from..b_to) or
// the range of /series (from, to), Dates with both ends included.
export type ActivePrsWindow = "window" | "sides" | "days";

// The runs' start times inside the days, on every stored version of a run:
// it prunes the read before the versions are deduplicated. With
// FROM_FIRST_DAY they are the read's whole PREWHERE: workflow_run is ordered
// by id, so every query reads run_started_at of the whole table, and reading
// the repository's name and the event only for the rows these keep costs a
// quarter of the CPU of letting ClickHouse pick the PREWHERE
// (query-validation.md).
const STARTED: Record<ActivePrsWindow, string> = {
  window:
    "run_started_at >= {start: DateTime64(3)} AND run_started_at < {end: DateTime64(3)}",
  sides: `(run_started_at >= {a_from: Date} AND run_started_at < {a_to: Date} + 1
        OR run_started_at >= {b_from: Date} AND run_started_at < {b_to: Date} + 1)`,
  days: "run_started_at >= {from: Date} AND run_started_at < {to: Date} + 1",
};

// Active PRs count only on days the rollup holds, which start on the
// repository's first stored day: no run before it is read, whatever the
// window (a year of the trend's daily totals otherwise reads runs the
// rollup never had). A repository without rows has no such day and keeps no
// run: its bound is 2200-01-01, inside run_started_at's DateTime64(9) range,
// which ends in 2262.
const FROM_FIRST_DAY = `run_started_at >= (
        SELECT if(count() = 0, toDateTime64('2200-01-01', 3), toDateTime64(min(day), 3))
        FROM ${TEST_COST} WHERE repo = {repo: String}
      )`;

// The days themselves, on each attempt's latest version's day.
const DAYS: Record<ActivePrsWindow, string> = {
  window: IN_WINDOW,
  sides: IN_SIDES,
  days: IN_RANGE,
};

const indent = (sql: string, by: string) => sql.replace(/\n/g, `\n${by}`);

// Each day's active pull requests: the repository's distinct pull requests
// with a workflow run, or a re-run's attempt, started that day (UTC), on the
// events whose jobs the rollup counts as PR-triggered (pull_request,
// pull_request_review, and pushes to ciflow/ branches). Not scoped by
// workflow, so every scope of a day divides by the same count and its parts
// sum to the whole.
//
// workflow_run keeps every version of a run, and a re-run's versions carry
// its attempt (run_attempt) and that attempt's start: each attempt of a run
// is its latest version by _inserted_at (argMax, GROUP BY id, run_attempt,
// cheaper than FINAL), so it counts on its own start's day, whatever days
// are asked for, as test_cost counts each attempt's jobs on theirs.
// Attempts that ended skipped or action_required ran no jobs and are left
// out. A run's pull request is, in order: the number a
// ciflow/<label>/<number> branch ends with; the run's one pull request when
// it targets this repository; the one pull request of this repository whose
// head is the run's head SHA (pr_by_sha), never a SHA two pull requests
// share; else its head repository and branch stand for one. A run's day is
// its start's (run_started_at), while the rollup's is its jobs' start: a run
// started just before midnight UTC can count on the day before its jobs.
//
// The repository's pull requests and their head SHAs are read whole, not
// pruned to the runs' SHAs: ClickHouse computes a CTE once per reference, so
// that pruning reads workflow_run a second time, which costs more than the
// two small tables (query-validation.md). Their numbers feed the IN set as
// read: a DISTINCT there more than doubles that read's CPU.
export function activePrsQuery(window: ActivePrsWindow): string {
  const ciflowPr = String.raw`toUInt64OrZero(extract(r.hb, '/(\\d+)$'))`;
  const ownPr =
    "length(r.pr_nums) = 1 AND length(r.pr_base_rids) = 1 AND r.pr_base_rids[1] = r.rid AND r.pr_nums[1] > 0";
  return `
WITH
  runs AS (
    SELECT
      toDate(argMax(run_started_at, _inserted_at)) AS day,
      argMax(event, _inserted_at) AS ev,
      argMax(head_branch, _inserted_at) AS hb,
      argMax(head_sha, _inserted_at) AS hs,
      argMax(head_repository.full_name, _inserted_at) AS hr,
      argMax(repository.id, _inserted_at) AS rid,
      argMax(pull_requests.number, _inserted_at) AS pr_nums,
      argMax(pull_requests.base.repo.id, _inserted_at) AS pr_base_rids,
      argMax(conclusion, _inserted_at) AS concl
    FROM default.workflow_run
    PREWHERE ${indent(STARTED[window], "  ")}
      AND ${FROM_FIRST_DAY}
    WHERE repository.full_name = {repo: String}
      AND (event IN ('pull_request', 'pull_request_review')
        OR (event = 'push' AND startsWith(head_branch, 'ciflow/')))
    GROUP BY id, run_attempt
    HAVING ${indent(DAYS[window], "  ")}
      AND concl NOT IN ('action_required', 'skipped')
  ),
  repo_prs AS (
    SELECT number FROM default.pull_request
    WHERE base.repo.full_name = {repo: String}
  ),
  by_sha AS (
    SELECT
      r.day AS day, r.ev AS ev, r.hb AS hb, r.hs AS hs, r.hr AS hr,
      multiIf(
        r.ev = 'push' AND ${ciflowPr} > 0, ${ciflowPr},
        ${ownPr}, toUInt64(r.pr_nums[1]),
        0
      ) AS direct_pr,
      uniqExactIf(s.number, s.number > 0) AS sha_pr_cnt,
      anyIf(s.number, s.number > 0) AS sha_pr
    FROM (
      SELECT head_sha AS sha, number FROM materialized_views.pr_by_sha
      WHERE number IN repo_prs
    ) AS s
    RIGHT JOIN (
      SELECT DISTINCT day, ev, hb, hs, hr, rid, pr_nums, pr_base_rids FROM runs
    ) AS r
      ON s.sha = r.hs AND r.ev != 'push' AND NOT (${ownPr})
    GROUP BY r.day, r.ev, r.hb, r.hs, r.hr, direct_pr
  )
SELECT toString(day) AS day_utc,
  toUInt32(uniqExact(multiIf(
    direct_pr > 0, concat('pr:', toString(direct_pr)),
    sha_pr_cnt = 1 AND sha_pr > 0, concat('pr:', toString(sha_pr)),
    concat('b:', hr, ':', hb)
  ))) AS active_prs
FROM by_sha
GROUP BY day_utc
ORDER BY day_utc
SETTINGS join_use_nulls = 0`;
}

export interface ActivePrsRow {
  day_utc: string;
  active_prs: number | string;
}

// Each of days' active PRs, in days' order: 0 for a day without a row.
export function activePrsOn(days: readonly string[], rows: ActivePrsRow[]) {
  const on = new Map(rows.map((r) => [r.day_utc, Number(r.active_prs) || 0]));
  return days.map((d) => on.get(d) ?? 0);
}
