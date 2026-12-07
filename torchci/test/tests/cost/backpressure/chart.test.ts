// The series card's chart geometry (lib/tests/cost/backpressure/chart.ts):
// the days shown and the lookback the first pooled value needs, nice ticks
// over a value range, paths that break at missing values, right-edge
// labels spread apart, one day's pooled inputs on the golden fixture
// (./fixture.ts: functorch GPU opens 11-25, inductor GPU surges 11-18, the
// clustered CPU tail surges 11-17), and a breakdown's top parts on a small
// synthetic answer (./synthetic.ts), which add up to the series' value.
import { capacityOf } from "lib/tests/cost/backpressure/capacity";
import {
  areaPath,
  breakdownParts,
  domainTicks,
  gapConnectors,
  hoursText,
  linePath,
  lineTicks,
  partValues,
  spreadLabels,
  stackValues,
  stepAreaPath,
  stepPath,
  surgeGap,
  surgeReadout,
  surgeTicks,
  sustainedReadout,
  sustainedTicks,
  tickText,
  TOP_PARTS,
  viewport,
} from "lib/tests/cost/backpressure/chart";
import { prepare } from "lib/tests/cost/backpressure/data";
import { DEFAULT_PARAMS, run } from "lib/tests/cost/backpressure/engine";
import type {
  Capacity,
  RunResult,
  SeriesResult,
} from "lib/tests/cost/backpressure/types";
import { FETCHED_AT, goldenTrend } from "./fixture";
import { testCapacity, trendOf } from "./synthetic";

const CAPACITY: Record<string, Capacity> = {
  "elastic-cpu-runners": { bucket: "elastic_cpu", source: "osdc", reason: "" },
  "elastic-gpu-runners": { bucket: "elastic_gpu", source: "osdc", reason: "" },
};
const prep = prepare(goldenTrend(), {
  capacity: (l) => CAPACITY[l],
  now: FETCHED_AT,
});
const R = run(prep, DEFAULT_PARAMS);
const series = (R: RunResult, key: string): SeriesResult => {
  const s = R.series.find((x) => x.key === key);
  if (!s) throw new Error(`no series ${key}`);
  return s;
};
const at = (day: string) => R.days.indexOf(day);
const x = (i: number) => i * 10;
const y = (v: number) => v;

describe("the days shown", () => {
  test("start early enough for the baseline's first pooled value", () => {
    const vp = viewport(R);
    expect(R.days[vp.i0]).toBe("2026-11-05");
    expect(R.days[vp.firstFull]).toBe("2026-11-09");
    expect(R.days[vp.i1]).toBe("2026-12-04");
    // The first value drawn has its whole window on the screen.
    const f = series(R, "functorch|elastic_gpu");
    expect(sustainedReadout(R, f, vp.firstFull)?.from).toBe(vp.i0);
  });

  test("never before the first day; a window wider than the history", () => {
    const vp = viewport({ ...R, P: { ...R.P, win: 30 } });
    expect(vp.i0).toBe(0);
    expect(vp.firstFull).toBe(29);
  });

  test("through the synthetic days when there are some", () => {
    const S = run(prep, { ...DEFAULT_PARAMS, hz: 2 });
    const vp = viewport(S);
    expect(vp.i1).toBe(S.days.length - 1);
    expect(S.days.length - S.nR).toBe(14);
  });
});

