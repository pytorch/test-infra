// The example trend answer beside this file, trend.json (an answer of GET
// /api/tests/cost/trend by day), checked against itself and the schema: A's
// and B's runner-hours, push:main runner-hours and pushes, PR-triggered
// runner-hours and active PRs, each day's totals as its cells summed over the
// owners, and no negative hour. Then the Growth tab against the Overview on
// trend.json and growth_trend.json: an owner's push:main hours per commit
// pooled over any whole days, its buckets summed, are the Overview's for the
// owner's scope; days still filling or missing from the daily totals are in
// no pooled Growth value, by design.

import type { BarsScope, Day, DayRange } from "lib/api/tests/cost/contracts";
import { addDays } from "lib/api/tests/cost/contracts";
import { type CostTrend, CostTrendSchema } from "lib/api/tests/cost/types";
import { CAPACITY_BUCKETS } from "lib/tests/cost/capacity";
import { foldBars, trendDayCells } from "lib/tests/cost/fold";
import {
  GROWTH_WINDOWS,
  growthCalendar,
  ownerGrowth,
  ownerHours,
  pooledOver,
} from "lib/tests/cost/growth";
import { shownRange, trendContext } from "lib/tests/cost/select";
import { spanTotals, trendStacks } from "lib/tests/cost/stacks";
import GROWTH_TREND_JSON from "./growth_trend.json";
import TREND_JSON from "./trend.json";

const answer = CostTrendSchema.parse(TREND_JSON);

const sum = (xs: Iterable<number>) => Array.from(xs).reduce((a, b) => a + b, 0);
const inRange = (day: string, from: string, to: string) =>
  day >= from && day <= to;
// Oct 22 – Oct 28 and Oct 29 – Nov 4.
const A_DAYS = ["2026-10-22", "2026-10-28"] as const;
const B_DAYS = ["2026-10-29", "2026-11-04"] as const;

// trend.json's cells on some days, from the JSON alone: [owner, label,
// runner-hours, push:main runner-hours].
function cellsOn(
  days: readonly [string, string]
): [string, string, number, number][] {
  return answer.cells
    .filter(([p]) => inRange(answer.periods[p], ...days))
    .map(([, o, l, h, main]) => [answer.owners[o], answer.labels[l], h, main]);
}

