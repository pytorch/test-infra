-- PR landing time avg and percentiles per {bucketSeconds} bucket (ending at
-- {stopTime}) plus whole_range = 1. Sibling of pr_landing_time_avg (pinned in
-- test/metricsQueries.test.ts; see pr_landing_time_avg/query.sql for CTE
-- notes). Quantile levels are Float32 values written out so quantileExact
-- matches Float32 {percentile} queries (picking floor(level * count)).
WITH
landings AS (
    SELECT
        pr_number,
        min(pushed_at) AS landed_at
    FROM (
        SELECT
            toUInt32OrZero(
                extract(
                    substringIndex(message, '\n', 1),
                    '\\(#([0-9]+)\\)\\s*$'
                )
            ) AS pr_number,
            sha,
            toDateTime(head_commit.timestamp) AS pushed_at
        FROM default.push
        ARRAY JOIN commits.id AS sha, commits.message AS message
        PREWHERE
            head_commit.timestamp
            >= {startTime: DateTime64(3)} - INTERVAL 365 DAY
            AND head_commit.timestamp < {stopTime: DateTime64(3)}
            AND ref IN ('refs/heads/master', 'refs/heads/main')
            AND repository.full_name = 'pytorch/pytorch'
    )
    WHERE pr_number > 0
    GROUP BY pr_number, sha
),

attempts AS (
    SELECT
        toUInt32(extractGroups(issue_url, 'issues/([0-9]+)')[1]) AS pr_number,
        created_at AS started_at
    FROM default.issue_comment FINAL
    PREWHERE
        created_at >= {startTime: DateTime64(3)} - INTERVAL 365 DAY
        AND created_at < {stopTime: DateTime64(3)}
        AND user.login = 'pytorchmergebot'
        AND dynamoKey LIKE 'pytorch/pytorch/%'
    WHERE
        body LIKE '%Merge started%'
),

landing_attempts AS (
    SELECT
        pr_number,
        toDateTime(landed[i]) AS merged_at,
        arrayFilter(
            x ->
            x <= landed[i]
            AND x > landed[i] - INTERVAL 365 DAY
            AND (i = 1 OR x > landed[i - 1]),
            started
        ) AS own_attempts
    FROM (
        SELECT
            pr_number,
            arraySort(groupUniqArrayIf(at, is_landing)) AS landed,
            arraySort(groupArrayIf(at, NOT is_landing)) AS started
        FROM (
            SELECT
                pr_number,
                landed_at AS at,
                true AS is_landing
            FROM landings
            UNION ALL
            SELECT
                pr_number,
                started_at AS at,
                false AS is_landing
            FROM attempts
        )
        GROUP BY pr_number
    )
    ARRAY JOIN arrayEnumerate(landed) AS i
    WHERE
        landed[i] >= {startTime: DateTime64(3)}
        AND notEmpty(own_attempts)
),

pr_landing_times AS (
    SELECT
        pr_number,
        merged_at,
        DATE_DIFF('second', own_attempts[1], merged_at)
        / 3600.0 AS landing_time_hours
    FROM landing_attempts
    WHERE
        landing_time_hours < 168  -- Exclude outliers > 1 week
        AND landing_time_hours > 0   -- Exclude negative times
)

SELECT
    grouping(bucket) AS whole_range,
    bucket,
    COUNT(*) AS prs,
    AVG(landing_time_hours) AS avg,
    quantilesExact(
        0.5, 0.8999999761581421, 0.949999988079071, 0.9900000095367432, 1
    )(landing_time_hours) AS quantiles,
    quantiles[1] AS p50,
    quantiles[2] AS p90,
    quantiles[3] AS p95,
    quantiles[4] AS p99,
    quantiles[5] AS p100
FROM (
    SELECT
        landing_time_hours,
        toDateTime(
            toUnixTimestamp({stopTime: DateTime64(3)})
            - (
                intDiv(
                    toUnixTimestamp({stopTime: DateTime64(3)})
                    - toUnixTimestamp(merged_at)
                    - 1,
                    {bucketSeconds: UInt32}
                )
                + 1
            )
            * {bucketSeconds: UInt32}
        ) AS bucket
    FROM pr_landing_times
)
GROUP BY
    GROUPING SETS (
        (bucket),
        ()
    )
ORDER BY
    whole_range DESC,
    bucket ASC
