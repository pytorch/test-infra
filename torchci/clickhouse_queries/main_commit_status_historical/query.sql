-- Count all main commits by push head time, as num_commits_master does.
-- A duplicate webhook can have a different dynamoKey, so FINAL alone does
-- not deduplicate pushes. A push with no new commits has no head to grade.
WITH pushes AS (
    SELECT
        tupleElement(p, 1) AS sha,
        tupleElement(p, 2) AS time,
        tupleElement(p, 3) AS n
    FROM (
        SELECT arrayJoin((
            SELECT groupArray((sha, time, n))
            FROM (
                SELECT
                    head_commit.'id' AS sha,
                    head_commit.'timestamp' AS time,
                    commits.size0 AS n
                FROM default.push
                WHERE
                    repository.full_name = 'pytorch/pytorch'
                    AND ref = 'refs/heads/main'
                    AND head_commit.'timestamp' >= {startTime: DateTime64(3)}
                    AND head_commit.'timestamp' < {stopTime: DateTime64(3)}
                    AND commits.size0 > 0
                LIMIT 1 BY (ref, before, after)
            )
        )) AS p
    )
),

-- Use the SHA indexes to find candidate ids, then read the latest rows.
-- ClickHouse expands each CTE per reference, but computes each scalar
-- subquery just once. Reuse the push and run sets for the id lookups.
runs AS (
    SELECT
        tupleElement(r, 1) AS id,
        tupleElement(r, 2) AS head_sha,
        tupleElement(r, 3) AS status
    FROM (
        SELECT arrayJoin((
            SELECT groupArray((id, head_sha, status))
            FROM default.workflow_run FINAL
            WHERE
                has({workflowNames: Array(String)}, lower(name))
                AND event != 'workflow_run'
                AND id IN (
                    SELECT id FROM materialized_views.workflow_run_by_head_sha
                    WHERE head_sha IN (SELECT sha FROM pushes)
                )
        )) AS r
    )
),

-- Match master_commit_red's pending rule per exact job identity.
-- Carry the latest attempt's failure flag through the same scan. Job id
-- breaks ties between runs with the same attempt, as in master_commit_red_avg.
attempts AS (
    SELECT
        job.head_sha AS sha,
        job.name AS name,
        count() AS jobs,
        max(job.conclusion IN ('failure', 'timed_out', 'cancelled'))
            AS ever_red,
        argMaxState(
            job.conclusion IN ('failure', 'timed_out', 'cancelled'),
            (job.run_attempt, job.id)
        ) AS last_attempt,
        (
            max(job.conclusion != '') = 0
            AND any(run.status) != 'completed'
            AND dateDiff('hour', max(job.created_at), now()) <= 36
        ) AS in_flight
    FROM default.workflow_job AS job FINAL
    INNER JOIN
        runs AS run
        ON run.id = job.run_id AND run.head_sha = job.head_sha
    WHERE
        job.name != 'ciflow_should_run'
        AND job.name != 'generate-test-matrix'
        AND job.name NOT LIKE '%rerun_disabled_tests%'
        AND job.name NOT LIKE '%unstable%'
        AND job.id IN (
            SELECT id FROM materialized_views.workflow_job_by_head_sha
            WHERE
                head_sha IN (SELECT sha FROM pushes)
                AND run_id IN (SELECT id FROM runs)
        )
    GROUP BY job.head_sha, job.name, job.run_id, job.run_attempt
),

-- Memory leak checks can still be in flight but do not count toward the
-- rate cards' job threshold or either failure flag.
by_name AS (
    SELECT
        sha,
        name NOT LIKE '%mem_leak_check%' AS counted,
        sum(jobs) AS jobs,
        max(in_flight) AS pending,
        max(ever_red) AS ever_red,
        argMaxMerge(last_attempt) AS last_red
    FROM attempts
    GROUP BY sha, name
),

-- Pending takes precedence from the first job. Apply the minimum job
-- count only to finished heads, then check the latest attempts first.
heads AS (
    SELECT
        sha,
        maxIf(ever_red, counted) AS had_failure,
        multiIf(
            max(pending), 'pending',
            sumIf(jobs, counted) <= 10, 'none',
            maxIf(last_red, counted), 'red',
            had_failure, 'flaky',
            'green'
        ) AS outcome
    FROM by_name
    GROUP BY sha
)

-- Only the head can be graded. No CI includes the rest of the push and
-- heads with too few jobs or no matching run.
SELECT
    date_trunc({granularity: String}, p.time) AS granularity_bucket,
    countIf(h.outcome = 'green') AS green,
    countIf(h.outcome = 'flaky') AS flaky,
    countIf(h.outcome = 'red') AS red,
    countIf(h.outcome = 'pending') AS pending,
    -- A subset of pending, never a separate outcome.
    countIf(h.outcome = 'pending' AND h.had_failure) AS pending_with_failures,
    sum(p.n) - green - flaky - red - pending AS no_ci,
    sum(p.n) AS total
FROM pushes AS p
LEFT JOIN heads AS h ON h.sha = p.sha
GROUP BY granularity_bucket
ORDER BY granularity_bucket ASC
