-- noqa: disable=CP05,LT01
-- ci.runs days kept past its 14-day TTL, for the planned test-cost backfill.
-- Same columns, codecs, sort key and daily partitions as runs (000001), with a
-- 90-day TTL and no by_job projection. Fully expired parts are dropped, not
-- rewritten; extend with ALTER TABLE ... MODIFY TTL, which only recalculates
-- TTL info.
-- Any ALTER of runs needs the same ALTER here.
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
TTL toDateTime(started_at) + INTERVAL 90 DAY
SETTINGS index_granularity = 8192, ttl_only_drop_parts = 1,
    materialize_ttl_recalculate_only = 1;

-- Daily at 10:00 UTC, copies the day from 11 days ago. Days stop changing
-- after a day, and runs starts expiring one at day + 14 00:00 UTC, so a failed
-- copy can be redone until then (duplicates collapse under FINAL):
--   INSERT INTO runs_archive SELECT * FROM runs FINAL WHERE toDate(started_at) = '<day>'
-- Retries wait 10, 20 and 40 min, longer than the other views: a missed day
-- is not redone by the next refresh. SELECT * fails the refresh if runs gains
-- a column this table lacks. EMPTY: the first copy is at the next 10:00 UTC.
-- One insert thread, large blocks, no filesystem cache fill and the caps keep
-- the copy light on its replica.
CREATE MATERIALIZED VIEW runs_archive_mv
REFRESH EVERY 1 DAY OFFSET 10 HOUR
SETTINGS refresh_retries = 3, refresh_retry_initial_backoff_ms = 600000,
    refresh_retry_max_backoff_ms = 3600000
APPEND TO runs_archive
EMPTY
AS
SELECT *
FROM runs FINAL
WHERE toDate(started_at) = toDate(now('UTC')) - 11
SETTINGS do_not_merge_across_partitions_select_final = 1, max_threads = 4,
    max_insert_threads = 1, min_insert_block_size_rows = 8388608,
    min_insert_block_size_bytes = 1073741824,
    read_from_filesystem_cache_if_exists_otherwise_bypass_cache = 1,
    max_memory_usage = 10000000000, max_execution_time = 3600;
