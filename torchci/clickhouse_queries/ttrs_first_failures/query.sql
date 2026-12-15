-- First red signal events (start_time, ttrs_mins) for the /metrics TTRS chart.
-- CTEs through workflow_failure mirror ttrs_percentiles (pinned in
-- test/metricsQueries.test.ts; see ttrs_percentiles/query.sql for CTE notes)
-- but for main_pr_shas: of the PRs against main, the KPI counts the merged
-- ones, the chart every one.
WITH
pr_run_shas AS (
  SELECT DISTINCT r.head_sha AS sha
  FROM materialized_views.workflow_job_by_started_at j
  ANY INNER JOIN (
    SELECT id, head_sha
    FROM default.workflow_run
    WHERE
      id in (
        select id from
        materialized_views.workflow_run_by_run_started_at
        where run_started_at >= {startTime: DateTime64(3)}
        and run_started_at < {stopTime: DateTime64(3)}
      )
      AND event = 'pull_request' -- Only measure TTRS against PRs
      AND repository.full_name = 'pytorch/pytorch'
      AND name IN ('pull', 'trunk', 'Lint') -- Ensure we don't pull in random PRs we don't care about
  ) r ON j.run_id = r.id
  WHERE
    j.started_at >= {startTime: DateTime64(3)}
    and j.started_at < {stopTime: DateTime64(3)}
),
pr_shas AS (
  SELECT
    p.number AS pr_number,
    CONCAT(
      'https://github.com/pytorch/pytorch/pull/',
      p.number
    ) AS url,
    p.head_sha AS sha
  FROM
    materialized_views.pr_by_sha p
  WHERE
    p.head_sha in (select sha from pr_run_shas)
  GROUP BY
    pr_number,
    url,
    sha
),
-- A PR need not have merged: a failure shows when it happens, not once its PR
-- lands. The PR is read in a subquery because base.ref does not resolve
-- through a join's alias.
main_pr_shas AS (
  SELECT
    DISTINCT pr.number as pr_number,
    s.url as url,
    s.sha
  FROM
    (
      SELECT number
      FROM default.pull_request final
      WHERE
        dynamoKey LIKE 'pytorch/pytorch/%'
        AND (
          base.ref = 'master'
          OR base.ref = 'main'
          OR base.ref like 'gh/%/base'
        )
    ) pr
    join pr_shas s on s.pr_number = pr.number
),
main_pr_sha_rows AS (
  SELECT
    tupleElement(s, 1) AS pr_number,
    tupleElement(s, 2) AS url,
    tupleElement(s, 3) AS sha
  FROM (
    SELECT
      arrayJoin(
        (SELECT groupArray((pr_number, url, sha)) FROM main_pr_shas)
      ) AS s
  )
),
workflow_runs AS (
  SELECT
    tupleElement(r, 1) AS id,
    tupleElement(r, 2) AS name,
    tupleElement(r, 3) AS html_url,
    tupleElement(r, 4) AS run_attempt
  FROM (
    SELECT
      arrayJoin(
        (
          SELECT groupArray((id, name, html_url, run_attempt))
          FROM default.workflow_run final
          PREWHERE
            id in (
              select id from materialized_views.workflow_run_by_head_sha
              where head_sha in (select sha from main_pr_sha_rows)
            )
          WHERE
            name = {workflow: String} -- Stick to pull workflows to reduce noise. Trendlines are the same within other workflows
        )
      ) AS r
  )
),
failed_jobs AS (
  SELECT id
  FROM default.workflow_job
  PREWHERE
    run_id in (select id from workflow_runs)
    AND conclusion = 'failure'
    AND run_attempt = 1
    AND name NOT LIKE 'lintrunner%'
    AND name NOT LIKE '%unstable%'
),
commit_job_durations AS (
  SELECT
    s.pr_number as pr_number,
    CAST(
      arrayZip(
        j.step_names,
        j.step_conclusions,
        j.step_started_at,
        j.step_completed_at
      ),
      'Array(Tuple(name String, conclusion String, started_at DateTime64(9), completed_at DateTime64(9)))'
    ) as steps,
    r.name AS workflow_name,
    j.name AS job_name,
    r.html_url AS workflow_url,
    s.sha as sha,
    j.conclusion AS conclusion,
    j.conclusion = 'cancelled' AS was_cancelled,
    j.run_attempt as run_attempt,
    r.run_attempt AS total_attempts,
    r.id AS workflow_run_id,
    s.url as url -- for debugging
  FROM
     (
       SELECT
         id, run_id, head_sha, name, conclusion, run_attempt,
         steps.name AS step_names,
         steps.conclusion AS step_conclusions,
         steps.started_at AS step_started_at,
         steps.completed_at AS step_completed_at
       FROM default.workflow_job final
       WHERE id in (select id from failed_jobs)
     ) j
     JOIN main_pr_sha_rows s ON j.head_sha = s.sha
     JOIN workflow_runs r ON j.run_id = r.id
  WHERE
    1 = 1
    AND j.conclusion = 'failure' -- we just care about failed jobs
    AND j.run_attempt = 1 -- only look at the first run attempt since reruns will either 1) succeed, so are irrelevant or 2) repro the failure, biasing our data
    and j.name NOT LIKE 'lintrunner%'
    and j.name NOT LIKE '%unstable%' -- The PR doesn't wait for unstable jobs, so they should be excluded when computing TTRS
  ),
  commit_job_durations_steps as (
      SELECT
    j.pr_number,
    js.'name' AS step_name,
    js.'conclusion' AS step_conclusion,
    js.'completed_at' AS failure_time,
    js.'started_at' AS start_time,
    j.workflow_name,
    j.job_name,
    j.workflow_url,
    j.sha,
    j.conclusion,
    j.conclusion = 'cancelled' AS was_cancelled,
    j.run_attempt,
    j.total_attempts,
    j.workflow_run_id,
    j.url -- for debugging
  FROM
   commit_job_durations j
    array JOIN j.steps as js
  WHERE
     js.'conclusion' = 'failure'
    and js.'name' LIKE 'Test%' -- Only consider test steps
),
workflow_failure AS (
  SELECT DISTINCT
    d.pr_number,
    d.sha,
    d.workflow_run_id,
    FIRST_VALUE(d.step_name) OVER(
      PARTITION BY d.pr_number, d.sha, d.workflow_run_id
      ORDER BY d.failure_time
    ) as step_name,
    FIRST_VALUE(d.workflow_name) OVER(
      PARTITION BY d.pr_number, d.sha, d.workflow_run_id
      ORDER BY d.failure_time
    ) as workflow_name,
    date_diff(
      'second',
      FIRST_VALUE(d.start_time) OVER(
        PARTITION BY d.pr_number, d.sha, d.workflow_run_id
        ORDER BY d.failure_time
      ),
      FIRST_VALUE(d.failure_time) OVER(
        PARTITION BY d.pr_number, d.sha, d.workflow_run_id
        ORDER BY d.failure_time
      )
    ) / 60.0 as ttrs_mins,
    FIRST_VALUE(d.workflow_url) OVER(
      PARTITION BY d.pr_number, d.sha, d.workflow_run_id
      ORDER BY d.failure_time
    ) as workflow_url,
    FIRST_VALUE(d.start_time) OVER(
      PARTITION BY d.pr_number, d.sha, d.workflow_run_id
      ORDER BY d.failure_time
    ) as start_time,
    FIRST_VALUE(d.failure_time) OVER(
      PARTITION BY d.pr_number, d.sha, d.workflow_run_id
      ORDER BY d.failure_time
    ) as failure_time
  FROM
    commit_job_durations_steps d
)

SELECT
    start_time,
    ttrs_mins
FROM
    workflow_failure
ORDER BY
    start_time ASC
