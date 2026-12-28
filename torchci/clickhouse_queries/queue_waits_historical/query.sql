-- Waits for a machine per machine type and bucketSeconds bucket (counted back
-- from stopTime), read from job records and not from queue snapshots, so that
-- a bucket's longest wait comes with what the jobs behind it did.
--
-- A job waits from its creation until a runner takes it (started_at, once it
-- has a runner), until it ends without one (completed_at), or until now. In
-- every bucket it waited in it is in one of three groups, by where it stood
-- when the bucket ended:
--   started        a runner took it in the bucket
--   never_started  it ended in the bucket and no runner had taken it (nearly
--                  always cancelled: by a person, by a concurrency group, or
--                  by GitHub, which cancels a queued job after 24 hours)
--   queued         it was still waiting (at now, in the bucket in progress)
-- Each group comes with its number of jobs, the longest any of them had
-- waited by the end of the wait or of the bucket (_s), and the repository of
-- the job that had (_repo; on a tie, the last by name). never_started and
-- queued leave a job out until it has waited 5 minutes, as the queue tables
-- do; started counts every job.
--
-- Left out: skipped jobs; the copies a re-run attempt carries of jobs that
-- already ran (they start before they are created); and a wait of over 48
-- hours. GitHub cancels a queued job after 24 hours, so a longer wait was for
-- something else (an approval, a concurrency group); shorter waits of that
-- kind cannot be told apart and are counted. The 48 hours also make the 2-day
-- id lookback (via workflow_job_by_created_at) exact.
--
-- Machine type, scope (orgs, repo) and the GitHub-hosted pools hidden for
-- repos other than pytorch/pytorch follow queued_jobs_by_label, the pools
-- being those of the range's last week. A job still waiting is one that query
-- would count: queued, no step, no conclusion, its run not completed or still
-- on record at an earlier attempt (a re-run none of whose jobs has started).
-- That query also counts an ARC job's first 10 minutes on a runner, while its
-- containers start; here a job has started once a runner took it.
WITH
toUnixTimestamp({startTime: DateTime64(3)}) AS range_start,
toUnixTimestamp({stopTime: DateTime64(3)}) AS range_stop,
{bucketSeconds: UInt32} AS step,
toUnixTimestamp(now()) AS present,
(
    SELECT (min(id), max(id))
    FROM materialized_views.workflow_job_by_created_at
    WHERE
        created_at >= {startTime: DateTime64(3)} - INTERVAL 2 DAY
        AND created_at < {stopTime: DateTime64(3)}
) AS job_ids,
(
    SELECT groupUniqArray(labels)
    FROM default.workflow_job
    WHERE
        created_at > least({stopTime: DateTime64(3)}, now()) - INTERVAL 1 WEEK
        AND created_at < {stopTime: DateTime64(3)}
        AND runner_name != ''
        AND LENGTH(labels) = 1
        AND (
            runner_group_name = 'GitHub Actions'
            OR (
                startsWith(runner_name, concat(labels[1], '-'))
                AND match(
                    substring(runner_name, LENGTH(labels[1]) + 2), '^\\d+$'
                )
            )
        )
) AS github_pools,
(
    SELECT groupUniqArray((run_id, run_attempt))
    FROM default.workflow_job
    WHERE
        created_at > now() - INTERVAL 2 DAY
        AND created_at < {stopTime: DateTime64(3)}
        AND status = 'queued'
        AND runner_id = 0
        AND conclusion = ''
) AS queued_attempts

SELECT
    toDateTime(range_stop - (back + 1) * step) AS bucket,
    machine_type,
    countIf(state = 1) AS started,
    maxIf(waited, state = 1) AS started_s,
    argMaxIf(repo, (waited, repo), state = 1) AS started_repo,
    countIf(state = 2) AS never_started,
    maxIf(waited, state = 2) AS never_started_s,
    argMaxIf(repo, (waited, repo), state = 2) AS never_started_repo,
    countIf(state = 3) AS queued,
    maxIf(waited, state = 3) AS queued_s,
    argMaxIf(repo, (waited, repo), state = 3) AS queued_repo
