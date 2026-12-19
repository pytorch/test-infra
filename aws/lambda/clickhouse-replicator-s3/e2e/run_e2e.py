"""E2E checks for the async tests.all_test_runs inserts; see README.md."""

import argparse
import collections
import concurrent.futures
import datetime
import importlib.util
import json
import os
import pathlib
import threading
import time
import urllib.parse
import urllib.request


LAMBDA_FILE = pathlib.Path(__file__).resolve().parents[1] / "lambda_function.py"
BUCKET = "gha-artifacts"
SYNC = "fortesting.all_test_runs_e2e_sync"
ASYNC = "fortesting.all_test_runs_e2e_async"
TUPLE_COLS = ["error", "failure", "rerun", "skipped"]
STRING_COLS = ["classname", "file", "invoking_file", "name", "result", "status"]
INT_COLS = ["job_id", "line", "workflow_id", "workflow_run_attempt"]
FLOAT_COLS = ["duration", "time"]

_local = threading.local()


def client():
    # One per thread, like one per Lambda container.
    if not hasattr(_local, "client"):
        import clickhouse_connect

        _local.client = clickhouse_connect.get_client(
            host=os.environ["CLICKHOUSE_ENDPOINT"],
            port=int(os.getenv("CLICKHOUSE_PORT", "8443")),
            username=os.environ["CLICKHOUSE_USERNAME"],
            password=os.environ["CLICKHOUSE_PASSWORD"],
            secure=True,
        )
    return _local.client


def query_rows(sql):
    """The only query call besides the lambda's inserts."""
    result = client().query(sql)
    return list(result.named_results()) if result.column_names else []


def count(source):
    return int(query_rows(f"SELECT count() AS n FROM {source}")[0]["n"])


def server_now():
    return query_rows("SELECT toString(now()) AS t")[0]["t"]


def quote(values):
    esc = (v.replace("\\", "\\\\").replace("'", "\\'") for v in values)
    return ",".join(f"'{v}'" for v in esc)


def pick_keys(args):
    """Up to --per-category keys per kind of file inserted in the window."""
    start = datetime.datetime.fromisoformat(args.since)
    end = start + datetime.timedelta(minutes=args.minutes)
    return query_rows(f"""
        SELECT key, toString(job) AS job, cat FROM (
            SELECT meta.key AS key, any(job_id) AS job,
                multiIf(max(rerun_count) > 0, 'rerun', max(failure_count) > 0,
                    'failure', max(error_count) > 0, 'error', max(skipped_count) > 0,
                    'skipped', count() > 500, 'big', 'plain') AS cat
            FROM tests.all_test_runs
            WHERE time_inserted >= '{start}' AND time_inserted < '{end}'
            GROUP BY key)
        ORDER BY cat, cityHash64(key) LIMIT {args.per_category} BY cat""")


def text(v, default):
    """A JSON value as ClickHouse reads it into a String or Float32 column."""
    return default if v is None else v if isinstance(v, str) else json.dumps(v)


def clickhouse_floats(rows):
    """Each row's Float32s as ClickHouse parses the lambda's JSON and prints them.
    Its parse is not correctly rounded: toFloat32('1.274') is 1.2739999."""
    parsed, tokens = {}, sorted({text(r.get(c), "0") for r in rows for c in FLOAT_COLS})
    for i in range(0, len(tokens), 5000):  # stay under max_query_size
        sql = f"""SELECT t, toString(toFloat32OrNull(t)) AS f
            FROM (SELECT arrayJoin([{quote(tokens[i : i + 5000])}]) AS t)"""
        parsed.update((r["t"], r["f"]) for r in query_rows(sql))
    return [[parsed[text(r.get(c), "0")] for c in FLOAT_COLS] for r in rows]


def canonical(row, floats):
    """One row as ClickHouse stores it, minus time_inserted; omitted -> '' / 0 / []."""
    body = {c: row.get(c) or [] for c in TUPLE_COLS}
    body.update({c: text(row.get(c), "") for c in STRING_COLS})
    body.update({c: int(row.get(c) or 0) for c in INT_COLS})  # Int64 comes quoted
    body.update(zip(FLOAT_COLS, floats), meta=row.get("meta"))
    return json.dumps(body, sort_keys=True)