describe("ticks", () => {
  test("a round step covering the range, not from zero", () => {
    expect(lineTicks(1.04, 1.47)).toEqual([1, 1.2, 1.4, 1.6]);
    expect(lineTicks(0.85, 1.58)).toEqual([0.8, 1, 1.2, 1.4, 1.6]);
    expect(lineTicks(0.85, 1.62)).toEqual([0.8, 1, 1.2, 1.4, 1.6, 1.8]);
    expect(lineTicks(3.6, 6.7)).toEqual([3, 4, 5, 6, 7]);
  });

  test("a flat range gets room; nothing to scale reads 0..1", () => {
    const t = lineTicks(1, 1);
    expect(t[0]).toBeLessThan(1);
    expect(t[t.length - 1]).toBeGreaterThan(1);
    expect(lineTicks(NaN, 2)).toEqual([0, 1]);
    expect(domainTicks([NaN, NaN])).toEqual([0, 1]);
  });

  test("a stack scales from zero", () => {
    expect(domainTicks([1.1, 1.4], true)[0]).toBe(0);
    expect(domainTicks([1.1, 1.4])[0]).toBe(1.1);
  });

  test("labels have the decimals the step needs", () => {
    expect([0.8, 1, 1.2].map((t) => tickText(t, [0.8, 1, 1.2]))).toEqual([
      "0.8",
      "1.0",
      "1.2",
    ]);
    expect(tickText(0.85, [0.8, 0.85])).toBe("0.85");
    expect(tickText(4, [3, 4, 5])).toBe("4");
  });

  test("the sustained scale holds the open line; the surge scale the firing line", () => {
    const f = series(R, "functorch|elastic_gpu");
    const vp = viewport(R);
    const st = sustainedTicks(R, f, vp, false);
    expect(st[0]).toBeLessThanOrEqual(Math.min(f.B, f.daily[vp.i0]));
    expect(st[st.length - 1]).toBeGreaterThanOrEqual(f.openL[vp.i1]);
    const ind = series(R, "inductor|elastic_gpu");
    const su = surgeTicks(ind, vp, false);
    const i = at("2026-11-18");
    expect(su[su.length - 1]).toBeGreaterThanOrEqual(ind.sR[i] + ind.sthr[i]);
  });
});

describe("paths", () => {
  const v = [1, NaN, 2, 3];
  test("a line breaks where a value is missing", () => {
    expect(linePath(v, 0, 3, x, y)).toBe("M0,1M20,2L30,3");
    expect(linePath(v, 2, 3, x, y)).toBe("M20,2L30,3");
  });

  test("a step line holds each value across its slot", () => {
    expect(stepPath([1, 1, NaN, 2], 0, 3, x, y)).toBe(
      "M0,1L10,1L10,1L20,1M30,2L40,2"
    );
  });

  test("areas close per run where both edges are known", () => {
    const upper = [2, 2, NaN, 3];
    const lower = [1, 1, 1, 1];
    expect(areaPath(upper, lower, 0, 3, x, y)).toBe(
      "M0,2L10,2L10,1L0,1ZM30,3L30,1Z"
    );
    expect(stepAreaPath([2], [1], 0, 0, x, y)).toBe("M0,2L10,2L10,1L0,1Z");
  });

  test("dotted connectors cross a weekend, not a longer gap", () => {
    const w = [1, 1, NaN, NaN, 2, NaN, NaN, NaN, NaN, 3];
    expect(gapConnectors(w, 0, 9, x, y)).toBe("M10,1L40,2");
  });
});

describe("labels at the right edge", () => {
  test("are spread apart and kept in the plot, in their own order", () => {
    expect(spreadLabels([105, 100, 300], 13, 0, 400)).toEqual([113, 100, 300]);
    expect(spreadLabels([395, 398], 13, 0, 400)).toEqual([387, 400]);
    expect(spreadLabels([-5], 13, 0, 400)).toEqual([0]);
  });
});

