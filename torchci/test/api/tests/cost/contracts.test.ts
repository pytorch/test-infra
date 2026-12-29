// The drill, bars, banner and cases answers' zod schemas infer exactly the interfaces the page codes
// against (lib/api/tests/cost/contracts.ts), every answer's echo
// rebuilds the URL that asked for it, and the one trend request holds every
// day the page reads hours on.
import {
  addDays,
  casesEcho,
  type CostCases,
  costCasesUrl,
  type CostCoverage,
  type CostCoverageJobs,
  costCoverageJobsUrl,
  costCoverageUrl,
  type CostOwners,
  costOwnersUrl,
  type CostScope,
  costScopeUrl,
  type CostSeries,
  costSeriesUrl,
  costTrendDaysUrl,
  coverageEcho,
  current,
  type Day,
  type DayRange,
  daysIn,
  decodeTrail,
  DEFAULT_SHOW,
  encodeTrail,
  FACTS_DAYS,
  jobsEcho,
  MAX_TREND_DAYS,
  ownersEcho,
  scopeEcho,
  seriesEcho,
  trendEcho,
  trendNeedDays,
  type TrendsQuery,
} from "lib/api/tests/cost/contracts";
import { parseTrail } from "lib/api/tests/cost/parameters";
import { compactTrend, trendWindow } from "lib/api/tests/cost/trend";
import {
  CostCasesSchema,
  CostCoverageJobsSchema,
  CostCoverageSchema,
  CostOwnersSchema,
  CostScopeSchema,
  CostSeriesSchema,
  type CostTrend,
} from "lib/api/tests/cost/types";
import {
  resolveCompare,
  shownRange,
  trendContext,
} from "lib/tests/cost/select";
import { trendNeedRanges } from "lib/tests/cost/trendNeed";
import type { z } from "zod/v4";

// Assignable both ways, checked by tsc: a field added, dropped or retyped on
// either side fails the type check.
type Both<A, B> = [A] extends [B] ? ([B] extends [A] ? true : false) : false;
const exact = <T extends true>(t: T) => t;
exact<Both<z.infer<typeof CostScopeSchema>, CostScope>>(true);
exact<Both<z.infer<typeof CostSeriesSchema>, CostSeries>>(true);
exact<Both<z.infer<typeof CostCasesSchema>, CostCases>>(true);
exact<Both<z.infer<typeof CostCoverageSchema>, CostCoverage>>(true);
exact<Both<z.infer<typeof CostCoverageJobsSchema>, CostCoverageJobs>>(true);
exact<Both<z.infer<typeof CostOwnersSchema>, CostOwners>>(true);

const A = { from: "2026-11-05", to: "2026-11-11" };
const B = { from: "2026-11-12", to: "2026-11-18" };
const TRAIL = decodeTrail("o:inductor;m:Linux%20x86_64%20avx512");
const SIDE = {
  days: [],
  pushes: [],
  filling: [],
  active_prs: [],
  pr_unclassified: [],
};

