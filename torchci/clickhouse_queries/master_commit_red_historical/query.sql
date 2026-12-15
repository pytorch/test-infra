-- Main commit outcomes (green, flaky, red, pending) per UTC {granularity}
-- bucket. Sibling of master_commit_red (pinned in test/metricsQueries.test.ts;
-- see master_commit_red/query.sql for CTE notes). Matches runs on head_sha
-- instead of head_commit.'id' to avoid reading the whole head_commit tuple.
WITH commits AS (
    SELECT
        tupleElement(c, 1) AS time,
        tupleElement(c, 2) AS sha
    FROM (
        SELECT
            arrayJoin((
                SELECT
                    groupArray(
                        (push.head_commit.'timestamp', push.head_commit.'id')
                    )
                FROM
                    push
                WHERE
                    push.ref IN ('refs/heads/master', 'refs/heads/main')
                    AND push.repository.'owner'.'name' = 'pytorch'
                    AND push.repository.'name' = 'pytorch'
                    AND push.head_commit.'timestamp'
                    >= {startTime: DateTime64(3)}
                    AND push.head_commit.'timestamp'
                    < {stopTime: DateTime64(3)}
            )) AS c
    )
),

all_runs AS (
    SELECT
        workflow_run.id AS id,
        workflow_run.head_sha AS sha,
        workflow_run.name AS name,
        workflow_run.status AS run_status,
        commit.time AS time
    FROM
        workflow_run FINAL
    JOIN commits commit ON workflow_run.head_sha = commit.sha
    WHERE
        workflow_run.name IN (
            'Lint',
            'pull',
            'trunk',
            'linux-aarch64',
            'docs-build'
        )
        AND workflow_run.event != 'workflow_run' -- Filter out workflow_run-triggered jobs, which have nothing to do with the SHA
        AND workflow_run.id IN (
            SELECT id FROM materialized_views.workflow_run_by_head_sha
            WHERE head_sha IN (SELECT sha FROM commits)
        )
),

all_jobs AS (
    SELECT
        all_runs.time AS time,
        all_runs.sha AS sha,
        all_runs.run_status AS run_status,
        job.run_attempt AS run_attempt,
        job.conclusion AS raw_conclusion,
        job.run_id AS run_id,
        job.created_at AS created_at,
        job.name AS exact_name,
        trim(
            replaceRegexpAll(
                replaceRegexpAll(
                    replaceRegexpAll(job.name, '\\s*\\(.*\\)$', ''),
                    ', \\d+, \\d+, ', ', '
                ),
                '\\s+', ' '
            )
        ) AS base_name
    FROM
        default.workflow_job job FINAL
    JOIN all_runs all_runs ON all_runs.id = workflow_job.run_id
    WHERE
        job.name != 'ciflow_should_run'
        AND job.name != 'generate-test-matrix'
        AND job.name NOT LIKE '%rerun_disabled_tests%'
        AND job.name NOT LIKE '%unstable%'
        AND job.id IN (
            SELECT id FROM materialized_views.workflow_job_by_head_sha
            WHERE head_sha IN (SELECT sha FROM commits)
        )
),

job_identity AS (
    SELECT
        time,
        sha,
        base_name,
        run_attempt,
        run_id,
        exact_name,
        multiIf(
            MAX(raw_conclusion IN ('failure', 'timed_out', 'cancelled')),
            'failed',
            MAX(raw_conclusion != ''),
            'resolved',
            any(run_status) = 'completed',
            'resolved',
            dateDiff('hour', MAX(created_at), now()) > 36,
            'failed',
            'pending'
        ) AS identity_state
    FROM all_jobs
    GROUP BY time, sha, base_name, run_attempt, run_id, exact_name
),

attempt_status AS (
    SELECT
        time,
        sha,
        base_name,
        run_attempt,
        run_id,
        MAX(identity_state = 'failed') AS attempt_has_failure,
        MAX(identity_state = 'pending') AS attempt_has_pending
    FROM job_identity
    GROUP BY time, sha, base_name, run_attempt, run_id
),

job_group_status AS (
    SELECT
        time,
        sha,
        base_name,
        MAX(attempt_has_pending) AS has_pending,
        MIN(attempt_has_failure) AS all_attempts_failed,
        MAX(attempt_has_failure) AS any_attempt_failed
    FROM attempt_status
    GROUP BY time, sha, base_name
),

commit_overall_conclusion AS (
    SELECT
        time,
        sha,
        CASE
            WHEN SUM(has_pending) > 0 THEN 'pending'
            WHEN SUM(all_attempts_failed) > 0 THEN 'red'
            WHEN SUM(any_attempt_failed) > 0 THEN 'flaky'
            ELSE 'green'
        END AS overall_conclusion
    FROM
        job_group_status
    GROUP BY
        time,
        sha
    HAVING
        COUNT(*) > 10 -- Filter out jobs that didn't run anything.
)

SELECT
    date_trunc({granularity: String}, time) AS granularity_bucket,
    countIf(overall_conclusion = 'red') AS red,
    countIf(overall_conclusion = 'flaky') AS flaky,
    countIf(overall_conclusion = 'pending') AS pending,
    countIf(overall_conclusion = 'green') AS green,
    COUNT(*) AS total
FROM
    commit_overall_conclusion
GROUP BY
    granularity_bucket
ORDER BY
    granularity_bucket ASC
