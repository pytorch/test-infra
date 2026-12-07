// The backpressure rules (lib/tests/cost/backpressure/engine.ts) on small
// synthetic answers (./synthetic.ts): 28 days from Monday 2026-11-02, 10
// pushes a day, baseline 11-02..11-08, evaluated from 11-09. An owner at
// 10 h a day reads 1.0 h/commit; on elastic CPU its allowed rise is the 0.5 h
// floor, so it opens above 1.5 and closes below 1.4.
import type { Day } from "lib/api/tests/cost/contracts";
import type { CostTrend } from "lib/api/tests/cost/types";
import { capacityOf } from "lib/tests/cost/backpressure/capacity";
import { prepare } from "lib/tests/cost/backpressure/data";
import {
  DEFAULT_PARAMS,
  decompose,
  isWeekday,
  overrideActive,
  resolveParams,
  run,
  seriesParams,
  surgeWindow,
  sustainedWindow,
} from "lib/tests/cost/backpressure/engine";
import type {
  Injection,
  Params,
  RunOptions,
  RunResult,
  SeriesOverride,
} from "lib/tests/cost/backpressure/types";
import { type Line, testCapacity, trendOf } from "./synthetic";

const START = "2026-11-02"; // a Monday
const DAYS = 28; // through Sunday 11-29
const WINDOWS: Partial<Params> = {
  bw0: "2026-11-02",
  bw1: "2026-11-08",
  ev0: "2026-11-09",
};

// hours a day: `before` until `from`, then `after` (through `to`, if given).
const step =
  (from: Day, after: number, before = 10, to?: Day) =>
  (day: Day) =>
    day >= from && (to === undefined || day <= to) ? after : before;
// hours a day from h/commit values on some days (10 pushes), 1.0 elsewhere.
const perCommit =
  (values: Record<string, number>) =>
  (day: Day): number =>
    10 * (values[day.slice(5)] ?? 1);

// The replay of a trend answer (with its days' totals edited, say).
function replay(
  trend: CostTrend,
  params: Partial<Params> = {},
  opts: RunOptions = {},
  now?: number
) {
  const prep = prepare(trend, { capacity: testCapacity(capacityOf), now });
  return { prep, R: run(prep, { ...WINDOWS, ...params }, opts) };
}
const trend = (lines: Line[], pushes: number | number[] = 10) =>
  trendOf({ start: START, days: DAYS, pushes, lines });

function sim(
  lines: Line[],
  params: Partial<Params> = {},
  opts: RunOptions = {},
  pushes: number | number[] = 10,
  now?: number
) {
  return replay(trend(lines, pushes), params, opts, now);
}
// 10 pushes a day, but none on these days.
const pushesWithout = (...days: Day[]) =>
  Array.from({ length: DAYS }, (_, i) =>
    days.some((d) => at0(d) === i) ? 0 : 10
  );
const at0 = (day: Day) =>
  (Date.parse(`${day}T00:00:00Z`) - Date.parse(`${START}T00:00:00Z`)) /
  86400000;

// "MM-DD type" of one series' events (all series without a key).
const events = (R: RunResult, key?: string, types?: string[]) =>
  R.events
    .filter(
      (e) => (!key || e.key === key) && (!types || types.includes(e.type))
    )
    .map((e) => `${e.day.slice(5)} ${e.type}`);
const seriesOf = (R: RunResult, key: string) => {
  const s = R.series.find((x) => x.key === key);
  if (!s) throw new Error(`no series ${key}`);
  return s;
};
const at = (R: RunResult, day: Day) => R.days.indexOf(day);

describe("params", () => {
  it("defaults to DEFAULT_PARAMS and keeps day counts whole", () => {
    expect(resolveParams()).toEqual(DEFAULT_PARAMS);
    const P = resolveParams({
      win: 0,
      k: 5,
      n: 3,
      sk: 2.4,
      hz: -1,
      bw0: undefined,
    });
    expect(P.bw0).toBe(DEFAULT_PARAMS.bw0);
    expect([P.win, P.k, P.n, P.sk, P.hz]).toEqual([1, 3, 3, 2, 0]);
  });
});

