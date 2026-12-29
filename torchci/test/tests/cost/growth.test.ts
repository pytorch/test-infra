// The Growth tab's math on growth_trend.json: a trend answer (rollup=day)
// as of 2026-12-22, cut from the growth mocks' data (pytorch/pytorch,
// 2026-10-29..12-21, push:main runner-hours split as the cost page splits
// them), for inductor, core_tests and unattributed:no_test_reports, with one
// runner label per capacity bucket holding the bucket's hours; four empty
// periods come first, as a longer request gives. The reference numbers are
// the mocks': 5-day window, baseline 10-29..11-25, X = 25%. The shown-range,
// typed-baseline and shortcut numbers were worked out apart from this code,
// from the same file.

import { addDays, type Day } from "lib/api/tests/cost/contracts";
import { type CostTrend, CostTrendSchema } from "lib/api/tests/cost/types";
import { capacityOf, UNMAPPED } from "lib/tests/cost/capacity";
import {
  baselineBounds,
  baselinePlace,
  baselineShortcuts,
  boundRange,
  type BucketGrowth,
  closedFrom,
  defaultBaseline,
  defaultOwner,
  growthCalendar,
  growthFetchDays,
  growthOwners,
  type GrowthSettings,
  isOver,
  lastWholeDay,
  openLine,
  ownerChoices,
  ownerGrowth,
  ownerHours,
  rangeIncluding,
  resolveBaseline,
  resolveOwner,
  runsOf,
  shownDays,
  shownRange,
} from "lib/tests/cost/growth";
import TREND_JSON from "./growth_trend.json";

const TREND = CostTrendSchema.parse(TREND_JSON);
const BASELINE = { from: "2026-10-29", to: "2026-11-25" };
const DEFAULTS: GrowthSettings = {
  window: 5,
  baseline: BASELINE,
  growthPct: 25,
};

function growth(
  owner: string,
  settings: Partial<GrowthSettings> = {},
  trend: CostTrend = TREND
): Record<string, BucketGrowth> {
  const calendar = growthCalendar(trend);
  const hours = ownerHours(trend, calendar, owner);
  return Object.fromEntries(
    ownerGrowth(hours, { ...DEFAULTS, ...settings }).map((g) => [g.bucket, g])
  );
}

// The runs above the open line, as days.
function runDays(trend: CostTrend, g: BucketGrowth): [Day, Day][] {
  const { days } = growthCalendar(trend);
  return g.runs.map((r) => [days[r.first], days[r.last]]);
}

// The same answer asked from an earlier day: empty periods before it.
function reachingBack(from: Day, trend: CostTrend = TREND): CostTrend {
  const copy: CostTrend = JSON.parse(JSON.stringify(trend));
  const before: Day[] = [];
  for (let d = from; d < copy.start; d = addDays(d, 1)) before.push(d);
  copy.start = from;
  copy.periods = [...before, ...copy.periods];
  for (const cell of copy.cells) cell[0] += before.length;
  return copy;
}

// A copy of the answer with its daily totals changed.
function withDaily(change: (_daily: CostTrend["daily"]) => void): CostTrend {
  const copy: CostTrend = JSON.parse(JSON.stringify(TREND));
  change(copy.daily);
  return copy;
}

