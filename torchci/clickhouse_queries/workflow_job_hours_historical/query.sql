-- Job seconds per workflow and {bucketSeconds} bucket (counted back from
-- {stopTime}) in {repo}: each finished job's run time, split across the
-- buckets it ran in and clipped to the range. Reads the workflow name and the
-- repo (dynamoKey is '<full_name>/<id>') off the job row, so no join.
-- A job counts once, for the time it ran on a runner. runner_id != 0 drops
-- jobs that never reached one (cancelled in the queue, or failed by GitHub
-- 30 days on): started_at to completed_at is then their wait, not a run.
-- completed_at > created_at drops the copies a re-run attempt carries of jobs
-- that already ran. The 7-day cap on a job's life, far above any that ran,
-- makes the 7-day id lookback (via workflow_job_by_created_at) exact.
WITH
toUnixTimestamp({startTime: DateTime64(3)}) AS range_start,
toUnixTimestamp({stopTime: DateTime64(3)}) AS range_stop,
{bucketSeconds: UInt32} AS step,
(
    SELECT (min(id), max(id))
    FROM materialized_views.workflow_job_by_created_at
    WHERE
        created_at >= {startTime: DateTime64(3)} - INTERVAL 7 DAY
        AND created_at < {stopTime: DateTime64(3)}
) AS job_ids

SELECT
    toDateTime(range_stop - (back + 1) * step) AS bucket,
    name,
    sum(
        least(ran_to, range_stop - back * step)
        - greatest(ran_from, range_stop - (back + 1) * step)
    ) AS seconds
FROM (
    SELECT
        workflow_name AS name,
        greatest(toUnixTimestamp(started_at), range_start) AS ran_from,
        least(toUnixTimestamp(completed_at), range_stop) AS ran_to,
        -- Buckets by number back from the stop: 0 is the last.
        arrayJoin(
            range(
                intDiv(range_stop - ran_to, step),
                intDiv(range_stop - ran_from - 1, step) + 1
            )
        ) AS back
    FROM default.workflow_job FINAL
    PREWHERE
        id >= tupleElement(job_ids, 1)
        AND id <= tupleElement(job_ids, 2)
    WHERE
        created_at >= {startTime: DateTime64(3)} - INTERVAL 7 DAY
        AND created_at < {stopTime: DateTime64(3)}
        AND startsWith(dynamoKey, concat({repo: String}, '/'))
        -- Unfinished jobs have completed_at at the epoch; skipped ones end
        -- at or before their start.
        AND completed_at > started_at
        AND completed_at > created_at
        AND completed_at <= created_at + INTERVAL 7 DAY
        AND runner_id != 0
        AND started_at < {stopTime: DateTime64(3)}
        AND completed_at > {startTime: DateTime64(3)}
)
GROUP BY
    bucket,
    name
ORDER BY
    bucket ASC,
    name ASC
