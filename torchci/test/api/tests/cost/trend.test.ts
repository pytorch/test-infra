import { GET } from "app/api/tests/cost/trend/route";
import { buildOpenApiDocument } from "lib/api/openapi";
import type { RawQuery } from "lib/api/parameters";
import { ErrorResponseSchema } from "lib/api/schema";
import { activePrsQuery } from "lib/api/tests/cost/activePrs";
import {
  addDays,
  COMPARE_PRESETS,
  type Day,
  type TrendContext,
} from "lib/api/tests/cost/contracts";
import { costTrendQueryParameters } from "lib/api/tests/cost/parameters";
import {
  trendDailyQuery,
  trendPushesQuery,
  trendQuery,
} from "lib/api/tests/cost/query";
import * as trend from "lib/api/tests/cost/trend";
import {
  compactTrend,
  getCostTrend,
  periodStart,
  trendWindow,
} from "lib/api/tests/cost/trend";
import { CostTrendSchema } from "lib/api/tests/cost/types";
import { PRESET_LOOKBACK_DAYS } from "lib/api/tests/cost/windows";
import * as clickhouse from "lib/clickhouse";
import { presetRanges } from "lib/tests/cost/select";
import { callRoute } from "test/api/routes";
import TREND_JSON from "test/tests/cost/trend.json";

// The routes are behind the GitHub gate, which has its own tests (auth.test.ts);
// here the handlers answer as themselves.
jest.mock("lib/api/auth", () => ({
  requireGithubWriteAccess: (handler: unknown) => handler,
}));

// The example answer beside the cost page's tests.
const ANSWER = CostTrendSchema.parse(TREND_JSON);
// A Thursday morning, UTC.
const NOW = new Date("2026-11-05T06:00:00Z");

