// "What changed" evidence (lib/tests/cost/backpressure/evidence.ts) on small
// synthetic answers (./synthetic.ts: 28 days from Monday 2026-11-02, 10
// pushes a day, baseline 11-02..11-08, evaluated from 11-09) and on the
// golden fixture (./fixture.ts).
import type { Day } from "lib/api/tests/cost/contracts";
import { capacityOf } from "lib/tests/cost/backpressure/capacity";
import { prepare } from "lib/tests/cost/backpressure/data";
import { run } from "lib/tests/cost/backpressure/engine";
import {
  OTHER,
  shapeOf,
  whatChanged,
} from "lib/tests/cost/backpressure/evidence";
import type {
  Capacity,
  Params,
  RunResult,
  SimEvent,
} from "lib/tests/cost/backpressure/types";
import { FETCHED_AT, goldenTrend } from "./fixture";
import { type Line, testCapacity, trendOf } from "./synthetic";

const WINDOWS: Partial<Params> = {
  bw0: "2026-11-02",
  bw1: "2026-11-08",
  ev0: "2026-11-09",
};
const LATE = Date.parse("2026-12-20T00:00:00Z");
function sim(
  lines: Line[],
  params: Partial<Params> = {},
  pushes: number | number[] = 10,
  now = LATE
) {
  const prep = prepare(
    trendOf({ start: "2026-11-02", days: 28, pushes, lines }),
    { capacity: testCapacity(capacityOf), now }
  );
  return { prep, R: run(prep, { ...WINDOWS, ...params }) };
}
const first = (R: RunResult, key: string, type: SimEvent["type"]) => {
  const e = R.events.find((x) => x.key === key && x.type === type);
  if (!e) throw new Error(`no ${type} on ${key}`);
  return e;
};
const sum = (xs: { delta: number }[]) => xs.reduce((t, c) => t + c.delta, 0);
const from = (d: Day) => (day: Day) => day >= d;

// a: cpu-x eases off from 11-16 while cpu-y jumps.
const lines: Line[] = [
  { owner: "a", label: "cpu-x", hours: (d) => (from("2026-11-16")(d) ? 6 : 8) },
  {
    owner: "a",
    label: "cpu-y",
    hours: (d) => (from("2026-11-16")(d) ? 16 : 2),
  },
  { owner: "a", label: "cpu-z", hours: () => 1 },
  { owner: "s", label: "cpu-x", hours: () => 1 },
];

describe("windows", () => {
  it("compares the baseline with the pooled window for a sustained Issue", () => {
    const { prep, R } = sim(lines);
    const open = first(R, "a|elastic_cpu", "open");
    const w = whatChanged(R, prep, "a|elastic_cpu", open)!;
    expect(w.rule).toBe("sustained");
    expect([w.before.from, w.before.to, w.before.n, w.before.pushes]).toEqual([
      "2026-11-02",
      "2026-11-08",
      7,
      70,
    ]);
    // 1.1 h/commit before, 2.3 from 11-16: the 5-day value passes 1.6 on
    // 11-18 (1.82).
    expect([w.after.from, w.after.to, w.after.n]).toEqual([
      "2026-11-14",
      "2026-11-18",
      5,
    ]);
    expect(w.after.value).toBeCloseTo(open.v!, 12);
    expect(w.before.value).toBeCloseTo(open.B!, 12);
    expect(w.change).toBeCloseTo(open.v! - open.B!, 12);
    expect([w.before.hoursPerDay, w.before.pushesPerDay]).toEqual([11, 10]);
  });

  it("compares the reference days with the checked weekdays for a surge", () => {
    const { prep, R } = sim(lines);
    const surge = first(R, "a|elastic_cpu", "surge");
    expect(surge.day).toBe("2026-11-16"); // Monday: Friday + Monday
    const w = whatChanged(R, prep, "a|elastic_cpu", surge)!;
    expect(w.rule).toBe("surge");
    expect(w.after.days).toEqual(["2026-11-13", "2026-11-16"]);
    expect([w.before.from, w.before.to]).toEqual(["2026-11-06", "2026-11-12"]);
    expect(w.after.value).toBeCloseTo(surge.vW!, 12);
    expect(w.before.value).toBeCloseTo(surge.vR!, 12);
    expect(w.after.weekendShare).toBe(0);
  });
});

