# Artifact identity migration

The collector and API distinguish publication sources and artifact variants. The
replacement key also includes RC so observations for two RCs in one run remain separate.
Adding only a variant column leaves the old replacement key able to collapse these rows.

**Merge prerequisite for PR #9650:** a ClickHouse operator must apply
`migrate_identity.sql` in production **before the PR is merged**. Merging deploys the
updated API and enables daily collector writes; both require the migrated table.
This SQL is prepared for manual application; the collector does not apply schema changes.

1. Pause artifact collector writes.
2. Execute the column addition, migration-table creation and copy statements.
3. Verify the copied rows, latest observations and normalized variants. Historical
   libtorch and Docker variants are recovered from their evidence URLs when available.
4. Execute the final `EXCHANGE TABLES` statement.
5. Verify the reader's SELECT grant and the collector's INSERT grant, deploy the updated
   reader/writer, and resume scans.

The exchange retains the old table as `release_artifact_observation_identity_migration`.
No table is dropped. Do not rerun the entire script after exchanging tables. A fresh
installation uses `schema.sql` directly.

Existing artifact pagination tokens use the previous identity shape. Refresh from the
first page after deploying the API; old cursor URLs will be rejected.

The migration and identity reads were smoke-tested with sample data on local ClickHouse
25.8 using ReplacingMergeTree. The production SharedReplacingMergeTree migration and
production query performance require verification against the deployed database.
