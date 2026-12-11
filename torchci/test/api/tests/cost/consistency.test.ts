// How the trend's queries read ci.test_cost: each day as last computed, by
// the runner labels a rates file prices, an owner's share split evenly,
// pushes to main by their day, PR-triggered hours as the triggers
// pull_request and ciflow; and the example trend beside the cost page's
// tests is what the endpoint makes of its rows, so the page's tests read a
// real answer.

import {
  trendDailyQuery,
  trendPushesQuery,
  trendQuery,
} from "lib/api/tests/cost/query";
import { compactTrend } from "lib/api/tests/cost/trend";
import { CostTrendSchema } from "lib/api/tests/cost/types";
import TREND_JSON from "test/tests/cost/trend.json";

const trend = CostTrendSchema.parse(TREND_JSON);

describe("how the trend reads the rows", () => {
  const trendSql = trendQuery("day");
  const daily = trendDailyQuery();

  test("the rows of the scope, each day as last computed, by the runner labels a rates file prices", () => {
    const scope = `(empty({workflows: Array(String)})
      OR lower(replaceRegexpAll(workflow_path, '^.*/|[.]ya?ml$', '')) IN {workflows: Array(String)})`;
    for (const sql of [trendSql, daily]) {
      expect(sql.replace(/\s+/g, " ")).toContain(scope.replace(/\s+/g, " "));
      expect(sql).toContain("(day, computed_at) IN (");
      expect(sql).toContain("SELECT day, max(computed_at) FROM ci.test_cost");
      expect(sql).toContain("arrayStringConcat(runner_labels, ',')");
    }
  });

  test("runner-hours as milliseconds over 3,600,000, rounded to 0.0001 h; those of pushes to main as the trigger push:main, of PRs as pull_request and ciflow", () => {
    for (const sql of [trendSql, daily]) {
      expect(sql).toMatch(/round\(sum[\s\S]*?\/ 3600000, 4\) AS runner_hours/);
      expect(sql).toContain("AS main_runner_hours");
      expect(sql).toContain("trigger = 'push:main'");
      expect(sql).toContain("AS pr_runner_hours");
      expect(sql).toContain("trigger IN ('pull_request', 'ciflow')");
      // No hours are summed by the trigger other: it only marks the days
      // without a PR-trigger split.
      expect(sql).not.toMatch(/sumIf\([^)]*trigger = 'other'/);
    }
    expect(trendSql).not.toMatch(/trigger = 'other'/);
    expect(daily).toContain("countIf(trigger = 'other') AS other_rows");
  });

  test("an owner's share alike: a file's hours split evenly among its owners, the buckets for files without", () => {
    // The trend gives each owner of a cell 1 / length(owner_list) of it.
    expect(trendSql).toContain("sum(ms / length(owner_list))");
    expect(trendSql).toContain("ARRAY JOIN owner_list AS owner");
    const buckets = `multiIf(c.test_file = '', ['unattributed:no_test_reports'],
        empty(o.owners), ['unattributed:no_owner'], o.owners) AS owner_list`;
    expect(trendSql.replace(/\s+/g, " ")).toContain(
      buckets.replace(/\s+/g, " ")
    );
    expect(trendSql).toContain(
      "SELECT file, owners FROM ci.owners FINAL WHERE repo = {repo: String}"
    );
  });

  test("pushes to main alike: distinct head commits pushed to main or master, by their day", () => {
    const sql = trendPushesQuery();
    expect(sql).toContain("uniqExact(head_commit.id) AS pushes");
    expect(sql).toContain("toDate(head_commit.timestamp)");
  });
});

describe("the example trend is what the endpoint makes of its rows", () => {
  test("trend.json: its cells, daily totals, pushes, active PRs and days without a PR-trigger split, as compactTrend answers them", () => {
    const rows = trend.cells.map(([p, o, l, h, main, pr]) => ({
      period: trend.periods[p],
      owner: trend.owners[o],
      label: trend.labels[l],
      runner_hours: h,
      main_runner_hours: main,
      pr_runner_hours: pr,
    }));
    const filling = new Set(trend.daily.filling);
    const unclassified = new Set(trend.daily.pr_unclassified);
    const dailyRows = trend.daily.cells.map(([d, l, h, main, pr]) => ({
      day_utc: trend.daily.days[d],
      label: trend.labels[l],
      runner_hours: h,
      main_runner_hours: main,
      pr_runner_hours: pr,
      filling: filling.has(trend.daily.days[d]) ? 1 : 0,
      pr_rows: unclassified.has(trend.daily.days[d]) ? 0 : 1,
      other_rows: 1,
    }));
    const pushRows = trend.daily.days.map((day, d) => ({
      day_utc: day,
      pushes: trend.daily.pushes[d],
    }));
    const prRows = trend.daily.days.map((day, d) => ({
      day_utc: day,
      active_prs: trend.daily.active_prs[d],
    }));
    expect(
      compactTrend(trend.periods, rows, dailyRows, pushRows, prRows)
    ).toEqual({
      owners: trend.owners,
      labels: trend.labels,
      cells: trend.cells,
      daily: {
        days: trend.daily.days,
        filling: trend.daily.filling,
        pushes: trend.daily.pushes,
        active_prs: trend.daily.active_prs,
        pr_unclassified: trend.daily.pr_unclassified,
        cells: trend.daily.cells,
      },
    });
  });
});
