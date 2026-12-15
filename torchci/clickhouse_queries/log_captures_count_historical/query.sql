-- Failed main-branch jobs by log classification with per-{bucketSeconds}
-- counts (`buckets` = (unix_start, count) pairs ending at {stopTime}, bucketed
-- by job created_at). Sibling of log_captures_count (pinned in
-- test/metricsQueries.test.ts; see log_captures_count/query.sql for notes).
WITH
(
    SELECT groupArray(id) FROM default.workflow_run FINAL
    WHERE
        id IN (
            SELECT run_id
            FROM default.workflow_job
            PREWHERE conclusion IN ('cancelled', 'failure', 'time_out', '')
            WHERE
                created_at >= {startTime: DateTime64(3)}
                AND created_at < {stopTime: DateTime64(3)}
        )
        AND head_branch = 'main'
        AND head_repository.full_name = 'pytorch/pytorch'
        AND event != 'workflow_run'
        AND event != 'repository_dispatch'
) AS main_runs,

jobs AS (
    SELECT
        if(
            j.torchci_classification.line = '',
            j.torchci_classification_temp.line,
            j.torchci_classification.line
        ) AS line,
        if(
            j.torchci_classification.line = '',
            j.torchci_classification_temp.captures,
            j.torchci_classification.captures
        ) AS captures,
        j.run_id,
        toUInt32(
            toUnixTimestamp({stopTime: DateTime64(3)})
            - (
                intDiv(
                    toUnixTimestamp({stopTime: DateTime64(3)})
                    - toUnixTimestamp(j.created_at)
                    - 1,
                    {bucketSeconds: UInt32}
                )
                + 1
            )
            * {bucketSeconds: UInt32}
        ) AS bucket
    FROM
        default.workflow_job j FINAL
    WHERE
        j.id IN (
            SELECT id
            FROM default.workflow_job
            PREWHERE
                conclusion IN ('cancelled', 'failure', 'time_out', '')
                AND run_id IN (SELECT arrayJoin(main_runs))
            WHERE
                created_at >= {startTime: DateTime64(3)}
                AND created_at < {stopTime: DateTime64(3)}
        )
        AND j.created_at >= {startTime: DateTime64(3)}
        AND j.created_at < {stopTime: DateTime64(3)}
        AND if(
            j.conclusion = '' AND j.torchci_classification_temp.line != '',
            'failure',
            j.conclusion
        ) IN ('cancelled', 'failure', 'time_out')
),

by_bucket AS (
    SELECT
        COUNT(*) AS num,
        any(line) AS example,
        captures AS captures,
        bucket
    FROM
        jobs j
    WHERE
        j.run_id IN (SELECT arrayJoin(main_runs))
    GROUP BY
        captures,
        bucket
)

SELECT
    SUM(b.num) AS num,
    any(b.example) AS example,
    b.captures AS captures,
    arraySort(groupArray((b.bucket, b.num))) AS buckets
FROM
    by_bucket b
GROUP BY
    b.captures
ORDER BY
    num DESC