describe("the trend's periods", () => {
  test("a day, its Monday, or the first of its month", () => {
    const day = Date.parse("2026-11-01T00:00:00Z"); // a Sunday
    const ymd = (ms: number) => new Date(ms).toISOString().slice(0, 10);
    expect(ymd(periodStart("day", day))).toBe("2026-11-01");
    expect(ymd(periodStart("week", day))).toBe("2026-10-26");
    expect(ymd(periodStart("week", Date.parse("2026-10-26T00:00:00Z")))).toBe(
      "2026-10-26"
    );
    expect(ymd(periodStart("month", day))).toBe("2026-11-01");
  });

  test("42 days, 26 weeks or 13 months ending with yesterday's, today left out; the daily totals from January 1", () => {
    const day = trendWindow("day", NOW);
    expect(day.periods).toHaveLength(42);
    expect([day.start, day.periods[41], day.end]).toEqual([
      "2026-09-24",
      "2026-11-04",
      "2026-11-05",
    ]);
    expect(day.params).toEqual({
      start: "2026-09-24 00:00:00.000",
      end: "2026-11-05 00:00:00.000",
    });
    expect(day.dailyParams.start).toBe("2026-01-01 00:00:00.000");
    const week = trendWindow("week", NOW);
    expect(week.periods).toHaveLength(26);
    // Yesterday was Wednesday Nov 4: its week began Monday Nov 2.
    expect([week.start, week.periods[25]]).toEqual([
      "2026-05-11",
      "2026-11-02",
    ]);
    const month = trendWindow("month", NOW);
    expect(month.periods).toHaveLength(13);
    expect([month.start, month.periods[12]]).toEqual([
      "2025-11-01",
      "2026-11-01",
    ]);
    // A year and a month back is before January 1: the daily totals start
    // there too.
    expect(month.dailyStart).toBe("2025-11-01");
  });

  test("periods asks for that many, capped per rollup; absent keeps the defaults", () => {
    const year = trendWindow("day", NOW, 366);
    expect(year.periods).toHaveLength(366);
    expect([year.start, year.periods[365], year.end]).toEqual([
      "2025-11-04",
      "2026-11-04",
      "2026-11-05",
    ]);
    // The daily totals start with the first period when it is before January 1.
    expect(year.dailyStart).toBe("2025-11-04");
    expect(trendWindow("day", NOW, 400).periods).toHaveLength(400);
    expect(trendWindow("week", NOW, 400).periods).toHaveLength(60);
    expect(trendWindow("month", NOW, 400).periods).toHaveLength(14);
    expect(trendWindow("day", NOW, undefined)).toEqual(trendWindow("day", NOW));
    expect(trendWindow("day", NOW, 42)).toEqual(trendWindow("day", NOW));
  });

  test("on January 1, the periods end on December 31 and the year to date is the year just ended", () => {
    const w = trendWindow("day", new Date("2027-01-01T05:00:00Z"));
    expect([w.periods[41], w.end, w.dailyStart]).toEqual([
      "2026-12-31",
      "2027-01-01",
      "2026-01-01",
    ]);
  });

  test("from January 2 the daily totals still reach 92 days back, past January 1 and short periods", () => {
    const jan2 = new Date("2027-01-02T06:00:00Z");
    // Day 14 asks 35 periods (from Nov 28), Day 42 49 (Nov 14), 28 vs 28
    // under either 64 (Oct 30): the daily totals start Oct 2 for each.
    for (const count of [35, 49, 64]) {
      const w = trendWindow("day", jan2, count);
      expect(w.start).toBe(addDays("2027-01-02", -count));
      expect(w.dailyStart).toBe("2026-10-02");
      expect(w.dailyParams).toEqual({
        start: "2026-10-02 00:00:00.000",
        end: "2027-01-02 00:00:00.000",
      });
    }
    // Day 90's 97 periods start earlier: the daily totals with them.
    expect(trendWindow("day", jan2, 97).dailyStart).toBe("2026-09-27");
    // March 1: 92 days back is still before January 1.
    expect(
      trendWindow("day", new Date("2027-03-01T06:00:00Z"), 49).dailyStart
    ).toBe("2026-11-29");
  });

  test("mid-year the daily totals are the year to date, or the periods when they start earlier", () => {
    const june = new Date("2027-06-15T06:00:00Z");
    expect(trendWindow("day", june, 35).dailyStart).toBe("2027-01-01");
    expect(trendWindow("day", june, 49).dailyStart).toBe("2027-01-01");
    expect(trendWindow("day", june, 372).dailyStart).toBe("2026-06-08");
    expect(trendWindow("week", june).dailyStart).toBe("2026-12-21");
  });

  test("the daily totals hold every preset's days on every day of eight years, yesterday filling or not", () => {
    const ms = (d: Day) => Date.parse(`${d}T00:00:00Z`);
    const misses: string[] = [];
    let farthest = 0;
    for (let end = "2024-01-01"; end <= "2031-12-31"; end = addDays(end, 1)) {
      // The fewest periods the page asks (the facts' 28 days and a week).
      const { dailyStart } = trendWindow(
        "day",
        new Date(`${end}T06:00:00Z`),
        35
      );
      for (const back of [1, 2]) {
        const ctx: TrendContext = {
          end,
          firstDay: null,
          lastFull: addDays(end, -back),
          days: new Set(),
          filling: new Set(),
        };
        for (const id of COMPARE_PRESETS) {
          const { a } = presetRanges(id, ctx);
          farthest = Math.max(farthest, (ms(end) - ms(a.from)) / 86_400_000);
          if (a.from < dailyStart) misses.push(`${end} L−${back} ${id}`);
        }
      }
    }
    expect(misses).toEqual([]);
    // The look-back is month over month's farthest reach, and no more.
    expect(farthest).toBe(PRESET_LOOKBACK_DAYS);
  });
});

