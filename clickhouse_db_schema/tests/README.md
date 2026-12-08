# Tests for the test_cost view

test_cost_mv (`ci/000005-test-cost-view.sql`, its query replaced by
`ci/000007-test-cost-pr-trigger.sql`) splits each test job's wall time among
test files two ways, occupancy and test-time ratio. These tests run its
committed SQL, 000007's `MODIFY QUERY`, on literal inputs:
`test_cost_harness.py` swaps its sources (`default.workflow_job`,
`default.workflow_run`, `ci.runs`, `ci.tests`, `ci.owners`) for literal tables
and its window for fixed dates (`rewritten_view` does the swapping for any
replacement SQL), then runs it as a SELECT on the service `migrate.py` uses
(`CLICKHOUSE_ENDPOINT`, `CLICKHOUSE_USERNAME`, `CLICKHOUSE_PASSWORD`). The
queries read no real table and write nothing, so a read-only user is enough;
without `CLICKHOUSE_ENDPOINT` the tests are skipped.

`test_cost.trigger` comes from the jobs' run (`default.workflow_run`), by
000007's rule: `push:main` for a push to `main` or `master`; `pull_request`
for a `pull_request` or `pull_request_review` run, or a push of a `ciflow/`
tag (`ciflow/<label>/<PR number>`); `other` for everything else (`schedule`,
`workflow_dispatch`, `pull_request_target`, pushes to other branches such as
`release/*`, `viable/strict` and `nightly`, and jobs whose run is missing).
000007 widens the column's `Enum8` with `pull_request` = 3 and keeps
`push:main` = 1 and `other` = 2, so rows written before it read back
unchanged; days computed before it count pull request jobs as `other` until
they are recomputed.

```
cd clickhouse_db_schema/tests
python3 -m unittest -v
```

`test_test_cost_migration.py` and `test_check_test_cost.py`'s checker tests
create databases, so they run only against a throwaway ClickHouse named by
`CLICKHOUSE_E2E_HOST` (as `aws/lambda/tests/test_clickhouse_replicator_s3_reports_e2e.py`
does), and refuse a server that is not local or has a `ci` database:

```
docker run -d --rm --name ch-e2e -p 127.0.0.1:18123:8123 \
    -e CLICKHOUSE_USER=e2e -e CLICKHOUSE_PASSWORD=e2e \
    -e CLICKHOUSE_DEFAULT_ACCESS_MANAGEMENT=1 clickhouse/clickhouse-server:26.6
cd clickhouse_db_schema/tests
CLICKHOUSE_E2E_HOST=127.0.0.1 CLICKHOUSE_E2E_PORT=18123 \
    python3 -m unittest test_test_cost_migration test_check_test_cost -v
```

`CLICKHOUSE_E2E_USER` and `CLICKHOUSE_E2E_PASSWORD` default to `e2e`.