def parity(args, lf):
    picks = pick_keys(args)
    print(f"parity: {len(picks)} keys, {args.since} +{args.minutes} min")
    outcomes, now = collections.defaultdict(collections.Counter), server_now()
    for p in picks:
        key, cat = p["key"], p["cat"]
        try:
            rows = lf.all_test_runs_rows(BUCKET, key, now)
        except Exception as e:  # handle_test_run_s3_small takes s3() then
            rows = None
            print(f"fallback {key}: {e!r}"[:300])
        if rows is None:
            outcomes[cat]["fallback"] += 1
            continue
        # Keys get re-uploaded: compare with the first insert in the hour after
        # the current object's Last-Modified (less 10 s for clock skew).
        url = f"https://{BUCKET}.s3.amazonaws.com/{urllib.parse.quote(key)}"
        with urllib.request.urlopen(urllib.request.Request(url, method="HEAD")) as h:
            lm = f"parseDateTimeBestEffort('{h.headers['Last-Modified']}') - 10"
        groups = collections.defaultdict(list)  # insert time -> its rows
        for r in query_rows(f"""
            SELECT toString(toDateTime(time_inserted)) AS ti,
                toString(duration) AS d, toString(time) AS tm,
                formatRowNoNewline('JSONEachRow', classname, error, failure, file,
                    invoking_file, job_id, line, name, rerun, result, skipped, status,
                    workflow_id, workflow_run_attempt, meta) AS j
            FROM tests.all_test_runs WHERE job_id = {p["job"]} AND meta.key = {quote([key])}
                AND time_inserted BETWEEN {lm} AND {lm} + 3600"""):
            groups[r["ti"]].append(canonical(json.loads(r["j"]), (r["d"], r["tm"])))
        if not groups:
            outcomes[cat]["changed"] += 1
            print(f"changed {key}: no insert in the hour after its Last-Modified")
            continue
        mine = collections.Counter(map(canonical, rows, clickhouse_floats(rows)))
        theirs = collections.Counter(groups[min(groups)])
        outcomes[cat]["match" if mine == theirs else "mismatch"] += 1
        if mine != theirs:
            diff = list(mine - theirs)[:1], list(theirs - mine)[:1]
            print(f"mismatch [{cat}] {key}: (lambda, stored) {diff}"[:1000])

    names = ["match", "fallback", "changed", "mismatch"]
    for cat, n in sorted(outcomes.items()):
        print(f"{cat:8} " + ", ".join(f"{n[o]} {o}" for o in names if n[o]))
    total = sum(outcomes.values(), collections.Counter())
    ok = total["mismatch"] == 0 and total["match"] > 0
    print(("PASS: " if ok else "FAIL: ") + ", ".join(f"{total[o]} {o}" for o in names))
    return ok


def files_per_flush(start, end, pushes):
    """(ok, detail) from system.query_log, or None if the login can't read it."""
    sql = f"""SELECT countIf(query_kind = 'Insert') AS inserts,
            countIf(query_kind = 'AsyncInsertFlush') AS flushes,
            countIf(exception_code != 0) AS errors, uniqExact(hostName()) AS hosts
        FROM clusterAllReplicas('default', system.query_log)
        WHERE event_date >= toDate('{start}') AND type != 'QueryStart'
          AND event_time BETWEEN toDateTime('{start}') - 5 AND toDateTime('{end}') + 60
          AND has(tables, '{ASYNC}') AND (query_kind = 'AsyncInsertFlush'
              OR is_initial_query AND position(query, 'FORMAT JSONEachRow') > 0)"""
    try:
        for _ in range(12):  # query_log flushes every ~7.5 s
            r = {k: int(v) for k, v in query_rows(sql)[0].items()}
            if r["inserts"] >= pushes:
                break
            time.sleep(5)
    except Exception as e:
        print(f"query_log not readable ({str(e)[:120]}); have a monitor run:{sql}")
        return None
    ok = pushes <= r["inserts"] and 0 < 2 * r["flushes"] <= r["inserts"]
    detail = "{inserts} pushes / {flushes} flushes, {hosts} hosts, {errors} errors"
    return ok and not r["errors"], detail.format(**r)