describe("the drill, bars, banner and cases answers", () => {
  test("each echo rebuilds its request's URL, workflows in any order", () => {
    const scope = CostScopeSchema.parse({
      repo: "pytorch/pytorch",
      workflows: ["pull", "trunk"],
      attribution: "occupancy",
      trail: TRAIL,
      by: "f",
      a: A,
      b: B,
      piece: "week",
      sides: [SIDE, SIDE],
      pieces: [{ side: 1, from: "2026-11-12", to: "2026-11-15" }],
      children: ["test/test_ops.py"],
      info: [{ coOwners: ["inductor", "module: tests"] }],
      labels: ["linux.2xlarge"],
      cells: [[1, 0, 0, 0, 1.5, 0.25, 0.5]],
      tests: [[1, 0, 1, 0]],
      query_duration_ms: 1,
    });
    expect(scopeEcho(scope)).toBe(
      costScopeUrl("pytorch/pytorch", ["trunk", "pull"], A, B, TRAIL, "f")
    );
    const series = CostSeriesSchema.parse({
      repo: "pytorch/pytorch",
      workflows: [],
      attribution: "occupancy",
      trail: [],
      by: "o",
      from: "2026-10-08",
      to: "2026-11-18",
      days: ["2026-11-18"],
      pushes: [86],
      filling: [],
      active_prs: [418],
      pr_unclassified: [],
      children: ["inductor"],
      rest: false,
      labels: ["x"],
      cells: [[0, 0, 0, 2, 1, 0.5]],
      query_duration_ms: 1,
    });
    const range = { from: "2026-10-08", to: "2026-11-18" };
    expect(seriesEcho(series)).toBe(
      costSeriesUrl("pytorch/pytorch", [], [], "o", range)
    );
    const cases = CostCasesSchema.parse({
      repo: "pytorch/pytorch",
      file: "test/test_ops.py",
      machine: "NVIDIA L4",
      environment: null,
      a: { ...A, covered_from: "2026-11-06", covered_days: 6 },
      b: { ...B, covered_from: "2026-11-12", covered_days: 7 },
      status: "too_big",
      lanes: [
        { environment: "6736396900082420103", estimate: 300, tooBig: true },
      ],
      environments: [],
      env_vars: [],
      tests: [],
      configs: [],
      cells: [],
      ranked_of: 0,
      query_duration_ms: 1,
    });
    expect(casesEcho(cases)).toBe(
      costCasesUrl("pytorch/pytorch", "test/test_ops.py", "NVIDIA L4", A, B)
    );
    const coverage = CostCoverageSchema.parse({
      repo: "pytorch/pytorch",
      workflows: ["trunk"],
      attribution: "occupancy",
      ...B,
      days: [],
      labels: [],
      cells: [],
      with_reports_h: 0,
      owned_h: 0,
      query_duration_ms: 1,
    });
    expect(coverageEcho(coverage)).toBe(
      costCoverageUrl("pytorch/pytorch", ["trunk"], B)
    );
    const jobs = CostCoverageJobsSchema.parse({
      repo: "pytorch/pytorch",
      org: "pytorch",
      ...B,
      repos: 21,
      labels: [],
      cells: [],
      query_duration_ms: 1,
    });
    expect(jobsEcho(jobs)).toBe(costCoverageJobsUrl("pytorch/pytorch", B));
    for (const piece of [null, "day"] as const) {
      const owners = CostOwnersSchema.parse({
        repo: "pytorch/pytorch",
        workflows: ["pull", "trunk"],
        attribution: "occupancy",
        ...B,
        piece,
        days: ["2026-11-12"],
        filling: [],
        rows: [
          {
            owner: "inductor",
            workflow: "pull",
            machine: "NVIDIA L4",
            machine_source: "environment",
            label: "x",
            runner_hours: 2,
          },
        ],
        machines: [],
        unprobed_labels: [],
        cells: piece === "day" ? [[0, 0, 2]] : [],
        method: "",
        query_duration_ms: 1,
      });
      expect(ownersEcho(owners)).toBe(
        costOwnersUrl(
          "pytorch/pytorch",
          ["trunk", "pull"],
          B,
          piece ?? undefined
        )
      );
    }
    // A kept answer for another URL is not current.
    expect(
      current(jobs, costCoverageJobsUrl("pytorch/pytorch", A), jobsEcho)
    ).toBeUndefined();
    expect(
      current(jobs, costCoverageJobsUrl("pytorch/pytorch", B), jobsEcho)
    ).toBe(jobs);
  });

  test("attribution=test_ratio is in every URL that splits time among files and its answer's echo; occupancy, the default, in none", () => {
    const repo = "pytorch/pytorch";
    const urls = (attribution?: "occupancy" | "test_ratio") => [
      costTrendDaysUrl(repo, ["pull"], 49, attribution),
      costScopeUrl(repo, ["pull"], A, B, TRAIL, "f", "day", attribution),
      costSeriesUrl(repo, ["pull"], TRAIL, "f", B, attribution),
      costCoverageUrl(repo, ["pull"], B, attribution),
      costOwnersUrl(repo, ["pull"], B, "day", attribution),
    ];
    expect(urls("occupancy")).toEqual(urls());
    for (const url of urls()) expect(url).not.toContain("attribution");
    for (const url of urls("test_ratio")) {
      // Before the workflows, which apiUrl appends last.
      expect(url).toMatch(/[?&]attribution=test_ratio(&workflow=pull)?$/);
    }
    // Echoes: an answer for test_ratio is not current for the occupancy URL.
    const owners = CostOwnersSchema.parse({
      repo,
      workflows: ["pull"],
      attribution: "test_ratio",
      ...B,
      piece: null,
      days: [],
      filling: [],
      rows: [],
      machines: [],
      unprobed_labels: [],
      cells: [],
      method: "",
      query_duration_ms: 1,
    });
    expect(ownersEcho(owners)).toBe(
      costOwnersUrl(repo, ["pull"], B, undefined, "test_ratio")
    );
    expect(
      current(owners, costOwnersUrl(repo, ["pull"], B), ownersEcho)
    ).toBeUndefined();
    const trend: CostTrend = {
      repo,
      rollup: "day",
      workflows: [],
      attribution: "test_ratio",
      start: "2026-11-18",
      end: "2026-11-19",
      periods: ["2026-11-18"],
      owners: [],
      labels: [],
      cells: [],
      daily: { start: "2026-11-18", ...SIDE, cells: [] },
      query_duration_ms: 1,
    };
    expect(trendEcho(trend)).toBe(costTrendDaysUrl(repo, [], 1, "test_ratio"));
    expect(trendEcho({ ...trend, attribution: "occupancy" })).toBe(
      costTrendDaysUrl(repo, [], 1)
    );
  });

  test("the API takes exactly the trails the page writes", () => {
    for (const text of [
      "",
      "o:inductor",
      "m:Unknown%20machine;o:unattributed%3Ano_owner",
      "o:inductor;m:NVIDIA%20L4;f:test%2Ftest_ops.py",
    ]) {
      expect(parseTrail(text)).toEqual(decodeTrail(text));
      expect(encodeTrail(parseTrail(text) ?? [])).toBe(text);
    }
    for (const text of [
      "o:a;o:b",
      "o:a b",
      "q:x",
      "o:",
      "f:x",
      "f:x;o:a",
      ";",
    ]) {
      expect([text, parseTrail(text)]).toEqual([text, null]);
    }
  });
});

