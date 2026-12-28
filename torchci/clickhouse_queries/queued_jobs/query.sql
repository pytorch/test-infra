--- This query is used by HUD metrics page to get the list of queued jobs
---
--- For EC2/LF runners: only jobs in 'queued' status
--- For ARC runners (labels containing l-): jobs in 'queued' status + jobs in 'in_progress'
---   still initializing containers (<=2 steps completed). Jobs with a recorded
---   conclusion are excluded to avoid counting stale entries.
---
--- Each row additionally carries is_stale, an ADVISORY flag marking a job whose
--- parent workflow run looks abandoned by GitHub. The discriminator, and the
--- reasons it cannot be treated as proof, are documented in
--- clickhouse_queries/queued_jobs_by_label/query.sql; it must stay in sync with
--- that query, since the metrics page uses one to summarise the other. This
--- query neither filters nor reorders on it, and the metrics page does not
--- either by default; it only annotates the row.
---
--- Scope: the orgs param (GitHub org logins) plus an optional repo param (repository
--- name, '' = every repo in those orgs except pytorch-canary). The defaults
--- (['pytorch'] / pytorch) keep the original pytorch/pytorch-only behaviour for
--- callers that pass no parameters, e.g. tools/torchci/queue_alert.py; the metrics
--- page passes orgs = ['pytorch', 'meta-pytorch'] and repo = '' to cover every repo
--- in both orgs. A caller still sending the old `org` param has it ignored and gets
--- the ['pytorch'] default, which is what every such caller asked for.
WITH possible_queued_jobs AS (
    SELECT
        id,
        run_id
    FROM default.workflow_job -- FINAL not needed since we just use this to filter a table that has already been FINALed
    WHERE
        created_at < (CURRENT_TIMESTAMP() - INTERVAL 5 MINUTE)
        AND created_at > (CURRENT_TIMESTAMP() - INTERVAL 1 WEEK)
        AND (
            --- EC2/LF: jobs still in queued status
            status = 'queued'
            OR
            --- ARC: jobs in_progress but possibly still initializing containers
            (
                status = 'in_progress'
                AND conclusion = ''
                AND arrayExists(x -> x LIKE '%l-%', labels)
            )
        )
),

--- Scalar tuple (.1 job ids, .2 run ids) evaluated once; see
--- queued_jobs_by_label/query.sql.
(
    SELECT (groupArray(id), groupUniqArray(run_id))
    FROM possible_queued_jobs
) AS possible_queued,

--- Runner pools demonstrably serving work — see queued_jobs_by_label/query.sql
--- for why the abandoned label is withheld from a pool that is not, and why the
--- key is the whole label array. Keep this CTE identical to the one there;
--- test/queuedJobsStale.test.ts enforces that.
live_runner_pools AS (
    SELECT DISTINCT labels
    FROM default.workflow_job
    WHERE
        created_at > (CURRENT_TIMESTAMP() - INTERVAL 1 HOUR)
        AND runner_name != ''
),

--- Runner pools hosted by GitHub (ubuntu-latest, macos-15-xlarge, and larger
--- runners with org-chosen names like 16-core-ubuntu or linux.24_04.4x).
--- Their queues are GitHub's, not ours, so they are hidden for repos other
--- than pytorch/pytorch (whose rows are left exactly as before). A label
--- counts as GitHub-hosted if a job asking for only that label ran on a
--- GitHub runner in the last week: either in the 'GitHub Actions' runner
--- group, or on a larger runner, which GitHub names <label>-<runner id>.
--- A queued job's runner group is empty until it starts, so the label is the
--- only thing to match on.
github_hosted_runner_pools AS (
    SELECT groupUniqArray(labels) AS pools
    FROM default.workflow_job
    WHERE
        created_at > (CURRENT_TIMESTAMP() - INTERVAL 1 WEEK)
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
),

