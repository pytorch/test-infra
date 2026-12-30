// The cost SQL against the rollup it reads, ci.test_cost
// (clickhouse_db_schema/ci/000004-test-cost-table.sql): every query reads
// that table through CI_DATABASE, only columns its DDL defines, each day as
// last computed, and sums every trigger together, setting the push:main part
// aside for cost per commit and the pull_request and ciflow parts for cost
// per active PR (the triggers 000008-test-cost-pr-trigger.sql adds); the
// pushes to main come from default.push, the active PRs from
// default.workflow_run. Whether the SQL returns the right rows is measured
// against the database in query-validation.md; these keep the text from
// drifting from the table it was measured on.

import { readFileSync } from "fs";
import { activePrsQuery } from "lib/api/tests/cost/activePrs";
import { casesGateQuery } from "lib/api/tests/cost/cases";
import { decodeTrail } from "lib/api/tests/cost/contracts";
import {
  coverageOwnedQuery,
  coverageTestsQuery,
} from "lib/api/tests/cost/coverage";
import { ownersDaysQuery, ownersQuery } from "lib/api/tests/cost/owners";
import {
  coverageQuery,
  FILLING_HOURS,
  PR_TRIGGERS,
  runnerHoursQuery,
  TEST_COST,
  trendDailyQuery,
  trendPushesQuery,
  trendQuery,
} from "lib/api/tests/cost/query";
import { DAYS, scopeDaysQuery, scopeQuery } from "lib/api/tests/cost/scope";
import { TREND_ROLLUPS } from "lib/api/tests/cost/windows";
import { CI_DATABASE } from "lib/api/tests/database";
import { join } from "path";

const DDL = readFileSync(
  join(
    __dirname,
    "../../../../../clickhouse_db_schema/ci/000004-test-cost-table.sql"
  ),
  "utf8"
);
// The migration that adds the triggers pull_request and ciflow to the table.
const PR_TRIGGER_DDL = readFileSync(
  join(
    __dirname,
    "../../../../../clickhouse_db_schema/ci/000008-test-cost-pr-trigger.sql"
  ),
  "utf8"
);
// The table's columns, as the DDL names them in backticks.
const COLUMNS = new Set(
  Array.from(
    DDL.slice(DDL.indexOf("CREATE TABLE")).matchAll(/^\s+`(\w+)`/gm),
    (m) => m[1]
  )
);
// Its sort key, whose leading (repo, day) every read filters on.
const SORT_KEY = DDL.slice(DDL.indexOf("ORDER BY"))
  .match(/\(([\s\S]*?)\)/)![1]
  .split(",")
  .map((c) => c.trim());

// Every query that reads the rollup, by name.
const READERS: Record<string, string> = {
  runnerHours: runnerHoursQuery(),
  coverage: coverageQuery(),
  ...Object.fromEntries(
    TREND_ROLLUPS.map((r) => [`trend ${r}`, trendQuery(r)])
  ),
  trendDaily: trendDailyQuery(),
  // The drill, its bars, the banner and the cases gate.
  "scope root": scopeQuery("sides", [], "o"),
  "scope pair files": scopeQuery(
    "sides",
    decodeTrail("o:inductor;m:Linux%20x86_64%20avx512"),
    "f"
  ),
  "series machines": scopeQuery("days", decodeTrail("o:inductor"), "m"),
  "series lanes": scopeQuery(
    "days",
    decodeTrail("o:inductor;m:NVIDIA%20L4;f:test%2Ftest_ops.py"),
    "lane"
  ),
  scopeDays: scopeDaysQuery("sides"),
  seriesDays: scopeDaysQuery("days"),
  coverageTests: coverageTestsQuery(),
  coverageOwned: coverageOwnedQuery(),
  casesGate: casesGateQuery(),
  // The owner bars.
  owners: ownersQuery(false),
  ownersByDay: ownersQuery(true),
  ownersDays: ownersDaysQuery(),
};

// The columns of test_cost the queries read, by name.
const READ = [
  "day",
  "repo",
  "workflow_path",
  "test_file",
  "environments_id",
  "runner_labels",
  "trigger",
  "occupancy_runner_milliseconds",
  "computed_at",
];

