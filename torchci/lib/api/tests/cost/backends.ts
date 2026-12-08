import { addDays, todayUtc } from "lib/api/tests/cost/contracts";
import type { CostBackendParams } from "lib/api/tests/cost/parameters";
import { COST_WINDOW_DAYS } from "lib/api/tests/cost/windows";
import { CI_WORKLOAD_HEAVY } from "lib/api/tests/database";
import {
  WORKFLOW_JOB_ORDER_SQL,
  WORKFLOW_RUN_ORDER_SQL,
} from "lib/api/tests/test/runs/workflow-query";
import { queryClickhouse } from "lib/clickhouse";
import {
  BACKEND_DRILL_LIMIT,
  type BackendCost,
  type BackendGroup,
  byRunnerTime,
  classifyBackend,
} from "lib/tests/cost/backend";

export const BACKEND_JOB_LIMIT = 50_000;

// Same runner occupancy and eligibility as coverage/jobs. Do not join test
// reports: their presence is not needed to account for time on a CI runner.
export const BACKEND_JOBS_SQL = `
SELECT toString(id) AS job_id, toString(run_id) AS workflow_run_id,
  name, toString(toDate(started_at, 'UTC')) AS day,
  arrayStringConcat(arraySort(labels), ',') AS label,
  dateDiff('millisecond', started_at, completed_at) AS runner_ms
FROM (
  SELECT id, run_id, name, labels, status, conclusion, runner_name,
    created_at, started_at, completed_at
  FROM default.workflow_job
  WHERE id IN (
      SELECT id FROM materialized_views.workflow_job_by_started_at
      WHERE started_at >= toDateTime({from: Date}, 'UTC')
        AND started_at < toDateTime({until: Date}, 'UTC')
    )
    AND started_at >= toDateTime({from: Date}, 'UTC')
    AND started_at < toDateTime({until: Date}, 'UTC')
    AND repository_full_name = {repo: String}
  ORDER BY ${WORKFLOW_JOB_ORDER_SQL}
  LIMIT 1 BY id
)
WHERE status = 'completed'
  AND conclusion NOT IN ('skipped', '')
  AND runner_name != ''
  AND started_at >= created_at
  AND dateDiff('second', started_at, completed_at) BETWEEN 0 AND 86400
  AND runner_ms > 0
LIMIT ${BACKEND_JOB_LIMIT + 1}`;

export const BACKEND_WORKFLOWS_SQL = `
SELECT toString(id) AS workflow_run_id, path
FROM default.workflow_run FINAL
WHERE id IN CAST({ids: Array(String)}, 'Array(Int64)')
ORDER BY ${WORKFLOW_RUN_ORDER_SQL}
LIMIT 1 BY id`;

type JobRow = {
  job_id: string;
  workflow_run_id: string;
  name: string;
  day: string;
  label: string;
  runner_ms: number | string;
};

export function groupBackendJobs(
  rows: JobRow[],
  paths: ReadonlyMap<string, string>,
  workflows: readonly string[]
): BackendGroup[] {
  const scope = new Set(workflows);
  const groups = new Map<
    string,
    { group: BackendGroup; labels: Map<string, number> }
  >();
  for (const row of rows) {
    const workflow = (paths.get(row.workflow_run_id) ?? "")
      .split("@", 1)[0]
      .replace(/^.*\/|[.]ya?ml$/gi, "")
      .toLowerCase();
    if (scope.size > 0 && !scope.has(workflow)) continue;
    const backend = classifyBackend(row.name, workflow);
    const key = `${row.day}:${backend}`;
    const { group, labels } = groups.get(key) ?? {
      group: { day: row.day, backend, labels: [], count: 0, jobs: [] },
      labels: new Map<string, number>(),
    };
    groups.set(key, { group, labels });
    const runner_ms = Number(row.runner_ms);
    group.count++;
    labels.set(row.label, (labels.get(row.label) ?? 0) + runner_ms);
    const last = group.jobs.at(-1);
    const job = {
      id: row.job_id,
      run_id: row.workflow_run_id,
      name: row.name,
      workflow,
      runner_ms,
    };
    if (
      group.jobs.length < BACKEND_DRILL_LIMIT ||
      (last && byRunnerTime(job, last) < 0)
    ) {
      group.jobs.push(job);
      group.jobs.sort(byRunnerTime);
      if (group.jobs.length > BACKEND_DRILL_LIMIT) group.jobs.pop();
    }
  }
  return [...groups.values()].map(({ group, labels }) => ({
    ...group,
    labels: [...labels],
  }));
}

export async function getCostBackends(
  params: CostBackendParams
): Promise<BackendCost> {
  const until = todayUtc();
  const size = COST_WINDOW_DAYS[params.window];
  const from = addDays(until, -size);
  const days = Array.from({ length: size }, (_, i) => addDays(from, i));
  const jobs: JobRow[] = await queryClickhouse(
    BACKEND_JOBS_SQL,
    { from, until, repo: params.repo },
    "tests_cost_backend_jobs",
    false,
    CI_WORKLOAD_HEAVY
  );
  // Never chart a truncated window: it would silently understate usage.
  if (jobs.length > BACKEND_JOB_LIMIT)
    return { days, groups: [], limited: true };

  const ids = [...new Set(jobs.map((row) => row.workflow_run_id))];
  const paths = new Map<string, string>();
  // Limit parameter size and look up only the workflow runs we actually need.
  for (let i = 0; i < ids.length; i += 500) {
    const rows: { workflow_run_id: string; path: string }[] =
      await queryClickhouse(
        BACKEND_WORKFLOWS_SQL,
        { ids: ids.slice(i, i + 500) },
        "tests_cost_backend_workflows"
      );
    for (const row of rows) paths.set(row.workflow_run_id, row.path);
  }
  return {
    days,
    groups: groupBackendJobs(jobs, paths, params.workflow ?? []),
    limited: false,
  };
}
