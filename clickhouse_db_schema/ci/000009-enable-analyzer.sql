-- noqa: disable=CP05,LT01
-- Switch our users to ClickHouse's new query analyzer (ClickHouse Support
-- cases 00056606 / 00059095). The service's `default` profile pins
-- compatibility = 24.2, which turns the analyzer off; that profile is managed
-- by ClickHouse Cloud and cannot be altered, so the setting goes on each user.
-- A user-level setting overrides the value compatibility implies.
--
-- ADD SETTINGS keeps each user's existing settings and profiles (hud_user's
-- hud_limited, iz2_readonly's limits, ...); plain SETTINGS would replace them.
-- IF EXISTS skips a user that has been dropped.
--
-- Effects: FINAL on a joined table, which the old analyzer ignored, is now
-- honoured, so queries like `... JOIN workflow_run AS workflow FINAL` stop
-- returning duplicate rows. Refreshable views run with their definer's
-- settings, so the two console users below are listed for the views they
-- define (materialized_views.queued_runners_mv and workflow_jobs_on_main_mv,
-- fortesting.test_cost_mv_v2); ci.health_mv, ci.test_cost_mv and
-- ci.runs_archive_mv follow hud_user_write.
--
-- Not listed: ClickHouse-internal users, other SQL console users and query
-- endpoints (ClickHouse switches those with the service), and
-- agent_sandbox_mcp (its settings live in pytorch/ci-infra clickhouse/).
--
-- Users are server-wide, not part of the ci database, so a sandbox run of
-- this file switches them for real without recording it in ci's ledger.
-- Applying needs the ALTER USER privilege.
-- Rollback, as a new migration:
--   ALTER USER IF EXISTS <same list> DROP SETTINGS enable_analyzer;

ALTER USER IF EXISTS
    default,
    hud_user,
    hud_user_write,
    hud_ci_user,
    hud_amd_user,
    grafana_read_only,
    pytorch_read_only,
    revert_lambda,
    oss_ci_job_queue_time_lambda,
    oss_ci_cur_lambda,
    update_viable_strict,
    queue_times_24h_stats,
    insert_into_misc_runner_cost,
    infra_metrics_insert,
    insert_health_definer,
    benchmark_regression_summary_report,
    torchci_claude_monitoring,
    analysis_atalman,
    atr_e2e_tmp,
    dev_local,
    iz2_readonly,
    `sql-console:huydo@meta.com`,
    `sql-console:georgehong@meta.com`
ADD SETTINGS enable_analyzer = 1;
