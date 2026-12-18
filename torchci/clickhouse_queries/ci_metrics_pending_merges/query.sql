-- Both force-merge charts count successful merges by the original command's
-- timestamp. A "Merge started" reply links that comment to a workflow run.
WITH
    'https://api.github.com/repos/pytorch/pytorch/issues/' AS pr_prefix,
    -- GitHub jobs cannot run for a week. Bound the status lookup only, never
    -- the original request time. Read the latest job and run for each attempt.
    (
        SELECT groupArray((run_id, run_attempt, substringIndex(name, '_', -1)))
        FROM default.workflow_job FINAL
        PREWHERE id IN (
            SELECT id FROM default.workflow_job
            PREWHERE workflow_name = 'Validate and merge PR'
                AND started_at >= now() - INTERVAL 7 DAY
                AND status = 'in_progress'
        )
        WHERE workflow_name = 'Validate and merge PR'
            AND started_at >= now() - INTERVAL 7 DAY
            AND startsWith(name, 'try_merge_pr_')
            AND startsWith(dynamoKey, 'pytorch/pytorch/')
            AND status = 'in_progress'
            AND conclusion = ''
    ) AS jobs,
    active AS (
        SELECT concat(pr_prefix, j.3) AS issue_url, j.1 AS run_id
        FROM (SELECT arrayJoin(jobs) AS j)
        WHERE (j.1, j.2) IN (
            SELECT id, run_attempt
            FROM default.workflow_run FINAL
            WHERE id IN (SELECT arrayJoin(jobs).1)
                AND event = 'repository_dispatch'
                AND status = 'in_progress'
                AND conclusion = ''
        )
    ),
    started AS (
        SELECT
            issue_url,
            toInt64OrZero(extract(body,
                '<!-- mergebot-status: merge success comment=([0-9]+) -->\\s*$'
            )) AS comment_id
        FROM default.issue_comment FINAL
        PREWHERE issue_url IN (SELECT concat(pr_prefix, arrayJoin(jobs).3))
            AND user.login = 'pytorchmergebot'
        WHERE startsWith(body, '### Merge started')
            -- Ignore-current replies may link to failed checks first. Match
            -- only the merge workflow link in the advanced debugging section.
            AND (issue_url, toInt64OrZero(extract(body,
                'href="https://github.com/pytorch/pytorch/actions/runs/([0-9]+)">here</a>'
            ))) IN (SELECT issue_url, run_id FROM active)
    )
SELECT DISTINCT toUnixTimestamp(created_at) AS time
FROM default.issue_comment FINAL
PREWHERE (issue_url, id) IN (SELECT issue_url, comment_id FROM started)
WHERE (body LIKE '%pytorchbot merge%' OR body LIKE '%pytorchmergebot merge%')
    AND user.login NOT LIKE '%pytorch-bot%'
    AND user.login NOT LIKE '%facebook-github-bot%'
    AND user.login NOT LIKE '%facebook-github-tools%'
    AND user.login NOT LIKE '%pytorchmergebot%'
    AND id NOT IN (
        SELECT comment_id FROM default.merges
        PREWHERE pr_num IN (SELECT toInt64OrZero(arrayJoin(jobs).3))
        WHERE owner = 'pytorch' AND project = 'pytorch'
    )
ORDER BY time