describe("the example answers", () => {
  test("trend.json holds 259 runner-hours over A's 7 days and 266 over B's, 68.25 and 75.25 of them of pushes to main, over 70 and 56 pushes", () => {
    for (const [days, hours, main, pushes] of [
      [A_DAYS, 259, 68.25, 70],
      [B_DAYS, 266, 75.25, 56],
    ] as const) {
      const cells = cellsOn(days);
      expect(sum(cells.map((c) => c[2]))).toBe(hours);
      expect(sum(cells.map((c) => c[3]))).toBe(main);
      const daily = answer.daily.days.flatMap((day, d) =>
        inRange(day, days[0], days[1]) ? [answer.daily.pushes[d]] : []
      );
      expect(daily).toHaveLength(7);
      expect(sum(daily)).toBe(pushes);
    }
  });

  test("each day's totals are its cells summed over the owners", () => {
    for (const [d, day] of answer.daily.days.entries()) {
      const p = answer.periods.indexOf(day);
      if (p < 0) continue;
      const byLabel = (rows: [number, number, number][]) => {
        const m = new Map<number, [number, number]>();
        for (const [l, h, main] of rows) {
          const t = m.get(l) ?? [0, 0];
          m.set(l, [t[0] + h, t[1] + main]);
        }
        return m;
      };
      expect(
        byLabel(
          answer.daily.cells
            .filter((c) => c[0] === d)
            .map(([, l, h, main]) => [l, h, main])
        )
      ).toEqual(
        byLabel(
          answer.cells
            .filter((c) => c[0] === p)
            .map(([, , l, h, main]) => [l, h, main])
        )
      );
    }
  });

  test("no hour is negative, and every cell's push:main hours are part of its runner-hours", () => {
    const tuples = [
      ...answer.cells.map(([, , , h, main]) => [h, main]),
      ...answer.daily.cells.map(([, , h, main]) => [h, main]),
    ];
    for (const [h, main] of tuples) {
      expect(main).toBeGreaterThanOrEqual(0);
      expect(main).toBeLessThanOrEqual(h);
    }
  });

  test("the schemas refuse a negative runner-hour", () => {
    const negative = (cells: unknown) => ({ ...TREND_JSON, cells });
    expect(
      CostTrendSchema.safeParse(negative([[0, 0, 0, -1, 0, 0]])).success
    ).toBe(false);
    expect(
      CostTrendSchema.safeParse(negative([[0, 0, 0, 1, -0.5, 0]])).success
    ).toBe(false);
    expect(
      CostTrendSchema.safeParse(negative([[0, 0, 0, 1, 0, -0.5]])).success
    ).toBe(false);
    expect(
      CostTrendSchema.safeParse({
        ...TREND_JSON,
        daily: { ...TREND_JSON.daily, cells: [[0, 0, -2, 0, 0]] },
      }).success
    ).toBe(false);
    expect(
      CostTrendSchema.safeParse(negative([[0, 0, 0, 1, 0, 0]])).success
    ).toBe(true);
  });

  test("trend.json's PR hours: 111 over A's 6 days with a PR split and 30 active PRs, 133 over B's 7 and 28; none on a day without a split", () => {
    const split = (day: string) => !answer.daily.pr_unclassified.includes(day);
    for (const [days, prHours, activePrs, splitDays] of [
      [A_DAYS, 111, 30, 6],
      [B_DAYS, 133, 28, 7],
    ] as const) {
      const cells = answer.cells.filter(([p]) =>
        inRange(answer.periods[p], days[0], days[1])
      );
      expect(sum(cells.map((c) => c[5]))).toBe(prHours);
      const on = answer.daily.days.flatMap((day, d) =>
        inRange(day, days[0], days[1]) && split(day) ? [d] : []
      );
      expect(on).toHaveLength(splitDays);
      expect(sum(on.map((d) => answer.daily.active_prs[d]))).toBe(activePrs);
    }
    expect(answer.daily.active_prs).toHaveLength(answer.daily.days.length);
    for (const day of answer.daily.pr_unclassified) {
      expect(answer.daily.days).toContain(day);
    }
    for (const [p, , , h, main, pr] of answer.cells) {
      expect(pr).toBeGreaterThanOrEqual(0);
      // PR-triggered and push:main hours are apart, both part of the cell's.
      expect(main + pr).toBeLessThanOrEqual(h);
      if (!split(answer.periods[p])) expect(pr).toBe(0);
    }
    // Each day's PR hours are its cells' summed over the owners.
    for (const [d, day] of answer.daily.days.entries()) {
      const p = answer.periods.indexOf(day);
      if (p < 0) continue;
      for (const l of answer.labels.keys()) {
        expect(
          sum(
            answer.daily.cells
              .filter((c) => c[0] === d && c[1] === l)
              .map((c) => c[4])
          )
        ).toBe(
          sum(
            answer.cells
              .filter((c) => c[0] === p && c[2] === l)
              .map((c) => c[5])
          )
        );
      }
    }
  });
});

// The Overview's per commit over a range for one owner: its cells alone
// (the owner's scope, as /series answers it) through trendDayCells →
// foldBars → trendStacks → spanTotals.
const ROOT: BarsScope = {
  trail: [],
  root: "o",
  by: "o",
  fromTrend: true,
  preview: false,
  hover: null,
};
function overview(trend: CostTrend, owner: string, range: DayRange) {
  const o = trend.owners.indexOf(owner);
  const scoped = { ...trend, cells: trend.cells.filter((c) => c[1] === o) };
  const ctx = trendContext(scoped);
  const fold = foldBars(
    trendDayCells(scoped),
    "day",
    shownRange("day", scoped.periods.length, ctx.end),
    ctx
  );
  const stacks = trendStacks(fold, {
    repo: scoped.repo,
    unit: "hours",
    per: "commit",
    pricer: null,
    scope: ROOT,
    colored: [],
  });
  return spanTotals(fold, stacks, range);
}

// Growth's, the three buckets summed: over a range, and per N-day window.
function growthOver(trend: CostTrend, owner: string, range: DayRange) {
  const hours = ownerHours(trend, growthCalendar(trend), owner);
  const pooled = CAPACITY_BUCKETS.map((b) => pooledOver(hours, b, range));
  return pooled.some((p) => p.value === null)
    ? null
    : pooled.reduce((sum, p) => sum + (p.value ?? 0), 0);
}
function growthWindows(trend: CostTrend, owner: string, n: number) {
  const calendar = growthCalendar(trend);
  const buckets = ownerGrowth(ownerHours(trend, calendar, owner), {
    window: n,
    baseline: null,
    growthPct: 25,
  });
  return calendar.days.map((day, i) => {
    const values = buckets.map((g) => g.value[i]);
    return {
      day,
      value: values.some((v) => v === null)
        ? null
        : values.reduce((sum: number, v) => sum + (v ?? 0), 0),
    };
  });
}
const windowEnding = (day: Day, n: number): DayRange => ({
  from: addDays(day, 1 - n),
  to: day,
});