describe("contributions", () => {
  it("adds up to the change exactly, negatives and Other included", () => {
    const { prep, R } = sim(lines);
    const w = whatChanged(
      R,
      prep,
      "a|elastic_cpu",
      first(R, "a|elastic_cpu", "open")
    )!;
    expect(w.labels.map((c) => c.id)).toEqual(["cpu-y", "cpu-x", "cpu-z"]);
    expect(w.labels[1].delta).toBeLessThan(0); // cpu-x eased off
    expect(sum(w.labels)).toBeCloseTo(w.change, 12);
    const top1 = whatChanged(
      R,
      prep,
      "a|elastic_cpu",
      first(R, "a|elastic_cpu", "open"),
      { top: 1 }
    )!;
    expect(top1.labels.map((c) => c.id)).toEqual(["cpu-y", OTHER]);
    expect(sum(top1.labels)).toBeCloseTo(w.change, 12);
    expect(top1.labels[1].delta).toBeCloseTo(
      w.labels[1].delta + w.labels[2].delta,
      12
    );
    expect(w.owners).toBeNull(); // a tracked owner
  });

  it("lists the clustered series' member owners, adding up too", () => {
    const prep = prepare(goldenTrend(), {
      capacity: (l) =>
        ((
          {
            "elastic-cpu-runners": {
              bucket: "elastic_cpu",
              source: "osdc",
              reason: "",
            },
            "elastic-gpu-runners": {
              bucket: "elastic_gpu",
              source: "osdc",
              reason: "",
            },
          } as Record<string, Capacity>
        )[l]),
      now: FETCHED_AT,
    });
    const R = run(prep);
    const key = "clustered|elastic_cpu";
    const w = whatChanged(R, prep, key, first(R, key, "surge"))!;
    expect(w.members).toBe(43);
    expect(w.owners!.map((c) => c.id)).toEqual([
      "meta tensors",
      "package/deploy",
      "typing",
      "nestedtensor",
      "mta",
      OTHER,
    ]);
    expect(sum(w.owners!)).toBeCloseTo(w.change, 12);
    expect(sum(w.labels)).toBeCloseTo(w.change, 12);
    expect(w.owners![1].delta).toBeLessThan(0);
  });

  it("gives no percentages from a zero baseline", () => {
    const { prep, R } = sim(
      [
        { owner: "big", label: "cpu", hours: () => 10 },
        {
          owner: "new",
          label: "cpu",
          hours: (d) => (from("2026-11-16")(d) ? 10 : 0),
        },
      ],
      { cut: 0 }
    );
    const key = "new|elastic_cpu";
    const w = whatChanged(R, prep, key, first(R, key, "open"))!;
    expect(w.before.hours).toBe(0);
    expect(w.hoursPerDayPct).toBeNull();
    expect(w.pushesPerDayPct).toBe(0);
    expect(w.labels.map((c) => c.before)).toEqual([0]);
  });
});

describe("shape", () => {
  it("classifies the daily level after the event", () => {
    const tol = 0.25;
    expect(shapeOf(1, 1.7, [1.7, 1.75, 1.7, 1.72, 1.69], tol)).toBe("step");
    expect(shapeOf(1, 1.7, [1.05, 0.98, 1.0, 1.1], tol)).toBe("spike");
    expect(shapeOf(1, 1.6, [1.6, 1.9, 2.2, 2.5], tol)).toBe("ramp");
    expect(shapeOf(1, 1.7, [1.9, 1.0, 1.9, 1.0], tol)).toBe("mixed");
    expect(shapeOf(1, 1.7, [1.7, 1.7], tol)).toBe("pending");
    expect(shapeOf(NaN, 1.7, [1.7, 1.7, 1.7], tol)).toBe("unknown");
  });

  it("reads settled days only: pending until three of them", () => {
    const step: Line[] = [
      {
        owner: "a",
        label: "cpu",
        hours: (d) => (from("2026-11-16")(d) ? 22 : 10),
      },
    ];
    const key = "a|elastic_cpu";
    const settled = sim(step);
    const w = whatChanged(
      settled.R,
      settled.prep,
      key,
      first(settled.R, key, "open")
    )!;
    expect(w.shape.kind).toBe("step");
    expect(w.shape.post).toHaveLength(5);
    expect(w.shape.tol).toBe(0.25);
    // Settled through 11-19: the 11-18 open has one settled day after it.
    const early = sim(step, {}, 10, Date.parse("2026-11-23T00:00:00Z"));
    const e = whatChanged(
      early.R,
      early.prep,
      key,
      first(early.R, key, "open")
    )!;
    expect(e.shape.post.map((p) => p.day)).toEqual(["2026-11-19"]);
    expect(e.shape.kind).toBe("pending");
    // A one-day jump the surge catches, gone the next day.
    const spike = sim([
      {
        owner: "a",
        label: "cpu",
        hours: (d) => (d === "2026-11-17" ? 30 : 10),
      },
    ]);
    const s = whatChanged(
      spike.R,
      spike.prep,
      key,
      first(spike.R, key, "surge")
    )!;
    expect(s.shape.kind).toBe("spike");
  });
});

describe("calendar", () => {
  it("notes a push-volume dip, never a holiday", () => {
    // 4 pushes a day from 11-16 against 10 before, hours flat per push.
    const pushes = Array.from({ length: 28 }, (_, i) => (i >= 14 ? 4 : 10));
    const { prep, R } = sim(
      [{ owner: "a", label: "cpu", hours: (_d, i) => (i >= 14 ? 8 : 10) }],
      {},
      pushes
    );
    const key = "a|elastic_cpu";
    const w = whatChanged(R, prep, key, first(R, key, "open"))!;
    // Opens 11-19 on 11-15..11-19: 26 pushes in 5 days against 10 a day.
    expect(w.calendar.pushDrop).toBeCloseTo(0.48, 12);
    expect(w.calendar.note).toBe("weekday / push-volume coincidence");
    expect(w.pushesPerDayPct).toBeCloseTo(-0.48, 12);
  });

  it("notes a sustained window without the baseline's weekend mix", () => {
    // Opens Friday 11-20 on a Monday..Friday window (0 of 5 weekend days
    // against 2 of 7).
    const { prep, R } = sim([
      {
        owner: "a",
        label: "cpu",
        hours: (d) => (d >= "2026-11-16" && d <= "2026-11-20" ? 16 : 10),
      },
    ]);
    const key = "a|elastic_cpu";
    const open = first(R, key, "open");
    const w = whatChanged(R, prep, key, open)!;
    expect(open.day).toBe("2026-11-20");
    expect([w.calendar.weekendBefore, w.calendar.weekendAfter]).toEqual([
      2 / 7,
      0,
    ]);
    expect(w.calendar.note).toBe("weekday / push-volume coincidence");
  });
});
