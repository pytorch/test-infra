-- Rollout checks (README.md): read-only, 10 minutes from t0 (UTC), pct = deployed percent.

-- 1. Per path (a failed flush fails each push; needs system.query_log). Promote if
--    async_errors / async_pushes <= sync_errors / sync_inserts; from 25%,
--    files_per_flush >= 3; at 100%, code_252 = 0.
WITH toDateTime('2026-12-01 18:00:00') AS t0, 5 AS pct,
     query_kind = 'Insert' AND position(query, 'FORMAT JSONEachRow') > 0 AS is_async,
     query_kind = 'Insert' AND position(query, 's3(') > 0 AS is_sync,
     toUInt64OrZero(extract(query, 'test_jsons_while_running/[0-9]+/([0-9]+)/')) % 100 < pct AS sampled
SELECT countIf(is_async) AS async_pushes, countIf(is_async AND exception_code != 0) AS async_errors,
       countIf(query_kind = 'AsyncInsertFlush') AS flushes,
       round(async_pushes / nullIf(flushes, 0), 1) AS files_per_flush,
       countIf(is_sync) AS sync_inserts, countIf(is_sync AND exception_code != 0) AS sync_errors,
       countIf(exception_code = 252) AS code_252,
       async_pushes - async_errors + countIf(is_sync AND sampled AND exception_code = 0 AND written_rows > 0) AS acked
FROM clusterAllReplicas('default', system.query_log)
WHERE event_date = toDate(t0) AND event_time >= t0 AND event_time < t0 + INTERVAL 10 MINUTE
  AND type != 'QueryStart' AND has(tables, 'tests.all_test_runs')
  AND (query_kind = 'AsyncInsertFlush' OR (query_kind = 'Insert' AND is_initial_query));

-- 2. Sampled files that landed, one time_inserted per insert. Promote if landed >= 1's
--    acked, less a few at the window edges (11-27 18:00: 382 = 382), and rows_1970 = 0.
--    In 252 episodes a failed s3() insert can land part of a file (landed > acked).
WITH toDateTime('2026-12-01 18:00:00') AS t0, 5 AS pct
SELECT uniqExact(meta.key, time_inserted) AS landed,
       (SELECT count() FROM tests.all_test_runs WHERE time_inserted < '2000-01-01') AS rows_1970
FROM tests.all_test_runs
WHERE time_inserted >= t0 AND time_inserted < t0 + INTERVAL 10 MINUTE AND job_id % 100 < pct;

-- 3. Most parts in any partition of ANY table on a replica (server-wide); 252 starts at
--    3,000. Promote if no higher than before (11-27 18:00: 47-263).
WITH toDateTime('2026-12-01 18:00:00') AS t0
SELECT max(value) AS max_parts FROM clusterAllReplicas('default', system.asynchronous_metric_log)
WHERE event_date = toDate(t0) AND event_time >= t0 AND event_time < t0 + INTERVAL 10 MINUTE
  AND metric = 'MaxPartCountForPartition';