FROM (
    SELECT
        machine_type,
        repo,
        if(until >= range_stop, -1, intDiv(range_stop - until - 1, step))
            AS end_back,
        arrayJoin(
            range(
                greatest(end_back, 0),
                intDiv(range_stop - greatest(created, range_start) - 1, step)
                + 1
            )
        ) AS back,
        least(until, range_stop - back * step) - created AS waited,
        if(back = end_back, fate, 3) AS state
    FROM (
        SELECT
            substringIndex(dynamoKey, '/', 2) AS repo,
            IF(
                LENGTH(labels) = 0,
                IF(
                    runner_group_name IS NOT null
                    AND runner_group_name != 'Default'
                    AND runner_group_name != 'GitHub Actions'
                    AND runner_group_name != ''
                    AND runner_group_name != 'linux.rocm.gpu.group',
                    runner_group_name,
                    'N/A'
                ),
                IF(LENGTH(labels) > 1, labels[2], labels[1])
            ) AS machine_type,
            multiIf(runner_id != 0, 1, conclusion != '', 2, 3) AS fate,
            toUnixTimestamp(created_at) AS created,
            multiIf(
                runner_id != 0, toUnixTimestamp(started_at),
                conclusion != '', toUnixTimestamp(completed_at),
                present
            ) AS until
        FROM default.workflow_job FINAL
        PREWHERE
            id >= tupleElement(job_ids, 1)
            AND id <= tupleElement(job_ids, 2)
        WHERE
            created_at >= {startTime: DateTime64(3)} - INTERVAL 2 DAY
            AND created_at < {stopTime: DateTime64(3)}
            AND has({orgs: Array(String)}, substringIndex(dynamoKey, '/', 1))
            AND (
                (
                    {repo: String} = ''
                    AND NOT endsWith(
                        substringIndex(dynamoKey, '/', 2), '/pytorch-canary'
                    )
                )
                OR endsWith(
                    substringIndex(dynamoKey, '/', 2),
                    concat('/', {repo: String})
                )
            )
            AND NOT (
                NOT startsWith(dynamoKey, 'pytorch/pytorch/')
                AND has(github_pools, labels)
            )
            AND conclusion != 'skipped'
            AND (
                (runner_id != 0 AND started_at >= created_at)
                OR (
                    runner_id = 0
                    AND conclusion != ''
                    AND completed_at >= created_at
                )
                OR (
                    runner_id = 0
                    AND conclusion = ''
                    AND status = 'queued'
                    AND steps.size0 = 0
                    AND created_at > now() - INTERVAL 2 DAY
                    AND (run_id, run_attempt) IN (
                        SELECT
                            queued.run_id,
                            queued.run_attempt
                        FROM (
                            SELECT
                                tupleElement(attempt, 1) AS run_id,
                                tupleElement(attempt, 2) AS run_attempt
                            FROM (
                                SELECT arrayJoin(queued_attempts) AS attempt
                            )
                        ) AS queued
                        JOIN (
                            SELECT
                                id,
                                status,
                                run_attempt
                            FROM default.workflow_run FINAL
                            WHERE
                                id IN (
                                    SELECT
                                        tupleElement(
                                            arrayJoin(queued_attempts), 1
                                        )
                                )
                        ) AS workflow ON workflow.id = queued.run_id
                        WHERE
                            queued.run_attempt > workflow.run_attempt
                            OR (
                                queued.run_attempt = workflow.run_attempt
                                AND workflow.status != 'completed'
                            )
                    )
                )
            )
            AND until - created <= 172800
            AND until >= range_start
    )
    WHERE state = 1 OR waited >= 300
)
GROUP BY
    bucket,
    machine_type
ORDER BY
    bucket ASC,
    machine_type ASC