describe("compactTrend", () => {
  const periods = ["2026-11-02", "2026-11-03"];
  const row = (
    period: string,
    owner: string,
    label: string,
    h: number,
    main = 0,
    pr = 0
  ) => ({
    period,
    owner,
    label,
    runner_hours: h,
    main_runner_hours: main,
    pr_runner_hours: pr,
  });
  const day = (
    d: string,
    label: string,
    h: number,
    main = 0,
    pr = 0,
    rows: { pr_rows: number | string; other_rows: number | string } = {
      pr_rows: 0,
      other_rows: 0,
    }
  ) => ({
    day_utc: d,
    label,
    runner_hours: h,
    main_runner_hours: main,
    pr_runner_hours: pr,
    ...rows,
  });

  test("names owners and labels once, most runner-hours first; cells as sorted index tuples with their push:main and PR hours, empty ones and periods outside the window left out; each day's pushes to main and active PRs", () => {
    expect(
      compactTrend(
        periods,
        [
          row("2026-11-03", "nn", "linux.2xlarge", 1, 0, 0.75),
          row("2026-11-02", "inductor", "linux.g6", 5, 2, 1.5),
          row("2026-11-02", "nn", "linux.g6", 2, 0.5),
          row("2026-11-03", "inductor", "linux.2xlarge", 0),
          row("2026-10-26", "inductor", "linux.g6", 9),
        ],
        [
          day("2026-11-03", "linux.2xlarge", 1, 0, 0.75),
          day("2026-11-02", "linux.g6", 7, 2.5, 1.5),
          // Before the periods: its label is named after theirs.
          day("2026-03-01", "macos-m1-stable", 50, 10),
        ],
        [
          { day_utc: "2026-11-02", pushes: "48" },
          { day_utc: "2026-03-01", pushes: 20 },
          // A day the rollup does not hold.
          { day_utc: "2026-11-04", pushes: 58 },
        ],
        [
          { day_utc: "2026-11-02", active_prs: "412" },
          { day_utc: "2026-11-03", active_prs: 380 },
          // A day the rollup does not hold.
          { day_utc: "2026-11-04", active_prs: 401 },
        ]
      )
    ).toEqual({
      owners: ["inductor", "nn"],
      labels: ["linux.g6", "linux.2xlarge", "macos-m1-stable"],
      cells: [
        [0, 0, 0, 5, 2, 1.5],
        [0, 1, 0, 2, 0.5, 0],
        [1, 1, 1, 1, 0, 0.75],
      ],
      daily: {
        days: ["2026-03-01", "2026-11-02", "2026-11-03"],
        filling: [],
        pushes: [20, 48, 0],
        active_prs: [0, 412, 380],
        pr_unclassified: [],
        cells: [
          [0, 2, 50, 10, 0],
          [1, 0, 7, 2.5, 1.5],
          [2, 1, 1, 0, 0.75],
        ],
      },
    });
  });

  test("a day whose rows of every workflow hold other and no pull_request or ciflow trigger has no PR-trigger split; one with PR rows, or with neither, has", () => {
    const out = compactTrend(
      periods,
      [],
      [
        // Unclassified: other rows in two groups, PR rows in none, the
        // rows outside the scope (label '') counted with the rest.
        day("2026-11-01", "linux.g6", 3, 0, 0, { pr_rows: 0, other_rows: 4 }),
        day("2026-11-01", "", 0, 0, 0, { pr_rows: "0", other_rows: "9" }),
        // Classified: one group outside the scope holds PR rows.
        day("2026-11-02", "linux.g6", 3, 0, 0, { pr_rows: 0, other_rows: 4 }),
        day("2026-11-02", "", 0, 0, 0, { pr_rows: 2, other_rows: 1 }),
        // Only pushes to main: nothing to split.
        day("2026-11-03", "linux.g6", 3, 3, 0, { pr_rows: 0, other_rows: 0 }),
        // Rows of neither trigger: nothing to split.
        day("2026-11-04", "linux.g6", 3),
      ],
      [],
      []
    );
    expect(out.daily.days).toEqual([
      "2026-11-01",
      "2026-11-02",
      "2026-11-03",
      "2026-11-04",
    ]);
    expect(out.daily.pr_unclassified).toEqual(["2026-11-01"]);
    // No active-PR rows: every day reads 0.
    expect(out.daily.active_prs).toEqual([0, 0, 0, 0]);
  });

  test("a day the scope ran nothing on is still a day with data; a day computed before its jobs finished is filling", () => {
    const out = compactTrend(
      periods,
      [row("2026-11-02", "inductor", "linux.g6", 5)],
      [
        { ...day("2026-11-02", "linux.g6", 5), filling: 0 },
        // The rows outside the scope, folded into label '' at 0 h.
        { ...day("2026-11-03", "", 0), filling: 1 },
      ],
      [],
      []
    );
    expect(out.labels).toEqual(["linux.g6"]);
    expect(out.daily).toEqual({
      days: ["2026-11-02", "2026-11-03"],
      filling: ["2026-11-03"],
      pushes: [0, 0],
      active_prs: [0, 0],
      pr_unclassified: [],
      cells: [[0, 0, 5, 0, 0]],
    });
  });

  test("loses no runner-hour: the cells hold the rows', the daily totals the daily rows', PR hours alike", () => {
    const rows = [
      row("2026-11-02", "inductor", "linux.g6", 5.25, 0, 2),
      row("2026-11-02", "unattributed:no_owner", "linux.g6", 0.5, 0, 0.25),
      row("2026-11-03", "nn", "linux.2xlarge", 3, 1, 1.5),
    ];
    const daily = [
      day("2026-11-02", "linux.g6", 5.75, 0, 2.25),
      day("2026-11-03", "linux.2xlarge", 3, 1, 1.5),
    ];
    const out = compactTrend(periods, rows, daily, [], []);
    const total = (xs: number[]) => xs.reduce((a, b) => a + b, 0);
    expect(total(out.cells.map((c) => c[3]))).toBe(8.75);
    expect(total(out.daily.cells.map((c) => c[2]))).toBe(8.75);
    expect(total(out.cells.map((c) => c[5]))).toBe(3.75);
    expect(total(out.daily.cells.map((c) => c[4]))).toBe(3.75);
  });
});

