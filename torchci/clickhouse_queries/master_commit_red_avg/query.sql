--- This query is used to show the average of trunk red commits on HUD metrics page
--- during a period of time
with pushes as (
  -- The pushes are read once: ClickHouse runs a CTE again at every reference
  -- (three of them below), and computes a scalar subquery once
  SELECT
    tupleElement(p, 1) AS sha
  FROM (
    SELECT
      arrayJoin((
        SELECT
          groupArray(tuple(push.head_commit.'id'))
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
    id
  FROM
    default.workflow_run as workflow_run FINAL
    JOIN pushes as push ON workflow_run.head_sha = push.sha
  WHERE
    -- Limit it to workflows which block viable/strict upgrades
    lower(workflow_run.name) in {workflowNames:Array(String)}
    AND workflow_run.event != 'workflow_run' -- Filter out worflow_run-triggered jobs, which have nothing to do with the SHA
    and workflow_run.id in (
        select id from materialized_views.workflow_run_by_head_sha
        where head_sha in (select sha from pushes)
    )
),
all_jobs AS (
  -- Grouped per (sha, name) rather than a window sort over all jobs.
  SELECT
    job.head_sha AS sha,
    COUNT(*) AS jobs,
    countIf(job.conclusion = '') AS pending,
    max(job.conclusion IN ('failure', 'timed_out', 'cancelled')) AS ever_red,
    argMax(
      job.conclusion IN ('failure', 'timed_out', 'cancelled'),
      -- Tie-break same run_attempt across re-dispatched runs by job.id.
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
  AVG(_broken_trunk_red) as broken_trunk_red,
  AVG(any_red) - AVG(_broken_trunk_red) AS flaky_red
FROM
  all_reds