const FIXTURES: [string, CostTrend][] = [
  ["trend.json", CostTrendSchema.parse(TREND_JSON)],
  ["growth_trend.json", CostTrendSchema.parse(GROWTH_TREND_JSON)],
];
const copy = (t: CostTrend): CostTrend => JSON.parse(JSON.stringify(t));

describe("Growth against the Overview", () => {
  test("every whole N-day window and range, every owner: the same h/commit", () => {
    // trend.json: pushes 10 then 8 a day, every cell with hours off main,
    // distributed absent its first 7 days; growth_trend.json: pushes from
    // 5 to 92 a day.
    for (const [name, trend] of FIXTURES) {
      const calendar = growthCalendar(trend);
      let compared = 0;
      for (const owner of trend.owners) {
        for (const n of GROWTH_WINDOWS) {
          for (const { day, value } of growthWindows(trend, owner, n)) {
            if (value === null) continue;
            const ov = overview(trend, owner, windowEnding(day, n));
            expect([name, owner, n, day, value]).toEqual([
              name,
              owner,
              n,
              day,
              expect.closeTo(ov.value, 9),
            ]);
            compared++;
          }
        }
        // The whole calendar, its first 28 days, and a range from before
        // the data (the days before it hold nothing in either).
        const first = calendar.days[0];
        const last = calendar.days[calendar.days.length - 1];
        for (const range of [
          { from: first, to: last },
          { from: first, to: addDays(first, 27) },
          { from: addDays(first, -30), to: addDays(first, 6) },
        ]) {
          expect(growthOver(trend, owner, range)).toBeCloseTo(
            overview(trend, owner, range).value,
            9
          );
        }
      }
      // N − 1 days at the start of each window size hold no value.
      expect(compared).toBe(
        trend.owners.length *
          GROWTH_WINDOWS.reduce((s, n) => s + calendar.days.length - n + 1, 0)
      );
    }
    // The reference: inductor, Dec 17 – 21.
    const [, growth] = FIXTURES[1];
    const dec = { from: "2026-12-17", to: "2026-12-21" };
    expect(overview(growth, "inductor", dec)).toMatchObject({
      pushes: 201,
      value: expect.closeTo(63.11984, 5),
    });
    expect(growthOver(growth, "inductor", dec)).toBeCloseTo(63.11984, 5);
  });

  test("a day still filling: in the Overview's span, in no pooled Growth value", () => {
    const trend = copy(FIXTURES[1][1]);
    trend.daily.filling = ["2026-12-21"];
    const dec = { from: "2026-12-17", to: "2026-12-21" };
    // The Overview reads Dec 21 as it is (and warns).
    expect(overview(trend, "inductor", dec).value).toBeCloseTo(63.11984, 5);
    // Growth withholds the 5-day value ending on it, and pools a range
    // over it from the whole days, as the Overview's span without it.
    const last = growthWindows(trend, "inductor", 5).at(-1);
    expect(last).toEqual({ day: "2026-12-21", value: null });
    const whole = overview(trend, "inductor", {
      from: "2026-12-17",
      to: "2026-12-20",
    }).value;
    expect(whole).toBeCloseTo(64.73448, 5);
    expect(growthOver(trend, "inductor", dec)).toBeCloseTo(whole, 9);
  });

  test("a day missing from the daily totals: its hours are in the Overview's span over no pushes, in no Growth value", () => {
    const trend = copy(FIXTURES[1][1]);
    const gone = "2026-11-10";
    const d = trend.daily.days.indexOf(gone);
    trend.daily.days.splice(d, 1);
    trend.daily.pushes.splice(d, 1);
    trend.daily.active_prs.splice(d, 1);
    const range = { from: "2026-11-08", to: "2026-11-12" };
    for (const owner of trend.owners) {
      const p = trend.periods.indexOf(gone);
      const o = trend.owners.indexOf(owner);
      const hoursThen = trend.cells
        .filter((c) => c[0] === p && c[1] === o)
        .reduce((sum, c) => sum + c[4], 0);
      expect(hoursThen).toBeGreaterThan(0);
      const ov = overview(trend, owner, range);
      expect(ov.days).toBe(5);
      expect(growthOver(trend, owner, range)).toBeCloseTo(
        (ov.hours - hoursThen) / ov.pushes,
        9
      );
      // Every window holding it has no Growth value.
      for (const { day, value } of growthWindows(trend, owner, 5)) {
        if (day >= gone && day <= addDays(gone, 4)) expect(value).toBeNull();
      }
    }
  });
});
