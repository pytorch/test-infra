import { metricBounds, MetricId, METRICS } from "lib/ciMetrics/metrics";
import { rangeOfLastDays } from "lib/ciMetrics/range";
import {
  dotsScale,
  gridOf,
  levelAt,
  nearOf,
  scaleOf,
} from "lib/ciMetrics/scale";
import { nextSort, SortBy, sortRows } from "lib/ciMetrics/sort";
import {
  quantileExact,
  roundHalfEven,
  STATS,
  trendOf,
} from "lib/ciMetrics/stats";

const upTo = (n: number) => Array.from({ length: n }, (_, i) => i + 1);

describe("the arithmetic the page shares with its queries", () => {
  test("quantileExact picks the element ClickHouse picks", () => {
    // floor(Float32(level) * count): Float32(0.95) * 20 < 19, so the 19th item.
    expect(quantileExact(upTo(20), 0.95)).toBe(19);
    expect(quantileExact(upTo(10), 0.9)).toBe(9);
    expect(quantileExact(upTo(107), 0.5)).toBe(54);
    expect(quantileExact(upTo(4), 0.5)).toBe(3);
    expect(quantileExact(upTo(20), 1)).toBe(20);
    expect(quantileExact([], 0.5)).toBeNull();
  });

  test("round() on a Float rounds a tie to the even number", () => {
    expect(roundHalfEven(16.5)).toBe(16);
    expect(roundHalfEven(17.5)).toBe(18);
    expect(roundHalfEven(2.5)).toBe(2);
    expect(roundHalfEven(17.016)).toBe(17);
    expect(roundHalfEven(20.9)).toBe(21);
  });

  test("the trend is the mean of the drawn buckets, weighed by their events", () => {
    // Two buckets back: (10 * 1 + 20 * 3) / 4, skipping null gaps.
    expect(trendOf([10, 20, null, 40], [1, 3, 0, 1], 2)).toEqual([
      10, 17.5, 20, 40,
    ]);
    expect(trendOf([10, 20, 30], null, 2)).toEqual([10, 15, 25]);
    expect(trendOf([null, null], null, 3)).toEqual([null, null]);
    // Minimum event threshold suppresses thin rolling windows.
    expect(trendOf([0, 100, 25], [1, 1, 4], 2, 3)).toEqual([null, null, 40]);
    expect(trendOf([0, 100, 25], [1, 1, 4], 2)).toEqual([0, 50, 40]);
  });
});

describe("a chart's scale", () => {
  test("a value at its limit is red, and one at its warning is yellow", () => {
    expect(nearOf(20)).toBe(15);
    expect(nearOf(null)).toBeNull();
    expect(levelAt(15, 20)).toBe("near");
    expect(levelAt(14.9, 20)).toBe("in");
    expect(levelAt(5, null)).toBe("");
    expect(levelAt(null, 20)).toBe("");
    expect(levelAt(21, 20)).toBe("over");
    expect(levelAt(20, 20)).toBe("over");
    expect(levelAt(19.9, 20)).toBe("near");
    // Explicit warning overrides the default 3/4 rule (5 vs 7.5 for limit 10).
    expect(levelAt(10, 10, 5)).toBe("over");
    expect(levelAt(9.99, 10, 5)).toBe("near");
    expect(levelAt(5, 10, 5)).toBe("near");
    expect(levelAt(4.99, 10, 5)).toBe("in");
    expect(levelAt(6, 10)).toBe("in");
    expect(levelAt(6, 10, 5)).toBe("near");
  });

  test("a limit is drawn where reaching it does not press the series flat", () => {
    const near = scaleOf([10, 12, 15], { limit: 20 });
    expect(near.limit).toBe(20);
    expect(near.top).toBeGreaterThan(20);
    const far = scaleOf([1, 2, 3], { limit: 20 });
    expect(far.limit).toBeNull();
    expect(far.top).toBeCloseTo(3.3);
    expect(scaleOf([null, null]).top).toBeGreaterThan(0);
    expect(scaleOf([0, 0])).toEqual({ floor: 0, top: 1, limit: null });
    expect(scaleOf([0, 0], { limit: 20 })).toEqual({
      floor: 0,
      top: 1,
      limit: null,
    });

    const floating = scaleOf([203, 205, 210], { float: true });
    expect(floating.floor).toBeGreaterThan(190);
    expect(floating.floor).toBeLessThan(203);
    expect(gridOf(floating, "count").length).toBeGreaterThanOrEqual(3);
  });

  test("a scale that runs past its unit's round steps keeps a few lines to read", () => {
    expect(gridOf({ floor: 1, top: 800, limit: null }, "h")).toEqual([
      192, 384, 576, 768,
    ]);
    expect(gridOf({ floor: 0, top: 90000, limit: null }, "count")).toEqual([
      0, 20000, 40000, 60000, 80000,
    ]);
    expect(
      gridOf({ floor: 310000, top: 590000, limit: null }, "count")
    ).toEqual([350000, 400000, 450000, 500000, 550000]);
    const smallest = { pct: 1, count: 1, h: 1 / 6, min: 1, s: 300 };
    let scales = 0;
    for (const unit of ["pct", "count", "h", "min", "s"] as const) {
      for (const floor of [0, 1, smallest[unit] * 3.7, smallest[unit] * 5e4]) {
        for (
          let span = smallest[unit] * 3;
          span < smallest[unit] * 1e8;
          span *= 1.07
        ) {
          const lines = gridOf({ floor, top: floor + span, limit: null }, unit);
          expect([unit, floor, span, lines.length >= 3]).toEqual([
            unit,
            floor,
            span,
            true,
          ]);
          expect([unit, floor, span, lines.length <= 7]).toEqual([
            unit,
            floor,
            span,
            true,
          ]);
          scales++;
        }
      }
    }
    expect(scales).toBeGreaterThan(4000);
  });

  test("the scale under dots holds their body, the figure and the limit", () => {
    const body = upTo(100);
    expect(dotsScale(body, 17, null).top).toBeCloseTo(110);
    // An extreme outlier sits on the top edge instead of flattening the body.
    expect(dotsScale([...body, 400], 17, null).top).toBeLessThan(150);
    expect(dotsScale(upTo(40), 17, 50).top).toBeGreaterThan(50);
    expect(dotsScale([1, 2, 3], 30, null).top).toBeGreaterThan(30);
  });
});