describe("growth calendar and defaults", () => {
  const calendar = growthCalendar(TREND);

  test("the calendar runs from the first day with owner hours to the last", () => {
    expect(calendar.days.length).toBe(54);
    expect(calendar.days[0]).toBe("2026-10-29");
    expect(calendar.days[53]).toBe("2026-12-21");
    // Pushes by day, not by index: the daily totals also hold March 1.
    expect(calendar.pushes.slice(0, 3)).toEqual([70, 76, 33]);
    expect(calendar.pushes[53]).toBe(46);
    expect(calendar.whole.every(Boolean)).toBe(true);
  });

  test("the default owner has the most hours; pseudo-owners come last", () => {
    const owners = growthOwners(TREND, calendar);
    expect(owners.map((o) => [o.owner, o.pseudo])).toEqual([
      ["inductor", false],
      ["core_tests", false],
      ["unattributed:no_test_reports", true],
    ]);
    expect(owners[0].perCommit).toBeCloseTo(65.84, 2);
    expect(defaultOwner(owners)).toBe("inductor");
    expect(resolveOwner(null, owners)).toBe("inductor");
    expect(resolveOwner("core_tests", owners)).toBe("core_tests");
    // An owner without hours in these days stays, last in the picker, so
    // its typed baselines never pass to another.
    expect(resolveOwner("nobody", owners)).toBe("nobody");
    expect(ownerChoices(owners, "nobody").map((o) => o.owner)).toEqual([
      "inductor",
      "core_tests",
      "unattributed:no_test_reports",
      "nobody",
    ]);
    expect(ownerChoices(owners, "nobody").at(-1)).toEqual({
      owner: "nobody",
      pseudo: false,
      hours: 0,
      perCommit: null,
    });
    expect(ownerChoices(owners, "core_tests")).toEqual(owners);

    // A pseudo-owner with the most hours still comes after the owners.
    const big: CostTrend = JSON.parse(JSON.stringify(TREND));
    for (const cell of big.cells) if (cell[1] === 2) cell[4] *= 100;
    const bigOwners = growthOwners(big, growthCalendar(big));
    expect(bigOwners.map((o) => o.owner).at(-1)).toBe(
      "unattributed:no_test_reports"
    );
    expect(defaultOwner(bigOwners)).toBe("inductor");
    expect(defaultOwner([])).toBeNull();
  });

  test("the default baseline is the first 28 days with data", () => {
    expect(defaultBaseline(calendar)).toEqual(BASELINE);
    expect(resolveBaseline({ from: null, to: null }, BASELINE)).toEqual(
      BASELINE
    );
    expect(resolveBaseline({ from: "2026-12-01", to: null }, BASELINE)).toEqual(
      { from: "2026-11-25", to: "2026-12-01" }
    );
    expect(resolveBaseline({ from: null, to: null }, null)).toBeNull();
  });

  test("only a daily trend is read", () => {
    expect(() => growthCalendar({ ...TREND, rollup: "week" })).toThrow();
  });
});

