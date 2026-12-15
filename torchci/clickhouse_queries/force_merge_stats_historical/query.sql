-- Force merge counts (total, with_failures_cnt, impatience_cnt) per
-- {granularity} bucket of the merge-request comment time. Sibling of
-- weekly_force_merge_stats (pinned in test/metricsQueries.test.ts; see
-- weekly_force_merge_stats/query.sql for CTE notes).
WITH issue_comments AS (
    SELECT
        issue_comment.id,
        issue_comment.user.login,
        issue_comment.author_association,
        issue_comment.body,
        issue_comment.issue_url,
        issue_comment.html_url,
        issue_comment.created_at,
        CAST(
            SUBSTR(
                issue_comment.issue_url,
                LENGTH(
                    'https://api.github.com/repos/pytorch/pytorch/issues/'
                ) + 1
            ) AS INT
        ) AS pr_num
    FROM
        issue_comment
    WHERE
        issue_comment.created_at >= {startTime: DateTime64(3)}
        AND issue_comment.created_at < {stopTime: DateTime64(3)}
        AND (
            issue_comment.body LIKE '%pytorchbot merge%'
            OR issue_comment.body LIKE '%pytorchmergebot merge%'
        )
        AND issue_comment.user.login NOT LIKE '%pytorch-bot%'
        AND issue_comment.user.login NOT LIKE '%facebook-github-bot%'
        AND issue_comment.user.login NOT LIKE '%facebook-github-tools%'
        AND issue_comment.user.login NOT LIKE '%pytorchmergebot%'
        AND startsWith(
            issue_comment.issue_url,
            'https://api.github.com/repos/pytorch/pytorch/issues/'
        )
),

filtered_merges AS (
    SELECT
        m.skip_mandatory_checks,
        failed_checks.size0 AS failed_checks_count,
        ignore_current_checks.size0 AS ignored_checks_count,
        pending_checks.size0 AS pending_checks_count,
        m.ignore_current,
        m.is_failed,
        m.pr_num,
        m.merge_commit_sha,
        m.comment_id
    FROM
        merges m
    WHERE
        m.owner = 'pytorch'
        AND m.project = 'pytorch'
        AND m.merge_commit_sha != '' -- only consider successful merges
),

all_merges AS (
    SELECT DISTINCT
        m.skip_mandatory_checks,
        m.failed_checks_count,
        m.ignored_checks_count,
        m.pending_checks_count,
        m.ignore_current,
        m.is_failed,
        m.pr_num,
        m.merge_commit_sha,
        max(c.created_at) AS time
    FROM
        filtered_merges m
    INNER JOIN issue_comments c ON m.comment_id = c.id
    GROUP BY
        m.skip_mandatory_checks,
        m.failed_checks_count,
        m.ignored_checks_count,
        m.pending_checks_count,
        m.ignore_current,
        m.is_failed,
        m.pr_num,
        m.merge_commit_sha
),

merges_identifying_force_merges AS (
    SELECT
        IF(
            (
                skip_mandatory_checks = true
                AND (
                    failed_checks_count > 0
                    OR pending_checks_count > 0
                )
            )
            OR (
                ignore_current = true
                AND is_failed = false
                AND ignored_checks_count > 0
            ),
            1,
            0
        ) AS force_merge,
        failed_checks_count,
        pr_num,
        merge_commit_sha,
        ignore_current,
        ignored_checks_count,
        time
    FROM
        all_merges
)

SELECT
    DATE_TRUNC({granularity: String}, time) AS granularity_bucket,
    COUNT(*) AS total,
    SUM(force_merge_with_failures) AS with_failures_cnt,
    SUM(force_merge) - SUM(force_merge_with_failures) AS impatience_cnt
FROM (
    SELECT
        time,
        force_merge,
        IF(
            force_merge = 1
            AND (
                failed_checks_count > 0
                OR ignored_checks_count > 0
            ),
            1,
            0
        ) AS force_merge_with_failures
    FROM
        merges_identifying_force_merges
)
GROUP BY
    granularity_bucket
ORDER BY
    granularity_bucket ASC
