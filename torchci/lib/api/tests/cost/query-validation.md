# Cost SQL validation

What `GET /api/tests/cost` costs the database, and evidence that its
runner-hours are the jobs' wall time. Measured 2026-11-04 against production
ClickHouse 26.6.1 through a read-only database user, while the rollup
`fortesting.test_cost` held 2026-11-01 to 11-04. Server figures are from
`system.query_log` (`clusterAllReplicas`), matched on a `log_comment` per run;
CPU is user plus system time. Every run was warm.

## The runner-hours query

`runnerHoursQuery()` over 2026-11-01 to 11-03 (3 days), 3,617 rows, 168,921
runner-hours, four runs alternating with the previous version of the query:

| Version                                                            | Server time | CPU-s | Rows read | Peak memory |
| ------------------------------------------------------------------ | ----------- | ----- | --------- | ----------- |
| Latest day by `max(computed_at) OVER (PARTITION BY day)` (shipped) | 0.31 s      | 0.34  | 0.46 M    | 65 MiB      |
| Latest day by `(day, computed_at) IN (…)`                          | 0.34 s      | 0.27  | 0.92 M    | 29 MiB      |

The shipped form reads `test_cost` once per reference of `latest` (two:
`label_machines` and `test_rows`) instead of twice each; the difference in
time is within noise. Both filter on the table's sort-key prefix, `(repo,
day)`. Client wall time, network and JSON included, was 1.0–1.2 s for 1 day
and 1.1–1.3 s for 7 days (which held 3). At about 0.3 CPU-seconds the query is
far below the heavy workload's bar ([Heavy
queries](../../../app/api/README.md#heavy-queries)), so it runs without it.
`coverageQuery()` takes about 0.3 s of client wall time.

Rolled up to (owner, workflow, runner label), the shipped query's rows equal
the previous version's exactly on these days (2,205 groups, 0 differing), and
no runner label's estimated machine changed: summing a label's reporting hours
by machine rather than by environment (one machine spans many environments)
changes nothing here, but picks the right machine where one machine's
environments together outweigh another machine's single environment.

## Totals against `workflow_job`

`test_cost` is checked against test jobs' wall time in `default.workflow_job`
(latest version of each job, the rollup's job rules, workflow path from
`default.workflow_run`) by day and workflow path, computed at 03:30 UTC on
2026-11-04:

| Day   | Workflow paths | Within rounding | Table      | `workflow_job` |
| ----- | -------------- | --------------- | ---------- | -------------- |
| 11-01 | 50             | 50              | 22,154.2 h | 22,154.2 h     |
| 11-02 | 51             | 51              | 54,971.9 h | 54,971.9 h     |
| 11-03 | 52             | 50              | 91,794.9 h | 91,807.8 h     |

Rounding is 0.5 ms per stored row. The two 11-03 paths that differ are fully
explained: two XPU nightly jobs that finished after the computation (42,805 s)
and one pull job whose row reached `workflow_job` after it (3,793 s). The next
refresh picks both up.

## Against HUD's cost analysis

HUD's cost analysis page (`duration_job_per_workflow_name`) reads
`misc.runner_cost`, which a lambda fills from `workflow_job` by the day jobs
completed, for jobs whose first runner label is in its price map. Over
2026-11-01 to 11-03, test jobs only (job names matching `test (`, builds
excluded):

| Workflow   | HUD (test jobs) | `test_cost` | Difference |
| ---------- | --------------- | ----------- | ---------- |
| pull       | 80,406 h        | 80,310 h    | 0.1%       |
| trunk      | 49,726 h        | 50,344 h    | −1.2%      |
| inductor   | 22,908 h        | 22,740 h    | 0.7%       |
| slow       | 3,164 h         | 3,260 h     | −2.9%      |
| rocm-mi300 | 1,934 h         | 2,016 h     | −4.1%      |
| xpu        | 65 h            | 3,702 h     | not priced |
| All        | 164,714 h       | 168,921 h   | −2.5%      |

XPU accounts for 3,637 of the 4,207 hours of difference: `linux.idc.xpu` is
not in the lambda's price map. Bucketed the same way (by completion day),
HUD's daily test hours are 1.3–1.9% below `workflow_job`'s, the price map's
coverage again. Single days differ more than the window (11-02: 49,757 h
against 54,972 h) because HUD buckets jobs by the day they completed and
`test_cost` by the day they started. HUD names workflows by display name
(`inductor-perf-nightly-h100`), the page by file name
(`inductor-perf-test-nightly-h100`); the workflows only one side names hold
1,730 and 1,692 hours.

## The move to `ci.test_cost`

Measured 2026-11-05/06 through `hud_user` (`readonly=2`, `max_threads=8`,
`max_memory_usage=8e9`, `max_execution_time`), server figures from
`X-ClickHouse-Summary`, alternating runs. `ci.test_cost` (000004/000005)
adds the `trigger` column; it holds 2026-10-29 on, a day after
`fortesting.test_cost` began. Every whole day both hold sums to the same
runner-hours, each day as last computed:

| Day   | `ci.test_cost` | of it `push:main` | `fortesting.test_cost` |
| ----- | -------------- | ----------------- | ---------------------- |
| 10-29 | 87,853.5 h     | 16,487.4 h (19%)  | 87,853.5 h             |
| 10-30 | 78,904.9 h     | 19,421.8 h (25%)  | 78,904.9 h             |
| 10-31 | 34,410.4 h     | 8,400.1 h (24%)   | 34,410.4 h             |
| 11-01 | 22,154.2 h     | 5,831.6 h (26%)   | 22,154.2 h             |
| 11-02 | 54,971.9 h     | 11,072.9 h (20%)  | 54,971.9 h             |
| 11-03 | 91,880.0 h     | 17,986.9 h (20%)  | 91,880.0 h             |
| 11-04 | 76,866.2 h     | 14,131.0 h (18%)  | 76,866.2 h             |

Every query sums both triggers into its runner-hours, so the move changes
no figure; `test/api/tests/cost/query.test.ts` keeps the SQL on the ci
table's columns.

## The trend and what changed

`trendQuery` and `trendDailyQuery` carry the runner-hours of pushes to
main beside the whole (`sumIf(…, trigger = 'push:main')`), for
cost per commit. Over 10-29..11-04:

- The trend's rows are those of the query before the change (8,329 rows,
  447,041.09 h, no row differs); its push:main hours by day are the
  table's above. Server time 0.53 s against 0.54 s (median of 6, within
  noise).
- The daily totals fold rows outside the workflow scope into one 0 h row a
  day (`label` ''), so a day with data is a day the rollup holds, not a day
  the scope ran: for `periodic`, the same 74 cells and 4,101.86 h, plus 7
  zero rows.

The daily totals (`trendDailyQuery`, and the pushes over the same days)
start at the earliest of January 1 of yesterday's year, the first period
and `PRESET_LOOKBACK_DAYS` (92) days back (`trendWindow`), so in January
they still hold every day the presets reach into December and before. The
SQL is unchanged; only its range grows, and only from January 2 to about
April 2. Measured 2026-12-03 through `hud_user`, `max_threads` 1, both of
its scans counted:

| Days read                         | Rows read | Bytes read | Server |
| --------------------------------- | --------- | ---------- | ------ |
| Oct 29 – Dec 2 (35)               | 6.33 M    | 109 MB     | 0.32 s |
| Oct 29 – Nov 11 (14, a month old) | 1.77 M    | 36 MB      | 0.12 s |
| Nov 19 – Dec 2 (14, recent)       | 3.80 M    | 57 MB      | 0.17 s |

Days a month or more old read about 126 K rows each, so the longest
January range, Day 14's 57 extra days (Jan 2 – Feb 4), reads about 7.2 M
rows more, and Day 42's 43 extra days about 5.4 M, fewer each day after
and none from about April 3: less than the year to date the same query
reads from then on (about 43 M rows by December). The pushes read every
row of `default.push` whatever the range (Pushes to main, below).

## Pushes to main

Pushes per day come from `default.push`: distinct head commits pushed to
`main` (or `master`), by the head commit's timestamp, which for a merge is
when it landed. They equal the distinct `head_sha` of push:main runs in
`workflow_run` on every day checked (10-29..11-04: 70, 76, 33, 23, 48, 69,
58). Read for a year (309 days, 14,518 pushes, the same in every form):

| Form                                                         | Rows read | Bytes read | Memory  |
| ------------------------------------------------------------ | --------- | ---------- | ------- |
| `head_commit.'timestamp'`, `repository.'full_name'` (prunes) | 0.69 M    | 2.8 GB     | 1.8 GiB |
| `repository.full_name`, `head_commit.'timestamp'` (prunes)   | 0.69 M    | 2.8 GB     | 540 MiB |
| `repository.full_name`, `head_commit.timestamp` (shipped)    | 2.65 M    | 138 MB     | 160 MiB |

The quoted form prunes by the sort key but reads whole tuples; the
subcolumns read every row of three small columns, about a second.

## Days still filling

The view recomputes the last days every 3 hours from 00:30 UTC, so the day
just ended is first whole after midnight. Of the test jobs that started on
11-02 and 11-03, the wall time of those finishing after 00:30 the next day
was 4.9% and 2.2%; after 03:30, 0.18% and 0.09%; after 06:30, 0.03%. A day
last computed before 03:00 the next day (`FILLING_HOURS`, 27 hours after it
began) is filling: the trend lists it, fades its bar, keeps it out of the
presets and says it reads low.

## Scope, series, coverage, coverage/jobs, cases

Measured 2026-11-19/20 through `hud_user` (`readonly=2`, 8 GB, `max_execution_time` 120,
the database's old analyzer), server figures from `FORMAT JSON` statistics, `max_threads` 1
(the CPU-seconds proxy) and 4, alternating runs, medians of 3. `ci.test_cost` held
pytorch/pytorch from 2026-10-29 (22 days), so the 28v28 and 365-day cases read the same
rows as 21 days: **re-measure once the rollup holds 90 days or more.**

### One builder for `/scope` and `/series` (`scopeQuery` in `scope.ts`)

Rows: each day as last computed (`latestDayRows`), the workflow scope, summed first by
side and piece (or day), then joined to machines and owners. Machine = the environment's,
else the runner label's machine that ISO week (`weekLabelMachines`: argMax over the
reporting rows of the whole weeks that touch the days, so any window over a week agrees),
else Unknown machine. The baseline is the straightforward form: every key
(side|day, piece, week, file, environment, label, workflow) pre-grouped, owners joined and
ARRAY JOINed first, then both machine joins, pill filters last. The shipped form keeps only
the keys the scope needs (no owner join without an owner pill or `by=o`, no machine joins
without a machine pill or `by=m`) and joins machines before owners. Same rows on every
case (0 differing; the baseline's 2 extra series rows hold 0 h):

| Query                            | Days              | Shipped 1 thr / 4 thr (ms)            | Baseline 1 / 4 (ms) | Rows read (shipped / base) | DB rows out |
| -------------------------------- | ----------------- | ------------------------------------- | ------------------- | -------------------------- | ----------- |
| scope by=o root                  | 7v7               | 383 / 261                             | 1,039 / 504         | 3.89 M / 8.72 M            | 4,700       |
| scope by=o root                  | 28v28             | 487 / 334                             | 1,205 / 613         | 4.76 M / 10.08 M           | 5,886       |
| scope by=o root                  | 365v365           | 483 / 352                             | 1,163 / 569         | 4.76 M / 10.08 M           | 5,886       |
| scope by=m at o:inductor         | 7v7               | 907 / 464                             | 998 / 566           | 8.72 M / 8.72 M            | 155         |
| scope by=m at o:inductor         | 28v28             | 1,005 / 527                           | 1,229 / 597         | 10.08 M                    | 191         |
| scope by=m at o:inductor         | 365v365           | 1,056 / 509                           | 1,218 / 556         | 10.08 M                    | 191         |
| scope by=f at inductor × avx512  | 7v7               | 873 / 431                             | 1,013 / 550         | 8.72 M                     | 1,902       |
| scope by=f at inductor × avx512  | 28v28             | 1,044 / 508                           | 1,241 / 618         | 10.08 M                    | 2,323       |
| scope by=f at inductor × avx512  | 365v365           | 1,032 / 524                           | 1,248 / 570         | 10.08 M                    | 2,323       |
| scope by=m root                  | 7v7 / 28v28 / 365 | 518 / 408, 653 / 398, 699 / 309       | —                   | 8.72–10.07 M               | 241–297     |
| series by=o root                 | 14 d              | 520 / 310                             | 1,290 / 718         | 3.89 M / 8.72 M            | 15,894      |
| series by=o root                 | 56 d              | 722 / 388                             | 2,218 / 756         | 4.76 M / 10.08 M           | 23,995      |
| series by=o root                 | 365 d             | 733 / 489                             | 2,151 / 775         | 4.76 M / 10.08 M           | 23,995      |
| series by=m at o:inductor        | 14 / 56 / 365 d   | 1,171 / 421, 1,556 / 623, 1,460 / 591 | —                   | 8.72–10.08 M               | 519–779     |
| series by=f at inductor × avx512 | 14 d              | 940 / 448                             | 1,278 / 567         | 8.72 M                     | 6,359       |
| series by=f at inductor × avx512 | 56 d              | 1,390 / 595                           | 1,829 / 741         | 10.08 M                    | 9,481       |
| series by=f at inductor × avx512 | 365 d             | 1,325 / 588                           | 1,983 / 700         | 10.08 M                    | 9,481       |
| days + pushes (`scopeDaysQuery`) | 7v7 / 28v28 / 365 | 1,164 / 315, 958 / 272, 1,257 / 331   | —                   | 4.7–5.1 M                  | 14–21       |

EXPLAIN (`indexes = 1`): test_cost prunes on `(repo, day)` to 239 of 308 granules (the table
is 332 granules in all); the label machines read the whole weeks (297 of 308). The pushes
read `default.push` by subcolumns, a full read of three small columns as the trend's pushes
do (3,926 granules, about a second on one thread). Nothing reaches a CPU-second and a half
on one thread: not heavy.

Answers through the dev server (bytes as JSON, wall time warm): scope by=o root 120 KB 0.4 s
(7v7), 150 KB (28v28 and 365); by=f pair 62–70 KB 0.5–0.7 s; by=m at inductor 7.7 KB 0.5 s;
by=lane at one file 5.6 KB 0.5 s; series by=o root 364 KB (14 d), 555 KB (56 d and 365 d)
0.3–1.2 s; by=m at inductor 14–20 KB; by=f pair 34–49 KB (30 files + rest). A year of days
at today's ~1,100 owner × label cells a day would be about 400 K series cells (~10 MB) at
the root; the page reads `/trend` there.

### Baseline equivalence (live, absolute dates)

- `/trend` without `periods`: the SQL `/trend`, `/changes` and `/cost` send is
  identical to main's builders before this change (compared in jest), and `periods=42`
  returns the same periods and cells as no `periods`. `periods=366` returns 366 periods (2025-11-19..2026-11-19, 650 KB, 0.55 s);
  `periods=401` is a 400.
- `/scope?by=o&a=2026-11-05..2026-11-11&b=2026-11-12..2026-11-18`: A 50,708.9 and B 43,869.0
  h a day, equal to `/changes` (every owner) to 0.0000%.
- inductor: its root row (14,426.74 → 11,795.25 h a day) equals the sum of its machines;
  inductor × Linux x86_64 avx512 (7,210.80 → 4,842.36) equals the sum of its 154 files;
  test_flex_attention.py's file row (1,986.824 → 743.944 h) equals the sum of its 8 lanes.
- `/series?trail=&by=o` over 2026-10-09..2026-11-19 equals `/trend?rollup=day` cell by cell
  (25,212 owner × label × day cells, 0 differing, max |diff| 0); days, pushes and filling
  equal the trend's.
- `/series` by=m at `o:inductor` over 2026-11-12..18 equals `/scope` by=m at `o:inductor`
  side B (41 machine × label keys, max |diff| 0.0002 h: per-piece against per-day rounding).
- `m:Linux x86_64 avx2`: `/scope` by=o 62.45 → 62.70 h; `/series` 133.24 h over 21 days.

### `/coverage` and `/coverage/jobs`

`coverageTestsQuery` arrayJoins each latest row into its segment (running = held,
setup_idle = occupancy − held, never below 0, as UInt64; no_reports; out_of_scope);
`coverageOwnedQuery` sums the scope's hours with reports and those of owned files. Over
B = 2026-11-12..18: running 172,204, setup and idle 84,581, no reports 50,299 h; Σ =
307,083.0 h = `/changes` B to 0.0000%; owned 97.4% of 256,785 h with reports. Server
0.10–0.47 s on one thread for 7 to 365 days: not heavy.

`coverageJobsQuery` applies test_cost_mv's job rules (latest version by `_inserted_at`,
completed, not skipped, on a runner, started ≥ created, 0–86,400 s) to jobs picked through
`materialized_views.workflow_job_by_started_at` (EXPLAIN: 743 of 33,550 granules of
workflow_job), grouped by day, repository and label (the browser's segments are folded in
Node). B slice of the 14-day window: org 458,405 h in 21 repos, pytorch/pytorch 368,707,
other repos 89,698; repo − tests = 61,624 h, never negative on any (day, label) pair. Shares:
other repos 19.6%, builds/lint/other 13.4%, no reports 11.0%, setup and idle 18.5%, running
37.6%; the page = 67.0%.

| Window  | 4 threads (3 runs)   | 1 thread | Rows read | Bytes read |
| ------- | -------------------- | -------- | --------- | ---------- |
| 7 days  | 2.42 / 2.30 / 2.36 s | 3.53 s   | 7.6 M     | 430 MB     |
| 14 days | 5.09 / 4.92 / 5.96 s | 9.20 s   | 15.3 M    | 872 MB     |
| 28 days | 9.49 / 9.55 / 9.32 s | 14.14 s  | 30.5 M    | 1.72 GB    |

14 days stays under 10 s at 4 threads, so `JOBS_WINDOW_DAYS` stays 14. Tagged heavy: the
endpoint accepts 28 days (14 server seconds on one thread) and finishes well inside 60 s at 4 threads.
Two rewrites were tried against the shipped form, alternating, same 3,468 rows each:
argMax per id instead of `ORDER BY _inserted_at DESC LIMIT 1 BY id` (4.34 / 4.07 / 4.66 s vs
5.10 / 4.73 / 4.57 s), and argMax plus a URL-prefix filter before the dedup, the repository
extracted once per job (4.61 / 6.55 / 4.75 s vs 4.80 / 4.87 / 4.94 s). Neither beats
run-to-run noise, so the form that mirrors test_cost_mv stays.

### The cases gate

`ci.runs` is sorted by `(tests_id, environments_id, …)` and partitioned by day. A file's
tests are hashes spread over every part, so the scan reads every granule holding one of
them in each covered day's parts, whatever the environments: EXPLAIN ESTIMATE gives the
same 1,119,024,178 rows for test_flex_attention.py on Linux x86_64 avx512 (10 environments)
and on NVIDIA H100 (1). **One environment costs as much as all of them** ("Try one
environment" saves nothing); fewer days do (B alone reads 0.48× of 13 days). Rows read
(EXPLAIN ESTIMATE = the scan's rows read) against the file's distinct tests in `ci.tests`,
13 covered days (2026-11-06..18):

| File                                                          | Tests       | Rows (estimate) | Model        | Scan at 4 threads                  |
| ------------------------------------------------------------- | ----------- | --------------- | ------------ | ---------------------------------- |
| test/test_futures.py                                          | 23          | 19 M            | 34 M         | —                                  |
| test/inductor/test_foreach.py                                 | 682         | 355 M           | 359 M        | —                                  |
| test/test_dlpack.py                                           | 1,016       | 465 M           | 475 M        | —                                  |
| test/nn/test_pooling.py                                       | 1,268       | 543 M           | 555 M        | —                                  |
| test/inductor/test_cpu_repro.py (avx512)                      | 1,325       | 575 M           | 572 M        | **19.8 s** (576 M read, 34 ns/row) |
| test/test_ops_jit.py                                          | 2,307       | 847 M           | 843 M        | —                                  |
| test/inductor/test_flex_attention.py (avx512)                 | 3,437       | 1.12 G          | 1.12 G       | **27.7 s** (H100: 19.3 s)          |
| test/test_fx.py                                               | 3,897       | 1.26 G          | 1.22 G       | —                                  |
| test/functorch/test_aotdispatch.py                            | 5,066       | 1.53 G          | 1.46 G       | —                                  |
| test/functorch/test_vmap.py                                   | 7,636       | 1.99 G          | 1.95 G       | —                                  |
| test/inductor/test_torchinductor.py (avx512)                  | 9,265       | 2.27 G          | 2.24 G       | **58.9 s** (26 ns/row)             |
| test/inductor/test_torchinductor_dynamic_shapes.py            | 11,367      | 2.55 G          | 2.57 G       | —                                  |
| test/test_ops_gradients.py / test_sparse.py / test_modules.py | 13.1–13.5 K | 2.88–2.95 G     | 2.85–2.90 G  | —                                  |
| test/test_decomp.py (avx512)                                  | 36,405      | 5.10 G          | 5.82 G       | not run (> 120 s predicted)        |
| test/test_ops.py (avx512, L4, A10G)                           | 188,568     | 9.52 G          | 10.9 G (cap) | **A10G: timed out at 120 s**       |

Model (`CASES_GATE`): rows = days × min(835 M, 44 M × (tests / 1,325)^0.7), within 5% of
every estimate above 600 tests and conservative below; seconds = 1 + rows × 34 ns (the
slowest rate measured). The gate passes a scan predicted at 45 s or less: test_cpu_repro
(20 s predicted, 19.8 measured) and test_flex_attention (39 s, 27.7) pass; test_torchinductor
(77 s predicted, 58.9 measured) is too big over 13 days and passes for B alone (42 s);
test_decomp and test_ops are too big for any week (test_ops passes for one day). Every scan
measured under 45 s passes. The gate itself (`casesGateQuery`: the file's lanes from
test_cost, its distinct tests from ci.tests) runs 0.08–0.31 s at 4 threads and reads no
runs. Live: test_ops.py × avx512 answers too_big in 0.73 s; test_cpu_repro.py × avx512
answers ok in 16.2 s (17 configurations, 400 cell rows of 8,696 cells).

The scan (`casesScanQuery`) names the runs once, explicit columns, `GROUP BY GROUPING SETS
((side, tests_id, environments_id, env_vars_id), (side, environments_id, env_vars_id))`,
then window functions rank cells by |B a day − A a day| and by B. It runs in the heavy
workload. It reads the runs without `FINAL`, as the commit summary's counts do: for 40 of test_cpu_repro.py's tests over 2026-11-12..18, 226,816 rows held 226,816 distinct sort keys (no duplicates waiting for a merge). A two-pass alternative (find the jobs from a few tests, then read the file's
tests through the `by_job` projection) was considered and not built: a job's tests are
hashes interleaved across files, so the projection would read whole jobs. The lossless fix
is a daily test-case rollup or `env_vars_id` in test_cost.

### `/owners` (`ownersQuery` in `owners.ts`)

The owner bars' rows: `GET /api/tests/cost`'s rows (owner, workflow, machine, machine
source, label) for any `from..to` and workflow scope, by day with `piece=day`. Live on
2026-11-24 against pytorch/pytorch (the rollup holds 2026-10-29..11-24), every query
through the read-only datasource with `max_threads=8`, literal parameters.

**Baseline** (validation only, never shipped): `runnerHoursQuery()` with only the
functional changes. The `latest` window reads `day BETWEEN from AND to`, and the scope
filters its latest rows (after each day's latest computation, which stays over every
row); `label_machines` becomes `ENV_MACHINES` + `weekLabelMachines(WEEKS.days)`, joined on
`toMonday(t.day)` and the label; `file` is folded away; `toString(t.day) AS day_utc` is
added for `piece=day`. The shipped query sums by (day), week, file, environment, label and
workflow first, as `scopeQuery` does, picks each day's computation with `latestDayRows`,
then joins machines and owners.

Equivalence, FULL OUTER JOIN of baseline and shipped on (owner, workflow, machine,
machine_source, label[, day_utc]):

| Case | Range             | Workflows   | Piece | Keys   | One side only | > 1e-6 h | max \|diff\| | Hours        |
| ---- | ----------------- | ----------- | ----- | ------ | ------------- | -------- | ------------ | ------------ |
| E1   | 2026-11-17..11-23 | all         | —     | 2,756  | 0             | 0        | 2.5e-11      | 303,768.52   |
| E2   | 2026-11-17..11-23 | all         | day   | 15,031 | 0             | 0        | 6.4e-12      | 303,768.52   |
| E3   | 2026-10-27..11-23 | all         | —     | 3,113  | 0             | 0        | 7.3e-11      | 1,288,430.27 |
| E4   | 2026-10-27..11-23 | pull, trunk | day   | 24,635 | 0             | 0        | 6.4e-12      | 990,383.70   |
| E5   | 2026-11-23        | all         | —     | 2,088  | 0             | 0        | 4.5e-12      | 43,527.62    |

- Anchor A1: the baseline with only the days changed (window label machines, no scope)
  over 2026-11-17..23 equals `runnerHoursQuery()` at 2026-11-17 00:00 .. 2026-11-24 00:00
  folded over file: 2,756 keys, 0 differing, max 6.4e-12 h, 303,768.52 h both (the
  window's answer).
- Split: `piece=day` summed over days equals the unsplit rows: E1 2,756 keys, E3 3,113, 0
  differing (max 1.5e-11 h).
- Against the drill: the shipped query's owner and machine totals (`''` as Unknown
  machine) against `scopeQuery("sides", [], "o" | "m")` side B on the same B. 7 days, every
  workflow: 70 owners (max |diff| 0.0007 h), 23 machines (0.0001); pull + trunk: 70
  owners (0.0003), 12 machines (0.0001). 28 days, every workflow: 71 owners (0.0016), 23
  machines (0.0007); pull + trunk: 71 (0.0008), 12 (0.0003). No key on one side only; the
  differences are `/scope`'s 4-decimal cell rounding.
- Why the week rule: over 7 days the window rule and the week rule give the same rows
  (2,756 keys, 0 differing). Over 2026-10-27..11-23 they part on 6 labels: 15,660 h
  (1.22% of 1,288,430 h) move between a machine and Unknown machine, which holds 13,281 h
  under the window rule and 28,941 h under the week rule (`linux.idc.xpu` 15,236 h of
  it: weeks without a reporting job). With the window rule the bars would disagree with
  the drill's machines on 28v28 and mom.

EXPLAIN `indexes = 1`, granules of test_cost kept after the min-max, partition and
primary-key steps, the same for baseline and shipped: 7 days, the B read 151 of 328 and
the week label machines 189 of 328 (whole weeks Nov 16–29); 28 days, 291 and 322 of 328.
The `(day, computed_at) IN` sets read the same `(repo, day)` prefix.

Timing from `system.query_log` (read through the read-only monitoring user), warm, 4–5
alternating runs of each (baseline, shipped, one rewrite), medians:

| Case      | Baseline: ms / CPU-s / rows read / memory | Shipped                       | Regroup rewrite               | Rows   |
| --------- | ----------------------------------------- | ----------------------------- | ----------------------------- | ------ |
| E1        | 362 / 0.90 / 4.31 M / 170 MiB             | 342 / 0.60 / 5.54 M / 100 MiB | 589 / 0.55 / 5.54 M / 93 MiB  | 2,756  |
| E2 (day)  | 792 / 0.96 / 4.31 M / 179 MiB             | 352 / 0.85 / 5.54 M / 102 MiB | 408 / 0.92 / 5.54 M / 106 MiB | 15,031 |
| E3        | 616 / 2.62 / 7.63 M / 197 MiB             | 652 / 1.42 / 10.0 M / 264 MiB | 634 / 1.22 / 10.0 M / 260 MiB | 3,113  |
| E4 (day)  | 762 / 2.00 / 7.63 M / 190 MiB             | 537 / 1.69 / 10.0 M / 225 MiB | 612 / 1.67 / 10.0 M / 223 MiB | 24,635 |
| days (E1) | —                                         | 51 / 0.03 / 1.23 M / 24 MiB   | —                             | 7      |

The shipped form uses a third less CPU than the baseline at 7 days and half at 28 (it
reads more rows: the `latestDayRows` sets and the label machines' whole weeks, but no
window function). The rewrite (re-grouping by day, file, label, workflow, machine and
source after the machine join, before the owner join; same rows: E1 2,756 and E4 24,635
keys, 0 differing) saves CPU only at 28 days and loses wall time at 7, inside run-to-run
noise, so it was not kept. None is heavy: under 3 CPU-s for 28 days.

Answer sizes, raw / gzip: 7 days 0.48 / 0.04 MB in hours, 0.71 / 0.12 MB with day cells
(14,621 cells); 28 days 0.54 / 0.04 MB, 1.40 / 0.37 MB (52,357 cells). Re-measure once
the rollup holds 90+ days.

## Active PRs and PR-triggered hours

Cost per active PR divides the runner-hours of triggers `pull_request` and `ciflow`
(`prMs`, `PR_TRIGGERS`) by each day's active pull requests (`activePrsQuery` in `activePrs.ts`), read from
`default.workflow_run` as its own query beside the others of `/trend`, `/scope` and
`/series`, so an answer waits for the slowest query, not their sum. Measured 2026-12-08
on production ClickHouse 26.6.1 through the read-only database user (the old analyzer),
pytorch/pytorch, server time and peak memory per run:

| Active PRs over                                   | Days | Server time | Peak memory |
| ------------------------------------------------- | ---- | ----------- | ----------- |
| One window, Dec 1 – 7                             | 7    | 2.06–3.33 s | 126–137 MB  |
| Two sides back to back (7v7)                      | 14   | 2.8 s       | 171 MiB     |
| One range, Nov 17 – Dec 7                         | 21   | 2.04 s      | 244 MB      |
| Two sides, Nov 17 – 23 and Dec 1 – 7              | 14   | 1.89 s      | 226 MB      |
| Two sides a year apart (Dec 1 – 7, 2025 and 2026) | 14   | 1.79 s      | 171 MB      |
| The same, pruned to the span between the sides    | 14   | 2.95 s      | 1.48 GB     |
| The trend's daily window, Jan 1 – Dec 7           | 341  | 4.38 s      | 1.36 GB     |
| The same, from the rollup's first day (shipped)   | 341  | 2.72 s      | 351 MB      |
| The widest range a request takes                  | 400  | 3.46 s      | 1.36 GiB    |

Two sides prune `run_started_at` to their two ranges (an OR), not to the span between
them: a year between the sides read the year. Every window also starts no earlier than
the repository's first day in `test_cost` (2026-10-29 for pytorch/pytorch), a scalar on
the table's `(repo, day)` prefix, since active PRs count only on days the rollup holds:
the trend's daily window starts January 1 (or earlier), and without it every `/trend`
read a year of runs, 4.4 s and 1.4 GB; with it, 2.7 s and 351 MB, the same counts. Dec
1 – 7 counted 539, 528, 454, 418, 162, 60 and 359 active PRs for pytorch/pytorch.

The table above is server time at the default threads. CPU, measured 2026-12-08 with
`max_threads` 1 (the CPU-seconds proxy: the read-only user cannot read
`system.query_log`), was higher than it suggests, and is what the shipped query cuts:

| Active PRs over (pytorch/pytorch unless named) | Days | Before | Shipped |
| ---------------------------------------------- | ---- | ------ | ------- |
| The trend's daily window from Oct 29 to Dec 7  | 40   | 14.4 s | 4.8 s   |
| Two sides back to back (7v7)                   | 14   | 12.6 s | 4.4 s   |
| One range, Nov 24 – Dec 7 (`/series`)          | 14   | —      | 3.8 s   |
| pytorch/vision (no rows), the trend's window   | 0    | 19.6 s | 1.9 s   |

At the default threads the shipped query answers the trend's window in 1.8 s and the
7v7 sides in 1.6 s. Nothing reaches the ten CPU-seconds that call for the heavy
workload, so the query stays untagged; trend, scope and series ask for it with the
server's one-minute query cache (`useQueryCache`), which serves the requests that
follow within the minute for the same repository and days.

- `workflow_run` is ordered by `(id, dynamoKey)`: `run_started_at` prunes no granule
  (`EXPLAIN indexes = 1`: 16,093 of 16,093), so every read reads `run_started_at` of
  the whole table. Left to choose the PREWHERE, ClickHouse also reads the repository's
  name for every row: 7 days of runs grouped took 7.7 s on one thread, and 1.7 s with
  `PREWHERE` on the start alone (the repository and the events in `WHERE`). Adding the
  repository's name to the PREWHERE brings it back to 7.5 s.
- A repository without rows in `test_cost` bounds the runs at 2200-01-01 (`count() = 0`),
  so it keeps none: before, `min` over no rows read from 1970-01-01, every run of
  the repository in the window (pytorch/vision: 196 days with active PRs).
- The repository's pull request numbers are an IN set without `DISTINCT`: with it,
  that read with `pr_by_sha` took 1.76 s on one thread, without it 0.71 s.
- Pruning `pr_by_sha` by its key, `head_sha IN` the runs' SHAs, and the pull requests to
  the numbers those SHAs map to, was measured and not shipped: ClickHouse computes a CTE
  once per reference, so the SHAs read `workflow_run` again. On the trend's window, one
  thread, the runs CTE referenced again took 14.8 s and a separate scan of the SHAs
  12.7 s, against 6.3 s without the pruning (all three with `DISTINCT`).
- Each attempt of a run counts on its own start's day (`GROUP BY id, run_attempt`), so a
  day counts the same whatever window asks for it. Against one run per id, Dec 1 – 7
  gained one active PR on Dec 2 and one on Dec 4 (first attempts of runs re-run on a
  later day) and lost none.

The PR-triggered hours add a `sumIf` beside push:main's to the queries that already read
the rows; whether a day has a PR-trigger split (`pr_unclassified`) counts its latest
computation's rows by trigger:

| Query                                                | Days | Server time | Peak memory |
| ---------------------------------------------------- | ---- | ----------- | ----------- |
| `trendDailyQuery`, with `pr_runner_hours` and counts | 40   | 0.41 s      | 122 MB      |
| `trendDailyQuery` as before                          | 40   | 0.63 s      | 73 MB       |
| `trendQuery("week")`, with `pr_runner_hours`         | 43   | 0.56 s      | 199 MB      |
| `scopeQuery` root by=o, with `pr_runner_hours` (7v7) | 14   | 0.79 s      | 121 MB      |
| `scopeDaysQuery`, with `pr_unclassified` (7v7)       | 14   | 1.11 s      | 90 MB       |

While the table's trigger lacks `'pull_request'` or `'ciflow'`, a comparison with the
missing value is false without error, inside `IN` too (`trigger IN ('pull_request',
'ciflow')` returns 0 rows, checked on the 2-value `Enum8('push:main' = 1, 'other' = 2)`
and on a 3-value one without `'ciflow'`): before the table holds them, the PR hours read
0 and every day is in `pr_unclassified`, as it should be until the days are recomputed.

## Attribution (occupancy or test ratio)

`attribution=test_ratio` swaps `occupancy_runner_milliseconds` for
`test_ratio_runner_milliseconds` (`ATTRIBUTION_MS` in `query.ts`) wherever a job's time
is split among its files; both columns sum to the job's wall time (000004). Measured
2026-12-28 on production ClickHouse through the read-only user, pytorch/pytorch, each
day's latest computation, the 28 days before 2026-12-28 (2.02 M rows) unless named:

| Check                                                                                           | Result                                                                        |
| ----------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------- |
| Sums by (day, labels, workflow, trigger): occupancy against test ratio                          | 0 of 5,726 groups off by more than a ms a row (max 68 ms); 974,889.257 h both |
| Rows without reports (`test_file = ''`): the two columns                                        | equal on all 3,401 rows                                                       |
| Sums by (day, labels, workflow, trigger, environment)                                           | 20 of 9,617 groups off, 0.03 h in all                                         |
| Week label machines (`argMax` by each column), 63 days                                          | 0 of 399 week-labels pick another machine                                     |
| Rows below their held time: occupancy / test ratio                                              | 0 / 440,226 of 2.02 M                                                         |
| `setup_idle`: per row from occupancy / whole-job test ratio less held / per row from test ratio | 266,818.19 / 266,818.19 / 276,648.33 h                                        |
| Per file, the hours the split moves                                                             | 38,133 of 869,330 h (4.4%), 1,435 files                                       |

So whole-job sums (the trend's daily totals, the banner's segments) read occupancy
whatever is asked, and so do the label machines, a pick the split moved on no
week-label; the banner's `setup_idle` must, since only occupancy keeps every row at or
above its held time. Machine-level sums follow the attribution (the 20 groups above). The swap reads one UInt64 column for another: EXPLAIN ESTIMATE of
the trend's cells over 2026 gives 9 parts, 5.32 M rows, 652 marks for both; four
alternating runs took 0.22–0.34 s (occupancy) and 0.22–0.44 s (test ratio), noise.