def write(args, lf):
    by_name = (SYNC + "_by_name", ASYNC + "_by_name")
    for t in (SYNC, ASYNC, *by_name):
        query_rows(f"TRUNCATE TABLE {t}")
    keys = [p["key"] for p in pick_keys(args)]
    print(f"write: {len(keys)} keys, {args.since} +{args.minutes} min")

    os.environ["ALL_TEST_RUNS_ASYNC_PERCENT"] = "100"
    failures, pushes, insert_async = [], [], lf.insert_all_test_runs_async

    def counted_async(table, rows):
        insert_async(table, rows)
        pushes.append(len(rows))

    lf.get_clickhouse_client, lf.insert_all_test_runs_async = client, counted_async
    # Collected here; never written to errors.gen_errors.
    lf.log_failure_to_clickhouse = lambda t, b, k, e: failures.append(f"{t} {k}: {e}")

    start = server_now()
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda k: lf.insert_all_test_runs_from_s3(SYNC, BUCKET, k), keys))
    async_start = server_now()
    with concurrent.futures.ThreadPoolExecutor(32) as pool:  # so pushes share flushes
        list(pool.map(lambda k: lf.handle_test_run_s3_small(ASYNC, BUCKET, k), keys))
    end = server_now()
    time.sleep(10)  # let other replicas see the new parts

    def differ(q, a, b):  # row groups of q over a not over b, and vice versa
        ex = "({} EXCEPT DISTINCT {})"
        return [count(ex.format(q.format(x), q.format(y))) for x, y in ((a, b), (b, a))]

    results = []

    def check(name, ok, detail):
        results.append(bool(ok))
        print(f"{'ok  ' if ok else 'FAIL'} {name}" + (f": {detail}" if detail else ""))

    check("no insert failures", not failures, "\n    ".join(failures[:5])[:2000])
    check("async path used", pushes, f"{len(pushes)} of {len(keys)} keys pushed")
    k = differ("SELECT meta.key, count() FROM {} GROUP BY ALL", SYNC, ASYNC)
    check("per-key row counts equal", k == [0, 0], f"{k[0]} / {k[1]} keys differ")
    full = "SELECT * EXCEPT (time_inserted), count() FROM {} GROUP BY ALL"
    for a, b in ((SYNC, ASYNC), by_name):
        d, rows = differ(full, a, b), count(a)
        detail = f"{d[0]} / {d[1]} row groups differ, {rows} rows"
        check(f"{b} == {a} (EXCEPT both ways)", d == [0, 0] and rows > 0, detail)
    near = f"toDateTime('{start}') - 120 AND toDateTime('{end}') + 120"  # not 1970
    for t in (SYNC, ASYNC):
        bad = count(f"{t} WHERE time_inserted NOT BETWEEN {near}")
        check(f"{t} time_inserted now (UTC)", not bad, f"{bad} rows outside")
    batching = files_per_flush(async_start, end, len(pushes))
    if batching:
        check("files per flush >= 2", *batching)
    unverified = "" if batching else " (files per flush unverified)"
    print(("PASS" if all(results) else "FAIL") + unverified)
    return all(results)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=["parity", "write"])
    p.add_argument("--since", required=True, help="UTC 'YYYY-MM-DD HH:MM:SS'")
    p.add_argument("--minutes", type=int, default=10, help="1-60 (default 10)")
    p.add_argument("--per-category", type=int, default=6, help="keys per kind")
    args = p.parse_args(argv)
    if not 0 < args.minutes <= 60:  # tests.all_test_runs is ~4 TiB
        p.error("--minutes must be 1-60")
    spec = importlib.util.spec_from_file_location("replicator_s3_lambda", LAMBDA_FILE)
    lf = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lf)
    return 0 if (parity if args.mode == "parity" else write)(args, lf) else 1


if __name__ == "__main__":
    raise SystemExit(main())
