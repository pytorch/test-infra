-- Toy copies of tests.all_test_runs and its by_name MV for `run_e2e.py write` (which empties
-- them first). The MV SELECT is tests.all_test_runs_by_name_mv's with the source swapped.

CREATE TABLE IF NOT EXISTS fortesting.all_test_runs_e2e_sync AS tests.all_test_runs;
CREATE TABLE IF NOT EXISTS fortesting.all_test_runs_e2e_async AS tests.all_test_runs;
CREATE TABLE IF NOT EXISTS fortesting.all_test_runs_e2e_sync_by_name AS tests.all_test_runs_by_name;
CREATE TABLE IF NOT EXISTS fortesting.all_test_runs_e2e_async_by_name AS tests.all_test_runs_by_name;

CREATE MATERIALIZED VIEW IF NOT EXISTS fortesting.all_test_runs_e2e_sync_by_name_mv TO fortesting.all_test_runs_e2e_sync_by_name
AS SELECT file, classname, name, invoking_file, time_inserted, job_id, workflow_id, workflow_run_attempt, status, result, time, duration, line, toUInt32(length(failure)) AS failure_count, toUInt32(length(error)) AS error_count, toUInt32(length(rerun)) AS rerun_count, toUInt32(length(skipped)) AS skipped_count, failure, error, rerun FROM fortesting.all_test_runs_e2e_sync;

CREATE MATERIALIZED VIEW IF NOT EXISTS fortesting.all_test_runs_e2e_async_by_name_mv TO fortesting.all_test_runs_e2e_async_by_name
AS SELECT file, classname, name, invoking_file, time_inserted, job_id, workflow_id, workflow_run_attempt, status, result, time, duration, line, toUInt32(length(failure)) AS failure_count, toUInt32(length(error)) AS error_count, toUInt32(length(rerun)) AS rerun_count, toUInt32(length(skipped)) AS skipped_count, failure, error, rerun FROM fortesting.all_test_runs_e2e_async;

-- Cleanup: DROP TABLE IF EXISTS fortesting.all_test_runs_e2e_sync_by_name_mv,
--     fortesting.all_test_runs_e2e_async_by_name_mv, fortesting.all_test_runs_e2e_sync_by_name,
--     fortesting.all_test_runs_e2e_async_by_name, fortesting.all_test_runs_e2e_sync, fortesting.all_test_runs_e2e_async;
