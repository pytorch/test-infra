import { addDays, todayUtc } from "lib/api/tests/cost/contracts";
import type { CostBackendParams } from "lib/api/tests/cost/parameters";
import { CI_WORKLOAD_HEAVY } from "lib/api/tests/database";
import {
  WORKFLOW_JOB_ORDER_SQL,
  WORKFLOW_RUN_ORDER_SQL,
} from "lib/api/tests/test/runs/workflow-query";
import { queryClickhouse } from "lib/clickhouse";
import {
  type BackendCost,
  groupBackendJobs,
  workflowKey,
} from "lib/tests/cost/backend";

export const BACKEND_JOB_LIMIT = 50_000;

// Same runner occupancy and eligibility as coverage/jobs; no test-report join.
export const BACKEND_JOBS_SQL = `
SELECT toString(id) AS job_id, toString(run_id) AS workflow_run_id,
  name, toString(toDate(started_at, 'UTC')) AS day,
  dateDiff('millisecond', started_at, completed_at) AS runner_ms
FROM (
  SELECT id, run_id, name, status, conclusion, runner_name,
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
  runner_ms: number | string;
};

export async function getCostBackends({
  repo,
  workflow,
}: CostBackendParams): Promise<BackendCost> {
  const until = todayUtc();
  const from = addDays(until, -7);
  const days = Array.from({ length: 7 }, (_, i) => addDays(from, i));
  const jobs: JobRow[] = await queryClickhouse(
    BACKEND_JOBS_SQL,
    { from, until, repo },
    "tests_cost_backend_jobs",
    false,
    CI_WORKLOAD_HEAVY
  );
  // Never chart a truncated window, even when only some workflows were requested.
  if (jobs.length > BACKEND_JOB_LIMIT)
    return { days, groups: [], limited: true };

  const scope = new Set(workflow ?? []);
  const paths = new Map<string, string>();
  // Attribution uses job names. Read workflow paths only for explicit scopes.
  if (scope.size > 0) {
    const ids = [
      ...new Set(jobs.map(({ workflow_run_id }) => workflow_run_id)),
    ];
    for (let i = 0; i < ids.length; i += 500) {
      const rows: { workflow_run_id: string; path: string }[] =
        await queryClickhouse(
          BACKEND_WORKFLOWS_SQL,
          { ids: ids.slice(i, i + 500) },
          "tests_cost_backend_workflows"
        );
      for (const row of rows)
        paths.set(row.workflow_run_id, workflowKey(row.path));
    }
  }
  const groups = groupBackendJobs(
    jobs
      .filter(
        (row) =>
          scope.size === 0 || scope.has(paths.get(row.workflow_run_id) ?? "")
      )
      .map((row) => ({
        id: row.job_id,
        run_id: row.workflow_run_id,
        name: row.name,
        day: row.day,
        runner_ms: Number(row.runner_ms),
      }))
  );
  return { days, groups, limited: false };
}
