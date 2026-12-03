# E2E checks for async `tests.all_test_runs` inserts

Verification tooling for the async path in `../lambda_function.py`; its PR explains the
change. Not deployed: the Makefile zips only `packages/` and `lambda_function.py`.

```bash
cd aws/lambda/clickhouse-replicator-s3/e2e
python3 -m venv .venv && .venv/bin/pip install clickhouse-connect==0.8.14
export CLICKHOUSE_ENDPOINT=<host> CLICKHOUSE_USERNAME=<user> CLICKHOUSE_PASSWORD=<password>
export CLICKHOUSE_PORT=8443  # optional; default 8443
```

Both modes pick up to `--per-category` keys (default 6) per kind of file (rerun, failure,
error, skipped, big, plain) inserted in `--since` + `--minutes` (1-60, default 10).

## parity: read-only

Runs the lambda's `all_test_runs_rows` (GET + normalize) on each key and compares the
rows, minus `time_inserted`, with the first insert in the hour after the object's
Last-Modified. Floats go through ClickHouse's text parse, which is not correctly rounded
(`toFloat32('1.274')` is 1.2739999); rounding in Python gives 3 of 23 false mismatches.
PASS needs 0 mismatches and a match; `fallback` (the lambda would take s3()) and
`changed` (no such insert) don't fail it.

```
$ .venv/bin/python run_e2e.py parity --since '2026-11-25 19:00:00' --per-category 4
parity: 23 keys, 2026-11-25 19:00:00 +10 min
big      4 match
...
PASS: 23 match, 0 fallback, 0 changed, 0 mismatch
```

## write: toy tables, needs a write login

Needs CREATE, INSERT, TRUNCATE on `fortesting`, SELECT on `tests.all_test_runs`, the S3
table function, and optionally `system.query_log`. Run `toy_tables.sql`, then `write`: it
empties the toy tables and writes each key with today's `insert_all_test_runs_from_s3`
into `_sync` and with `handle_test_run_s3_small` at 100% into `_async`, 32 at a time so
pushes share flushes. Failures are collected locally, never sent to `errors.gen_errors`.
From a local ClickHouse 26.4 dry run:

```
$ .venv/bin/python run_e2e.py write --since "$(date -u -v-30M '+%F %T')" --minutes 30
write: 36 keys, 2026-11-29 01:30:00 +30 min
ok   no insert failures
ok   async path used: 35 of 36 keys pushed
ok   per-key row counts equal: 0 / 0 keys differ
ok   fortesting.all_test_runs_e2e_async == fortesting.all_test_runs_e2e_sync (EXCEPT both ways): 0 / 0 row groups differ, 19255 rows
ok   fortesting.all_test_runs_e2e_async_by_name == fortesting.all_test_runs_e2e_sync_by_name (EXCEPT both ways): 0 / 0 row groups differ, 19255 rows
ok   fortesting.all_test_runs_e2e_sync time_inserted now (UTC): 0 rows outside
ok   fortesting.all_test_runs_e2e_async time_inserted now (UTC): 0 rows outside
ok   files per flush >= 2: 35 pushes / 2 flushes, 1 hosts, 0 errors
PASS
```

Without `query_log` it prints that query for a monitoring user and ends
`PASS (files per flush unverified)`. Drop the toy tables afterwards (end of
`toy_tables.sql`). The lambda PR merges after a PASS on Cloud.

## Rollout

Raise `ALL_TEST_RUNS_ASYNC_PERCENT` 5 -> 25 -> 100, one PR each, holding each step
through a weekday US peak (~17:00-22:00 UTC). Promote only if, over a few peak windows,
every condition in `rollout_checks.sql` holds and the Lambda has no `Task timed out` or
`Runtime.OutOfMemory`, `max(@maxMemoryUsed)` < 100 MiB of 128, and `Errors`, `Throttles`
and `AsyncEventAge` no worse than a pre-change weekday. Otherwise set the percent to 0.

Rollback: a PR setting the percent to 0 (or a revert) auto-deploys; both paths write
identical rows. Don't set the env var by CLI: `--environment` replaces every variable.
