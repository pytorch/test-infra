-- Main-branch commits, reverts, pushes, and inter-push gaps per {granularity}
-- bucket (plus a before_range = 1 row for the newest push before {startTime}).
-- Sibling of num_commits_master, reverts, and last_branch_push (pinned in
-- test/metricsQueries.test.ts).
-- Subcolumns (repository.name, commits.size0) avoid reading wide tuples;
-- head_commit.'timestamp' uses the sort key so the range prunes (reading the
-- whole head_commit tuple).
WITH pushes AS (
    SELECT
        head_commit.'timestamp' AS time,
        IF(
            repository.full_name = 'pytorch/pytorch'
            AND ref = 'refs/heads/main',
            commits.size0,
            0
        ) AS n_commits,
        (
            ref IN ('refs/heads/master', 'refs/heads/main')
            AND repository.owner.name = 'pytorch'
            AND repository.name = 'pytorch'
            AND (
                head_commit.'message' LIKE 'Revert %'
                OR head_commit.'message' LIKE 'Back out%'
            )
        ) AS is_revert,
        (
            ref = 'refs/heads/main'
            AND repository.owner.name = 'pytorch'
            AND repository.name = 'pytorch'
        ) AS is_main_push
    FROM
        push
    WHERE
        ref IN ('refs/heads/master', 'refs/heads/main')
        AND (
            repository.full_name = 'pytorch/pytorch'
            OR (
                repository.owner.name = 'pytorch'
                AND repository.name = 'pytorch'
            )
        )
        AND head_commit.'timestamp' >= {startTime: DateTime64(3)}
        AND head_commit.'timestamp' < {stopTime: DateTime64(3)}
    -- A push the webhook delivered twice is one push. The two rows differ
    -- only in dynamoKey, which is in the table's sort key, so FINAL keeps both
    LIMIT 1 BY ref, before, after
)

SELECT *
FROM (
    SELECT
        DATE_TRUNC({granularity: String}, time) AS granularity_bucket,
        0 AS before_range,
        SUM(n_commits) AS commits,
        countIf(is_revert) AS reverts,
        countIf(is_main_push) AS pushes,
        minIf(time, is_main_push) AS first_push,
        maxIf(time, is_main_push) AS last_push,
        arrayMax(
            arrayDifference(
                arraySort(groupArrayIf(toUnixTimestamp(time), is_main_push))
            )
        ) AS longest_gap_s
    FROM
        pushes
    GROUP BY
        granularity_bucket
    UNION ALL
    SELECT
        DATE_TRUNC({granularity: String}, time) AS granularity_bucket,
        1 AS before_range,
        0 AS commits,
        0 AS reverts,
        1 AS pushes,
        time AS first_push,
        time AS last_push,
        0 AS longest_gap_s
    FROM (
        SELECT head_commit.'timestamp' AS time
        FROM
            push
        WHERE
            ref = 'refs/heads/main'
            AND repository.owner.name = 'pytorch'
            AND repository.name = 'pytorch'
            AND head_commit.'timestamp' < {startTime: DateTime64(3)}
            -- Read bound only: main has never gone a month without a push.
            AND head_commit.'timestamp'
            >= {startTime: DateTime64(3)} - INTERVAL 30 DAY
        ORDER BY
            head_commit.'timestamp' DESC
        LIMIT 1
    )
)
ORDER BY
    before_range ASC,
    granularity_bucket ASC