describe("growth reference numbers", () => {
  test("inductor, 5 days at 12-21", () => {
    const g = growth("inductor");
    const expected: [string, number, number, number][] = [
      ["elastic_cpu", 31.25, 34.61, 43.26],
      ["elastic_gpu", 12.31, 14.06, 17.58],
      ["fixed", 19.56, 17.33, 21.66],
    ];
    for (const [bucket, now, baseline, open] of expected) {
      const b = g[bucket];
      expect(b.latest?.index).toBe(53);
      expect(b.latest?.value).toBeCloseTo(now, 2);
      expect(b.baseline).toBeCloseTo(baseline, 2);
      expect(b.open).toBeCloseTo(open, 2);
      expect(b.floorBinds).toBe(false);
      expect(b.baselineDays).toBe(28);
      expect(b.daysValued).toBe(50);
      expect(b.daysAbove).toBe(0);
    }
    expect(g.elastic_cpu.peak?.pct).toBeCloseTo(16.78, 2);
    expect(g.elastic_cpu.closedFrom).toMatchObject({
      kind: "growth",
      wholePct: 17,
    });
    expect(g.fixed.opens).toBe(false);
    expect(g.elastic_gpu.floor).toBe(0.25);
  });

  test("core_tests exceeds projected growth on CPU and fixed", () => {
    const g = growth("core_tests");
    expect(runDays(TREND, g.elastic_cpu)).toEqual([
      ["2026-11-02", "2026-11-07"],
    ]);
    expect(runDays(TREND, g.fixed)).toEqual([["2026-12-16", "2026-12-21"]]);
    expect(g.elastic_gpu.daysAbove).toBe(0);
    expect(g.elastic_cpu.daysAbove).toBe(6);
    // GPU peaks 9.1% over its baseline: X = 10% keeps it closed, 9% opens.
    expect(g.elastic_gpu.closedFrom).toMatchObject({
      kind: "growth",
      wholePct: 10,
    });
    expect(growth("core_tests", { growthPct: 10 }).elastic_gpu.daysAbove).toBe(
      0
    );
    expect(growth("core_tests", { growthPct: 9 }).elastic_gpu.daysAbove).toBe(
      1
    );
  });

  test("the window and X move the values and the open line", () => {
    const three = growth("inductor", { window: 3 });
    expect(three.elastic_gpu.daysValued).toBe(52);
    expect(runDays(TREND, three.elastic_gpu)).toEqual([
      ["2026-11-01", "2026-11-01"],
    ]);
    const seven = growth("inductor", { window: 7 });
    expect(seven.elastic_cpu.latest?.value).toBeCloseTo(31.6474, 3);
    expect(seven.elastic_cpu.value.slice(0, 6)).toEqual(Array(6).fill(null));

    const ten = growth("inductor", { growthPct: 10 });
    expect(ten.fixed.open).toBeCloseTo(19.0625, 3);
    expect(ten.fixed.daysAbove).toBe(16);
    expect(runDays(TREND, ten.fixed)).toEqual([
      ["2026-11-03", "2026-11-05"],
      ["2026-12-08", "2026-12-10"],
      ["2026-12-12", "2026-12-21"],
    ]);
  });
});

describe("days left out", () => {
  test("a day still filling is in no pooled value", () => {
    const trend = withDaily((d) => {
      d.filling = ["2026-12-21"];
    });
    const g = growth("inductor", {}, trend);
    expect(g.elastic_cpu.value[53]).toBeNull();
    expect(g.elastic_cpu.latest?.index).toBe(52);
    // Its daily ratio stays, marked by the calendar.
    expect(g.elastic_cpu.daily[53]).not.toBeNull();
    expect(growthCalendar(trend).filling[53]).toBe(true);
    // The baseline over it leaves it out.
    const late = growth(
      "inductor",
      { baseline: { from: "2026-12-15", to: "2026-12-21" } },
      trend
    );
    expect(late.elastic_cpu.baselineDays).toBe(6);
    expect(defaultBaseline(growthCalendar(trend))).toEqual(BASELINE);
  });

  test("a day missing from the daily totals is in no pooled value", () => {
    const trend = withDaily((d) => {
      const i = d.days.indexOf("2026-11-10");
      d.days.splice(i, 1);
      d.pushes.splice(i, 1);
      d.active_prs.splice(i, 1);
    });
    const g = growth("inductor", {}, trend);
    const days = growthCalendar(trend).days;
    const at = (day: Day) => days.indexOf(day);
    expect(g.elastic_cpu.daily[at("2026-11-10")]).toBeNull();
    for (const day of ["2026-11-10", "2026-11-12", "2026-11-14"]) {
      expect(g.elastic_cpu.value[at(day)]).toBeNull();
    }
    expect(g.elastic_cpu.value[at("2026-11-15")]).not.toBeNull();
    expect(g.elastic_cpu.baselineDays).toBe(27);
    expect(g.elastic_cpu.baseline).toBeCloseTo(34.8892, 3);
  });

  test("no baseline range is no baseline: the comparison is unavailable", () => {
    const g = growth("inductor", { baseline: null });
    expect(g.elastic_cpu).toMatchObject({
      baseline: null,
      computed: null,
      baselineDays: 0,
      open: null,
      daysAbove: 0,
      peak: null,
      closedFrom: null,
    });
    expect(g.elastic_cpu.daysValued).toBe(50);
    // A typed baseline still holds.
    expect(
      growth("inductor", { baseline: null, entered: { elastic_cpu: 33 } })
        .elastic_cpu.open
    ).toBe(41.25);
  });

  test("a baseline over a filling day only is none", () => {
    const trend = withDaily((d) => {
      d.filling = ["2026-12-21"];
    });
    const day = { from: "2026-12-21", to: "2026-12-21" };
    const g = growth("inductor", { baseline: day }, trend);
    expect(g.elastic_cpu.baselineDays).toBe(0);
    expect(g.elastic_cpu.open).toBeNull();
    expect(g.elastic_cpu.above.some(Boolean)).toBe(false);
  });

  test("a baseline without data has no open line", () => {
    const g = growth("inductor", {
      baseline: { from: "2026-01-01", to: "2026-01-31" },
    });
    expect(g.elastic_cpu.baseline).toBeNull();
    expect(g.elastic_cpu.open).toBeNull();
    expect(g.elastic_cpu.daysAbove).toBe(0);
    expect(g.elastic_cpu.peak).toBeNull();
    expect(g.elastic_cpu.closedFrom).toBeNull();
    expect(g.elastic_cpu.latest?.index).toBe(53);
  });
});

