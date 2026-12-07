// Reference results replayed on live data. capacity_days.json holds the
// push:main runner-hours of every owner on elastic CPU and elastic GPU
// runners per day, 2026-10-29..12-04, from a pytorch/pytorch
// /api/tests/cost/trend?rollup=day&periods=40 answer (end 2026-12-06): the
// endpoint's runner-hours, unrounded, summed per bucket, as [owner, bucket,
// hours by day]. It is rebuilt here as a /trend answer with one label per
// bucket, plus a filling day (12-05) that must be left out (./fixture.ts).
import { prepare } from "lib/tests/cost/backpressure/data";
import { run } from "lib/tests/cost/backpressure/engine";
import type {
  Capacity,
  Params,
  RunResult,
} from "lib/tests/cost/backpressure/types";
import { FETCHED_AT, FILLING, FIXTURE, goldenTrend } from "./fixture";

const CAPACITY: Record<string, Capacity> = {
  "elastic-cpu-runners": { bucket: "elastic_cpu", source: "osdc", reason: "" },
  "elastic-gpu-runners": { bucket: "elastic_gpu", source: "osdc", reason: "" },
};

const prep = prepare(goldenTrend(), {
  capacity: (l) => CAPACITY[l],
  now: FETCHED_AT,
});

// "MM-DD type owner / group" for the eligible openings and closes.
const issues = (R: RunResult) =>
  R.events
    .filter(
      (e) =>
        ["open", "close", "surge"].includes(e.type) && e.role !== "under_cutoff"
    )
    .map((e) => `${e.day.slice(5)} ${e.type} ${e.name} / ${e.g.id}`);
const replay = (params: Partial<Params> = {}) => run(prep, params);

describe("golden fixture", () => {
  it("is whole days 10-29..12-04", () => {
    expect([prep.firstDay, prep.lastWhole, prep.days.length]).toEqual([
      "2026-10-29",
      "2026-12-04",
      37,
    ]);
    expect(prep.filling).toEqual([FILLING]);
    // Fetched 12-06 03:26 UTC: 12-02 settled at 12-05 21:30 UTC, 12-03 not.
    expect(prep.provisionalFrom).toBe("2026-12-03");
    // The endpoint's runner-hours, all of them.
    let fixture = 0;
    for (const [, , hours] of FIXTURE.rows as [number, number, number[]][])
      for (const h of hours) fixture += h;
    let folded = 0;
    prep.ol.forEach((a) => a.forEach((h) => (folded += h)));
    expect(folded).toBeCloseTo(fixture, 6);
    expect(prep.grains.capacity.map((g) => g.labels)).toEqual([[0], [1], []]);
  });
});

describe("reference results (capacity grain, tracked + clustered)", () => {
  it("defaults", () => {
    const R = replay();
    expect(issues(R)).toEqual([
      "11-17 surge clustered / elastic_cpu",
      "11-18 surge inductor / elastic_gpu",
      "11-19 open clustered / elastic_cpu",
      "11-24 close clustered / elastic_cpu",
      "11-25 open functorch / elastic_gpu",
      "11-28 open nn / elastic_gpu",
    ]);
    // The clustered surge is replaced by its sustained Issue.
    const replaced = R.events.find((e) => e.type === "surge_close")!;
    expect([replaced.day, replaced.name, replaced.g.id]).toEqual([
      "2026-11-19",
      "clustered",
      "elastic_cpu",
    ]);
    expect(R.summary).toMatchObject({
      underCutoffSustained: 1,
      underCutoffSurge: 2,
      trackedOwners: 24,
      untrackedOwners: 43,
      seriesEvaluated: 50,
      trackedSeries: 48,
      floorBinds: 30,
      zeroBaseline: 0,
    });
    expect([R.summary.sustained.all, R.summary.surge.all]).toEqual([3, 2]);
    // functorch's GPU open: the 5-day value over 11-21..11-25.
    const f = R.series.find((s) => s.key === "functorch|elastic_gpu")!;
    const open = f.events.find((e) => e.type === "open")!;
    expect(open.v!).toBeGreaterThan(open.T!);
    expect(f.open).toBe(true);
  });

  it("cutoff 0, evaluated through 11-27: meta tensors CPU 11-21..11-23", () => {
    const R = replay({ cut: 0, ev1: "2026-11-27" });
    expect(R.summary).toMatchObject({
      trackedOwners: 67,
      untrackedOwners: 0,
      seriesEvaluated: 134,
      trackedSeries: 134,
      floorBinds: 116,
      zeroBaseline: 2, // owners new after the baseline week: the floor alone
    });
    expect([R.summary.sustained.all, R.summary.surge.all]).toEqual([2, 3]);
    expect(issues(R).filter((x) => x.includes("meta tensors"))).toEqual([
      "11-18 surge meta tensors / elastic_cpu",
      "11-21 open meta tensors / elastic_cpu",
      "11-23 close meta tensors / elastic_cpu",
    ]);
    expect(R.events.every((e) => e.day <= "2026-11-27")).toBe(true);
  });

  it("close persistence 2: meta tensors closes 11-24", () => {
    expect(issues(replay({ cut: 0, ev1: "2026-11-27", ck: 2 }))).toEqual([
      "11-18 surge inductor / elastic_gpu",
      "11-18 surge meta tensors / elastic_cpu",
      "11-19 surge custom-operators / elastic_cpu",
      "11-21 open meta tensors / elastic_cpu",
      "11-24 close meta tensors / elastic_cpu",
      "11-25 open functorch / elastic_gpu",
    ]);
  });

  it("minimum opens 2 of 3: functorch GPU opens 11-26", () => {
    const R = replay({ k: 2, n: 3 });
    const opens = issues(R).filter((x) => x.includes(" open "));
    expect(opens).toEqual([
      "11-26 open functorch / elastic_gpu",
      "11-29 open nn / elastic_gpu",
    ]);
    expect(R.events.find((e) => e.type === "open")!.hits).toBe(2);
  });
});
