-- LF vs comparable job counts per {granularity} bucket. Sibling of
-- lf_rollover_percentage (pinned in test/metricsQueries.test.ts; see
-- lf_rollover_percentage/query.sql for normalized_jobs notes). Share the
-- completed LF name set between the counts and the pending marker.
WITH
    normalized_jobs AS (
        SELECT
            substringIndex(j.name, ',', 1) AS job_name, -- Remove shard number and label from job names
            startsWith(l, 'lf.') OR startsWith(l, 'lf-') AS is_lf,
            DATE_TRUNC({granularity: String}, j.created_at) AS bucket
        FROM
            workflow_job AS j
            ARRAY JOIN j.labels as l
        WHERE
            j.created_at >= {startTime: DateTime64(3)}
            AND j.created_at < {stopTime: DateTime64(3)}
            AND j.status = 'completed'
            AND j.runner_id > 0
            AND l != 'self-hosted'
            AND l NOT LIKE 'lf.c.%'
            AND l NOT LIKE '%.canary'
            AND l NOT LIKE 'c.%'
            AND l NOT LIKE 'c-%'
    ),
    -- Use the creation-time index to bound both FINAL lookups by ID.
    -- The seven-day job lifetime only bounds this status lookup.
    candidates AS (
        SELECT id, run_id
        FROM default.workflow_job
        WHERE
            created_at >= {startTime: DateTime64(3)}
            AND created_at < {stopTime: DateTime64(3)}
            AND created_at >= now() - INTERVAL 7 DAY
            AND status = 'in_progress'
            AND conclusion = ''
    ),
    active_jobs AS (
        SELECT
            j.run_id,
            j.run_attempt,
            substringIndex(j.name, ',', 1) AS job_name,
            DATE_TRUNC({granularity: String}, j.created_at) AS bucket,
            j.labels
        FROM default.workflow_job AS j FINAL
        PREWHERE j.id IN (SELECT id FROM candidates)
        WHERE
            j.created_at >= {startTime: DateTime64(3)}
            AND j.created_at < {stopTime: DateTime64(3)}
            AND j.created_at >= now() - INTERVAL 7 DAY
            AND j.created_at <= now()
            AND j.started_at > 0 AND j.started_at <= now()
            AND j.status = 'in_progress'
            AND j.conclusion = ''
            AND j.runner_id > 0
    ),
    by_name AS (
        SELECT
            job_name,
            bucket,
            countIf(is_lf) AS lf,
            count(*) AS n,
            0 AS pending,
            0 AS pending_lf
        FROM
            normalized_jobs
        GROUP BY
            job_name,
            bucket
        UNION ALL
        -- An assigned job on an open run can still affect this bucket. Check
        -- its parent attempt too, since job completion events can go missing.
        SELECT
            job_name,
            bucket,
            0 AS lf,
            0 AS n,
            1 AS pending,
            startsWith(l, 'lf.') OR startsWith(l, 'lf-') AS pending_lf
        FROM active_jobs
        ARRAY JOIN labels AS l
        WHERE
            (run_id, run_attempt) IN (
                SELECT id, run_attempt
                FROM default.workflow_run FINAL
                WHERE
                    id IN (SELECT run_id FROM candidates)
                    AND status != 'completed'
                    AND conclusion = ''
            )
            AND l != 'self-hosted'
            AND l NOT LIKE 'lf.c.%'
            AND l NOT LIKE '%.canary'
            AND l NOT LIKE 'c.%'
            AND l NOT LIKE 'c-%'
    )

SELECT
    bucket AS granularity_bucket,
    sum(lf) AS lf_jobs,
    sum(n) AS jobs,
    max(pending) AS pending
FROM
    (
        SELECT
            bucket,
            lf,
            n,
            pending,
            pending_lf,
            max(lf) OVER (PARTITION BY job_name) AS name_lf
        FROM
            by_name
    )
WHERE
    -- A job running on LF can be its name's first LF job. Do not include
    -- other jobs with that name in the counts until it actually finishes.
    name_lf > 0 OR pending_lf
GROUP BY
    bucket
ORDER BY
    bucket ASC