describe("open line, smallest X and runs", () => {
  test("the floor sets the open line when X% of the baseline is less", () => {
    expect(openLine(1, 25, 0.5)).toEqual({
      rise: 0.5,
      open: 1.5,
      floorBinds: true,
    });
    expect(openLine(4, 25, 0.5)).toEqual({
      rise: 1,
      open: 5,
      floorBinds: false,
    });
  });

  test("the smallest X that stays closed", () => {
    expect(closedFrom(1, 1.4, 0.5)).toEqual({ kind: "floor" });
    expect(closedFrom(0, 0.2, 0.25)).toEqual({ kind: "floor" });
    expect(closedFrom(0, 0.7, 0.25)).toEqual({ kind: "never" });
    // A peak exactly on the open line stays closed.
    const exact = closedFrom(10, 13, 0.5);
    expect(exact).toMatchObject({ kind: "growth", wholePct: 30 });
    expect(exact.kind === "growth" && exact.pct).toBeCloseTo(30, 9);
    expect(closedFrom(10, 13.01, 0.5)).toMatchObject({ wholePct: 31 });
  });

  test("a value on the open line within float noise stays closed", () => {
    // One GPU label, 100 pushes a day: 46 h a day pools to 0.46 h/commit,
    // and a typed 0.21 puts the open line at 0.21 + 0.25, which is
    // 0.45999999999999996 in floats.
    const gpu = (h: number): BucketGrowth => {
      const trend: CostTrend = JSON.parse(JSON.stringify(TREND));
      trend.labels = ["gpu"];
      trend.cells = trend.periods.flatMap((d, p) =>
        d >= "2026-10-29" ? [[p, 0, 0, h, h, 0]] : []
      );
      trend.daily.pushes = trend.daily.pushes.map(() => 100);
      const hours = ownerHours(
        trend,
        growthCalendar(trend),
        "inductor",
        () => ({
          bucket: "elastic_gpu",
          source: "osdc",
          reason: "test",
        })
      );
      return ownerGrowth(hours, {
        ...DEFAULTS,
        entered: { elastic_gpu: 0.21 },
      })[1];
    };
    expect(0.21 + 0.25).toBeLessThan(0.46);
    const tie = gpu(46);
    expect(tie.latest?.value).toBe(0.46);
    expect(tie.daysAbove).toBe(0);
    expect(tie.closedFrom).toEqual({ kind: "floor" });
    // A real rise over it opens on every day.
    const over = gpu(46.01);
    expect(over.latest?.value).toBeCloseTo(0.4601, 9);
    expect(over.daysAbove).toBe(50);
    expect(over.closedFrom).toMatchObject({ kind: "growth", wholePct: 120 });
    expect(isOver(0.46, 0.21 + 0.25)).toBe(false);
    expect(isOver(0.4601, 0.46)).toBe(true);
  });

  test("the smallest X on a decimal tie is the tie", () => {
    // 0.555 is 85% over 0.3, though the open line at 85% is
    // 0.5549999999999999 in floats: X = 85 holds it, as the crossings say.
    expect(openLine(0.3, 85, 0.25).open).toBeLessThan(0.555);
    expect(closedFrom(0.3, 0.555, 0.25)).toMatchObject({ wholePct: 85 });
    expect(closedFrom(0.3, 0.5551, 0.25)).toMatchObject({ wholePct: 86 });
  });

  test("runs of days", () => {
    expect(runsOf([])).toEqual([]);
    expect(runsOf([true, true, false, true])).toEqual([
      { first: 0, last: 1 },
      { first: 3, last: 3 },
    ]);
  });

  test("labels keep their capacity; an unmapped one is fixed and flagged", () => {
    const calendar = growthCalendar(TREND);
    const lookup = (label: string) =>
      label === "linux.rocm.gpu.mi350.dpx.1" ? UNMAPPED : capacityOf(label);
    const hours = ownerHours(TREND, calendar, "inductor", lookup);
    expect(
      hours.labels.map((l) => [l.label, l.capacity.bucket, l.capacity.source])
    ).toEqual([
      ["mt-l-x86iavx512-16-128", "elastic_cpu", "osdc"],
      ["linux.rocm.gpu.mi350.dpx.1", "fixed", "unmapped"],
      ["mt-l-x86aavx2-11-41-l4", "elastic_gpu", "osdc"],
    ]);
    expect(hours.hours.fixed).toEqual(hours.labels[1].hours);
    expect(ownerHours(TREND, calendar, "nobody").labels).toEqual([]);
  });
});