// The page's trend URL (cost.tsx): periods= from today's clock, the URL's
// trends state and the answer kept, if any.
describe("trendNeedDays: the one trend request holds every day the page reads hours on", () => {
  const Q: TrendsQuery = {
    rollup: "day",
    show: null,
    cmp: null,
    a: null,
    b: null,
    per: "day",
    unit: "hours",
  };
  const periodsFor = (
    q: Partial<TrendsQuery>,
    today: Day,
    answer?: CostTrend
  ) => trendNeedDays(today, trendNeedRanges({ ...Q, ...q }, today, answer));
  // The server's answer to periods=n asked on today: data every day from Oct
  // 29, 2026, yesterday still filling or not.
  function answerFor(n: number, today: Day, filling: boolean): CostTrend {
    const w = trendWindow("day", new Date(`${today}T06:00:00Z`), n);
    const days: Day[] = [];
    for (
      let d = w.dailyStart < "2026-10-29" ? "2026-10-29" : w.dailyStart;
      d < w.end;
      d = addDays(d, 1)
    ) {
      days.push(d);
    }
    const yesterday = addDays(w.end, -1);
    const compact = compactTrend(
      w.periods,
      [],
      days.map((d) => ({
        day_utc: d,
        label: "linux.g6",
        runner_hours: 1,
        main_runner_hours: 0,
        pr_runner_hours: 0,
        filling: filling && d === yesterday ? 1 : 0,
        pr_rows: 1,
        other_rows: 0,
      })),
      [],
      []
    );
    return {
      repo: "pytorch/pytorch",
      rollup: "day",
      workflows: [],
      attribution: "occupancy",
      start: w.start,
      end: w.end,
      periods: w.periods,
      owners: compact.owners,
      labels: compact.labels,
      cells: compact.cells,
      daily: { start: w.dailyStart, ...compact.daily },
      query_duration_ms: 0,
    };
  }
  const holds = (answer: CostTrend, r: DayRange) =>
    r.from >= answer.start && r.to < answer.end;

  test("28 vs 28 under Day 42 holds A, which starts 57 days back, and the answer asks for the same URL", () => {
    for (const today of [
      "2026-12-27",
      "2027-01-05",
      "2027-03-15",
      "2027-11-20",
    ]) {
      const q = { cmp: "28v28" as const };
      // 49 periods (Day 42's) would leave 8 of A's 28 days out.
      expect(periodsFor({}, today)).toBe(49);
      const n = periodsFor(q, today);
      expect(n).toBe(64);
      for (const filling of [false, true]) {
        const answer = answerFor(n, today, filling);
        const c = resolveCompare({ ...Q, ...q }, trendContext(answer))!;
        expect(c.preset).toBe("28v28");
        expect(holds(answer, c.a) && holds(answer, c.b)).toBe(true);
        expect(periodsFor(q, today, answer)).toBe(n);
      }
    }
  });

  test("a URL's a before the window: its days and its neighbour b are held, Show untouched", () => {
    const today = "2026-12-03";
    const a = { from: "2026-09-01", to: "2026-09-07" };
    // Sep 1 – Dec 2 is 93 days, and a week.
    expect(periodsFor({ a }, today)).toBe(100);
    expect(periodsFor({ a, show: 14 }, today)).toBe(100);
    const answer = answerFor(100, today, false);
    const c = resolveCompare({ ...Q, a }, trendContext(answer))!;
    expect(c.b).toEqual({ from: "2026-09-08", to: "2026-09-14" });
    expect(holds(answer, c.a) && holds(answer, c.b)).toBe(true);
    expect(periodsFor({ a }, today, answer)).toBe(100);
    // An absolute b before an a: b's days count too.
    expect(
      periodsFor({ a: { from: "2026-11-01", to: "2026-11-07" }, b: a }, today)
    ).toBe(100);
    // A week rollup's a snaps to its Monday (Aug 31) first.
    expect(periodsFor({ rollup: "week", show: 4, a }, today)).toBe(101);
  });

  test("capped at 400 periods; never fewer than the facts' days and their week", () => {
    expect(MAX_TREND_DAYS).toBe(400);
    expect(
      periodsFor({ a: { from: "2025-06-01", to: "2025-06-07" } }, "2026-12-03")
    ).toBe(400);
    expect(
      trendNeedDays("2026-12-03", [{ from: "2020-01-01", to: "2020-01-01" }])
    ).toBe(400);
    expect(FACTS_DAYS + 7).toBe(35);
    expect(periodsFor({ show: 14 }, "2026-12-03")).toBe(35);
    expect(periodsFor({ show: 1 }, "2026-12-03")).toBe(35);
    expect(trendNeedDays("2026-12-03", [])).toBe(35);
    expect(trendNeedDays("2026-12-03", [null, undefined])).toBe(35);
  });

  test("A and B inside the window ask what the shown bars do, before and after the answer: no second request", () => {
    const cases: Partial<TrendsQuery>[] = [
      {},
      { show: 14 },
      { show: 90 },
      { show: 365 },
      { cmp: "7v7" },
      { show: 14, cmp: "7v7" },
      {
        a: { from: "2026-11-10", to: "2026-11-16" },
        b: { from: "2026-11-24", to: "2026-11-30" },
      },
      { b: { from: "2026-11-24", to: "2026-11-30" } },
      { rollup: "week", show: null },
      { rollup: "week", show: 13 },
      { rollup: "week", show: 6 },
      { rollup: "month", show: null },
      { rollup: "month", show: 6 },
      { rollup: "month", show: 4 },
      { cmp: "28v28", show: 90 },
    ];
    for (const today of ["2026-12-03", "2027-01-02", "2027-07-01"]) {
      for (const q of cases) {
        const t = { ...Q, ...q };
        if ((q.a || q.b) && today !== "2026-12-03") continue;
        const shown = shownRange(
          t.rollup,
          t.show ?? DEFAULT_SHOW[t.rollup],
          today
        );
        // The shown bars alone: what the page asked before A and B counted.
        const n = Math.max(35, Math.min(400, daysIn(shown) + 7));
        expect([today, q, periodsFor(q, today)]).toEqual([today, q, n]);
        for (const filling of [false, true]) {
          const answer = answerFor(n, today, filling);
          expect([today, q, filling, periodsFor(q, today, answer)]).toEqual([
            today,
            q,
            filling,
            n,
          ]);
        }
      }
    }
  });

  test("moving A earlier asks once more; the answer kept meanwhile changes nothing", () => {
    const today = "2026-12-03";
    const near = { a: { from: "2026-11-10", to: "2026-11-16" } };
    const far = { a: { from: "2026-10-01", to: "2026-10-07" } };
    expect(periodsFor(near, today)).toBe(49);
    const kept = answerFor(49, today, false);
    // Oct 1 – Dec 2 is 63 days, and a week.
    expect(periodsFor(far, today, kept)).toBe(70);
    expect(periodsFor(far, today, answerFor(70, today, false))).toBe(70);
  });
});
