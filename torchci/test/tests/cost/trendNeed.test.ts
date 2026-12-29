// The trend request against a year of history (synthetic, uneven hours every
// day from Oct 29, 2026): for every end date from Dec 4, 2026 to Dec 31,
// 2027, the page's URL (contracts.ts trendNeedDays of trendNeedRanges),
// the server's window (trendWindow, compactTrend) and the panel's folding
// (trendDayCells, foldBars, trendStacks, spanTotals) give A and B their
// true per-bar value, the presets their true availability, and the data
// start its true effect, with no second request once the answer is in.
// Days without data that move A and B off the first URL cost one more
// request, and an answer from before 00:00 UTC none.

import {
  addDays,
  type BarsScope,
  type Day,
  type DayRange,
  MAX_TREND_DAYS,
  type Per,
  type Rollup,
  type TrendContext,
  trendNeedDays,
  type TrendsQuery,
} from "lib/api/tests/cost/contracts";
import { compactTrend, trendWindow } from "lib/api/tests/cost/trend";
import type { CostTrend } from "lib/api/tests/cost/types";
import { foldBars, rollupUnits, trendDayCells } from "lib/tests/cost/fold";
import {
  comparePresets,
  dataDays,
  resolveCompare,
  shownRange,
  trendContext,
  visibleRange,
} from "lib/tests/cost/select";
import { spanTotals, trendStacks } from "lib/tests/cost/stacks";
import { trendNeedRanges } from "lib/tests/cost/trendNeed";

const FIRST = "2026-10-29";
const ms = (d: Day) => Date.parse(`${d}T00:00:00Z`);
const index = (d: Day) => Math.round((ms(d) - ms(FIRST)) / 86_400_000);
// Each day's hours, push:main hours and pushes to main: uneven, so a side
// reading days it doesn't hold would show.
const hours = (d: Day) => 100 + ((index(d) * 37) % 101);
const mainHours = (d: Day) => hours(d) / 4;
const pushes = (d: Day) => 40 + (index(d) % 13);
// PR-triggered hours and active PRs, on days with a PR split: every day
// from Dec 10, 2026 (the days before were computed before the split).
const PR_SPLIT = "2026-12-10";
const prHours = (d: Day) => hours(d) / 2;
const activePrs = (d: Day) => 300 + ((index(d) * 11) % 97);
// Yesterday is still filling on every other end date.
const fillingOn = (end: Day) => index(end) % 2 === 0;

const days = (r: DayRange): Day[] => {
  const out: Day[] = [];
  for (let d = r.from; d <= r.to; d = addDays(d, 1)) out.push(d);
  return out;
};