describe("one day's pooled inputs", () => {
  test("sustained: the window's hours over its pushes, the engine's value", () => {
    const f = series(R, "functorch|elastic_gpu");
    const open = f.events.find((e) => e.type === "open")!;
    expect(open.day).toBe("2026-11-25");
    const w = sustainedReadout(R, f, open.i)!;
    expect([R.days[w.from], R.days[w.to]]).toEqual([
      "2026-11-21",
      "2026-11-25",
    ]);
    expect(w.value).toBeCloseTo(f.roll[open.i], 12);
    expect(w.value).toBeCloseTo(open.v!, 12);
    expect(w.pushes).toBe(
      R.pushes.slice(w.from, w.to + 1).reduce((a, b) => a + b, 0)
    );
    expect(sustainedReadout(R, f, 2)).toBeNull();
  });

  test("surge: the last two weekdays and the 7 days before them", () => {
    const ind = series(R, "inductor|elastic_gpu");
    const e = ind.events.find((x) => x.type === "surge")!;
    expect(e.day).toBe("2026-11-18");
    const w = surgeReadout(R, ind, e.i)!;
    expect(w.checked.map((j) => R.days[j])).toEqual([
      "2026-11-17",
      "2026-11-18",
    ]);
    expect([R.days[w.ref[0]], R.days[w.ref[1]]]).toEqual([
      "2026-11-10",
      "2026-11-16",
    ]);
    expect([w.vW, w.vR, w.rise, w.T]).toEqual([e.vW, e.vR, e.rise, e.T]);
    expect(w.hours / w.pushes).toBeCloseTo(e.vW!, 12);
    expect(w.fires).toBe(true);
  });

  test("a Monday checks Friday and Monday", () => {
    const ind = series(R, "inductor|elastic_gpu");
    const w = surgeReadout(R, ind, at("2026-11-23"))!;
    expect(w.checked.map((j) => R.days[j])).toEqual([
      "2026-11-20",
      "2026-11-23",
    ]);
    expect(R.days[w.ref[1]]).toBe("2026-11-19");
  });

  test("days without a check say why", () => {
    const ind = series(R, "inductor|elastic_gpu");
    expect(surgeReadout(R, ind, at("2026-11-21"))).toBeNull();
    expect(surgeGap(R, at("2026-11-21"))).toBe("weekend: not checked");
    expect(surgeGap(R, at("2026-11-12"))).toBe("not evaluated");
  });

  test("hours read as whole hours, small ones to a tenth", () => {
    expect(hoursText(264.4)).toBe("264 h");
    expect(hoursText(1204.2)).toBe("1,204 h");
    expect(hoursText(3.44)).toBe("3.4 h");
  });
});

describe("a breakdown", () => {
  // One owner on seven elastic CPU labels of different sizes, 10 pushes a
  // day: the top five by hours, then the rest summed.
  const labels = [
    "cpu-a",
    "cpu-b",
    "cpu-c",
    "cpu-d",
    "cpu-e",
    "cpu-f",
    "cpu-g",
  ];
  const trend = trendOf({
    start: "2026-11-02",
    days: 28,
    pushes: 10,
    lines: labels.map((label, k) => ({
      owner: "a",
      label,
      hours: () => 7 - k,
    })),
  });
  const small = prepare(trend, { capacity: testCapacity(capacityOf) });
  const S = run(small, {
    bw0: "2026-11-02",
    bw1: "2026-11-08",
    ev0: "2026-11-09",
  });
  const rec = series(S, "a|elastic_cpu");
  const vp = viewport(S);
  const parts = breakdownParts(small, S, rec, "runner", vp);

  test("keeps the top five in entity order, then the rest summed", () => {
    expect(parts.map((p) => p.name)).toEqual([
      "cpu-a",
      "cpu-b",
      "cpu-c",
      "cpu-d",
      "cpu-e",
      "other (2)",
    ]);
    expect(parts.filter((p) => !p.other)).toHaveLength(TOP_PARTS);
    expect(parts.map((p) => p.position)).toEqual([0, 1, 2, 3, 4, -1]);
    expect(parts[5].members).toBe(2);
    expect(parts[5].hours[10]).toBe(2 + 1);
  });

  test("the parts' pooled values add up to the series' value", () => {
    for (const rule of ["sustained", "surge"] as const) {
      const values = partValues(S, rec, parts, rule);
      const top = stackValues(values).at(-1)!.upper;
      for (let i = vp.firstFull; i <= vp.i1; i++) {
        const whole = rule === "sustained" ? rec.roll[i] : rec.sW[i];
        if (Number.isFinite(whole)) expect(top[i]).toBeCloseTo(whole, 12);
        else if (rule === "surge") expect(values[0][i]).toBeNaN();
      }
    }
  });

  test("stacks each part on the ones before it", () => {
    const edges = stackValues([
      Float64Array.from([1, 2]),
      Float64Array.from([3, 4]),
    ]);
    expect(Array.from(edges[1].lower)).toEqual([1, 2]);
    expect(Array.from(edges[1].upper)).toEqual([4, 6]);
  });
});