describe("getCostTrend", () => {
  afterEach(() => jest.restoreAllMocks());

  test("asks the cells, the daily totals, the pushes to main and the active PRs over their windows, in parallel, the first two in the scope, none heavy, and answers its schema", async () => {
    const query = jest
      .spyOn(clickhouse, "queryClickhouse")
      .mockImplementation(async (_sql, _params, id) =>
        id === "tests_cost_trend"
          ? [
              {
                period: "2026-11-02",
                owner: "inductor",
                label: "linux.g6",
                runner_hours: 4,
                main_runner_hours: 1,
                pr_runner_hours: 2,
              },
            ]
          : id === "tests_cost_trend_daily"
          ? [
              {
                day_utc: "2026-11-02",
                label: "linux.g6",
                runner_hours: 4,
                main_runner_hours: 1,
                pr_runner_hours: 2,
                pr_rows: "12",
                other_rows: "3",
                filling: 0,
              },
              {
                day_utc: "2026-11-03",
                label: "linux.g6",
                runner_hours: 3,
                main_runner_hours: 1,
                pr_runner_hours: 0,
                pr_rows: "0",
                other_rows: "7",
                filling: 0,
              },
            ]
          : id === "tests_cost_trend_active_prs"
          ? [{ day_utc: "2026-11-02", active_prs: 412 }]
          : [{ day_utc: "2026-11-02", pushes: "48" }]
      );
    const answer = await getCostTrend(
      {
        repo: "pytorch/pytorch",
        rollup: "week",
        workflow: ["pull", "trunk"],
        attribution: "occupancy",
      },
      NOW
    );
    expect(query.mock.calls.map((c) => c[2])).toEqual([
      "tests_cost_trend",
      "tests_cost_trend_daily",
      "tests_cost_trend_pushes",
      "tests_cost_trend_active_prs",
    ]);
    expect(query.mock.calls[0][0]).toBe(trendQuery("week"));
    expect(query.mock.calls[1][0]).toBe(trendDailyQuery());
    expect(query.mock.calls[2][0]).toBe(trendPushesQuery());
    expect(query.mock.calls[3][0]).toBe(activePrsQuery("window"));
    // Pushes to main and active PRs are the repository's, whatever the
    // scope, over the daily totals' days.
    for (const call of [query.mock.calls[2], query.mock.calls[3]]) {
      expect(call[1]).toEqual({
        repo: "pytorch/pytorch",
        start: "2026-01-01 00:00:00.000",
        end: "2026-11-05 00:00:00.000",
      });
    }
    expect(query.mock.calls[0][1]).toEqual({
      repo: "pytorch/pytorch",
      workflows: ["pull", "trunk"],
      start: "2026-05-11 00:00:00.000",
      end: "2026-11-05 00:00:00.000",
    });
    expect(query.mock.calls[1][1]).toMatchObject({
      start: "2026-01-01 00:00:00.000",
      workflows: ["pull", "trunk"],
    });
    // About 0.4 CPU-seconds today and 3 for a year of months, the pushes
    // about a second: not heavy.
    expect(query.mock.calls.map((c) => c[4])).toEqual([
      undefined,
      undefined,
      undefined,
      undefined,
    ]);
    // Only the active PRs are kept by the server's query cache.
    expect(query.mock.calls.map((c) => c[3])).toEqual([
      undefined,
      undefined,
      undefined,
      true,
    ]);
    expect(CostTrendSchema.safeParse(answer).success).toBe(true);
    expect(answer).toMatchObject({
      rollup: "week",
      workflows: ["pull", "trunk"],
      start: "2026-05-11",
      end: "2026-11-05",
      cells: [[25, 0, 0, 4, 1, 2]],
      daily: {
        start: "2026-01-01",
        days: ["2026-11-02", "2026-11-03"],
        pushes: [48, 0],
        active_prs: [412, 0],
        pr_unclassified: ["2026-11-03"],
        cells: [
          [0, 0, 4, 1, 2],
          [1, 0, 3, 1, 0],
        ],
      },
    });
  });

  test("issues the four queries before awaiting any: wall time is the slowest, not the sum", async () => {
    const pending: ((_rows: unknown[]) => void)[] = [];
    jest
      .spyOn(clickhouse, "queryClickhouse")
      .mockImplementation(
        () => new Promise((resolve) => pending.push(resolve as never))
      );
    const answer = getCostTrend(
      { repo: "pytorch/pytorch", rollup: "day", attribution: "occupancy" },
      NOW
    );
    await Promise.resolve();
    expect(pending).toHaveLength(4);
    for (const resolve of pending) resolve([]);
    await expect(answer).resolves.toMatchObject({
      daily: { days: [], active_prs: [], pr_unclassified: [] },
    });
  });

  test("in January the daily totals and pushes read 92 days back, the cells their periods", async () => {
    const query = jest
      .spyOn(clickhouse, "queryClickhouse")
      .mockResolvedValue([]);
    const answer = await getCostTrend(
      {
        repo: "pytorch/pytorch",
        rollup: "day",
        periods: 49,
        attribution: "occupancy",
      },
      new Date("2027-01-02T06:00:00Z")
    );
    expect(
      query.mock.calls.map((c) => (c[1] as { start: string }).start)
    ).toEqual([
      "2026-11-14 00:00:00.000",
      "2026-10-02 00:00:00.000",
      "2026-10-02 00:00:00.000",
      "2026-10-02 00:00:00.000",
    ]);
    expect([answer.start, answer.daily.start]).toEqual([
      "2026-11-14",
      "2026-10-02",
    ]);
  });

  test("every workflow when none is asked for", async () => {
    const query = jest
      .spyOn(clickhouse, "queryClickhouse")
      .mockResolvedValue([]);
    const answer = await getCostTrend(
      { repo: "pytorch/pytorch", rollup: "day", attribution: "occupancy" },
      NOW
    );
    expect(query.mock.calls[0][1]).toMatchObject({ workflows: [] });
    expect(answer.workflows).toEqual([]);
  });

  test("each rollup's SQL starts its periods as periodStart does, and reads each day's latest computation", () => {
    expect(trendQuery("day")).toContain("toString(day) AS period");
    expect(trendQuery("week")).toContain("toString(toMonday(day)) AS period");
    expect(trendQuery("month")).toContain(
      "toString(toStartOfMonth(day)) AS period"
    );
    for (const sql of [trendQuery("day"), trendDailyQuery()]) {
      expect(sql).toContain("(day, computed_at) IN (");
      expect(sql).toContain("{workflows: Array(String)}");
      expect(sql).not.toContain("OVER (");
    }
    // An alias named day would stand for the column in WHERE.
    expect(trendDailyQuery()).not.toMatch(/AS day\b/);
  });
});

