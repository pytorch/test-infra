// The Growth tab's words and layout (lib/tests/cost/growthView.ts): values,
// rises and percents as the readout and tooltip write them, the owner
// picker's names and groups, the smallest X that stays closed, the
// baseline band's days and tab, the chart's ticks and x ticks, and the
// direct labels pushed apart within the plot.

import type { BucketGrowth, GrowthCalendar } from "lib/tests/cost/growth";
import {
  axisTicks,
  baselineTabTexts,
  chartTicks,
  closedFromText,
  dayOffset,
  isWeekend,
  mondays,
  ownerGroup,
  ownerName,
  pctOver,
  pctText,
  perCommitText,
  placeLabels,
  riseText,
  tickText,
  weekdayLabel,
  windowPushes,
} from "lib/tests/cost/growthView";

const DAYS = [
  "2026-11-27",
  "2026-11-28",
  "2026-11-29",
  "2026-11-30",
  "2026-12-01",
  "2026-12-02",
  "2026-12-03",
  "2026-12-04",
  "2026-12-05",
  "2026-12-06",
  "2026-12-07",
];

describe("words", () => {
  test("values in h/commit, rises and percents with a true minus", () => {
    expect(perCommitText(31.2549)).toBe("31.25");
    expect(perCommitText(null)).toBe("—");
    expect(perCommitText(Number.NaN)).toBe("—");
    expect(riseText(8.6549)).toBe("+8.65 h");
    expect(riseText(-3.3649)).toBe("\u22123.36 h");
    expect(riseText(-0.001)).toBe("+0.00 h");
    expect(pctText(16.78)).toBe("+17%");
    expect(pctText(-9.7)).toBe("\u221210%");
    expect(pctText(null)).toBe("—");
    expect(pctOver(43.26, 34.61)).toBeCloseTo(24.99, 1);
    expect(pctOver(1, 0)).toBeNull();
    expect(pctOver(null, 1)).toBeNull();
  });

  test("the smallest X that stays closed", () => {
    expect(
      closedFromText({ kind: "growth", pct: 16.78, wholePct: 17 }, 0.5)
    ).toBe("X ≥ 17%");
    expect(closedFromText({ kind: "floor" }, 0.25)).toBe(
      "any X (floor 0.25 h covers it)"
    );
    expect(closedFromText({ kind: "never" }, 0.5)).toBe("none (baseline 0)");
    expect(closedFromText(null, 0.5)).toBe("—");
  });

  test("days: weekday labels, weekends and Mondays", () => {
    expect(weekdayLabel("2026-12-21")).toBe("Mon, Dec 21");
    expect(isWeekend("2026-12-19")).toBe(true);
    expect(isWeekend("2026-12-21")).toBe(false);
    expect(mondays(DAYS).map((i) => DAYS[i])).toEqual([
      "2026-11-30",
      "2026-12-07",
    ]);
  });

  test("owners: pseudo-owners by what they hold, in their own group", () => {
    expect(ownerName("inductor")).toBe("inductor");
    expect(ownerName("unattributed:no_test_reports")).toBe(
      "Unattributed · no test reports"
    );
    const owner = (perCommit: number | null, pseudo = false) => ({
      owner: "x",
      pseudo,
      hours: 1,
      perCommit,
    });
    expect(ownerGroup(owner(65.8))).toBe("Owners");
    expect(ownerGroup(owner(0.5))).toBe("Owners");
    expect(ownerGroup(owner(0.2))).toBe("Long tail · under 0.5 h/commit");
    expect(ownerGroup(owner(null))).toBe("Long tail · under 0.5 h/commit");
    expect(ownerGroup(owner(9, true))).toBe("Unattributed (pseudo-owners)");
    // An owner the URL names without hours in these days: its own group.
    expect(ownerGroup({ ...owner(null), hours: 0 })).toBe(
      "No push:main hours in these days"
    );
  });
});

