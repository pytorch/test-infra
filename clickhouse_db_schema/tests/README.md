# Tests for the test_cost view

test_cost_mv (`ci/000005-test-cost-view.sql`, its query last replaced by
`ci/000009-test-cost-job-kind.sql`) splits each test job's wall time among
test files two ways, occupancy and test-time ratio. A job gets rows if it has
test reports, or if it is a test job: named `test (...)`, or declared with
`job-kind: test` (a step named exactly `torchci-job v1 kind=test`, see
`docs/job_kind.md`). These tests run its committed SQL, 000009's
`MODIFY QUERY`, on literal inputs:
`test_cost_harness.py` swaps its sources (`default.workflow_job`,
`default.workflow_run`, `ci.runs`, `ci.tests`, `ci.owners`) for literal tables
and its window for fixed dates (`rewritten_view` does the swapping for any
replacement SQL), then runs it as a SELECT on the service `migrate.py` uses
(`CLICKHOUSE_ENDPOINT`, `CLICKHOUSE_USERNAME`, `CLICKHOUSE_PASSWORD`). The
queries read no real table and write nothing, so a read-only user is enough;
without `CLICKHOUSE_ENDPOINT` the tests are skipped.

`test_cost.trigger` comes from the jobs' run (`default.workflow_run`), by
000008's rule: `push:main` for a push to `main` or `master`; `pull_request`
for a `pull_request` or `pull_request_review` run, a pull request's own runs;
`ciflow` for a push of a `ciflow/` tag (`ciflow/<label>/<PR number>`, pushed
by a pull request's ciflow labels); `other` for everything else (`schedule`,
`workflow_dispatch`, `pull_request_target`, pushes to other branches such as
`release/*`, `viable/strict` and `nightly`, and jobs whose run is missing).
000008 widens the column's `Enum8` with `pull_request` = 3 and `ciflow` = 4
and keeps `push:main` = 1 and `other` = 2, so rows written before it read back
unchanged; days computed before it count pull request and ciflow jobs as
`other` until they are recomputed.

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
| `test_test_cost_migration.py` | Applies every `ci` migration through `migrate.py` to fresh databases (the view's `ci.*` and `default.*` reads renamed to them; `health_mv` and 000003's service-wide objects left out), then checks 000008: `trigger`'s four-value `Enum8`, rows written before it read back unchanged, it runs again cleanly, and a `SYSTEM REFRESH VIEW` appends each job's hours under its trigger. |
| `check_test_cost.py` | Read-only sanity checks of the filled table after a refresh or backfill: freshness, both methods' totals agree, totals match job wall time in `default.workflow_job`, row bounds, rows for test jobs without reports, executed time against `ci.runs`, owner drift, parallelism and overhead, hours by trigger against `default.workflow_run`. `python3 check_test_cost.py --days 2026-11-01:2026-11-03`. Hours by trigger use 000008's four triggers on a day whose latest computation has `pull_request` or `ciflow` rows, else 000005's two (`pull_request` and `ciflow` both counted as `other`), so days not recomputed since 000008 pass. Days before `ci.runs`' retention floor (the day after its oldest run, and no earlier than 12 days ago) have lost their runs: the no-report and executed-time checks report them as INFO, and the totals and trigger checks require at least their test jobs' wall time. |
| `test_check_test_cost.py` | `check_test_cost.py`'s per-day trigger rule, and the whole checker on databases built like the migration test's: a day as the view computes it, a day recomputed with two triggers, and a day past `ci.runs` retention. |

Every test also checks the invariants: both methods add up to the counted
jobs' wall time, held time adds up to busy time (the union of spans), and no
row holds more than it is charged.