describe("sustained", () => {
  it("opens on a step once the 5-day pooled value is above B + A", () => {
    const { R } = sim([
      { owner: "a", label: "cpu", hours: step("2026-11-16", 22) },
    ]);
    const s = seriesOf(R, "a|elastic_cpu");
    expect([s.B, s.A, s.floorBinds]).toEqual([1, 0.5, true]);
    // 11-17: (3 × 10 + 2 × 22) / 50 = 1.48; 11-18: 86 / 50 = 1.72.
    expect(s.roll[at(R, "2026-11-17")]).toBeCloseTo(1.48, 10);
    expect(sustainedWindow(R, s, at(R, "2026-11-18"))).toEqual({
      from: at(R, "2026-11-14"),
      to: at(R, "2026-11-18"),
      hours: 86,
      pushes: 50,
      whole: true,
    });
    expect(events(R, s.key, ["open", "close"])).toEqual(["11-18 open"]);
    const open = s.events.find((e) => e.type === "open")!;
    expect(open.v).toBeCloseTo(1.72, 10);
    expect([open.T, open.B, open.A, open.hits]).toEqual([1.5, 1, 0.5, 1]);
    expect(s.open).toBe(true);
  });

  it("opens on a slow ramp that never surges", () => {
    // +0.06 h/commit a day from 11-09: the 5-day value passes 1.5 on 11-19
    // (1.54); the 2 weekdays sit ~0.33 above the days before them.
    const ramp = (_d: Day, i: number) => 10 + (i >= 7 ? 0.6 * (i - 6) : 0);
    const { R } = sim([{ owner: "a", label: "cpu", hours: ramp }]);
    expect(events(R)).toEqual(["11-19 open"]);
  });

  it("ignores a one-day spike the 5-day pool absorbs; the surge catches it", () => {
    const { R } = sim([
      {
        owner: "a",
        label: "cpu",
        hours: step("2026-11-18", 30, 10, "2026-11-18"),
      },
    ]);
    const s = seriesOf(R, "a|elastic_cpu");
    expect(s.roll[at(R, "2026-11-18")]).toBeCloseTo(1.4, 10);
    // Wed and Thu each pool the spike against a quiet week; the second
    // breach adds nothing new, and a surge Issue never closes by itself.
    expect(events(R)).toEqual(["11-18 surge", "11-19 surge_update"]);
    expect([s.open, s.surgeOpen]).toEqual([false, true]);
  });

  it("opens on k of the last n checks", () => {
    const lines = [
      {
        owner: "a",
        label: "cpu",
        hours: perCommit({ "11-17": 2, "11-19": 2 }),
      },
    ];
    const types = ["open", "close"];
    const once = sim(lines, { win: 1 }).R;
    expect(events(once, undefined, types)).toEqual([
      "11-17 open",
      "11-18 close",
      "11-19 open",
      "11-20 close",
    ]);
    const twoOfThree = sim(lines, { win: 1, k: 2, n: 3 }).R;
    expect(events(twoOfThree, undefined, types)).toEqual([
      "11-19 open",
      "11-20 close",
    ]);
    expect(twoOfThree.events.find((e) => e.type === "open")!.hits).toBe(2);
  });

  it("closes after ck days in a row below the close line", () => {
    // 1-day values: 2.0 opens, 1.2 is below 1.4, 1.45 is between the lines
    // and resets the streak.
    const lines = [
      {
        owner: "a",
        label: "cpu",
        hours: perCommit({
          "11-16": 2,
          "11-17": 1.2,
          "11-18": 1.45,
          "11-19": 1.2,
          "11-20": 1.2,
        }),
      },
    ];
    const types = ["open", "close"];
    expect(events(sim(lines, { win: 1 }).R, undefined, types)).toEqual([
      "11-16 open",
      "11-17 close",
    ]);
    expect(events(sim(lines, { win: 1, ck: 2 }).R, undefined, types)).toEqual([
      "11-16 open",
      "11-20 close",
    ]);
    // The same on the 5-day value: 11-23 pools 67 h / 50 = 1.34.
    const back = [
      {
        owner: "a",
        label: "cpu",
        hours: step("2026-11-16", 20, 10, "2026-11-20"),
      },
    ].map((l) => ({
      ...l,
      hours: (d: Day) => (d > "2026-11-20" ? 9 : l.hours(d)),
    }));
    expect(events(sim(back).R, undefined, types)).toEqual([
      "11-18 open",
      "11-23 close",
    ]);
    const persisted = sim(back, { ck: 2 }).R;
    expect(events(persisted, undefined, types)).toEqual([
      "11-18 open",
      "11-24 close",
    ]);
    expect(persisted.events.find((e) => e.type === "close")!.why).toBe(
      "recovered"
    );
  });

  it("restarts the recovery streak after a day without a value", () => {
    // 1-day values: opens 11-16; below the close line 11-17, no pushes
    // 11-18, below again 11-19 and 11-20: two in a row only on 11-20.
    const lines = [
      {
        owner: "a",
        label: "cpu",
        hours: perCommit({
          "11-16": 2,
          "11-17": 1.2,
          "11-19": 1.2,
          "11-20": 1.2,
        }),
      },
    ];
    const { R } = sim(
      lines,
      { win: 1, ck: 2 },
      {},
      pushesWithout("2026-11-18")
    );
    expect(
      Number.isNaN(seriesOf(R, "a|elastic_cpu").roll[at(R, "2026-11-18")])
    ).toBe(true);
    expect(events(R, undefined, ["open", "close"])).toEqual([
      "11-16 open",
      "11-20 close",
    ]);
  });

  it("closes on an approved baseline change and rebases", () => {
    const { R } = sim(
      [{ owner: "a", label: "cpu", hours: step("2026-11-16", 22) }],
      {},
      {
        actions: [{ owner: "a", group: "elastic_cpu", day: "2026-11-20" }],
      }
    );
    const s = seriesOf(R, "a|elastic_cpu");
    expect(events(R, s.key, ["open", "close", "rebase"])).toEqual([
      "11-18 open",
      "11-21 close",
      "11-21 rebase",
    ]);
    expect(s.events.find((e) => e.type === "close")!.why).toBe(
      "approved baseline change"
    );
    const i = at(R, "2026-11-21");
    expect(s.baseL[i]).toBeCloseTo(2.2, 10);
    expect(s.openL[i]).toBeCloseTo(2.2 + 0.55, 10);
    expect([s.B, s.A]).toEqual([1, 0.5]); // as first frozen
  });

  it("applies approvals inside the evaluated range only", () => {
    // Opens 11-18; evaluated 11-16..11-20. An approval takes effect the
    // day after it.
    const lines = [{ owner: "a", label: "cpu", hours: step("2026-11-16", 22) }];
    const window = { ev0: "2026-11-16", ev1: "2026-11-20" };
    const types = ["open", "close", "rebase"];
    const approved = (day?: Day) => {
      const actions = day ? [{ owner: "a", group: "elastic_cpu", day }] : [];
      const R = sim(lines, window, { actions }).R;
      const s = seriesOf(R, "a|elastic_cpu");
      return {
        events: events(R, s.key, types),
        open: s.open,
        base: s.baseL[at(R, "2026-11-20")],
      };
    };
    const plain = { events: ["11-18 open"], open: true, base: 1 };
    expect(approved()).toEqual(plain);
    // Before the range (in effect 11-13) or after it (11-27): nothing.
    expect(approved("2026-11-12")).toEqual(plain);
    expect(approved("2026-11-26")).toEqual(plain);
    // Inside (in effect 11-20): closes and rebases to the 5-day value of
    // 11-19, (10 + 4 × 22) / 50.
    const inside = approved("2026-11-19");
    expect(inside.events).toEqual([
      "11-18 open",
      "11-20 close",
      "11-20 rebase",
    ]);
    expect(inside.open).toBe(false);
    expect(inside.base).toBeCloseTo(1.96, 10);
  });

  it("starts the k-of-n count afresh after an approved baseline change", () => {
    // 1-day values 2.0 on 11-16 and 11-17 open on 2 of 3 checks; the
    // approval of 11-17 rebases to 2.0 (opens above 2.5) from 11-18. Two
    // checks at 2.6 reopen on the second, not on the first.
    const lines = [
      {
        owner: "a",
        label: "cpu",
        hours: perCommit({
          "11-16": 2,
          "11-17": 2,
          "11-18": 2.6,
          "11-19": 2.6,
        }),
      },
    ];
    const { R } = sim(
      lines,
      { win: 1, k: 2, n: 3 },
      { actions: [{ owner: "a", group: "elastic_cpu", day: "2026-11-17" }] }
    );
    expect(events(R, undefined, ["open", "close", "rebase"])).toEqual([
      "11-17 open",
      "11-18 close",
      "11-18 rebase",
      "11-19 open",
      "11-20 close",
    ]);
    const reopen = R.events.filter((e) => e.type === "open")[1];
    expect([reopen.hits, reopen.T]).toEqual([2, 2.5]);
  });
});

