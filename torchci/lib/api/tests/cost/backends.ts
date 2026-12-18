import { queryClickhouse } from "lib/api/tests/clickhouse";
import { addDays, todayUtc } from "lib/api/tests/cost/contracts";
import type { CostBackendParams } from "lib/api/tests/cost/parameters";
import { CI_WORKLOAD_HEAVY } from "lib/api/tests/database";
import {
  WORKFLOW_JOB_ORDER_SQL,
  WORKFLOW_RUN_ORDER_SQL,
} from "lib/api/tests/test/runs/workflow-query";
import {
  BACKEND_DRILL_LIMIT,
  BACKEND_RULES,
  type Backend,
  type BackendCost,
} from "lib/tests/cost/backend";

const BACKEND_QUERY_CACHE_SECONDS = 300;

const WINDOW = `started_at >= toDateTime({from: Date}, 'UTC')
    AND started_at < toDateTime({until: Date}, 'UTC')`;
// The cheap URL check moves non-ET rows out before reads of the other
// columns. Keep the exact alias check: it identifies the first URL match.
const JOBS_IN_WINDOW = `PREWHERE ${WINDOW}
  AND position(url, concat('https://api.github.com/repos/', {repo: String}, '/actions/jobs/')) != 0
WHERE id IN (
  SELECT id FROM materialized_views.workflow_job_by_started_at
  WHERE ${WINDOW}
) AND repository_full_name = {repo: String}`;

export function backendCostQuery(
  repo: CostBackendParams["repo"],
  scoped: boolean
) {
  const { matches, shared, override } = BACKEND_RULES[repo];
  const params = Object.fromEntries(
    matches.map(([, pattern], i) => [`pattern${i}`, pattern.source])
  );
  const tests = matches.map(
    ([backend], i) =>
      `if(match(normalized, {pattern${i}: String}), '${backend}', '')`
  );
  // Look up only candidate workflow runs, and only if a workflow filter is set.
  // Do not filter the workflow runs by date: reruns may refer to older runs.
  const scope = scoped
    ? `AND run_id IN (
    SELECT id FROM (
      SELECT id, path FROM default.workflow_run FINAL
      WHERE id IN (SELECT run_id FROM default.workflow_job ${JOBS_IN_WINDOW})
      ORDER BY ${WORKFLOW_RUN_ORDER_SQL}
      LIMIT 1 BY id
    )
    WHERE lower(replaceRegexpAll(splitByChar('@', path)[1], '^.*/|[.]ya?ml$', '')) IN {workflows: Array(String)}
  )`
    : "";
  return {
    params: {
      ...params,
      shared: shared.source,
      override: override[1].source,
      override_label: override[0],
    },
    sql: `
SELECT day, backend, sum(runner_ms) AS total_ms, count() AS job_count,
  groupArraySorted(${BACKEND_DRILL_LIMIT})(tuple(-runner_ms, toString(id), toString(run_id), name)) AS jobs
FROM (
  -- Dictionary-encode names for repeated regexes; keep the original for drill-down.
  WITH lower(toLowCardinality(name)) AS lower_name,
    replaceRegexpAll(replaceRegexpAll(lower_name, '[ _]+', '-'), {bare_metal: String}, '') AS normalized,
    arrayFilter(x -> x != '', [${tests.join(", ")}]) AS matches
  SELECT id, run_id, name, toString(toDate(started_at, 'UTC')) AS day,
    dateDiff('millisecond', started_at, completed_at) AS runner_ms,
    multiIf(match(lower_name, {shared: String}), 'Shared CI',
      match(replaceAll(lower_name, '_', '-'), {override: String}), {override_label: String},
      length(matches) = 1, matches[1], 'Unclassified') AS backend
  FROM (
    SELECT id, run_id, name, status, conclusion, runner_name,
      created_at, started_at, completed_at
    FROM default.workflow_job
    ${JOBS_IN_WINDOW}
    ORDER BY ${WORKFLOW_JOB_ORDER_SQL}
    LIMIT 1 BY id
  )
  WHERE status = 'completed'
    AND conclusion NOT IN ('skipped', '')
    AND runner_name != ''
    AND started_at >= created_at
    AND dateDiff('second', started_at, completed_at) BETWEEN 0 AND 86400
    AND runner_ms > 0
    ${scope}
)
GROUP BY day, backend
ORDER BY day, backend`,
  };
}

type BackendRow = {
  day: string;
  backend: Backend;
  total_ms: number | string;
  job_count: number | string;
  jobs: [number | string, string, string, string][];
};

export async function getCostBackends({
  repo,
  workflow,
}: CostBackendParams): Promise<BackendCost> {
  const until = todayUtc();
  const from = addDays(until, -7);
  const days = Array.from({ length: 7 }, (_, i) => addDays(from, i));
  const workflows = workflow ?? [];
  const { sql, params } = backendCostQuery(repo, workflows.length > 0);
  const rows: BackendRow[] = await queryClickhouse(
    sql,
    { ...params, from, until, repo, workflows, bare_metal: "\\bbare-metal\\b" },
    "tests_cost_backend_jobs",
    true,
    { ...CI_WORKLOAD_HEAVY, query_cache_ttl: BACKEND_QUERY_CACHE_SECONDS }
  );
  return {
    days,
    groups: rows.map(({ day, backend, total_ms, job_count, jobs }) => ({
      day,
      backend,
      runner_ms: Number(total_ms),
      count: Number(job_count),
      jobs: jobs.map(([ms, id, run_id, name]) => ({
        id,
        run_id,
        name,
        runner_ms: -Number(ms),
      })),
    })),
  };
}
