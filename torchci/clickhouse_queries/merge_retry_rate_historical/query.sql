-- Landings and retried landings (>1 attempt) per {granularity} bucket.
-- Sibling of merge_retry_rate (pinned in test/metricsQueries.test.ts); shared
-- CTEs match pr_landing_time_avg (see pr_landing_time_avg/query.sql).
-- Buckets by landing time rather than PR creation time so recent buckets do
-- not hold only single-attempt landings or keep changing for weeks.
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
)

SELECT
    DATE_TRUNC({granularity: String}, merged_at) AS granularity_bucket,
    COUNT(*) AS prs,
    countIf(length(own_attempts) > 1) AS retried
FROM landing_attempts
-- Exclude pytorchupdatebot PRs via LEFT ANTI JOIN (not NOT IN) so ClickHouse
-- does not push the subquery into landing_attempts and re-read it.
LEFT ANTI JOIN (
    SELECT toUInt32(number) AS pr_number
    FROM default.pull_request
    WHERE
        -- Trailing slash excludes pytorch/pytorch-integration-testing.
        dynamoKey LIKE 'pytorch/pytorch/%'
        AND user.login = 'pytorchupdatebot'
) AS bot USING (pr_number)
GROUP BY granularity_bucket
ORDER BY granularity_bucket ASC