describe("floors", () => {
  it("uses the larger of pct × B and the bucket's floor", () => {
    const { R } = sim([
      { owner: "a", label: "cpu", hours: () => 10 }, // B 1.0: CPU floor 0.5
      { owner: "b", label: "cpu", hours: () => 40 }, // B 4.0: 25% = 1.0
      { owner: "c", label: "gpu", hours: () => 8 }, // B 0.8: GPU floor 0.25
      { owner: "d", label: "gpu", hours: () => 20 }, // B 2.0: 25% = 0.5
    ]);
    const got = (key: string) => {
      const s = seriesOf(R, key);
      return [s.B, s.A, s.floorBinds];
    };
    expect(got("a|elastic_cpu")).toEqual([1, 0.5, true]);
    expect(got("b|elastic_cpu")).toEqual([4, 1, false]);
    expect(got("c|elastic_gpu")).toEqual([0.8, 0.25, true]);
    expect(got("d|elastic_gpu")).toEqual([2, 0.5, false]);
    const b = seriesOf(R, "b|elastic_cpu");
    expect([
      b.openL[at(R, "2026-11-20")],
      b.closeL[at(R, "2026-11-20")],
    ]).toEqual([5, 4.8]);
    const doubled = sim([{ owner: "a", label: "cpu", hours: () => 10 }], {
      fc: 1,
    }).R;
    expect(seriesOf(doubled, "a|elastic_cpu").A).toBe(1);
  });

  it("gives the fixed bucket the CPU floor when all its machines are CPUs", () => {
    // 1-day values on linux.s390x: B 1.0; 1.4 on 11-18 is under the CPU
    // rule's 1.5 at capacity grain as at runner grain.
    const s390x: Line = {
      owner: "a",
      label: "linux.s390x",
      hours: perCommit({ "11-18": 1.4 }),
    };
    const capacity = sim(
      [s390x],
      { win: 1 },
      { selected: new Set(["fixed"]) }
    ).R;
    const runner = sim(
      [s390x],
      { win: 1 },
      { grain: "runner", selected: new Set(["l:linux.s390x"]) }
    ).R;
    const fixed = seriesOf(capacity, "a|fixed");
    expect([fixed.floor, fixed.A]).toEqual([0.5, 0.5]);
    expect(seriesOf(runner, "a|l:linux.s390x").floor).toBe(0.5);
    expect(events(capacity, undefined, ["open"])).toEqual([]);
    expect(events(runner, undefined, ["open"])).toEqual([]);
    // With a GPU machine in the bucket: the GPU floor, and 1.4 opens.
    const mixed = sim(
      [s390x, { owner: "b", label: "linux.rocm.gpu.mi300.1", hours: () => 1 }],
      { win: 1, cut: 0 },
      { selected: new Set(["fixed"]) }
    ).R;
    expect(seriesOf(mixed, "a|fixed").floor).toBe(0.25);
    expect(events(mixed, "a|fixed", ["open"])).toEqual(["11-18 open"]);
  });

  it("gives a fixed group the CPU floor on a CPU machine, else the GPU floor", () => {
    const { prep, R } = sim(
      [
        { owner: "a", label: "linux.s390x", hours: () => 10 },
        { owner: "a", label: "linux.rocm.gpu.mi300.1", hours: () => 10 },
      ],
      {},
      {
        grain: "runner",
        selected: new Set(["l:linux.s390x", "l:linux.rocm.gpu.mi300.1"]),
      }
    );
    expect(prep.labels.map((l) => [l.bucket, l.machine, l.cpu])).toEqual([
      ["fixed", "s390x", true],
      ["fixed", "AMD Instinct MI300X", false],
    ]);
    expect(seriesOf(R, "a|l:linux.s390x").floor).toBe(0.5);
    expect(seriesOf(R, "a|l:linux.rocm.gpu.mi300.1").floor).toBe(0.25);
  });
});

describe("surge", () => {
  it("fires on a jump and is replaced by the sustained Issue", () => {
    const { R } = sim([
      { owner: "a", label: "cpu", hours: step("2026-11-16", 22) },
    ]);
    const s = seriesOf(R, "a|elastic_cpu");
    // Mon 11-16: Fri + Mon = 32 h / 20 = 1.6 against 11-06..11-12 = 1.0.
    const surge = s.events.find((e) => e.type === "surge")!;
    expect(surge.day).toBe("2026-11-16");
    expect([surge.vR, surge.T]).toEqual([1, 0.5]);
    expect(surge.vW).toBeCloseTo(1.6, 10);
    expect(surge.rise).toBeCloseTo(0.6, 10);
    expect(
      events(R, s.key, ["surge", "surge_update", "open", "surge_close"])
    ).toEqual([
      "11-16 surge",
      "11-17 surge_update",
      "11-18 open",
      "11-18 surge_close",
    ]);
    expect(s.events.find((e) => e.type === "surge_close")!.why).toBe(
      "superseded by sustained Issue"
    );
    // Later breaches while the sustained Issue is open add nothing new.
    expect(s.events.filter((e) => e.type === "surge_covered").length).toBe(4);
    expect([R.summary.surge.all, R.summary.sustained.all]).toEqual([1, 1]);
  });

  it("checks weekdays only: Friday and Monday against the week before Friday", () => {
    const { R } = sim([{ owner: "a", label: "cpu", hours: () => 10 }]);
    const weekday = R.days.map(isWeekday);
    const P = resolveParams();
    expect(surgeWindow(weekday, at(R, "2026-11-16"), P)).toEqual({
      checked: [at(R, "2026-11-16"), at(R, "2026-11-13")],
      ref: [at(R, "2026-11-06"), at(R, "2026-11-12")],
    });
    expect(surgeWindow(weekday, at(R, "2026-11-14"), P)).toBeNull();
    expect(
      surgeWindow(weekday, at(R, "2026-11-16"), { ...P, swd: false })
    ).toEqual({
      checked: [at(R, "2026-11-16"), at(R, "2026-11-15")],
      ref: [at(R, "2026-11-08"), at(R, "2026-11-14")],
    });
    expect(surgeWindow(weekday, 3, P)).toBeNull(); // no week before
  });

  it("skips weekends; a weekend step reaches the 5-day value first", () => {
    // 19 h from Saturday 11-14: Monday's Fri + Mon is 1.45 (rise 0.45), while
    // the 5-day value (calendar days) is 77 / 50 = 1.54 on Monday.
    const { R } = sim([
      { owner: "a", label: "cpu", hours: step("2026-11-14", 19) },
    ]);
    expect(events(R, undefined, ["open", "surge", "surge_covered"])).toEqual([
      "11-16 open",
      "11-17 surge_covered",
      "11-18 surge_covered",
    ]);
    const s = seriesOf(R, "a|elastic_cpu");
    for (const day of ["2026-11-14", "2026-11-15", "2026-11-21"])
      expect(Number.isNaN(s.sW[at(R, day)])).toBe(true);
  });
});

