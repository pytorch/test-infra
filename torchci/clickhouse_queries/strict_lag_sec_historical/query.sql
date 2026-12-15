-- viable/strict lag avg and percentiles per {bucketSeconds} bucket (ending at
-- {stopTime}) plus whole_range = 1, sampled every 10 minutes using
-- repository.pushed_at vs head_commit.timestamp. Sibling of strict_lag_sec
-- (pinned in test/metricsQueries.test.ts). Unlike strict_lag_historical, which
-- measures commit age on promotion day. Quantile levels are the Float32
-- values of the page's other percentile queries, so that a percentile picks
-- the same reading everywhere (floor(level * count)).
WITH events AS (
    SELECT
        toDateTime(repository.pushed_at) AS at,
        head_commit.timestamp AS commit_time,
        ref = 'refs/heads/viable/strict' AS is_strict
    FROM
        push
    -- head_commit.timestamp (subcolumn) scans 8 bytes/row instead of reading
    -- the full head_commit tuple via sort key head_commit.'timestamp'. The
    -- 1-month lookback bounds the read while finding each branch's prior push.
    PREWHERE
        head_commit.timestamp >= {startTime: DateTime64(3)} - INTERVAL 30 DAY
        AND head_commit.timestamp < {stopTime: DateTime64(3)}
    WHERE
        ref IN ({head: String}, 'refs/heads/viable/strict')
        AND repository.owner.name = {owner: String}
        AND repository.name = {repo: String}
        AND head_commit.id != ''
),

-- The pushes and the times to read at, on one clock. A push at the very
-- second of a reading comes first, so the reading sees it.
timeline AS (
    SELECT
        at,
        0 AS is_reading,
        commit_time,
        is_strict
    FROM
        events
    UNION ALL
    SELECT
        toDateTime(
            arrayJoin(
                range(
                    toUnixTimestamp({startTime: DateTime64(3)}),
                    -- A range may end with its hour in progress: there is
                    -- no lag to read after the present.
                    least(
                        toUnixTimestamp({stopTime: DateTime64(3)}),
                        toUnixTimestamp(now())
                    ),
                    600
                )
            )
        ) AS at,
        1 AS is_reading,
        toDateTime64(0, 9) AS commit_time,
        false AS is_strict
),

readings AS (
    SELECT
        at,
        is_reading,
        maxIf(commit_time, is_reading = 0 AND NOT is_strict) OVER (
            ORDER BY at ASC, is_reading ASC
            ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
        ) AS master,
        maxIf(commit_time, is_reading = 0 AND is_strict) OVER (
            ORDER BY at ASC, is_reading ASC
            ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
        ) AS strict
    FROM
        timeline
)

SELECT
    grouping(bucket) AS whole_range,
    bucket,
    COUNT(*) AS readings,
    AVG(strict_lag_sec) AS avg,
    quantilesExact(
        0.5, 0.8999999761581421, 0.949999988079071, 0.9900000095367432, 1
    )(strict_lag_sec) AS quantiles,
    quantiles[1] AS p50,
    quantiles[2] AS p90,
    quantiles[3] AS p95,
    quantiles[4] AS p99,
    quantiles[5] AS p100
FROM (
    SELECT
        DATE_DIFF('second', strict, master) AS strict_lag_sec,
        toDateTime(
            toUnixTimestamp({stopTime: DateTime64(3)})
            - (
                intDiv(
                    toUnixTimestamp({stopTime: DateTime64(3)})
                    - toUnixTimestamp(at)
                    - 1,
                    {bucketSeconds: UInt32}
                )
                + 1
            )
            * {bucketSeconds: UInt32}
        ) AS bucket
    FROM
        readings
    WHERE
        is_reading = 1
        AND toUnixTimestamp(master) != 0
        AND toUnixTimestamp(strict) != 0
)
GROUP BY
    GROUPING SETS (
        (bucket),
        ()
    )
ORDER BY
    whole_range DESC,
    bucket ASC