| File | Checks |
| --- | --- |
| `test_test_cost_toy.py` | Timelines small enough for pencil and paper, each drawn in its docstring with the arithmetic: overlapping, touching and identical spans; reports with many tests; gaps inside and between reports; skipped runs; C++ modules and xdist reports; multi-file reports; clipping to the job; which jobs count; runner labels; days `ci.runs` no longer holds; triggers; owners. |
| `test_test_cost_realistic.py` | CI-sized shards (setup, serial phase, a pool of 3, stragglers, skips, C++) and one real job (`fixtures/`) against `reference.py`, a separate brute-force statement of the same definitions, to 1e-6 s per row and column. |
| `test_test_cost_migration.py` | Applies every `ci` migration through `migrate.py` to fresh databases (the view's `ci.*` and `default.*` reads renamed to them; `health_mv` and 000003's service-wide objects left out), then checks 000007: `trigger`'s three-value `Enum8`, rows written before it read back unchanged, it runs again cleanly, and a `SYSTEM REFRESH VIEW` appends each job's hours under its trigger. |
| `check_test_cost.py` | Read-only sanity checks of the filled table after a refresh or backfill: freshness, both methods' totals agree, totals match job wall time in `default.workflow_job`, row bounds, rows for test jobs without reports, executed time against `ci.runs`, owner drift, parallelism and overhead, hours by trigger against `default.workflow_run`. `python3 check_test_cost.py --days 2026-11-01:2026-11-03`. Hours by trigger use 000007's three triggers on a day whose latest computation has `pull_request` rows, else 000005's two (`pull_request` counted as `other`), so days not recomputed since 000007 pass. Days before `ci.runs`' retention floor (the day after its oldest run, and no earlier than 12 days ago) have lost their runs: the no-report and executed-time checks report them as INFO, and the totals and trigger checks require at least their test jobs' wall time; the totals check also compares each such day's total with the first copy the backfill took of it from the checked table (earliest `backed_up_at` among rows whose `source_table` is the `--table` checked) in `fortesting.test_cost_backfill_backup`, when there is one. |
| `test_check_test_cost.py` | `check_test_cost.py`'s per-day trigger rule, and the whole checker on databases built like the migration test's: a day as the view computes it, a day recomputed with two triggers, and a day past `ci.runs` retention against backups (the first copy of the checked table counts; later copies and the sandbox's do not). |
| `test_backfill_test_cost.py` | `ci/backfill_test_cost.py` (below): argument checks, report key filtering, S3 listing pages and broken listings, which failures are retried, skipped or raised, the snapshot check, each workflow's plan, the pre-write totals, days too old for S3, scratch drops that fail, and a dry run that only reads; end to end against a throwaway ClickHouse and a local mock S3, under both analyzers: an expired day with pull request only, other only and mixed workflows equal to the view's result over every report (reports the replicator could not ingest skipped), a rerun giving the same rows, both fallbacks, a small-side report S3 keeps refusing aborting the day, a `ci.test_cost` without 000007, a subtracted rest's held time capped at its occupancy, the gate and the publish refusing a concurrent computation, a publish whose outcome is unknown keeping its stage table, reports gone from S3, a retained day, the backup and its restore. |

Every test also checks the invariants: both methods add up to the counted
jobs' wall time, held time adds up to busy time (the union of spans), and no
row holds more than it is charged.

## Backfilling `pull_request` into old days (`ci/backfill_test_cost.py`)

`test_cost_mv` recomputes only `today() - 3 .. today()`, so days computed
before 000007 keep their pull request jobs under `other`.
`ci/backfill_test_cost.py` writes each `(repo, day)` once more, as one new
computation that readers then take as the day's latest, starting from
`ci.test_cost`'s latest computation of the day (the baseline):

- Days `ci.runs` still holds in full (from `check_test_cost.RETENTION_FLOOR`:
  the day after its oldest run, and no earlier than 12 days ago) are
  recomputed with 000007's query, as the view runs it.
- Older days: a workflow whose counted jobs that day are all pull request jobs,
  or all others (or none), is relabelled. A workflow with both reads back from
  S3 (`s3://gha-artifacts/torchci-reports/`, kept 90 days) the reports of the
  side with fewer jobs, loads them with the replicator's SQL, computes that
  side with 000007's query, and keeps the baseline minus that side as the
  other.
- Both sides of a workflow are recomputed from S3 instead when a report of its
  small side may postdate the baseline (uploaded later than 5 minutes before
  the baseline was computed), or when the small side holds more time than the
  baseline on any row (a report the baseline lacked). `--no-fallback` aborts
  the day instead.
- A subtracted workflow's rest has its held time capped at its occupancy:
  each side rounds its own columns, so the difference can come out 1 ms over.

Reading the reports, a failure that may pass when tried again (no ClickHouse
error code, such as a dropped connection or a proxy's 502, 503 or 429; S3
errors; timeouts; memory and concurrency limits: `TRANSIENT_ERRORS`) is
retried with backoff, and so is a listing's (throttling, timeouts, S3 server
and network errors). A report whose own content fails the replicator's SQL (an
invalid run id, a language `ci.tests` lacks: `CONTENT_ERRORS`) is skipped, as
the replicator failed on it and stored none of it. Any other failure, or one
that outlasts its retries, aborts the day with nothing written: a small side
missing a report would move its time to the other trigger without changing
the totals the gate checks. Days older than `today() - 85` are refused: S3
deletes the reports 90 days after they are written, so some may be gone.
ClickHouse itself retries an S3 that keeps failing (its server setting
`s3_retry_attempts`), past `max_execution_time`, so such a load ends as a
client timeout after 600 s, which the script then retries.

Nothing is written until the staged day passes these checks: it has rows, no
repeated keys, and no row whose held time exceeds its occupancy; the target's
latest computation is unchanged since it was read; per workflow, the
baseline's totals, within 1 ms per row on all five columns for relabelled and
subtracted workflows, and within 1 ms per row plus 1 % (`MAX_DRIFT`) for
recomputed ones (fallbacks, and every workflow of a day `ci.runs` holds):
either way on the wall time columns, only downwards on executed, skipped and
held time, so a recomputation missing reports (expired from S3, say) is
refused.

