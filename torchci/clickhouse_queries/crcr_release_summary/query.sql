-- Keep one latest completed workflow run per downstream repo and release
-- candidate, then retain each job's final attempt from that run.
WITH recent_releases AS (
    SELECT release
    FROM default.crcr_workflow_job FINAL
    WHERE
        event_type = 'release'
        AND release != ''
        AND rc != ''
        AND status = 'completed'
    GROUP BY release
    ORDER BY
        toUInt32OrZero(splitByChar('.', release)[1]) DESC,
        toUInt32OrZero(splitByChar('.', release)[2]) DESC,
        toUInt32OrZero(splitByChar('.', release)[3]) DESC
    LIMIT 5
),

completed_runs AS (
    SELECT
        downstream_repo,
        release,
        rc,
        run_id,
        max(started_at) AS last_started_at
    FROM default.crcr_workflow_job FINAL
    WHERE
        event_type = 'release'
        AND release IN (SELECT release FROM recent_releases)
        AND rc != ''
        AND status = 'completed'
    GROUP BY downstream_repo, release, rc, run_id
),

latest_runs AS (
    SELECT
        downstream_repo,
        release,
        rc,
        argMax(run_id, tuple(last_started_at, run_id)) AS run_id
    FROM completed_runs
    GROUP BY downstream_repo, release, rc
),

latest_attempts AS (
    SELECT
        downstream_repo,
        release,
        rc,
        run_id,
        job_name,
        max(run_attempt) AS max_attempt
    FROM default.crcr_workflow_job FINAL
    WHERE
        event_type = 'release'
        AND release IN (SELECT release FROM recent_releases)
        AND status = 'completed'
        AND (downstream_repo, release, rc, run_id) IN (
            SELECT
                downstream_repo,
                release,
                rc,
                run_id
            FROM latest_runs
        )
    GROUP BY downstream_repo, release, rc, run_id, job_name
)

SELECT
    release,
    rc,
    uniqExact(downstream_repo) AS repos,
    countIf(conclusion = 'success') AS successes,
    countIf(conclusion = 'failure') AS failures,
    countIf(conclusion = 'timed_out') AS timed_out,
    count() AS total,
    if(total > 0, successes / total, 0) AS pass_rate,
    max(started_at) AS last_run,
    argMax(pytorch_head_sha, started_at) AS latest_sha
FROM default.crcr_workflow_job FINAL
WHERE
    event_type = 'release'
    AND release IN (SELECT release FROM recent_releases)
    AND status = 'completed'
    AND (downstream_repo, release, rc, run_id, job_name, run_attempt) IN (
        SELECT
            downstream_repo,
            release,
            rc,
            run_id,
            job_name,
            max_attempt
        FROM latest_attempts
    )
GROUP BY release, rc
ORDER BY
    toUInt32OrZero(splitByChar('.', release)[1]) DESC,
    toUInt32OrZero(splitByChar('.', release)[2]) DESC,
    toUInt32OrZero(splitByChar('.', release)[3]) DESC,
    toUInt32OrZero(replaceRegexpOne(rc, '^rc', '')) DESC