describe("the rollup the cost queries read", () => {
  test("is ci.test_cost, named through CI_DATABASE, in every query; none reads the sandbox", () => {
    expect(TEST_COST).toBe(`${CI_DATABASE}.test_cost`);
    expect(TEST_COST).toBe("ci.test_cost");
    for (const [name, sql] of Object.entries(READERS)) {
      expect([name, sql.includes("FROM ci.test_cost")]).toEqual([name, true]);
      expect([name, sql.includes("fortesting")]).toEqual([name, false]);
    }
  });

  test("its DDL defines every column the queries read, the trigger among them, and sorts by (repo, day) first", () => {
    expect(COLUMNS).toEqual(
      new Set([
        "day",
        "repo",
        "workflow_path",
        "test_file",
        "test_module",
        "environments_id",
        "runner_labels",
        "trigger",
        "owners",
        "executed_test_milliseconds",
        "skipped_test_milliseconds",
        "held_milliseconds",
        "occupancy_runner_milliseconds",
        "test_ratio_runner_milliseconds",
        "computed_at",
      ])
    );
    for (const column of READ) expect(COLUMNS.has(column)).toBe(true);
    expect(SORT_KEY.slice(0, 2)).toEqual(["repo", "day"]);
    expect(SORT_KEY).toContain("trigger");
    expect(DDL).toMatch(/trigger` Enum8\('push:main' = 1, 'other' = 2\)/);
    // Every column a query names that is one of some test_cost's is this
    // one's: a renamed column fails here, not in production.
    const anyRollupColumn =
      /\b(\w+_milliseconds|computed_at|runner_labels|workflow_path|test_file|test_module|environments_id|trigger)\b/g;
    for (const [name, sql] of Object.entries(READERS)) {
      for (const [column] of sql.matchAll(anyRollupColumn)) {
        expect([name, column, COLUMNS.has(column)]).toEqual([
          name,
          column,
          true,
        ]);
      }
    }
  });

  test("each read filters on the repository and its days, the sort key's prefix", () => {
    for (const [name, sql] of Object.entries(READERS)) {
      expect([name, sql]).toEqual([
        name,
        expect.stringContaining("repo = {repo: String}"),
      ]);
      expect([name, /\bday (>=|BETWEEN)/.test(sql)]).toEqual([name, true]);
    }
  });
});

describe("each day as last computed", () => {
  test("every query summing runner-hours reads each day's latest computation", () => {
    expect(runnerHoursQuery()).toContain(
      "max(computed_at) OVER (PARTITION BY day)"
    );
    for (const sql of [
      ...TREND_ROLLUPS.map((r) => trendQuery(r)),
      trendDailyQuery(),
      scopeQuery("sides", [], "o"),
      scopeQuery("days", decodeTrail("m:NVIDIA%20L4"), "o"),
      coverageTestsQuery(),
      coverageOwnedQuery(),
      casesGateQuery(),
      ownersQuery(false),
      ownersQuery(true),
    ]) {
      expect(sql).toContain("(day, computed_at) IN (");
      expect(sql).toContain("SELECT day, max(computed_at) FROM ci.test_cost");
    }
  });

  test("a day is filling until its computation began 27 hours after it did, 3 after it ended", () => {
    expect(FILLING_HOURS).toBe(27);
    expect(trendDailyQuery()).toContain(
      "max(computed_at) < addHours(toDateTime(min(day), 'UTC'), 27) AS filling"
    );
  });
});

describe("the triggers", () => {
  test("the queries' triggers are the table's once the migration widens it: push:main, other, pull_request and ciflow", () => {
    const widened = PR_TRIGGER_DDL.match(
      /MODIFY COLUMN trigger Enum8\(([^)]*)\)/
    );
    expect(widened?.[0]).toBe(
      "MODIFY COLUMN trigger Enum8('push:main' = 1, 'other' = 2, 'pull_request' = 3, 'ciflow' = 4)"
    );
    const values = Array.from(
      widened![1].matchAll(/'([^']*)' = \d+/g),
      (m) => m[1]
    );
    const compared = new Set<string>();
    for (const [name, sql] of Object.entries(READERS)) {
      const found = [
        ...Array.from(sql.matchAll(/trigger = '([^']*)'/g), (m) => m[1]),
        ...Array.from(sql.matchAll(/trigger IN \(([^)]*)\)/g), (m) =>
          Array.from(m[1].matchAll(/'([^']*)'/g), (v) => v[1])
        ).flat(),
      ];
      for (const value of found) {
        compared.add(value);
        expect([name, values]).toEqual([name, expect.arrayContaining([value])]);
      }
    }
    expect(Array.from(compared).sort()).toEqual([
      "ciflow",
      "other",
      "pull_request",
      "push:main",
    ]);
  });

  test("sum together in every query; the trend sets push:main's part and the PR triggers' (pull_request and ciflow) aside", () => {
    // No query groups or filters rows by trigger: each sums every row of a
    // key, every trigger alike, into its runner-hours.
    for (const [name, sql] of Object.entries(READERS)) {
      expect([name, /GROUP BY[^)]*trigger/.test(sql)]).toEqual([name, false]);
      expect([name, /WHERE[^()]*trigger/.test(sql)]).toEqual([name, false]);
    }
    // The part of pushes to main, beside the whole, for cost per commit.
    const part =
      "sumIf(occupancy_runner_milliseconds, trigger = 'push:main') AS main_ms";
    for (const sql of TREND_ROLLUPS.map((r) => trendQuery(r))) {
      expect(sql).toContain("sum(occupancy_runner_milliseconds) AS ms");
      expect(sql).toContain(part);
      expect(sql).toContain("AS main_runner_hours");
    }
    expect(trendDailyQuery()).toContain("AND trigger = 'push:main'");
    // The part of PR-triggered jobs, both triggers, for cost per active PR,
    // in every query that sets push:main's aside.
    expect(PR_TRIGGERS).toBe("trigger IN ('pull_request', 'ciflow')");
    const prPart =
      "sumIf(occupancy_runner_milliseconds, trigger IN ('pull_request', 'ciflow')) AS pr_ms";
    for (const sql of [
      ...TREND_ROLLUPS.map((r) => trendQuery(r)),
      READERS["scope root"],
      READERS["series lanes"],
    ]) {
      expect(sql).toContain(prPart);
      expect(sql).toContain("AS pr_runner_hours");
    }
    expect(trendDailyQuery()).toContain(
      "AND trigger IN ('pull_request', 'ciflow')) / 3600000, 4) AS pr_runner_hours"
    );
    for (const sql of Object.values(READERS)) {
      expect(sql).not.toContain("trigger = 'pull_request'");
      expect(sql).not.toContain("trigger = 'ciflow'");
    }
    for (const sql of [runnerHoursQuery(), coverageQuery()]) {
      expect(sql).not.toMatch(/\btrigger\b/);
    }
  });

  test("a day without a PR-trigger split is read from every workflow's rows of its latest computation", () => {
    const daily = trendDailyQuery();
    // The counts sit outside the scope's sumIf, so rows of every workflow
    // count; the daily rows read only the latest computation.
    expect(daily).toContain(
      "countIf(trigger IN ('pull_request', 'ciflow')) AS pr_rows"
    );
    expect(daily).toContain("countIf(trigger = 'other') AS other_rows");
    expect(daily).not.toMatch(/countIf\([^)]*workflows/);
    for (const sql of [READERS.scopeDays, READERS.seriesDays]) {
      expect(sql).toContain("AS pr_unclassified");
      expect(sql).toContain("GROUP BY day, computed_at");
      expect(sql).not.toContain("{workflows");
    }
  });
});

describe("the active PRs", () => {
  const SQL = {
    window: activePrsQuery("window"),
    sides: activePrsQuery("sides"),
    days: activePrsQuery("days"),
  };

  test("bind the repository and the days as parameters, never interpolated", () => {
    for (const [name, sql] of Object.entries(SQL)) {
      expect([name, sql]).toEqual([
        name,
        expect.stringContaining("repository.full_name = {repo: String}"),
      ]);
      expect([name, sql]).toEqual([
        name,
        expect.stringContaining("base.repo.full_name = {repo: String}"),
      ]);
      expect([name, /pytorch\//.test(sql)]).toEqual([name, false]);
    }
    expect(SQL.window).toContain(
      "run_started_at >= {start: DateTime64(3)} AND run_started_at < {end: DateTime64(3)}"
    );
    expect(SQL.window).toContain(
      "day >= toDate({start: DateTime64(3)}) AND day < toDate({end: DateTime64(3)})"
    );
    expect(SQL.days).toContain(
      "run_started_at >= {from: Date} AND run_started_at < {to: Date} + 1"
    );
    expect(SQL.days).toContain(DAYS.days);
    const sides = SQL.sides.replace(/\s+/g, " ");
    expect(sides).toContain(
      "(run_started_at >= {a_from: Date} AND run_started_at < {a_to: Date} + 1 OR run_started_at >= {b_from: Date} AND run_started_at < {b_to: Date} + 1)"
    );
    expect(sides).toContain(DAYS.sides.replace(/\s+/g, " "));
  });

  test("read no run before the repository's first day in the rollup, in every window, by a scalar on its (repo, day) prefix; a repository without rows keeps none", () => {
    const clamp = `run_started_at >= (
        SELECT if(count() = 0, toDateTime64('2200-01-01', 3), toDateTime64(min(day), 3))
        FROM ${TEST_COST} WHERE repo = {repo: String}
      )`;
    for (const [name, sql] of Object.entries(SQL)) {
      const prewhere = sql.slice(
        sql.indexOf("PREWHERE"),
        sql.indexOf("\n    WHERE")
      );
      expect([name, prewhere]).toEqual([name, expect.stringContaining(clamp)]);
    }
  });

  test("prewhere on the runs' start alone, the repository and the events after it", () => {
    for (const [name, sql] of Object.entries(SQL)) {
      const prewhere = sql.slice(
        sql.indexOf("PREWHERE"),
        sql.indexOf("\n    WHERE")
      );
      const where = sql.slice(
        sql.indexOf("\n    WHERE"),
        sql.indexOf("GROUP BY id")
      );
      expect([name, prewhere.length > 0, where.length > 0]).toEqual([
        name,
        true,
        true,
      ]);
      for (const column of ["repository", "event", "head_branch"]) {
        expect([name, prewhere.includes(column)]).toEqual([name, false]);
      }
      expect([name, where]).toEqual([
        name,
        expect.stringContaining("WHERE repository.full_name = {repo: String}"),
      ]);
      expect([name, where.includes("run_started_at")]).toEqual([name, false]);
    }
  });

  test("take each attempt of a run as its latest version by _inserted_at, without FINAL, and leave out attempts that ran no jobs", () => {
    for (const sql of Object.values(SQL)) {
      expect(sql).toContain("FROM default.workflow_run\n");
      expect(sql).not.toContain("FINAL");
      // Per attempt, not per run: a re-run's attempt counts on its own
      // start's day and its first attempt on its own, whatever days are
      // asked for.
      expect(sql).toContain("GROUP BY id, run_attempt\n");
      for (const column of [
        "run_started_at",
        "event",
        "head_branch",
        "head_sha",
        "conclusion",
        "pull_requests.number",
      ]) {
        expect(sql).toContain(`argMax(${column}, _inserted_at)`);
      }
      expect(sql).toContain(
        "toDate(argMax(run_started_at, _inserted_at)) AS day"
      );
      expect(sql).toContain("concl NOT IN ('action_required', 'skipped')");
      // The events the rollup counts as PR-triggered (000008).
      expect(sql.replace(/\s+/g, " ")).toContain(
        "(event IN ('pull_request', 'pull_request_review') OR (event = 'push' AND startsWith(head_branch, 'ciflow/')))"
      );
    }
  });

  test("name a run's pull request by its ciflow branch, its own pull request, or a head SHA only one of the repository's pull requests has", () => {
    const sql = SQL.days;
    // A ClickHouse string literal spells one backslash as two: the regex
    // is /(\d+)$, the number a ciflow/<label>/<number> branch ends with.
    expect(sql).toContain(String.raw`extract(r.hb, '/(\\d+)$')`);
    expect(sql).toContain("r.pr_base_rids[1] = r.rid");
    expect(sql).toContain(
      "SELECT head_sha AS sha, number FROM materialized_views.pr_by_sha"
    );
    expect(sql).toContain("WHERE number IN repo_prs");
    // An IN set needs no DISTINCT, which more than doubles the read's CPU.
    expect(sql).toContain("SELECT number FROM default.pull_request");
    expect(sql).not.toContain("DISTINCT number");
    expect(sql).toContain("sha_pr_cnt = 1 AND sha_pr > 0");
    expect(sql).toContain("concat('b:', hr, ':', hb)");
    expect(sql).toContain("toUInt32(uniqExact(");
    expect(sql).toContain("SETTINGS join_use_nulls = 0");
    expect(sql).toMatch(/AS day_utc,[\s\S]*AS active_prs\nFROM by_sha/);
  });
});

describe("the pushes to main", () => {
  test("are distinct head commits pushed to main, read by subcolumns", () => {
    const sql = trendPushesQuery();
    expect(sql).toContain("uniqExact(head_commit.id) AS pushes");
    expect(sql).toContain("repository.full_name = {repo: String}");
    expect(sql).toContain("ref IN ('refs/heads/main', 'refs/heads/master')");
    expect(sql).toContain("NOT deleted");
    // The quoted form (head_commit.'timestamp') prunes by the sort key but
    // reads whole tuples: 20 times the bytes for a year
    // (query-validation.md).
    expect(sql).not.toMatch(/(head_commit|repository)\.'/);
    expect(sql).toContain("head_commit.timestamp >= {start: DateTime64(3)}");
  });
});

describe("the daily totals", () => {
  test("count every day the rollup holds, not just the days the scope ran", () => {
    const daily = trendDailyQuery();
    const where = daily.slice(
      daily.indexOf("WHERE"),
      daily.indexOf("GROUP BY")
    );
    expect(where).not.toContain("{workflows: Array(String)}");
    expect(daily).toContain("sumIf(occupancy_runner_milliseconds, (empty(");
  });
});