describe("layout", () => {
  test("the baseline band: its days from the first shown, its tab's words", () => {
    expect(dayOffset("2026-09-23", "2026-10-29")).toBe(36);
    expect(dayOffset("2026-11-27", "2026-11-01")).toBe(-26);
    expect(dayOffset("2026-03-07", "2026-03-09")).toBe(2);
    expect(baselineTabTexts({ from: "2026-10-29", to: "2026-11-25" })).toEqual([
      "Baseline · Oct 29 – Nov 25 · 28 d",
      "Baseline · 28 d",
      "Baseline",
    ]);
  });

  test("x ticks: Mondays named while a week has room, else months", () => {
    const days = Array.from({ length: 90 }, (_, k) => {
      const d = new Date(Date.UTC(2026, 8, 23 + k));
      return d.toISOString().slice(0, 10);
    });
    const weeks = axisTicks(days, 11);
    expect(weeks.map((t) => t.label)).toEqual([
      "Sep 28",
      "Oct 5",
      "Oct 12",
      "Oct 19",
      "Oct 26",
      "Nov 2",
      "Nov 9",
      "Nov 16",
      "Nov 23",
      "Nov 30",
      "Dec 7",
      "Dec 14",
      "Dec 21",
    ]);
    // Every other Monday named, back from the last.
    const every = axisTicks(days, 5).filter((t) => t.label !== null);
    expect(every.map((t) => t.label)).toEqual([
      "Sep 28",
      "Oct 12",
      "Oct 26",
      "Nov 9",
      "Nov 23",
      "Dec 7",
      "Dec 21",
    ]);
    expect(axisTicks(days, 2).map((t) => [t.label, t.month])).toEqual([
      ["Oct 2026", true],
      ["Nov", true],
      ["Dec", true],
    ]);
  });

  test("ticks reach past the largest mark shown, open lines included", () => {
    const g = (
      daily: (number | null)[],
      value: (number | null)[],
      open: number
    ) => ({ daily, value, open } as unknown as BucketGrowth);
    expect(chartTicks([g([40.1, null], [35, null], 43.26)])).toEqual([
      0, 10, 20, 30, 40, 50,
    ]);
    expect(chartTicks([g([3], [3.2], 6.22)])).toEqual([0, 2, 4, 6, 8]);
    expect(chartTicks([])).toEqual([0, 0.2, 0.4, 0.6, 0.8, 1]);
    // Only the days from the first shown count.
    expect(chartTicks([g([40.1, 3], [35, 3.2], 6.22)], 1)).toEqual([
      0, 2, 4, 6, 8,
    ]);
    expect(tickText(10, 10)).toBe("10");
    expect(tickText(0.5, 0.5)).toBe("0.5");
    expect(tickText(0.25, 0.05)).toBe("0.25");
  });

  test("direct labels are pushed apart and kept in the plot", () => {
    // Two labels wanting the same place: the second moves under the first.
    expect(
      placeLabels(
        [
          { y: 100, above: 8, below: 21 },
          { y: 100, above: 8, below: 21 },
        ],
        0,
        400
      )
    ).toEqual([100, 133]);
    // Near the bottom, they move up from it.
    expect(
      placeLabels(
        [
          { y: 395, above: 8, below: 21 },
          { y: 390, above: 8, below: 21 },
        ],
        0,
        400
      )
    ).toEqual([379, 346]);
    // Near the top, down from it.
    expect(placeLabels([{ y: 2, above: 7, below: 6 }], 10, 400)).toEqual([17]);
    // Labels far apart stay where they are.
    expect(
      placeLabels(
        [
          { y: 50, above: 7, below: 6 },
          { y: 300, above: 7, below: 6 },
        ],
        0,
        400
      )
    ).toEqual([50, 300]);
  });

  test("a window's pushes, fewer days at the calendar's start", () => {
    const calendar = {
      days: DAYS.slice(0, 4),
      pushes: [10, 20, 30, 40],
    } as GrowthCalendar;
    expect(windowPushes(calendar, 3, 3)).toEqual({ first: 1, pushes: 90 });
    expect(windowPushes(calendar, 1, 5)).toEqual({ first: 0, pushes: 30 });
  });
});
