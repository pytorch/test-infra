-- LF vs comparable job counts per {granularity} bucket. Sibling of
-- lf_rollover_percentage (pinned in test/metricsQueries.test.ts; see
-- lf_rollover_percentage/query.sql for normalized_jobs notes). Counts by
-- job_name and bucket to avoid reading workflow_job twice via self-join.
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
    by_name AS (
        SELECT
            job_name,
            bucket,
            countIf(is_lf) AS lf,
            count(*) AS n
        FROM
            normalized_jobs
        GROUP BY
            job_name,
            bucket
    )

SELECT
    bucket AS granularity_bucket,
    sum(lf) AS lf_jobs,
    sum(n) AS jobs
FROM
    (
        SELECT
            bucket,
            lf,
            n,
            max(lf) OVER (PARTITION BY job_name) AS name_lf
        FROM
            by_name
    )
WHERE
    name_lf > 0
GROUP BY
    bucket
ORDER BY
    bucket ASC
