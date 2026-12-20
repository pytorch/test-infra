-- Query to calculate average PR landing time for recent period
-- Times each landing on main from its first "Merge started" comment. Read from
-- push commits rather than pull_request (which holds only the last closed_at
-- and keeps its "Merged" label through reverts).
WITH
-- Main commits ending in "(#N)" (reverts end in a quote or their own PR #),
-- deduplicated per (pr_number, sha) at first push; 1-year lookback finds a
-- PR's prior landing.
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
    -- Immutable across comment versions, so safe in PREWHERE before FINAL.
    PREWHERE
        created_at >= {startTime: DateTime64(3)} - INTERVAL 365 DAY
        AND created_at < {stopTime: DateTime64(3)}
        AND user.login = 'pytorchmergebot'
        -- Use trailing slash to avoid matching pytorch/pytorch-integration-testing
        AND dynamoKey LIKE 'pytorch/pytorch/%'
    WHERE
        body LIKE '%Merge started%'
),

-- Pair each landing with merge attempts since the PR's prior landing (within
-- 1 year); excludes landings without mergebot attempts.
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
        -- UNION ALL reads push and issue_comment side by side.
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
        -- Use seconds so sub-minute merges do not truncate to 0 and fail > 0.
        DATE_DIFF('second', own_attempts[1], merged_at)
        / 3600.0 AS landing_time_hours
    FROM landing_attempts
    WHERE
        landing_time_hours < 168  -- Exclude outliers > 1 week
        AND landing_time_hours > 0   -- Exclude negative times
)

-- Return average landing time in hours
SELECT ROUND(AVG(landing_time_hours), 2) AS avg_hours
FROM pr_landing_times