Then the target's latest computation of the day is copied to
`fortesting.test_cost_backfill_backup`, with `backed_up_at` (the new
computation's `computed_at`) and `source_table`, checked once more to be the
latest, and the day is written with one `INSERT` of one block, so readers
never see half of it. If that `INSERT` fails without a ClickHouse error code
(a timeout, a dropped connection), it may still be running or have committed:
the day is reported with the count to check and the restore, and its stage
table is kept for the `INSERT` that may still read it.

Each day of an `--execute` run prints its scratch tables,
`fortesting.backfill_test_cost_{runs,computed,stage}_<tag>`. They are dropped
after the day, also when it fails, but for a kept stage table; a drop that
fails is printed and the others go on. Drop any left over (the process killed,
a failed drop, a kept stage table once its count settles) by name:
`DROP TABLE IF EXISTS fortesting.backfill_test_cost_stage_<tag> SYNC`, and
find them with
`SELECT name FROM system.tables WHERE database = 'fortesting' AND name LIKE 'backfill_test_cost_%'`.
Never with `migrate.py drop`: it empties the whole sandbox, the backup
included; copy `fortesting.test_cost_backfill_backup` elsewhere first if the
sandbox must be emptied.

One operator runs the backfill at a time: two runs on the same day can both
pass the last check before either writes.

Run order:

1. Apply 000007 to `ci` (by hand, as `migrate.py` documents) and to the
   sandbox the backfill writes by default:
   `python3 migrate.py --folder ci apply --execute`.
2. Dry run, which writes nothing:
   `python3 ci/backfill_test_cost.py --days 2026-10-29:<today - 4>` (days from
   ClickHouse's `today() - 3` on are left to `test_cost_mv`). It covers
   every repository `ci.test_cost` has on those days, or one with
   `--repo owner/name`, and prints, per `(repo, day)`, whether `ci.runs` still
   holds it, each workflow's jobs and plan, and how many reports it would read.
3. The sandbox: the same with `--execute`, then
   `python3 tests/check_test_cost.py --days ... --table fortesting.test_cost`.
4. `ci.test_cost`: the same with `--execute --dangerously-and-irreversibly-write-ci`.
   An AI agent must never pass this flag; only a human decides that, by hand.
   `--skip-completed` skips days whose latest computation already has
   `pull_request` rows and the baseline's wall time, so an interrupted run can
   resume.
5. Deploy the HUD change (any order is safe: days without the split read "no
   PR data" in Per active PR).

Each written day prints the `INSERT` that makes the computation it replaced
the latest again. To undo the backfill of a day entirely, restore its earliest
backup, which holds the day as the view computed it:

```sql
INSERT INTO ci.test_cost (day, repo, workflow_path, test_file, test_module, environments_id,
    runner_labels, trigger, owners, executed_test_milliseconds, skipped_test_milliseconds,
    held_milliseconds, occupancy_runner_milliseconds, test_ratio_runner_milliseconds, computed_at)
SELECT day, repo, workflow_path, test_file, test_module, environments_id, runner_labels, trigger,
    owners, executed_test_milliseconds, skipped_test_milliseconds, held_milliseconds,
    occupancy_runner_milliseconds, test_ratio_runner_milliseconds, now64(3, 'UTC')
FROM fortesting.test_cost_backfill_backup
WHERE source_table = 'ci.test_cost' AND repo = 'pytorch/pytorch' AND day = toDate('2026-11-01')
    AND backed_up_at = (SELECT min(backed_up_at) FROM fortesting.test_cost_backfill_backup
        WHERE source_table = 'ci.test_cost' AND repo = 'pytorch/pytorch' AND day = toDate('2026-11-01'))
SETTINGS max_threads = 1, max_insert_threads = 1, max_insert_block_size = 1000000000,
    min_insert_block_size_rows = 1000000000, min_insert_block_size_bytes = 1000000000000
```

`test_backfill_test_cost.py`'s unit tests need no ClickHouse. Its end-to-end
tests need a throwaway server named by `CLICKHOUSE_E2E_HOST` (and `_PORT`,
`_USER`, `_PASSWORD`) whose 127.0.0.1 is this machine, such as a container on
the host network, because the test serves the reports from a local mock S3
(`CLICKHOUSE_E2E_FIXTURE_HOST` overrides the address). It creates and drops
`ci`, `fortesting`, `history` and two `default` tables, so it refuses a server
that already has them.
