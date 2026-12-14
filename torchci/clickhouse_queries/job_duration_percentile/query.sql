-- Job duration percentile (started_at -> completed_at) on first-attempt push
-- runs. Bounds sort-key id via *_by_created_at and reads each table FINAL in
-- its own subquery (default analyzer does not apply FINAL to a joined table).
WITH
(
    SELECT (min(id), max(id))
    FROM materialized_views.workflow_run_by_created_at
    WHERE
        created_at >= {startTime: DateTime64(3)}
        AND created_at < {stopTime: DateTime64(3)}
) AS run_ids,

(
    SELECT (min(id), max(id))
    FROM materialized_views.workflow_job_by_created_at
    WHERE
        created_at >= {startTime: DateTime64(3)}
        AND created_at < {stopTime: DateTime64(3)}
) AS job_ids

SELECT
    quantileExact({percentile: Float32})(duration_sec) AS duration_sec,
    name,
    count(*) AS count
FROM (
    SELECT
        DATE_DIFF(
            'second',
            job.started_at,
            job.completed_at
        ) AS duration_sec,
        CONCAT(workflow.name, ' / ', job.name) AS name
    FROM (
        SELECT
            name,
            run_id,
            started_at,
            completed_at
        FROM default.workflow_job FINAL
        PREWHERE
            id >= tupleElement(job_ids, 1)
            AND id <= tupleElement(job_ids, 2)
        WHERE
            created_at >= {startTime: DateTime64(3)}
            AND created_at < {stopTime: DateTime64(3)}
            AND created_at != toDateTime64(0, 9)
            AND name != 'ciflow_should_run'
            AND name != 'generate-test-matrix'
            AND name != 'get_workflow_conclusion'
            AND conclusion = 'success'
    ) job
    JOIN (
        SELECT
            id,
            name,
            created_at
        FROM default.workflow_run FINAL
        PREWHERE
            id >= tupleElement(run_ids, 1)
            AND id <= tupleElement(run_ids, 2)
        WHERE
            created_at >= {startTime: DateTime64(3)}
            AND created_at < {stopTime: DateTime64(3)}
            AND repository.full_name = 'pytorch/pytorch'
            AND head_branch LIKE {branch: String}
            AND run_attempt = 1
            AND event = 'push'
    ) workflow ON workflow.id = job.run_id
) AS duration
GROUP BY name
ORDER BY count * duration_sec DESC