function get(query: RawQuery = { repo: "pytorch/pytorch" }) {
  return callRoute(GET, "/api/tests/cost/trend", query);
}

describe("app/api/tests/cost/trend", () => {
  let getTrend: jest.SpyInstance;

  beforeEach(() => {
    getTrend = jest.spyOn(trend, "getCostTrend").mockResolvedValue(ANSWER);
  });

  afterEach(() => {
    jest.restoreAllMocks();
  });

  test.each([
    {},
    { repo: "pytorch" },
    { repo: "pytorch/pytorch", rollup: "year" },
    { repo: "pytorch/pytorch", rollup: ["day", "week"] },
    { repo: "pytorch/pytorch", workflow: "" },
    { repo: "pytorch/pytorch", workflow: "x".repeat(101) },
    { repo: "pytorch/pytorch", window: "7d" },
    { repo: "pytorch/pytorch", owner: "inductor" },
    // Rates stay in the browser.
    { repo: "pytorch/pytorch", rates: "{}" },
    { repo: "pytorch/pytorch", periods: "401" },
    { repo: "pytorch/pytorch", periods: "0" },
    { repo: "pytorch/pytorch", periods: "1.5" },
    { repo: "pytorch/pytorch", periods: "many" },
  ])(
    "rejects invalid or unsupported parameters before querying %j",
    async (query) => {
      const res = await get(query);
      expect(res.status).toBe(400);
      expect(res.body.code).toBe("invalid_parameters");
      expect(ErrorResponseSchema.parse(res.body)).toEqual(res.body);
      expect(getTrend).not.toHaveBeenCalled();
    }
  );

  test("answers days by default for every workflow, cached privately for ten minutes", async () => {
    const res = await get();
    expect(res.status).toBe(200);
    expect(getTrend).toHaveBeenCalledWith({
      repo: "pytorch/pytorch",
      rollup: "day",
      attribution: "occupancy",
    });
    expect(res.body).toEqual(ANSWER);
    expect(res.headers.get("Cache-Control")).toBe("private, max-age=600");
    expect(res.headers.get("Vary")).toBe("Authorization, Cookie");
  });

  test("takes a rollup and the workflows once each, sorted", async () => {
    const res = await get({
      repo: "pytorch/pytorch",
      rollup: "month",
      workflow: ["trunk", "pull", "trunk"],
    });
    expect(res.status).toBe(200);
    expect(getTrend).toHaveBeenCalledWith({
      repo: "pytorch/pytorch",
      rollup: "month",
      workflow: ["pull", "trunk"],
      attribution: "occupancy",
    });
  });

  test("takes periods up to 400 as a number", async () => {
    const res = await get({ repo: "pytorch/pytorch", periods: "366" });
    expect(res.status).toBe(200);
    expect(getTrend).toHaveBeenCalledWith({
      repo: "pytorch/pytorch",
      rollup: "day",
      periods: 366,
      attribution: "occupancy",
    });
    const over = await get({ repo: "pytorch/pytorch", periods: "401" });
    expect(over.body.issues).toEqual([
      {
        path: ["periods"],
        message: "periods must be a whole number from 1 to 400",
      },
    ]);
  });

  test("logs query failures and answers 500 without exposing details", async () => {
    getTrend.mockRejectedValue(new Error("private database connection failed"));
    const consoleError = jest
      .spyOn(console, "error")
      .mockImplementation(() => {});
    const res = await get();
    expect(res.status).toBe(500);
    expect(res.body).toEqual({
      error: "Failed to compute the runner-hours trend",
      code: "internal_error",
    });
    expect(consoleError).toHaveBeenCalled();
  });
});

