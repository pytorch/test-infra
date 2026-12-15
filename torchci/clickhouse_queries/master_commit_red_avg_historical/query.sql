-- Per-{granularity} counts of finished main commits, broken_trunk_red (red on
-- last attempt), and any_red (red on any attempt). Sibling of
-- master_commit_red_avg (pinned in test/metricsQueries.test.ts; see
-- master_commit_red_avg/query.sql for CTE notes).
with pushes as (
  SELECT
    tupleElement(p, 1) AS sha,
    tupleElement(p, 2) AS time
  FROM (
    SELECT
      arrayJoin((
        SELECT
          groupArray(tuple(push.head_commit.'id', push.head_commit.'timestamp'))
        FROM
          default.push
        WHERE
          push.ref IN ('refs/heads/master', 'refs/heads/main')
          AND push.repository.'owner'.'name' = 'pytorch'
          AND push.repository.'name' = 'pytorch'
          AND push.head_commit.'timestamp' >= {startTime : DateTime64(3)}
          AND push.head_commit.'timestamp' < {stopTime : DateTime64(3)}
      )) AS p
  )
),
all_runs as (
  SELECT
    id,
    push.time AS time
  FROM
    default.workflow_run as workflow_run FINAL
    JOIN pushes as push ON workflow_run.head_sha = push.sha
  WHERE
    lower(workflow_run.name) in {workflowNames:Array(String)}
    AND workflow_run.event != 'workflow_run' -- Filter out worflow_run-triggered jobs, which have nothing to do with the SHA
    and workflow_run.id in (
        select id from materialized_views.workflow_run_by_head_sha
        where head_sha in (select sha from pushes)
    )
),
all_jobs AS (
  SELECT
    job.head_sha AS sha,
    any(run.time) AS time,
    COUNT(*) AS jobs,
    countIf(job.conclusion = '') AS pending,
    max(job.conclusion IN ('failure', 'timed_out', 'cancelled')) AS ever_red,
    argMax(
      job.conclusion IN ('failure', 'timed_out', 'cancelled'),
      (job.run_attempt, job.id)
    ) AS last_red
  FROM
    default.workflow_job as job FINAL
    join all_runs as run ON run.id = workflow_job.run_id
  WHERE
    job.name != 'ciflow_should_run'
    AND job.name != 'generate-test-matrix'
    AND job.name NOT LIKE '%rerun_disabled_tests%'
    AND job.name NOT LIKE '%mem_leak_check%'
    AND job.name NOT LIKE '%unstable%'
    and job.id in (
        select id from materialized_views.workflow_job_by_head_sha
        where head_sha in (select sha from pushes)
    )
  GROUP BY
    job.name,
    job.head_sha
),
all_reds AS (
  SELECT
    any(time) AS time,
    CAST(SUM(ever_red) > 0 AS Int8) AS any_red,
    CAST(SUM(last_red) > 0 AS Int8) AS _broken_trunk_red
  FROM
    all_jobs
  GROUP BY
    sha
  HAVING
    SUM(jobs) > 10 -- Filter out jobs that didn't run anything.
    AND SUM(pending) = 0 -- Filter out commits that still have pending jobs.
)
SELECT
  date_trunc({granularity: String}, time) AS granularity_bucket,
  COUNT(*) AS commits,
  SUM(_broken_trunk_red) AS broken_trunk_red,
  SUM(any_red) AS any_red
FROM
  all_reds
GROUP BY
  granularity_bucket
ORDER BY
  granularity_bucket ASC
