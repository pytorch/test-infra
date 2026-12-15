-- Seconds since the workflow last succeeded on pytorch/pytorch main (15d).
-- Lower-bounding sort-key id via workflow_run_by_created_at turns the scan
-- into a key range without dropping any run created in the window.
SELECT
    DATE_DIFF('second', created_at, CURRENT_TIMESTAMP())
        AS last_success_seconds_ago
FROM default.workflow_run
WHERE
    id >= (
        SELECT min(id)
        FROM materialized_views.workflow_run_by_created_at
        WHERE created_at > CURRENT_TIMESTAMP() - INTERVAL 15 DAY
    )
    AND conclusion = 'success'
    AND created_at > CURRENT_TIMESTAMP() - INTERVAL 15 DAY
    AND name = {workflowName: String}
    AND head_commit.id IN (
        SELECT head_commit.id
        FROM default.push
        WHERE
            ref IN ('refs/heads/master', 'refs/heads/main')
            AND repository.owner.name = 'pytorch'
            AND repository.name = 'pytorch'
    )
ORDER BY
    created_at DESC
LIMIT 1