// The server's answer to periods=n on end, as getCostTrend builds it, from
// the days `has` keeps (every day by default).
function serve(
  n: number,
  end: Day,
  has: (_day: Day) => boolean = () => true
): CostTrend {
  const w = trendWindow("day", new Date(`${end}T06:00:00Z`), n);
  const yesterday = addDays(end, -1);
  const held = (from: Day) =>
    days({ from: from < FIRST ? FIRST : from, to: yesterday }).filter(has);
  const daily = held(w.dailyStart);
  const compact = compactTrend(
    w.periods,
    held(w.start).map((d) => ({
      period: d,
      owner: "inductor",
      label: "linux.g6",
      runner_hours: hours(d),
      main_runner_hours: mainHours(d),
      pr_runner_hours: d >= PR_SPLIT ? prHours(d) : 0,
    })),
    daily.map((d) => ({
      day_utc: d,
      label: "linux.g6",
      runner_hours: hours(d),
      main_runner_hours: mainHours(d),
      pr_runner_hours: d >= PR_SPLIT ? prHours(d) : 0,
      filling: fillingOn(end) && d === yesterday ? 1 : 0,
      pr_rows: d >= PR_SPLIT ? 1 : 0,
      other_rows: 1,
    })),
    daily.map((d) => ({ day_utc: d, pushes: pushes(d) })),
    daily.map((d) => ({ day_utc: d, active_prs: activePrs(d) }))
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

// What the browser would know with every day of the history (once per end).
const truths = new Map<Day, TrendContext>();
function truth(end: Day): TrendContext {
  const known = truths.get(end);
  if (known !== undefined) return known;
  const all = days({ from: FIRST, to: addDays(end, -1) });
  const y = addDays(end, -1);
  const filling = new Set(fillingOn(end) ? [y] : []);
  const ctx = {
    end,
    firstDay: FIRST,
    lastFull: filling.has(y) ? addDays(end, -2) : y,
    days: new Set(all),
    filling,
  };
  truths.set(end, ctx);
  return ctx;
}

// A side's true value: per bar of the rollup, per commit, or per active PR
// over its days with a PR split (0 without one).
function trueValue(rollup: Rollup, per: Per, r: DayRange) {
  const held = days(r).filter((d) => d >= FIRST);
  const sum = (f: (_day: Day) => number, ds: Day[]) =>
    ds.reduce((s, d) => s + f(d), 0);
  const split = held.filter((d) => d >= PR_SPLIT);
  return per === "commit"
    ? sum(mainHours, held) / sum(pushes, held)
    : per === "pr"
    ? split.length === 0
      ? 0
      : sum(prHours, split) / sum(activePrs, split)
    : sum(hours, held) / rollupUnits(rollup, held);
}

const ROOT: BarsScope = {
  trail: [],
  root: "o",
  by: "o",
  fromTrend: true,
  preview: false,
  hover: null,
};
const Q: TrendsQuery = {
  rollup: "day",
  show: null,
  cmp: null,
  a: null,
  b: null,
  per: "day",
  unit: "hours",
};

const SCENARIOS: [string, Partial<TrendsQuery>][] = [
  ["Day 14, day over day", { show: 14 }],
  ["Day 42, day over day", {}],
  ["Day 14, 28 vs 28", { show: 14, cmp: "28v28" }],
  ["Day 42, 28 vs 28", { cmp: "28v28" }],
  ["Day 42, 28 vs 28 per commit", { cmp: "28v28", per: "commit" }],
  ["Day 42, 28 vs 28 per active PR", { cmp: "28v28", per: "pr" }],
  [
    "Week 13, week over week per active PR",
    { rollup: "week", show: 13, per: "pr" },
  ],
  ["Day 42, month over month (a hand-written URL)", { cmp: "mom" }],
  ["Day 42, 7 vs 7", { cmp: "7v7" }],
  ["Week 13, week over week", { rollup: "week", show: 13 }],
  ["Month 6, month over month", { rollup: "month", show: 6 }],
  [
    "Day 42, a URL's a of Nov 2 – 8, 2026",
    { a: { from: "2026-11-02", to: "2026-11-08" } },
  ],
];

describe("the trend request over a year of history", () => {
  const ends = days({ from: "2026-12-04", to: "2027-12-31" });

  test.each(SCENARIOS)(
    "%s: A and B read their true value, the presets their true availability, one request",
    (_name, partial) => {
      const q = { ...Q, ...partial };
      const show = q.show ?? { day: 42, week: 52, month: 12 }[q.rollup];
      const wrong: string[] = [];
      let capped = 0;
      for (const end of ends) {
        const n = trendNeedDays(end, trendNeedRanges(q, end, undefined));
        const answer = serve(n, end);
        // The answer asks for the URL that brought it.
        const again = trendNeedDays(end, trendNeedRanges(q, end, answer));
        if (again !== n) wrong.push(`${end}: asks ${again} after ${n}`);
        const ctx = trendContext(answer);
        const real = truth(end);
        const c = resolveCompare(q, ctx)!;
        const shown = shownRange(q.rollup, show, ctx.end);
        const folded = foldBars(trendDayCells(answer), q.rollup, shown, ctx);
        const stacks = trendStacks(folded, {
          repo: answer.repo,
          unit: "hours",
          per: q.per,
          pricer: null,
          scope: ROOT,
          colored: [],
        });
        for (const side of ["a", "b"] as const) {
          const r = c[side];
          const t = spanTotals(folded, stacks, r);
          // A side reaching past the 400 days asked averages the days held,
          // and one wholly past them reads no data.
          const held =
            r.from >= answer.start ? r : { from: answer.start, to: r.to };
          if (held !== r) capped++;
          if (held.from > held.to) {
            if (t.days !== 0 || dataDays(ctx, r) !== 0) {
              wrong.push(`${end} ${side}: past the 400 days`);
            }
            continue;
          }
          const want = trueValue(q.rollup, q.per, held);
          if (Math.abs(t.value - want) > 1e-9 * want) {
            wrong.push(`${end} ${side}: ${t.value} for ${want}`);
          }
          // Its chip's days with data and the off-chart pill's "before the
          // data" read as with the whole history.
          if (dataDays(ctx, held) !== dataDays(real, held)) {
            wrong.push(`${end} ${side}: chip days`);
          }
          if (
            held === r &&
            r.to < (ctx.firstDay ?? "") !== r.to < real.firstDay!
          ) {
            wrong.push(`${end} ${side}: before the data`);
          }
        }
        const available = comparePresets(ctx).map((p) => p.available);
        const want = comparePresets(real).map((p) => p.available);
        if (available.join() !== want.join()) {
          wrong.push(`${end}: presets ${available} for ${want}`);
        }
        const drawn = visibleRange(q.rollup, shown, ctx);
        const whole = visibleRange(q.rollup, shown, real);
        if (JSON.stringify(drawn) !== JSON.stringify(whole)) {
          wrong.push(`${end}: draws ${JSON.stringify(drawn)}`);
        }
      }
      expect(wrong).toEqual([]);
      // Only the URL's absolute a outgrows the 400 days, in December 2027.
      expect(capped > 0).toBe(q.a !== null);
    }
  );

  test("an answer whose days without data move A and B asks once more, for the URL that holds them", () => {
    // No hours in the 50 days before Mar 1, 2027: day over day reads the
    // last two days with data, Jan 9 and 10, which the first URL (Day 42's
    // bars and a week) doesn't reach.
    const end = "2027-03-01";
    const gap = addDays(end, -50);
    const has = (d: Day) => d < gap;
    const ask = (answer: CostTrend | undefined) =>
      trendNeedDays(end, trendNeedRanges(Q, end, answer));
    const n = ask(undefined);
    expect(n).toBe(49);
    const first = serve(n, end, has);
    const c = resolveCompare(Q, trendContext(first))!;
    expect(c.b).toEqual({ from: addDays(gap, -1), to: addDays(gap, -1) });
    expect(c.a).toEqual({ from: addDays(gap, -2), to: addDays(gap, -2) });
    expect(c.a.from < first.start).toBe(true);
    // The answer adds them: one more request, which holds them, and asks
    // for itself.
    const n2 = ask(first);
    expect(n2).toBe(52 + 7);
    const second = serve(n2, end, has);
    expect(second.start <= c.a.from).toBe(true);
    expect(ask(second)).toBe(n2);
    expect(resolveCompare(Q, trendContext(second))).toEqual(c);
    // A and B read their true value from it.
    const ctx = trendContext(second);
    const folded = foldBars(
      trendDayCells(second),
      "day",
      shownRange("day", 42, end),
      ctx
    );
    const stacks = trendStacks(folded, {
      repo: second.repo,
      unit: "hours",
      per: "day",
      pricer: null,
      scope: ROOT,
      colored: [],
    });
    for (const side of ["a", "b"] as const) {
      expect(spanTotals(folded, stacks, c[side]).value).toBeCloseTo(
        hours(c[side].from),
        9
      );
    }
  });

  test.each([
    ["Day 14, 28 vs 28", { show: 14, cmp: "28v28" }],
    ["Day 42, 28 vs 28", { cmp: "28v28" }],
    ["Day 42, a gap of 50 days", {}],
  ] as [string, Partial<TrendsQuery>][])(
    "%s: an answer from before 00:00 UTC adds nothing to the URL, which settles in one request",
    (_name, partial) => {
      const q = { ...Q, ...partial };
      for (const day of days({ from: "2027-03-01", to: "2027-03-14" })) {
        const gap = addDays(day, -50);
        const has = (d: Day) => q.cmp !== null || d < gap;
        const ask = (end: Day, answer: CostTrend | undefined) =>
          trendNeedDays(end, trendNeedRanges(q, end, answer));
        // The page's answer for `day`, settled.
        let kept = serve(ask(day, undefined), day, has);
        kept = serve(ask(day, kept), day, has);
        expect(ask(day, kept)).toBe(kept.periods.length);
        // Past 00:00 UTC it still holds the last answer: its URL is the
        // one with no answer in, and today's answer settles from there.
        const next = addDays(day, 1);
        expect(trendNeedRanges(q, next, kept)).toEqual(
          trendNeedRanges(q, next, undefined)
        );
        let answer = serve(ask(next, kept), next, has);
        answer = serve(ask(next, answer), next, has);
        expect(ask(next, answer)).toBe(answer.periods.length);
      }
    }
  );

  test("the URL's a of Nov 2 – 8, 2026 is held with a week to spare, then up to its first day until it is 400 days back", () => {
    const q = { ...Q, a: { from: "2026-11-02", to: "2026-11-08" } };
    const asked = (end: Day) =>
      trendNeedDays(end, trendNeedRanges(q, end, undefined));
    // Day 42's bars reach further back than A at first.
    expect(asked("2026-12-04")).toBe(49);
    // Nov 2 – May 31 is 211 days, and a week.
    expect(asked("2027-06-01")).toBe(218);
    expect(serve(asked("2027-06-01"), "2027-06-01").start).toBe("2026-10-26");
    expect(asked("2027-11-30")).toBe(MAX_TREND_DAYS);
    expect(serve(400, "2027-11-30").start).toBe("2026-10-26");
    expect(serve(400, "2027-12-07").start).toBe("2026-11-02");
    // Past it, A averages the days the 400 hold (Nov 26 – Dec 31: none).
    expect(serve(asked("2027-12-31"), "2027-12-31").start).toBe("2026-11-26");
  });
});
