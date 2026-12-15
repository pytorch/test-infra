-- Workflow duration avg and percentiles per {bucketSeconds} bucket (ending at
-- {stopTime}) plus whole_range = 1, scoped to pytorch/pytorch. Sibling of
-- workflow_duration_percentile and workflow_duration_avg (pinned in
-- test/metricsQueries.test.ts; those queries do not filter by repository).
-- Filters repo via dynamoKey ('<full_name>/<id>') instead of the wide
-- repository Tuple, and bounds id via workflow_run_by_created_at. Quantile
-- levels are Float32 values written out so quantileExact matches Float32
-- {percentile} queries (picking floor(level * count)).
SELECT
    name,
    grouping(bucket) AS whole_range,
    bucket,
    COUNT(*) AS runs,
    AVG(duration_sec) AS avg,
    quantilesExact(
        0.5, 0.8999999761581421, 0.949999988079071, 0.9900000095367432, 1
    )(duration_sec) AS quantiles,
    quantiles[1] AS p50,
    quantiles[2] AS p90,
    quantiles[3] AS p95,
    quantiles[4] AS p99,
    quantiles[5] AS p100
FROM (
    SELECT
        DATE_DIFF(
            'second',
            workflow.created_at,
            workflow.updated_at
        ) AS duration_sec,
        name,
        toDateTime(
            toUnixTimestamp({stopTime: DateTime64(3)})
            - (
                intDiv(
                    toUnixTimestamp({stopTime: DateTime64(3)})
                    - toUnixTimestamp(workflow.created_at)
                    - 1,
                    {bucketSeconds: UInt32}
                )
                + 1
            )
            * {bucketSeconds: UInt32}
        ) AS bucket
    FROM
        default.workflow_run workflow FINAL
    WHERE
        workflow.id >= (
            SELECT (min(id), max(id))
            FROM materialized_views.workflow_run_by_created_at
            WHERE
                created_at >= {startTime: DateTime64(3)}
                AND created_at < {stopTime: DateTime64(3)}
        ).1
        AND workflow.id <= (
            SELECT (min(id), max(id))
            FROM materialized_views.workflow_run_by_created_at
            WHERE
                created_at >= {startTime: DateTime64(3)}
                AND created_at < {stopTime: DateTime64(3)}
        ).2
        AND conclusion = 'success'
        AND lower(workflow.name) IN {workflowNames: Array(String)}
        AND workflow.created_at >= {startTime: DateTime64(3)}
        AND workflow.created_at < {stopTime: DateTime64(3)}
        AND workflow.run_attempt = 1
        AND startsWith(workflow.dynamoKey, 'pytorch/pytorch/')
)
GROUP BY
    GROUPING SETS (
        (name, bucket),
        (name)
    )
ORDER BY
    name ASC,
    whole_range DESC,
    bucket ASC