--- EC2/LF runners: existing logic, only jobs in queued status
ec2_queued_jobs AS (
    SELECT
        DATE_DIFF(
            'second',
            job.created_at,
            CURRENT_TIMESTAMP()
        ) AS queue_s,
        CONCAT(workflow.name, ' / ', job.name) AS name,
        job.html_url,
        IF(
            LENGTH(job.labels) = 0,
            'N/A',
            IF(
                LENGTH(job.labels) > 1,
                job.labels[2],
                job.labels[1]
            )
        ) AS machine_type,
        (
            workflow.updated_at = workflow.created_at
            AND workflow.created_at < (CURRENT_TIMESTAMP() - INTERVAL 6 HOUR)
            AND job.status = 'queued'
            AND job.runner_name = ''
            AND LENGTH(job.steps) = 0
            AND LENGTH(job.labels) > 0
            AND job.labels IN (SELECT labels FROM live_runner_pools)
        ) AS is_stale,
        workflow.repo_full_name AS repo,
        workflow.head_sha AS head_sha,
        workflow.head_branch AS head_branch,
        workflow.event AS event,
        CASE
            WHEN
                workflow.head_branch LIKE 'trunk/%'
                AND workflow.event = 'workflow_dispatch'
                THEN 'autorevert'
            WHEN workflow.head_branch LIKE 'ciflow/%' THEN 'ciflow'
            WHEN
                workflow.head_branch = 'main' OR workflow.event = 'push'
                THEN 'main'
            ELSE 'other'
        END AS source_type,
        CASE
            WHEN workflow.head_branch LIKE 'ciflow/trunk/%'
                THEN
                    replaceRegexpOne(workflow.head_branch, '^ciflow/trunk/', '')
            WHEN workflow.head_branch LIKE 'ciflow/%' THEN
                replaceRegexpOne(workflow.head_branch, '^ciflow/[^/]+/', '')
        END AS ciflow_id
    FROM (
        --- Narrow subcolumn reads (steps.size0, repository.*); see
        --- queued_jobs_by_label/query.sql.
        SELECT
            id,
            run_id,
            run_attempt,
            name,
            html_url,
            created_at,
            status,
            conclusion,
            labels,
            runner_name,
            runner_group_name,
            arrayWithConstant(steps.size0, 0) AS steps
        FROM default.workflow_job FINAL
        WHERE id IN (SELECT arrayJoin(possible_queued.1))
    ) job
    JOIN (
        SELECT
            id,
            run_attempt,
            name,
            status,
            created_at,
            updated_at,
            head_sha,
            head_branch,
            event,
            `repository.owner.login` AS owner_login,
            `repository.name` AS repo_name,
            `repository.full_name` AS repo_full_name
        FROM default.workflow_run FINAL
        WHERE id IN (SELECT arrayJoin(possible_queued.2))
    ) workflow ON workflow.id = job.run_id
    WHERE
        workflow.owner_login IN {orgs: Array(String)}
        AND (
            --- pytorch-canary is for testing CI changes, so it is left out of
            --- the org-wide view
            (
                {repo: String} = ''
                AND workflow.repo_name != 'pytorch-canary'
            )
            OR workflow.repo_name = {repo: String}
        )
        AND NOT (
            workflow.repo_full_name != 'pytorch/pytorch'
            AND has((SELECT pools FROM github_hosted_runner_pools), job.labels)
        )
        AND job.status = 'queued'
        --- Cancelled-before-start jobs can retain status = 'queued'.
        AND job.conclusion = ''
        AND LENGTH(job.steps) = 0
        --- A re-run emits no workflow_run event until one of its jobs starts, so
        --- until then the run's row still shows the previous attempt, completed.
        AND (
            job.run_attempt > workflow.run_attempt
            OR (
                job.run_attempt = workflow.run_attempt
                AND workflow.status != 'completed'
            )
        )
        --- Exclude ARC runners from this path
        AND NOT arrayExists(x -> x LIKE '%l-%', job.labels)
),