describe("the days shown", () => {
  const calendar = growthCalendar(TREND);
  const END = "2026-12-22";

  test("the last N days through yesterday, before the data hatched", () => {
    expect(shownRange(END, 90)).toEqual({
      from: "2026-09-23",
      to: "2026-12-21",
    });
    const ninety = shownDays(calendar, 90);
    expect(ninety.range).toEqual(shownRange(END, 90));
    expect(ninety.days.length).toBe(90);
    expect(ninety.days[0]).toBe("2026-09-23");
    expect(ninety.days[89]).toBe("2026-12-21");
    // Shown day k is calendar day k + offset: the data begins at k = 36.
    expect(ninety.offset).toBe(-36);
    expect(ninety.days[36]).toBe(calendar.days[0]);
    expect(ninety.dataFrom).toBe("2026-10-29");
    const thirty = shownDays(calendar, 30);
    expect(thirty.offset).toBe(24);
    expect(thirty.days[0]).toBe(calendar.days[24]);
    expect(thirty.days[0]).toBe("2026-11-22");
    expect(thirty.dataFrom).toBeNull();
  });

  test("the default baseline is the first 28 days with data shown", () => {
    expect(defaultBaseline(calendar, shownRange(END, 90))).toEqual(BASELINE);
    expect(defaultBaseline(calendar, shownRange(END, 30))).toEqual({
      from: "2026-11-22",
      to: "2026-12-19",
    });
    // Fewer whole days shown than 28: all of them.
    const trend = withDaily((d) => {
      d.filling = ["2026-12-21"];
    });
    expect(defaultBaseline(growthCalendar(trend), shownRange(END, 7))).toEqual({
      from: "2026-12-15",
      to: "2026-12-20",
    });
  });

  test("the request: the days shown or back to the baseline, plus N − 1", () => {
    const ask = { range: 90, window: 5 };
    expect(growthFetchDays(END, ask)).toBe(94);
    expect(growthFetchDays(END, { ...ask, range: 365, window: 7 })).toBe(371);
    // A baseline inside the days shown asks no further back.
    expect(growthFetchDays(END, { ...ask, from: "2026-11-01" })).toBe(94);
    // Show 30 with a baseline from the data's first day: 54 days back.
    expect(
      growthFetchDays(END, { range: 30, window: 5, from: "2026-10-29" })
    ).toBe(58);
    // Days given backwards: the earlier one counts.
    expect(
      growthFetchDays(END, {
        range: 30,
        window: 3,
        from: "2026-12-01",
        to: "2026-10-29",
      })
    ).toBe(56);
    // The editor's Year to date reaches back to January 1: 355 days.
    expect(growthFetchDays(END, { ...ask, yearToDate: "2026-12-21" })).toBe(
      359
    );
    // A baseline before the last year reaches back to its first day only.
    expect(growthFetchDays(END, { ...ask, from: "2025-06-01" })).toBe(369);
    // Both days set before it: drawn as the default, so the days shown.
    expect(
      growthFetchDays(END, {
        range: 30,
        window: 5,
        from: "0026-10-05",
        to: "0026-11-25",
      })
    ).toBe(34);
    expect(
      growthFetchDays(END, { ...ask, from: "0026-10-05", to: "2026-11-25" })
    ).toBe(369);
  });

  test("a baseline's days: the last year through yesterday, in order", () => {
    const bounds = baselineBounds(END);
    expect(bounds).toEqual({ from: "2025-12-22", to: "2026-12-21" });
    expect(
      boundRange({ from: "2026-11-25", to: "2026-10-29" }, bounds)
    ).toEqual({ from: "2026-10-29", to: "2026-11-25" });
    expect(
      boundRange({ from: "0026-10-05", to: "2027-01-05" }, bounds)
    ).toEqual(bounds);
    expect(
      boundRange({ from: "0026-10-05", to: "0026-11-25" }, bounds)
    ).toBeNull();
    expect(
      boundRange({ from: "2027-01-01", to: "2027-01-05" }, bounds)
    ).toBeNull();
    // Bounded, the URL's days; wholly outside, the default.
    expect(
      resolveBaseline(
        { from: "0026-10-05", to: "2026-11-25" },
        BASELINE,
        bounds
      )
    ).toEqual({ from: "2025-12-22", to: "2026-11-25" });
    expect(
      resolveBaseline(
        { from: "0026-10-05", to: "0026-11-25" },
        BASELINE,
        bounds
      )
    ).toEqual(BASELINE);
    expect(
      resolveBaseline({ from: null, to: "2027-01-05" }, BASELINE, bounds)
    ).toEqual({ from: BASELINE.from, to: "2026-12-21" });
    expect(
      resolveBaseline({ from: "0026-10-05", to: "0026-11-25" }, null, bounds)
    ).toBeNull();
  });

  test("on January 2, with January 1 filling, Year to date asks for the year before", () => {
    // Today Jan 2, 2027: the last whole day is Dec 31, so Year to date is
    // 2026's, and the request reaches its January 1 (366 days + 4).
    const today = "2027-01-02";
    const ask = { range: 30, window: 5, yearToDate: "2026-12-31" };
    expect(growthFetchDays(today, ask)).toBe(370);
    // An answer of that size, every day with hours, January 1 filling.
    const periods = Array.from({ length: 370 }, (_, i) =>
      addDays(addDays(today, -370), i)
    );
    const trend: CostTrend = {
      repo: "pytorch/pytorch",
      rollup: "day",
      workflows: [],
      attribution: "occupancy",
      start: periods[0],
      end: today,
      periods,
      owners: ["inductor"],
      labels: ["mt-l-x86iavx512-16-128"],
      cells: periods.map((_, p) => [p, 0, 0, 10, 10, 0]),
      daily: {
        start: periods[0],
        days: periods,
        filling: ["2027-01-01"],
        pushes: periods.map(() => 4),
        active_prs: periods.map(() => 0),
        pr_unclassified: [],
        cells: [],
      },
      query_duration_ms: 0,
    };
    const calendar = growthCalendar(trend);
    expect(lastWholeDay(calendar)).toBe("2026-12-31");
    const [ytd] = baselineShortcuts(
      ownerHours(trend, calendar, "inductor"),
      "elastic_cpu",
      { from: "2026-12-01", to: "2026-12-28" }
    );
    expect(ytd).toMatchObject({
      range: { from: "2026-01-01", to: "2026-12-31" },
      days: 365,
      complete: true,
      value: 2.5,
    });
  });

  test("a baseline wholly before the days shown widens Show to hold it", () => {
    const thirty = shownRange(END, 30);
    expect(baselinePlace(BASELINE, thirty)).toBe("cut");
    expect(baselinePlace(BASELINE, shownRange(END, 90))).toBe("inside");
    const early = { from: "2026-10-29", to: "2026-11-20" };
    expect(baselinePlace(early, thirty)).toBe("before");
    expect(rangeIncluding(early, END)).toBe(90);
    expect(rangeIncluding({ from: "2026-11-22", to: "2026-12-01" }, END)).toBe(
      30
    );
    expect(rangeIncluding({ from: "2026-06-01", to: "2026-06-28" }, END)).toBe(
      365
    );
    // Further back than a year: still the year, the longest there is.
    expect(rangeIncluding({ from: "2025-06-01", to: "2025-06-28" }, END)).toBe(
      365
    );
  });

  test("the peak, smallest X and days above cover the days shown", () => {
    const shown = shownRange(END, 30);
    const all = growth("core_tests");
    const g = growth("core_tests", { shown });
    // CPU opened Nov 2–7, before the days shown: not counted.
    expect(all.elastic_cpu.daysAbove).toBe(6);
    expect(g.elastic_cpu.daysAbove).toBe(0);
    expect(g.elastic_cpu.runs).toEqual([]);
    expect(g.elastic_cpu.above.some(Boolean)).toBe(false);
    expect(g.elastic_cpu.daysValued).toBe(30);
    expect(g.elastic_cpu.peak?.rise).toBeCloseTo(-2.4143, 3);
    expect(growthCalendar(TREND).days[g.elastic_cpu.peak?.index ?? -1]).toBe(
      "2026-12-01"
    );
    expect(g.elastic_cpu.closedFrom).toEqual({ kind: "floor" });
    expect(all.elastic_cpu.closedFrom).toMatchObject({ wholePct: 45 });
    // Fixed opened Dec 16–21, shown.
    expect(runDays(TREND, g.fixed)).toEqual([["2026-12-16", "2026-12-21"]]);
    expect(g.fixed.peak?.pct).toBeCloseTo(45.2365, 3);
    // The values, the baseline and now stay whole.
    expect(g.elastic_cpu.value).toEqual(all.elastic_cpu.value);
    expect(g.elastic_cpu.baseline).toBe(all.elastic_cpu.baseline);
    expect(g.elastic_cpu.latest).toEqual(all.elastic_cpu.latest);
  });
});