describe("trend OpenAPI", () => {
  const document = buildOpenApiDocument();
  const operation = (document.paths["/api/tests/cost/trend"] as any).get;
  const schemas = document.components.schemas as Record<string, any>;

  test("documents the repository, a rollup of day, week or month, and repeated workflows", () => {
    expect(operation.operationId).toBe("getTestsCostTrend");
    expect(operation.tags).toEqual(["tests"]);
    expect(operation.parameters).toEqual(costTrendQueryParameters());
    expect(operation.parameters.map((p: any) => p.name)).toEqual([
      "repo",
      "rollup",
      "workflow",
      "periods",
      "attribution",
    ]);
    const rollup = operation.parameters.find((p: any) => p.name === "rollup");
    expect(rollup.schema).toMatchObject({
      enum: ["day", "week", "month"],
      default: "day",
    });
  });

  test("answers CostTrend, compact, with no prices; errors for bad parameters and failures, no 429", () => {
    expect(
      operation.responses["200"].content["application/json"].schema
    ).toEqual({ $ref: "#/components/schemas/CostTrend" });
    for (const status of ["400", "500"]) {
      expect(
        operation.responses[status].content["application/json"].schema
      ).toEqual({ $ref: "#/components/schemas/ErrorResponse" });
    }
    expect(operation.responses).not.toHaveProperty("429");
    expect(schemas.CostTrend.properties.cells.description).toMatch(
      /\[period, owner, label, runner_hours, main_runner_hours, pr_runner_hours\]/
    );
    expect(operation.description).toMatch(/The API holds no prices/);
    expect(Object.keys(schemas.CostTrend.properties)).not.toEqual(
      expect.arrayContaining([expect.stringMatching(/cost|rate|price|budget/i)])
    );
  });
});