describe("tracking", () => {
  const lines: Line[] = [
    { owner: "big", label: "cpu", hours: () => 10 }, // 1.0: tracked
    { owner: "s1", label: "cpu", hours: step("2026-11-16", 12, 2) }, // 0.2
    { owner: "s2", label: "cpu", hours: () => 1 }, // 0.1
    { owner: "unattributed:no_owner", label: "cpu", hours: () => 50 },
  ];

  it("sums owners under the cutoff into one clustered series", () => {
    const { prep, R } = sim(lines);
    const name = (oi: number) => prep.owners[oi];
    expect([...R.tracked].map(name)).toEqual(["big"]);
    expect([...R.untracked].map(name)).toEqual(["s1", "s2"]);
    expect(R.series.map((s) => `${s.key} ${s.role}`)).toEqual([
      "big|elastic_cpu tracked",
      "s1|elastic_cpu under_cutoff",
      "s2|elastic_cpu under_cutoff",
      "unattributed:no_owner|elastic_cpu unattributed",
      "clustered|elastic_cpu clustered",
    ]);
    const clu = seriesOf(R, "clustered|elastic_cpu");
    expect(clu.hours[at(R, "2026-11-10")]).toBe(3);
    expect(clu.hours[at(R, "2026-11-20")]).toBe(13);
    expect(R.ownerBaseline[prep.owners.indexOf("s1")]).toBeCloseTo(0.2, 10);
    // s1 alone would breach, but only the clustered series counts.
    expect(events(R, undefined, ["open"])).toEqual([
      "11-18 open",
      "11-18 open",
    ]);
    expect(R.summary.sustained.all).toBe(1);
    expect(R.summary.underCutoffSustained).toBe(1);
    expect([R.summary.seriesEvaluated, R.summary.trackedSeries]).toEqual([
      2, 1,
    ]);
  });

  it("shows unattributed owners with their values, never alerted", () => {
    const { R } = sim([
      ...lines,
      // A jump that would open and surge anything evaluated.
      {
        owner: "unattributed:no_test_reports",
        label: "cpu",
        hours: step("2026-11-16", 40, 10),
      },
    ]);
    const u = seriesOf(R, "unattributed:no_test_reports|elastic_cpu");
    expect(u.role).toBe("unattributed");
    expect([u.B, u.A]).toEqual([1, 0.5]);
    expect(u.daily[at(R, "2026-11-20")]).toBe(4);
    expect(u.roll[at(R, "2026-11-20")]).toBe(4);
    expect(u.sW[at(R, "2026-11-17")]).toBe(4); // checked, for inspection
    expect([u.events, u.open, u.surgeOpen]).toEqual([[], false, false]);
    // Not in the long tail, the owner sets or the counts.
    expect(
      seriesOf(R, "clustered|elastic_cpu").hours[at(R, "2026-11-20")]
    ).toBe(13);
    expect(R.tracked.size + R.untracked.size).toBe(3);
    expect(R.events.some((e) => e.role === "unattributed")).toBe(false);
    expect(R.summary).toMatchObject({
      sustained: { all: 1 },
      surge: { all: 1 },
      seriesEvaluated: 2,
    });
  });

  it("shows the long tail without evaluating it on clu=display", () => {
    const { R } = sim(lines, { clu: "display" });
    const clu = seriesOf(R, "clustered|elastic_cpu");
    expect([clu.role, clu.events]).toEqual(["clustered_display", []]);
    expect(R.summary.sustained.all).toBe(0);
    expect(R.summary.seriesEvaluated).toBe(1);
  });

  it("tracks every owner at cut 0", () => {
    const { R } = sim(lines, { cut: 0 });
    expect(R.tracked.size).toBe(3);
    expect(R.series.some((s) => s.name === "clustered")).toBe(false);
    expect(R.summary.sustained.all).toBe(1); // s1, now its own series
  });

  it("keeps a new owner's hours in the long tail, and tracks it at cut 0", () => {
    // n starts on 11-16 at 40 h a day: a zero baseline, under the cutoff.
    const newOwner: Line[] = [
      { owner: "big", label: "cpu", hours: () => 10 },
      { owner: "t", label: "cpu", hours: () => 1 },
      { owner: "n", label: "cpu", hours: step("2026-11-16", 40, 0) },
    ];
    const { prep, R } = sim(newOwner);
    const name = (oi: number) => prep.owners[oi];
    expect([...R.untracked].map(name)).toEqual(["t", "n"]);
    const clu = seriesOf(R, "clustered|elastic_cpu");
    const members = R.series.filter((s) => s.role === "under_cutoff");
    expect(members.map((s) => s.name)).toEqual(["t", "n"]);
    // The long tail is every member's hours, every day.
    clu.hours.forEach((h, i) =>
      expect(h).toBe(members.reduce((sum, s) => sum + s.hours[i], 0))
    );
    expect(clu.hours[at(R, "2026-11-15")]).toBe(1);
    expect(clu.hours[at(R, "2026-11-16")]).toBe(41);
    expect(events(R, clu.key, ["open"])).toEqual(["11-16 open"]);
    // At cut 0 n is tracked, evaluated from B = 0 against the floor:
    // 40 h / 50 pushes = 0.8 > 0.5 on 11-16.
    const all = sim(newOwner, { cut: 0 }).R;
    const n = seriesOf(all, "n|elastic_cpu");
    expect([n.role, n.B, n.A]).toEqual(["tracked", 0, 0.5]);
    expect(events(all, n.key, ["open"])).toEqual(["11-16 open"]);
    expect(all.summary).toMatchObject({
      seriesEvaluated: 3,
      trackedSeries: 3,
      zeroBaseline: 1,
    });
  });

  it("evaluates a zero baseline in a group nobody used in the baseline week", () => {
    // a's CPU hours track it; its GPU hours start on 11-16 at 0.5 h/commit,
    // the first GPU hours of anyone: 5-day values 0.1, 0.2, 0.3 > 0 + 0.25.
    const { R } = sim([
      { owner: "a", label: "cpu", hours: () => 10 },
      { owner: "a", label: "gpu", hours: step("2026-11-16", 5, 0) },
    ]);
    const s = seriesOf(R, "a|elastic_gpu");
    expect([s.B, s.A, s.floorBinds]).toEqual([0, 0.25, true]);
    expect(events(R, s.key, ["open"])).toEqual(["11-18 open"]);
    expect(R.summary).toMatchObject({
      seriesEvaluated: 2,
      trackedSeries: 2,
      floorBinds: 2,
      zeroBaseline: 1,
    });
    expect(R.summary.sustained.all).toBe(1);
  });

  it("evaluates the long tail and its owners from a zero baseline", () => {
    // u is under the cutoff (CPU 0.1 h/commit); its GPU hours start on
    // 11-16: the GPU long tail is u's, evaluated against the floor.
    const lines: Line[] = [
      { owner: "a", label: "cpu", hours: () => 10 },
      { owner: "a", label: "gpu", hours: () => 10 },
      { owner: "u", label: "cpu", hours: () => 1 },
      { owner: "u", label: "gpu", hours: step("2026-11-16", 5, 0) },
    ];
    const { R } = sim(lines);
    expect(R.series.map((s) => `${s.key} ${s.B}`)).toEqual([
      "a|elastic_cpu 1",
      "u|elastic_cpu 0.1",
      "clustered|elastic_cpu 0.1",
      "a|elastic_gpu 1",
      "u|elastic_gpu 0",
      "clustered|elastic_gpu 0",
    ]);
    expect(events(R, "clustered|elastic_gpu", ["open"])).toEqual([
      "11-18 open",
    ]);
    expect(R.summary).toMatchObject({ seriesEvaluated: 4, zeroBaseline: 1 });
    // Tracked at cut 0, u's GPU series is evaluated from zero and opens.
    const all = sim(lines, { cut: 0 }).R;
    expect(events(all, "u|elastic_gpu", ["open"])).toEqual(["11-18 open"]);
    expect(all.summary.zeroBaseline).toBe(1);
  });

  it("keeps sub-centihour hours: the cutoff and open line are exact", () => {
    // Two labels of 2.496 h a day: 0.4992 h/commit, under the 0.5 cutoff
    // (rounded to 0.01 h per label it would read 0.50, tracked).
    const pair = (h: number): Line[] => [
      { owner: "a", label: "cpu", hours: () => 10 },
      { owner: "t", label: "cpu-x", hours: () => h },
      { owner: "t", label: "cpu-y", hours: () => h },
    ];
    const under = sim(pair(2.496)).R;
    expect(ownerNames(under)).toEqual([["a"], ["t"]]);
    expect(under.ownerBaseline[1]).toBeCloseTo(0.4992, 12);
    expect(ownerNames(sim(pair(2.5)).R)).toEqual([["a", "t"], []]);
    // Tiny hours still make an owner (in the long tail).
    expect(ownerNames(sim(pair(0.0001)).R)).toEqual([["a"], ["t"]]);
    // 1-day values: 7.502 + 7.502 h on 11-18 is 1.5004 > 1.5 (rounded per
    // label, 15.00 h: not above).
    const split = (h: number): Line[] => [
      {
        owner: "a",
        label: "cpu-x",
        hours: (d) => (d === "2026-11-18" ? h : 5),
      },
      {
        owner: "a",
        label: "cpu-y",
        hours: (d) => (d === "2026-11-18" ? h : 5),
      },
    ];
    expect(
      events(sim(split(7.502), { win: 1 }).R, undefined, ["open"])
    ).toEqual(["11-18 open"]);
    expect(events(sim(split(7.5), { win: 1 }).R, undefined, ["open"])).toEqual(
      []
    );
  });

  it("evaluates a group first used after the baseline week from zero", () => {
    // a moves from cpu-old to cpu-new on 11-16: flat at capacity grain; at
    // runner grain cpu-new starts from B = 0 and opens on the floor.
    const lines: Line[] = [
      { owner: "a", label: "cpu-old", hours: step("2026-11-16", 0) },
      { owner: "a", label: "cpu-new", hours: step("2026-11-16", 10, 0) },
    ];
    const capacity = sim(lines).R;
    expect(capacity.series.map((s) => s.key)).toEqual(["a|elastic_cpu"]);
    expect(capacity.events).toEqual([]);
    const runner = sim(lines, {}, { grain: "runner" }).R;
    expect(runner.series.map((s) => `${s.key} ${s.B}`)).toEqual([
      "a|l:cpu-old 1",
      "a|l:cpu-new 0",
    ]);
    expect(events(runner, undefined, ["open"])).toEqual(["11-18 open"]);
    expect(runner.events.find((e) => e.type === "open")!.key).toBe(
      "a|l:cpu-new"
    );
  });
});