describe("baselines typed in", () => {
  test("an entered baseline is used everywhere downstream", () => {
    const g = growth("inductor", { entered: { elastic_cpu: 30 } });
    expect(g.elastic_cpu.entered).toBe(true);
    expect(g.elastic_cpu.baseline).toBe(30);
    expect(g.elastic_cpu.computed).toBeCloseTo(34.6055, 3);
    expect(g.elastic_cpu.baselineDays).toBe(28);
    expect(g.elastic_cpu.open).toBe(37.5);
    expect(runDays(TREND, g.elastic_cpu)).toEqual([
      ["2026-11-02", "2026-11-05"],
    ]);
    expect(g.elastic_cpu.peak?.rise).toBeCloseTo(10.4134, 3);
    expect(g.elastic_cpu.peak?.pct).toBeCloseTo(34.7115, 3);
    expect(g.elastic_cpu.closedFrom).toMatchObject({ wholePct: 35 });
    // The other buckets keep the range's.
    expect(g.elastic_gpu.entered).toBe(false);
    expect(g.elastic_gpu.baseline).toBe(g.elastic_gpu.computed);
    expect(g.elastic_gpu.baseline).toBeCloseTo(14.06, 2);

    const gpu = growth("inductor", { entered: { elastic_gpu: 11 } });
    expect(gpu.elastic_gpu.open).toBe(13.75);
    expect(gpu.elastic_gpu.daysAbove).toBe(7);
    expect(gpu.elastic_gpu.peak?.pct).toBeCloseTo(59.0819, 3);
  });

  test("an entered baseline holds without data in the range", () => {
    const g = growth("inductor", {
      baseline: { from: "2026-01-01", to: "2026-01-31" },
      entered: { elastic_cpu: 33 },
    });
    expect(g.elastic_cpu.computed).toBeNull();
    expect(g.elastic_cpu.baseline).toBe(33);
    expect(g.elastic_cpu.open).toBe(41.25);
    expect(g.elastic_cpu.daysAbove).toBe(0);
    expect(g.elastic_cpu.peak?.pct).toBeCloseTo(22.465, 3);
    expect(g.elastic_gpu.baseline).toBeNull();
  });

  test("a value not above 0 is no entered baseline", () => {
    for (const v of [0, -1, NaN, Infinity]) {
      const g = growth("inductor", { entered: { elastic_cpu: v } });
      expect(g.elastic_cpu.entered).toBe(false);
      expect(g.elastic_cpu.baseline).toBeCloseTo(34.61, 2);
    }
  });
});