--- ARC runners: queued OR in_progress but still initializing containers
arc_queued_jobs AS (
    SELECT
        DATE_DIFF(
            'second',
            job.created_at,
            CURRENT_TIMESTAMP()
        ) AS queue_s,
        CONCAT(workflow.name, ' / ', job.name) AS name,
        job.html_url,
        IF(
            LENGTH(job.labels) > 1,
            job.labels[2],
            job.labels[1]
        ) AS machine_type,
        (
            workflow.updated_at = workflow.created_at
            AND workflow.created_at < (CURRENT_TIMESTAMP() - INTERVAL 6 HOUR)
            AND job.status = 'queued'
            AND job.runner_name = ''
            AND LENGTH(job.steps) = 0
            AND LENGTH(job.labels) > 0
            AND job.labels IN (SELECT labels FROM live_runner_pools)
        ) AS is_stale,
        workflow.repo_full_name AS repo,
        workflow.head_sha AS head_sha,
        workflow.head_branch AS head_branch,
        workflow.event AS event,
        CASE
            WHEN
                workflow.head_branch LIKE 'trunk/%'
                AND workflow.event = 'workflow_dispatch'
                THEN 'autorevert'
            WHEN workflow.head_branch LIKE 'ciflow/%' THEN 'ciflow'
            WHEN
                workflow.head_branch = 'main' OR workflow.event = 'push'
                THEN 'main'
            ELSE 'other'
        END AS source_type,
        CASE
            WHEN workflow.head_branch LIKE 'ciflow/trunk/%'
                THEN
                    replaceRegexpOne(workflow.head_branch, '^ciflow/trunk/', '')
            WHEN workflow.head_branch LIKE 'ciflow/%' THEN
                replaceRegexpOne(workflow.head_branch, '^ciflow/[^/]+/', '')
        END AS ciflow_id
    FROM (
        SELECT
            id,
            run_id,
            run_attempt,
            name,
            html_url,
            created_at,
            status,
            conclusion,
            labels,
            runner_name,
            runner_group_name,
            arrayWithConstant(steps.size0, 0) AS steps
        FROM default.workflow_job FINAL
        WHERE id IN (SELECT arrayJoin(possible_queued.1))
    ) job
    JOIN (
        SELECT
            id,
            run_attempt,
            name,
            status,
            created_at,
            updated_at,
            head_sha,
            head_branch,
            event,
            `repository.owner.login` AS owner_login,
            `repository.name` AS repo_name,
            `repository.full_name` AS repo_full_name
        FROM default.workflow_run FINAL
        WHERE id IN (SELECT arrayJoin(possible_queued.2))
    ) workflow ON workflow.id = job.run_id
    WHERE
        workflow.owner_login IN {orgs: Array(String)}
        AND (
            --- pytorch-canary is for testing CI changes, so it is left out of
            --- the org-wide view
            (
                {repo: String} = ''
                AND workflow.repo_name != 'pytorch-canary'
            )
            OR workflow.repo_name = {repo: String}
        )
        AND NOT (
            workflow.repo_full_name != 'pytorch/pytorch'
            AND has((SELECT pools FROM github_hosted_runner_pools), job.labels)
        )
        --- ARC runner detection: labels contain l- pattern
        AND arrayExists(x -> x LIKE '%l-%', job.labels)
        --- A re-run emits no workflow_run event until one of its jobs starts, so
        --- until then the run's row still shows the previous attempt, completed.
        AND (
            job.run_attempt > workflow.run_attempt
            OR (
                job.run_attempt = workflow.run_attempt
                AND workflow.status != 'completed'
            )
        )
        AND job.conclusion = ''
        AND (
            --- Phase 1: still in queued status
            (job.status = 'queued' AND LENGTH(job.steps) = 0)
            OR
            --- Phase 2: picked up by runner but still initializing containers.
            --- Container init is always the first 2 steps (Set up job +
            --- Initialize containers). If only those steps exist, actual
            --- work hasn't started yet. The 10 min cap guards against stale
            --- step data in ClickHouse — the job is either running ok or fails
            --- already if it has less than 2 steps after 10 minutes
            (
                job.status = 'in_progress'
                AND LENGTH(job.steps) > 0
                AND LENGTH(job.steps) <= 2
                AND job.created_at > (CURRENT_TIMESTAMP() - INTERVAL 10 MINUTE)
            )
        )
)

SELECT * FROM (
    SELECT * FROM ec2_queued_jobs
    UNION ALL
    SELECT * FROM arc_queued_jobs
)
ORDER BY
    queue_s DESC
SETTINGS allow_experimental_analyzer = 1;