// Tracked and untracked owners' names.
const ownerNames = (R: RunResult) => {
  const names = (set: ReadonlySet<number>) =>
    [...set].map((oi) => ["a", "t"][oi] ?? String(oi));
  return [names(R.tracked), names(R.untracked)];
};

describe("what-ifs", () => {
  const two: Line[] = [
    { owner: "a", label: "cpu-x", hours: () => 10 },
    { owner: "a", label: "cpu-y", hours: () => 10 },
    { owner: "b", label: "cpu-x", hours: () => 1 }, // under the cutoff
  ];
  const hoursOf = (R: RunResult, key: string, days: Day[]) =>
    days.map((d) => seriesOf(R, key).hours[at(R, d)]);

  it("applies an injection per label, so it survives a grain change", () => {
    const inj: Injection = {
      grain: "runner",
      group: "l:cpu-x",
      owner: "a",
      kind: "step",
      pct: 1,
      start: "2026-11-16",
    };
    const days = ["2026-11-15", "2026-11-16", "2026-11-25"];
    const capacity = sim(two, {}, { injections: [inj] }).R;
    expect(hoursOf(capacity, "a|elastic_cpu", days)).toEqual([20, 30, 30]);
    const runner = sim(two, {}, { grain: "runner", injections: [inj] }).R;
    expect(hoursOf(runner, "a|l:cpu-x", days)).toEqual([10, 20, 20]);
    expect(hoursOf(runner, "a|l:cpu-y", days)).toEqual([10, 10, 10]);
  });

  it("ramps, spikes, and targets the tracked or untracked owners", () => {
    const days = [
      "2026-11-15",
      "2026-11-16",
      "2026-11-17",
      "2026-11-19",
      "2026-11-25",
    ];
    const ramp: Injection = {
      grain: "capacity",
      group: "elastic_cpu",
      owner: "*tracked",
      kind: "ramp",
      pct: 1,
      rampDays: 4,
      start: "2026-11-16",
    };
    const R = sim(two, {}, { grain: "runner", injections: [ramp] }).R;
    expect(hoursOf(R, "a|l:cpu-x", days)).toEqual([10, 12.5, 15, 20, 20]);
    expect(hoursOf(R, "b|l:cpu-x", days)).toEqual([1, 1, 1, 1, 1]);
    const spike: Injection = {
      ...ramp,
      owner: "*untracked",
      kind: "spike",
      pct: 2,
    };
    const S = sim(two, {}, { grain: "runner", injections: [spike] }).R;
    expect(hoursOf(S, "b|l:cpu-x", days)).toEqual([1, 3, 1, 1, 1]);
    expect(hoursOf(S, "a|l:cpu-x", days)).toEqual([10, 10, 10, 10, 10]);
  });

  it("extends the data by synthetic weeks with the weekday profile", () => {
    const pushes = Array.from({ length: DAYS }, (_, i) => 10 + (i % 7));
    const lines: Line[] = [
      { owner: "a", label: "cpu", hours: (_d, i) => pushes[i] },
    ];
    const inj: Injection = {
      grain: "capacity",
      group: "elastic_cpu",
      owner: "*tracked",
      kind: "step",
      pct: 1.5,
      start: "2026-11-30",
    };
    const { R } = sim(lines, { hz: 1 }, { injections: [inj] }, pushes);
    expect([R.nR, R.days.length, R.ev1]).toEqual([28, 35, 34]);
    expect(R.days[28]).toBe("2026-11-30");
    expect(R.pushes.slice(28)).toEqual(pushes.slice(21, 28)); // the last week's
    const open = R.events.find((e) => e.type === "open")!;
    expect([open.day, open.synthetic, open.provisional]).toEqual([
      "2026-12-02",
      true,
      false,
    ]);
    expect(R.summary.sustained).toEqual({
      all: 1,
      settled: 0,
      provisional: 0,
      synthetic: 1,
    });
  });
});