describe("the baseline editor's shortcuts", () => {
  const shortcuts = (trend: CostTrend, owner = "inductor") =>
    baselineShortcuts(
      ownerHours(trend, growthCalendar(trend), owner),
      "elastic_cpu",
      BASELINE
    );

  test("year to date, the last 28 days and the selected range", () => {
    const [ytd, last28, selected] = shortcuts(reachingBack("2026-01-01"));
    expect(ytd).toMatchObject({
      kind: "ytd",
      name: "Year to date",
      range: { from: "2026-01-01", to: "2026-12-21" },
      days: 54,
      dataFrom: "2026-10-29",
      complete: true,
    });
    expect(ytd.value).toBeCloseTo(34.0389, 3);
    expect(last28).toMatchObject({
      kind: "last28",
      name: "Last 28 days",
      range: { from: "2026-11-24", to: "2026-12-21" },
      days: 28,
      dataFrom: null,
      complete: true,
    });
    expect(last28.value).toBeCloseTo(33.4894, 3);
    expect(selected).toMatchObject({
      kind: "selected",
      name: "Selected range",
      range: BASELINE,
      days: 28,
      dataFrom: null,
    });
    expect(selected.value).toBe(growth("inductor").elastic_cpu.computed);
    expect(
      baselineShortcuts(
        ownerHours(TREND, growthCalendar(TREND), "core_tests"),
        "fixed",
        BASELINE
      )[0].value
    ).toBeCloseTo(5.4, 3);
  });

  test("year to date is incomplete until the request reaches January 1", () => {
    const [ytd] = shortcuts(TREND);
    expect(TREND.start).toBe("2026-10-25");
    expect(ytd.complete).toBe(false);
    // The same days are in it: the data begins after the answer's start.
    expect(ytd.value).toBeCloseTo(34.0389, 3);
  });

  test("a day still filling is no last whole day", () => {
    const trend = withDaily((d) => {
      d.filling = ["2026-12-21"];
    });
    expect(lastWholeDay(growthCalendar(trend))).toBe("2026-12-20");
    const [ytd, last28] = shortcuts(trend);
    expect(ytd.range.to).toBe("2026-12-20");
    expect(last28.range).toEqual({ from: "2026-11-23", to: "2026-12-20" });
    expect(last28.days).toBe(28);
  });
});
