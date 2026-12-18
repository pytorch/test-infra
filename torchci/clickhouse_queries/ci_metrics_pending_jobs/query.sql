-- A small, independent snapshot of which UTC hours can still receive results.
-- The chart ranges all start and end on hour boundaries. Return neither job
-- counts nor partial durations: this must never affect a chart's statistics.
WITH
    now() AS observed,
    -- GitHub jobs cannot run for a week (as in workflow_job_hours_historical).
    -- This small set feeds both the workflow lookup and the activity checks.
    (
        SELECT groupArray((
            id, run_id, run_attempt, created_at, started_at, name, head_sha,
            status = 'in_progress' AND runner_id != 0
            AND started_at > 0 AND started_at <= observed
        ))
        FROM default.workflow_job FINAL
        PREWHERE id IN (
            SELECT id FROM default.workflow_job
            WHERE created_at >= observed - INTERVAL 7 DAY AND created_at <= observed
                AND status IN ('queued', 'in_progress') AND conclusion = ''
        )
        WHERE
            created_at >= observed - INTERVAL 7 DAY AND created_at <= observed
            AND startsWith(dynamoKey, 'pytorch/pytorch/')
            AND status IN ('queued', 'in_progress') AND conclusion = ''
    ) AS active,
    jobs AS (
        SELECT
            j.1 AS id, j.2 AS run_id, j.3 AS run_attempt, j.4 AS created_at,
            j.5 AS started_at, j.6 AS name, j.7 AS head_sha, j.8 AS running
        FROM (SELECT arrayJoin(active) AS j)
    ),
    -- A cancelled run can still look open, or a finished run can have a
    -- stranded job. Require both to be open on the same attempt.
    runs AS (
        SELECT
            id, run_attempt, created_at, name,
            head_branch = 'main' AND head_repository.full_name = 'pytorch/pytorch'
            AND event NOT IN ('workflow_run', 'repository_dispatch') AS on_main
        FROM default.workflow_run FINAL
        WHERE id IN (SELECT run_id FROM jobs)
            AND status != 'completed' AND conclusion = ''
    ),
    -- Only a first failure of a Test step can add a dot to Time to Red Signal.
    (
        SELECT groupArray((id, head_sha))
        FROM jobs
        WHERE running AND run_attempt = 1
            AND name NOT LIKE 'lintrunner%' AND name NOT LIKE '%unstable%'
            AND run_id IN (SELECT id FROM runs WHERE name = 'pull')
    ) AS pull_jobs,
    -- As in ttrs_first_failures, PR eligibility belongs to the SHA. A
    -- ciflow push can run pull on the same SHA as a qualifying PR run.
    prs AS (
        SELECT number, head_sha
        FROM materialized_views.pr_by_sha
        WHERE head_sha IN (
            SELECT head_sha FROM default.workflow_run
            PREWHERE id IN (
                SELECT id FROM materialized_views.workflow_run_by_head_sha
                WHERE head_sha IN (SELECT arrayJoin(pull_jobs).2)
            )
            WHERE event = 'pull_request' AND name IN ('pull', 'trunk', 'Lint')
                AND startsWith(dynamoKey, 'pytorch/pytorch/')
                AND run_started_at >= {startTime: DateTime64(3)}
                AND run_started_at < {stopTime: DateTime64(3)}
                AND id IN (
                    SELECT run_id FROM default.workflow_job
                    PREWHERE id IN (
                        SELECT id FROM materialized_views.workflow_job_by_head_sha
                        WHERE head_sha IN (SELECT arrayJoin(pull_jobs).2)
                    )
                    WHERE started_at >= {startTime: DateTime64(3)}
                        AND started_at < {stopTime: DateTime64(3)}
                )
        )
    ),
    tests AS (
        SELECT
            id,
            -- Steps are often absent until completion. Only backdate a
            -- signal to an earlier hour if a running Test step says so.
            arrayFirst(
                (t, n, s) -> startsWith(n, 'Test') AND s = 'in_progress' AND t > 0,
                steps.started_at, steps.name, steps.status
            ) AS test_start
        FROM default.workflow_job FINAL
        PREWHERE id IN (SELECT arrayJoin(pull_jobs).1)
        WHERE
            head_sha IN (
                SELECT head_sha FROM prs WHERE number IN (
                    SELECT number FROM default.pull_request FINAL
                    PREWHERE number IN (
                        SELECT number FROM materialized_views.pr_by_sha
                        WHERE head_sha IN (SELECT arrayJoin(pull_jobs).2)
                    )
                    WHERE startsWith(dynamoKey, 'pytorch/pytorch/')
                        AND (base.ref IN ('master', 'main') OR base.ref LIKE 'gh/%/base')
                )
            )
            -- A job with only setup metadata can still reach a Test step.
            -- Once all reported Test steps finish, cleanup is not a signal.
            AND (
                NOT arrayExists(n -> startsWith(n, 'Test'), steps.name)
                OR arrayExists(
                    (n, s) -> startsWith(n, 'Test') AND s != 'completed',
                    steps.name, steps.status
                )
            )
            AND run_id NOT IN (
                SELECT run_id FROM default.workflow_job FINAL
                PREWHERE id IN (
                    SELECT id FROM materialized_views.workflow_job_by_head_sha
                    WHERE head_sha IN (SELECT arrayJoin(pull_jobs).2)
                )
                WHERE run_attempt = 1 AND conclusion = 'failure'
                    AND name NOT LIKE 'lintrunner%' AND name NOT LIKE '%unstable%'
                    AND arrayExists(
                        (n, s) -> startsWith(n, 'Test') AND s = 'failure',
                        steps.name, steps.conclusion
                    )
            )
    ),
    events AS (
        SELECT arrayJoin([
            (concat('tts_', lower(r.name)), if(
                r.run_attempt = 1 AND lower(r.name) IN ('pull', 'trunk'), r.created_at, toDateTime(0)
            )),
            ('failed', if(r.on_main, j.created_at, toDateTime(0))),
            ('load', if(j.running, j.started_at, toDateTime(0))),
            ('ttrs', if(t.id > 0, if(t.test_start > 0, t.test_start, observed), toDateTime(0)))
        ]) AS item
        FROM jobs AS j
        INNER JOIN runs AS r ON j.run_id = r.id AND j.run_attempt = r.run_attempt
        LEFT JOIN tests AS t ON j.id = t.id
    )
-- A running job contributes load in every hour it ran, even across a boundary.
SELECT DISTINCT
    item.1 AS metric,
    arrayJoin(range(
        toUnixTimestamp(toStartOfHour(item.2)),
        toUnixTimestamp(if(item.1 = 'load' AND item.2 > 0, observed, item.2)) + 1,
        3600
    )) AS time
FROM events
WHERE item.2 > 0
ORDER BY metric, time