describe("data validity", () => {
  it("reads a day without pushes as a gap and needs a full window", () => {
    const pushes = pushesWithout("2026-11-18");
    const { prep, R } = sim(
      [{ owner: "a", label: "cpu", hours: () => 10 }],
      {},
      {},
      pushes
    );
    const s = seriesOf(R, "a|elastic_cpu");
    // In the daily totals with no pushes: no daily value, but the day sits
    // inside a pool that has pushes.
    expect(prep.available[16]).toBe(true);
    expect(Number.isNaN(s.daily[16])).toBe(true);
    expect(s.roll[16]).toBeCloseTo(50 / 40, 10); // 5 days of hours, 4 of pushes
    expect([0, 1, 2, 3].map((i) => Number.isNaN(s.roll[i]))).toEqual([
      true,
      true,
      true,
      true,
    ]);
    expect(s.roll[4]).toBe(1);
  });

  it("never alerts on days missing from the daily totals", () => {
    // 10 h a day throughout; the daily totals lack Mon-Wed 11-16..11-18.
    // Read as zero pushes with the hours kept, they would surge 11-16 and
    // open 11-17 at 1.67 h/commit.
    const t = trend([{ owner: "a", label: "cpu", hours: () => 10 }]);
    const missing = ["2026-11-16", "2026-11-17", "2026-11-18"];
    for (const day of missing) {
      const i = t.daily.days.indexOf(day);
      t.daily.days.splice(i, 1);
      t.daily.pushes.splice(i, 1);
    }
    const { prep, R } = replay(t);
    expect(missing.map((d) => prep.available[prep.days.indexOf(d)])).toEqual([
      false,
      false,
      false,
    ]);
    expect(R.events).toEqual([]);
    const s = seriesOf(R, "a|elastic_cpu");
    // Every 5-day window holding a missing day is undefined.
    const undef = (day: Day) => Number.isNaN(s.roll[at(R, day)]);
    expect(undef("2026-11-15")).toBe(false);
    for (let d = 16; d <= 22; d++) expect(undef(`2026-11-${d}`)).toBe(true);
    expect(s.roll[at(R, "2026-11-23")]).toBe(1);
    // No surge check reads a missing day, checked or in the reference.
    const checked = R.days.filter((_, i) => Number.isFinite(s.sW[i]));
    expect(
      checked.filter((d) => d >= "2026-11-16" && d <= "2026-11-27")
    ).toEqual(["2026-11-27"]);
    expect(s.rise[at(R, "2026-11-27")]).toBe(0);
  });

  it("never alerts on a filling day inside the range", () => {
    // 11-17 is still filling: 3 of its 10 hours in, 4 of its 10 pushes.
    const t = trend(
      [
        {
          owner: "a",
          label: "cpu",
          hours: (d) => (d === "2026-11-17" ? 3 : 10),
        },
      ],
      Array.from({ length: DAYS }, (_, i) => (i === 15 ? 4 : 10))
    );
    t.daily.filling = ["2026-11-17"];
    const { prep, R } = replay(t);
    const i = prep.days.indexOf("2026-11-17");
    expect([prep.available[i], prep.pushes[i]]).toEqual([false, 0]);
    expect(R.events).toEqual([]);
    const s = seriesOf(R, "a|elastic_cpu");
    expect(Number.isNaN(s.roll[at(R, "2026-11-19")])).toBe(true);
    expect(s.roll[at(R, "2026-11-22")]).toBe(1);
  });

  it("replays nothing for windows outside the data or out of order", () => {
    const lines = [{ owner: "a", label: "cpu", hours: step("2026-11-16", 22) }];
    const why = (params: Partial<Params>, pushes?: number[]) => {
      const { R } = sim(lines, params, {}, pushes);
      expect([R.series, R.events, R.tracked.size]).toEqual([[], [], 0]);
      return R.insufficient;
    };
    // Entirely before the data (11-02..11-29), or partly.
    expect(why({ bw0: "2026-10-01", bw1: "2026-10-07" })).toBe(
      "baseline 2026-10-01..2026-10-07 is outside the data (2026-11-02..2026-11-29)"
    );
    expect(why({ bw0: "2026-10-30", bw1: "2026-11-05" })).toMatch(
      /^baseline 2026-10-30\.\.2026-11-05 is outside/
    );
    expect(why({ bw0: "2026-11-08", bw1: "2026-11-02" })).toMatch(
      /ends before it starts$/
    );
    expect(why({}, pushesWithout(...dayRange("2026-11-02", 7)))).toBe(
      "baseline 2026-11-02..2026-11-08 has no pushes"
    );
    expect(why({ ev0: "2026-12-01" })).toMatch(/^evaluation start 2026-12-01/);
    expect(why({ ev1: "2026-12-31" })).toMatch(/^evaluation end 2026-12-31/);
    expect(why({ ev0: "2026-11-20", ev1: "2026-11-10" })).toMatch(
      /ends before it starts$/
    );
    // A baseline day missing from the daily totals.
    const t = trend(lines);
    const i = t.daily.days.indexOf("2026-11-04");
    t.daily.days.splice(i, 1);
    t.daily.pushes.splice(i, 1);
    expect(replay(t).R.insufficient).toBe(
      "baseline 2026-11-02..2026-11-08 has days missing from the daily totals"
    );
    // Replayed: the windows' indexes are the days asked for.
    const { R } = sim(lines);
    expect(R.insufficient).toBeNull();
    expect([R.bw0, R.bw1, R.ev0, R.ev1].map((j) => R.days[j])).toEqual([
      "2026-11-02",
      "2026-11-08",
      "2026-11-09",
      "2026-11-29",
    ]);
  });

  it("splits Issue counts into settled and provisional by the clock", () => {
    // Tuesday 11-24 surges; the sustained open is on 11-26. At 12:00 UTC
    // on 11-29, 11-25 has settled (at 21:30 UTC on 11-28) and 11-26 not.
    const lines = [{ owner: "a", label: "cpu", hours: step("2026-11-24", 22) }];
    const noon = Date.parse("2026-11-29T12:00:00Z");
    const { prep, R } = sim(lines, {}, {}, 10, noon);
    expect(prep.provisionalFrom).toBe("2026-11-26");
    expect(events(R, undefined, ["surge", "open"])).toEqual([
      "11-24 surge",
      "11-26 open",
    ]);
    expect(R.summary.surge).toEqual({
      all: 1,
      settled: 1,
      provisional: 0,
      synthetic: 0,
    });
    expect(R.summary.sustained).toEqual({
      all: 1,
      settled: 0,
      provisional: 1,
      synthetic: 0,
    });
    // From 21:30 UTC on 11-29, 11-26 is settled.
    const later = sim(lines, {}, {}, 10, Date.parse("2026-11-29T21:30:00Z")).R;
    expect(later.summary.sustained).toMatchObject({
      settled: 1,
      provisional: 0,
    });
  });
});

