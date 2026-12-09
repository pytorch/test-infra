-- noqa: disable=CP05,LT01
-- A copy of ci.runs days from before its 14-day TTL drops them, so the planned
-- test-cost backfill, and anything else that needs per-test history, can
-- still read them. runs_archive has the same columns, codecs, sort key and
-- daily partitions as runs (000001), with no TTL and no by_job projection.
-- Dropping the view stops the copies; the table can be kept or dropped on its
-- own.
--
-- Once a day at 10:00 UTC, a quiet hour, the view copies the two days runs
-- will drop next (today - 13 and today - 12), so each day is copied twice
-- before its rows can start expiring at day + 14 00:00 UTC. A repeated or
-- partial copy is harmless: the table keeps runs' replacement key, so
-- duplicates collapse under FINAL. There is no EMPTY clause, so the first
-- refresh runs at CREATE.
-- Reports that reach runs after the second copy are not archived.
CREATE TABLE runs_archive
(
    id                     UUID CODEC(NONE),
    tests_id               UInt64 CODEC(ZSTD(1)),
    environments_id        UInt64 CODEC(ZSTD(1)),
    env_vars_id            UInt64 CODEC(ZSTD(1)),
    github_workflow_job_id Int64 CODEC(Delta(8), ZSTD(1)),
    report_uuid            UUID CODEC(ZSTD(1)),
    rerun_number           UInt16,
    outcome                Enum8(
        'unknown' = 0, 'passed' = 1, 'failed' = 2, 'error' = 3, 'skipped' = 4,
        'xfailed' = 5, 'xpassed' = 6, 'crashed' = 7, 'timed_out' = 8
    ) DEFAULT 'unknown',
    outcome_summary        String CODEC(ZSTD(1)),
    started_at             DateTime64(3, 'UTC') CODEC(Delta(8), ZSTD(1)),
    ended_at               DateTime64(3, 'UTC') CODEC(Delta(8), ZSTD(1))
)
ENGINE = ReplacingMergeTree
PARTITION BY toDate(started_at)
PRIMARY KEY (tests_id, environments_id, env_vars_id, started_at)
ORDER BY (tests_id, environments_id, env_vars_id, started_at, github_workflow_job_id, rerun_number)
SETTINGS index_granularity = 8192;

-- One insert thread and large insert blocks keep its memory low and its parts
-- few enough for merges to fold quickly; nothing waits on it. The filesystem
-- cache is bypassed so old days do not push recent ones out. The memory and
-- time caps sit well above a normal copy, so a runaway refresh fails and
-- retries instead of crowding its replica.
CREATE MATERIALIZED VIEW runs_archive_mv
REFRESH EVERY 1 DAY OFFSET 10 HOUR
SETTINGS refresh_retries = 3, refresh_retry_initial_backoff_ms = 30000,
    refresh_retry_max_backoff_ms = 300000
APPEND TO runs_archive
AS
SELECT
    id, tests_id, environments_id, env_vars_id, github_workflow_job_id,
    report_uuid, rerun_number, outcome, outcome_summary, started_at, ended_at
FROM ci.runs FINAL
WHERE toDate(started_at) BETWEEN today() - 13 AND today() - 12
SETTINGS do_not_merge_across_partitions_select_final = 1, max_threads = 4,
    max_insert_threads = 1, min_insert_block_size_rows = 8388608,
    min_insert_block_size_bytes = 1073741824,
    read_from_filesystem_cache_if_exists_otherwise_bypass_cache = 1,
    max_memory_usage = 10000000000, max_execution_time = 3600;
