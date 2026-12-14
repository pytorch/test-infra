-- Failed main-branch jobs grouped by log classification (count + example).
-- Looks up main_runs via scalar subquery rather than JOIN because ClickHouse's
-- default analyzer does not apply FINAL to a joined table (and a scalar
-- subquery evaluates once for its two uses).
WITH
-- Reads head_repository.full_name subcolumn so FINAL avoids the wide tuple.
-- First pass scans narrow workflow_job columns without FINAL (including ''
-- conclusion, since conclusion_kg marks running jobs failed once a failure
-- line is captured); FINAL re-tests the full rule on the stored final row.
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
        -- Written out instead of the alias columns (torchci_classification_kg,
        -- conclusion_kg) so only needed fields are read, not both full tuples.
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
        j.run_id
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
)

SELECT
    COUNT(*) AS num,
    any(line) AS example,
    captures AS captures
FROM
    jobs j
WHERE
    j.run_id IN (SELECT arrayJoin(main_runs))
GROUP BY
    captures
ORDER BY
    COUNT(*) DESC