// n days from `from`.
const dayRange = (from: Day, n: number): Day[] =>
  Array.from({ length: n }, (_, i) =>
    new Date(Date.parse(`${from}T00:00:00Z`) + i * 86400000)
      .toISOString()
      .slice(0, 10)
  );

describe("decompose", () => {
  it("splits a series into exact parts", () => {
    const lines: Line[] = [
      { owner: "a", label: "cpu-x", hours: () => 10 },
      { owner: "a", label: "cpu-y", hours: (_d, i) => i },
      { owner: "s", label: "cpu-x", hours: () => 1 },
      { owner: "t", label: "cpu-y", hours: () => 2 },
    ];
    const { prep, R } = sim(lines);
    const rec = seriesOf(R, "a|elastic_cpu");
    const parts = decompose(prep, R, rec, "runner");
    expect([...parts.keys()]).toEqual(["cpu-x", "cpu-y"]);
    const i = at(R, "2026-11-20");
    expect(parts.get("cpu-x")![i] + parts.get("cpu-y")![i]).toBe(rec.hours[i]);
    const clu = decompose(
      prep,
      R,
      seriesOf(R, "clustered|elastic_cpu"),
      "runner"
    );
    expect([clu.get("cpu-x")![i], clu.get("cpu-y")![i]]).toEqual([1, 2]);
  });
});

