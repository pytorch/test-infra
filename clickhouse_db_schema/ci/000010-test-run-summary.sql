-- noqa: disable=CP05,LT01
-- Per-run test summary from torchci reports, the ci counterpart of
-- default.test_run_summary: one row per (workflow run attempt, job, test file,
-- suite, environment, env var set). Written by pytorch's upload-test-stats.yml
-- through the S3 replicator, one batch per upload of a run attempt. Counts and
-- times follow health's definitions (000002).
--
-- Readers take each run's latest workflow_run_attempt, then that attempt's
-- latest generated_at, so only the latest upload of the latest attempt counts,
-- and read with FINAL, which collapses a batch delivered twice. A run whose
-- latest attempt has no batch yet is not measured.
CREATE TABLE test_run_summary
(
    -- The run attempt this batch summarizes.
    `workflow_run_id`           Int64,
    `workflow_run_attempt`      UInt16,
    -- Set once per batch by the uploader. A re-upload is a newer batch that
    -- wins whole; a repeated delivery of one batch has the same value.
    `generated_at`              DateTime64(3, 'UTC'),

    -- The job, = runs.github_workflow_job_id, and the attempt it ran in. A job
    -- GitHub copied into a later attempt without re-running it keeps its
    -- original id and attempt.
    `github_workflow_job_id`    Int64,
    `job_run_attempt`           UInt16,

    -- What ran and where: the keys of tests and runs.
    `repo`                      LowCardinality(String),
    -- tests.file: the launched file, test/test_ops.py, or cpp/<binary>.
    `test_file`                 LowCardinality(String),
    -- tests.suite: the innermost Python class or gtest suite.
    `suite`                     String,
    -- = runs.environments_id and runs.env_vars_id, computed by the replicator
    -- with the catalogs' own id expressions.
    `environments_id`           UInt64,
    `env_vars_id`               UInt64,

    -- Attempts grouped into runs by outcome. A run is a test's first attempt
    -- plus its retries: reruns in its process, and later processes in the job
    -- that follow one that ended failing. Failures are failed, error, crashed
    -- and timed_out.
    -- Runs whose first attempt was not skipped; skips add no run.
    `runs`                      UInt32,
    -- First attempt passed and no attempt failed.
    `passed_runs`               UInt32,
    -- At least one attempt failed.
    `failed_runs`               UInt32,
    -- Failed runs whose last attempt passed.
    `flaky_runs`                UInt32,

    -- Attempts, retries included: together these count the rows of ci.runs.
    -- Skipped; health calls this skipped_runs.
    `skipped_attempts`          UInt32,
    -- Not skipped.
    `attempts`                  UInt32,

    -- Times in ms, sums of max(0, ended_at - started_at). Total and skipped
    -- together are the time of the rows of ci.runs.
    -- Attempts not skipped, retries included: the machine time.
    `total_duration_ms`         UInt64,
    -- The first attempt of each run; retries cost total - this.
    `first_attempt_duration_ms` UInt64,
    -- The first attempt of each passed run; its mean is this / passed_runs.
    `passed_duration_ms`        UInt64,
    -- Skipped attempts.
    `skipped_duration_ms`       UInt64,

    `first_started_at`          DateTime64(3, 'UTC'),
    `last_ended_at`             DateTime64(3, 'UTC'),

    `_meta`                     Tuple(bucket String, key String),  -- noqa: CP01
    `_inserted_at`              DateTime MATERIALIZED now()
)
ENGINE = ReplacingMergeTree(generated_at)
PARTITION BY toYYYYMM(first_started_at)
ORDER BY (
    workflow_run_id,
    workflow_run_attempt,
    github_workflow_job_id,
    test_file,
    suite,
    environments_id,
    env_vars_id
)
TTL toDateTime(first_started_at) + INTERVAL 90 DAY;