describe("a table's order", () => {
  interface Row {
    name: string;
    n: number | null;
  }
  const columns = [
    { key: "name", text: true, sort: (row: Row) => row.name },
    { key: "n", sort: (row: Row) => row.n },
    { key: "plain" },
  ];
  const own: SortBy = { column: "n", way: -1 };

  test("another column: largest first (A to Z), the other way, then the table's own", () => {
    const first = nextSort(columns[0], null, own);
    expect(first).toEqual({ column: "name", way: 1 });
    const second = nextSort(columns[0], first, own);
    expect(second).toEqual({ column: "name", way: -1 });
    expect(nextSort(columns[0], second, own)).toBeNull();

    // Own column has two steps: reversed, then reset.
    const turned = nextSort(columns[1], null, own);
    expect(turned).toEqual({ column: "n", way: 1 });
    expect(nextSort(columns[1], turned, own)).toBeNull();
  });

  test("rows sort by a column, with nothing last", () => {
    const rows: Row[] = [
      { name: "b", n: 2 },
      { name: "a", n: null },
      { name: "c", n: 9 },
    ];
    expect(
      sortRows(rows, columns, { column: "n", way: -1 }).map((row) => row.name)
    ).toEqual(["c", "b", "a"]);
    expect(
      sortRows(rows, columns, { column: "name", way: 1 }).map((row) => row.name)
    ).toEqual(["a", "b", "c"]);
    expect(
      sortRows(rows, columns, { column: "name", way: -1 }).map(
        (row) => row.name
      )
    ).toEqual(["c", "b", "a"]);
    const gaps: Row[] = [
      { name: "x", n: null },
      { name: "b", n: 2 },
      { name: "y", n: null },
      { name: "c", n: 9 },
    ];
    for (const way of [1, -1] as const) {
      expect(
        sortRows(gaps, columns, { column: "n", way })
          .map((row) => row.name)
          .slice(2)
      ).toEqual(["x", "y"]);
    }
    expect(sortRows(rows, columns, null)).toBe(rows);
    expect(sortRows(rows, columns, { column: "plain", way: 1 })).toBe(rows);
  });
});

describe("the page's limits and warnings", () => {
  const week = rangeOfLastDays(7, 1_765_000_000);
  const month = rangeOfLastDays(30, 1_765_000_000);
  const marks = (id: MetricId, stat: (typeof STATS)[number] = "p50") => {
    const { warn, limit } = metricBounds(id, week, stat);
    return [warn, limit];
  };

  test("the others turn yellow three quarters of the way to their limit", () => {
    // Explicit warning overrides the 3/4 rule.
    expect(marks("lag")).toEqual([4, 6]);
    expect(marks("red")).toEqual([15, 20]);
    expect(marks("flaky")).toEqual([15, 20]);
    // Time to Red Signal has a limit at p90 alone.
    expect(marks("ttrs", "p90")).toEqual([37.5, 50]);
    expect(marks("ttrs", "p50")).toEqual([null, null]);
    // Reverts: 10/week scaled to range length.
    expect(marks("reverts")).toEqual([7.5, 10]);
    expect(metricBounds("reverts", month, "p50").limit).toBeCloseTo(300 / 7, 9);
    expect(metricBounds("reverts", month, "p50").warn).toBeCloseTo(225 / 7, 9);
    expect(marks("commits")).toEqual([null, null]);
    expect(marks("disabled")).toEqual([null, null]);
  });

  test("a warning stands under its limit and over 0", () => {
    const ids = Object.keys(METRICS) as MetricId[];
    let limited = 0;
    for (const id of ids) {
      for (const range of [week, month]) {
        for (const stat of STATS) {
          const { limit, warn } = metricBounds(id, range, stat);
          if (limit === null) {
            expect(warn).toBeNull();
            continue;
          }
          limited += 1;
          expect(warn).not.toBeNull();
          expect(warn!).toBeGreaterThan(0);
          expect(warn!).toBeLessThan(limit);
        }
      }
    }
    expect(limited).toBeGreaterThan(0);
  });
});