describe("series overrides", () => {
  // Two owners closing on the same dips: a recovers below 1.4 on 11-21
  // and 11-22 only.
  const dips = perCommit({
    "11-16": 3,
    "11-17": 3,
    "11-19": 0.2,
    "11-20": 0.2,
    "11-23": 3,
  });
  const lines: Line[] = [
    { owner: "a", label: "cpu", hours: dips },
    { owner: "b", label: "cpu", hours: dips },
  ];
  const ov = (
    owner: string,
    params: SeriesOverride["params"],
    grain: SeriesOverride["grain"] = "capacity",
    group = "elastic_cpu"
  ): SeriesOverride => ({ grain, group, owner, params });

  it("applies the exact series' override on top of the global settings", () => {
    const { R } = sim(lines, {}, { overrides: [ov("a", { ck: 3 })] });
    const a = seriesOf(R, "a|elastic_cpu");
    const b = seriesOf(R, "b|elastic_cpu");
    expect([a.P.ck, a.overridden, b.P.ck, b.overridden]).toEqual([
      3,
      ["ck"],
      1,
      [],
    ]);
    expect(b.P).toBe(R.P);
    // a replays as a global ck = 3 would.
    const { R: all3 } = sim(lines, { ck: 3 });
    expect(events(R, a.key)).toEqual(events(all3, a.key));
    expect(events(R, b.key)).not.toEqual(events(all3, b.key));
    expect(overrideActive(R, ov("a", { ck: 3 }))).toBe(true);
  });

  it("normalizes overrides, later ones winning per setting", () => {
    const P = resolveParams();
    expect(seriesParams(P, { k: 5, n: 3, win: 0 }).P).toMatchObject({
      k: 3,
      n: 3,
      win: 1,
    });
    // Only rule settings; an override equal to the global one changes none.
    const bad = { cut: 9, ck: 1 } as unknown as SeriesOverride["params"];
    expect(seriesParams(P, bad)).toEqual({ P, overridden: [] });
    const { R } = sim(
      lines,
      {},
      { overrides: [ov("a", { ck: 3, close: 0.6 }), ov("a", { ck: 2 })] }
    );
    const a = seriesOf(R, "a|elastic_cpu");
    expect([a.P.ck, a.P.close, a.overridden]).toEqual([
      2,
      0.6,
      ["close", "ck"],
    ]);
    // The series' window and lines follow its settings.
    expect(a.closeL[at(R, "2026-11-20")]).toBeCloseTo(1 + 0.6 * 0.5, 10);
  });

  it("is inactive outside its grain or group", () => {
    const off = [
      ov("a", { ck: 3 }, "runner", "l:cpu"),
      ov("a", { ck: 3 }, "capacity", "elastic_gpu"),
      ov("nobody", { ck: 3 }),
    ];
    const { R } = sim(lines, {}, { overrides: off });
    expect(R.series.every((s) => s.overridden.length === 0)).toBe(true);
    expect(off.map((o) => overrideActive(R, o))).toEqual([false, false, false]);
    const { R: byLabel } = sim(lines, {}, { grain: "runner", overrides: off });
    expect(seriesOf(byLabel, "a|l:cpu").P.ck).toBe(3);
    expect(overrideActive(byLabel, off[0])).toBe(true);
  });

  it("reads the series' window in sustainedWindow", () => {
    const { R } = sim(lines, {}, { overrides: [ov("a", { win: 7 })] });
    const i = at(R, "2026-11-20");
    expect(sustainedWindow(R, seriesOf(R, "a|elastic_cpu"), i)!.from).toBe(
      i - 6
    );
    expect(sustainedWindow(R, seriesOf(R, "b|elastic_cpu"), i)!.from).toBe(
      i - 4
    );
  });
});

describe("only", () => {
  const lines: Line[] = [
    { owner: "big", label: "cpu", hours: step("2026-11-16", 22) },
    { owner: "s1", label: "cpu", hours: step("2026-11-16", 12, 2) },
    { owner: "s2", label: "cpu", hours: () => 1 },
    { owner: "g", label: "gpu", hours: step("2026-11-18", 9, 5) },
  ];
  const strip = (R: RunResult, key: string) => {
    const { g: _g, P: _P, ...rest } = seriesOf(R, key);
    return JSON.stringify({ ...rest, hours: [...rest.hours] });
  };

  it("replays a subset exactly as the full run, membership global", () => {
    const keys = ["s1|elastic_cpu", "clustered|elastic_cpu", "g|elastic_gpu"];
    const { R: full } = sim(lines);
    for (const key of keys) {
      const { R } = sim(lines, {}, { only: new Set([key]) });
      expect(R.series.map((s) => s.key)).toEqual([key]);
      expect(strip(R, key)).toBe(strip(full, key));
      expect([...R.tracked]).toEqual([...full.tracked]);
      expect([...R.untracked]).toEqual([...full.untracked]);
      expect(R.events).toEqual(full.events.filter((e) => e.key === key));
    }
  });

  it("shares the global part between replays that differ in rule settings", () => {
    const { prep } = sim(lines);
    const opts = { ...WINDOWS, ck: 1 };
    const a = run(prep, opts);
    const b = run(
      prep,
      { ...opts, ck: 3 },
      { only: new Set(["big|elastic_cpu"]) }
    );
    expect(b.olX).toBe(a.olX);
    expect(seriesOf(b, "big|elastic_cpu").hours).toBe(
      seriesOf(a, "big|elastic_cpu").hours
    );
    // A what-if is another scope.
    const c = run(prep, opts, {
      injections: [
        {
          grain: "capacity",
          group: "elastic_cpu",
          owner: "big",
          kind: "step",
          pct: 1,
          start: "2026-11-20",
        },
      ],
    });
    expect(c.olX).not.toBe(a.olX);
    expect(run(prep, opts).olX).toBe(a.olX);
  });
});

describe("surge review scenario (sreset)", () => {
  // The isolated increases: 2.0 h/commit on Tue 11-10 and Tue 11-24 on a
  // GPU owner at 1.0 (floor 0.25: fires above +0.25).
  const lines: Line[] = [
    {
      owner: "g",
      label: "gpu",
      hours: perCommit({ "11-10": 2, "11-24": 2 }),
    },
  ];

  it("is off by default: the second increase adds no new Issue", () => {
    const { R } = sim(lines);
    expect(R.sreset).toBe(0);
    expect(events(R)).toEqual([
      "11-10 surge",
      "11-11 surge_update",
      "11-24 surge_update",
      "11-25 surge_update",
    ]);
    expect(seriesOf(R, "g|elastic_gpu").surgeOpen).toBe(true);
  });

  it("closes a surge Issue after sreset weekdays, so it fires again", () => {
    const { R } = sim(lines, {}, { sreset: 3 });
    expect(R.sreset).toBe(3);
    expect(events(R)).toEqual([
      "11-10 surge",
      "11-11 surge_update",
      "11-13 surge_close",
      "11-24 surge",
      "11-25 surge_update",
      "11-27 surge_close",
    ]);
    expect(
      R.events.filter((e) => e.type === "surge_close").map((e) => e.why)
    ).toEqual(["reviewed (scenario)", "reviewed (scenario)"]);
    expect(R.summary.surge.all).toBe(2);
  });
});
