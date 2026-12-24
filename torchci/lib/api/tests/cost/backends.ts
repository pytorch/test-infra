import { queryClickhouse } from "lib/api/tests/clickhouse";
import { addDays, todayUtc } from "lib/api/tests/cost/contracts";
import type { CostBackendParams } from "lib/api/tests/cost/parameters";
import { CI_WORKLOAD_HEAVY } from "lib/api/tests/database";
import {
  WORKFLOW_JOB_ORDER_SQL,
  WORKFLOW_RUN_ORDER_SQL,
} from "lib/api/tests/test/runs/workflow-query";
import {
  BACKEND_RULES,
  type Backend,
  type BackendCost,
  type BackendFamily,
  type BackendGroup,
  type BackendTotals,
  type BackendVariant,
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
SELECT day, backend, name, sum(runner_ms) AS total_ms, count() AS job_count,
  countIf(conclusion = 'timed_out') AS timeout_count,
  sumIf(runner_ms, conclusion = 'timed_out') AS timeout_ms
FROM (
  -- Dictionary-encode names for repeated regexes; keep the original for drill-down.
  WITH lower(toLowCardinality(name)) AS lower_name,
    replaceRegexpAll(replaceRegexpAll(lower_name, '[ _]+', '-'), {bare_metal: String}, '') AS normalized,
    arrayFilter(x -> x != '', [${tests.join(", ")}]) AS matches
  SELECT name, conclusion, toString(toDate(started_at, 'UTC')) AS day,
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
GROUP BY day, backend, name`,
  };
}

type BackendRow = {
  day: string;
  backend: Backend;
  name: string;
  total_ms: number | string;
  job_count: number | string;
  timeout_count: number | string;
  timeout_ms: number | string;
};

// GitHub prefixes reusable jobs with callers. Use the first explicit matrix
// invocation, dropping wrappers around it. Without a matrix use the first
// caller, or the job itself for a standalone job. Keep the full tuple so
// model, shard and configuration combinations are not silently conflated.
function jobFamily(name: string): [string, string] {
  const parts = name.split(" / ").map((part) => part.trim());
  for (const part of parts) {
    const matrix = /^(.+?) \((.+)\)$/.exec(part);
    if (matrix) {
      const [caller] = parts;
      // A backend selector can wrap a generic test job. Preserve that selector
      // as the family so different callers of the same test are not conflated.
      return matrix[1].startsWith("test-backend-") && caller !== part
        ? [caller, matrix[2]]
        : [matrix[1], matrix[2]];
    }
  }
  return [parts[0] || name || "Unnamed job", ""];
}

function addTotals(target: BackendTotals, source: BackendTotals) {
  target.runner_ms += source.runner_ms;
  target.count += source.count;
  target.timeout_count += source.timeout_count;
  target.timeout_ms += source.timeout_ms;
}

const empty = (): BackendTotals => ({
  runner_ms: 0,
  count: 0,
  timeout_count: 0,
  timeout_ms: 0,
});
const byHours = (a: BackendVariant, b: BackendVariant) =>
  b.runner_ms - a.runner_ms || a.name.localeCompare(b.name);

export function foldBackendRows(rows: BackendRow[]): BackendGroup[] {
  type Family = BackendVariant & { variants: Map<string, BackendVariant> };
  const groups = new Map<
    string,
    { day: string; backend: Backend; families: Map<string, Family> }
  >();
  for (const row of rows) {
    const { day, backend } = row;
    const key = `${day}:${backend}`;
    const group = groups.get(key) ?? { day, backend, families: new Map() };
    groups.set(key, group);
    const [name, variant] = jobFamily(row.name);
    const family = group.families.get(name) ?? {
      name,
      ...empty(),
      variants: new Map(),
    };
    group.families.set(name, family);
    const detail = family.variants.get(variant) ?? {
      name: variant,
      ...empty(),
    };
    family.variants.set(variant, detail);
    const totals = {
      runner_ms: Number(row.total_ms),
      count: Number(row.job_count),
      timeout_count: Number(row.timeout_count),
      timeout_ms: Number(row.timeout_ms),
    };
    addTotals(detail, totals);
    addTotals(family, totals);
  }
  return [...groups.values()]
    .map(({ day, backend, families }) => {
      const sorted: BackendFamily[] = [...families.values()]
        .sort(byHours)
        .map(({ variants, ...family }) => ({
          ...family,
          variants: [...variants.values()].sort(byHours),
        }));
      return {
        day,
        backend,
        runner_ms: sorted.reduce((sum, f) => sum + f.runner_ms, 0),
        count: sorted.reduce((sum, f) => sum + f.count, 0),
        families: sorted,
      };
    })
    .sort(
      (a, b) => a.day.localeCompare(b.day) || a.backend.localeCompare(b.backend)
    );
}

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
  return { days, groups: foldBackendRows(rows) };
}
