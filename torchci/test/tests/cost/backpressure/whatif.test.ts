// The What-if popover's pure parts (lib/tests/cost/backpressure/whatif.ts)
// and the card's "Try it" helpers, on the golden fixture (./fixture.ts,
// defaults: functorch GPU sustained 11-25, clustered CPU surge 11-17
// replaced 11-19): a what-if or an approval from the form, why an approval
// can't apply, removing a what-if, the scenarios and what choosing one
// changes, and the surge Try it's day.
import {
  approvalText,
  openIssueOn,
  surgeTryDay,
  tryNote,
} from "lib/tests/cost/backpressure/card";
import { prepare } from "lib/tests/cost/backpressure/data";
import { DEFAULT_PARAMS, run } from "lib/tests/cost/backpressure/engine";
import type {
  Capacity,
  Injection,
  RunResult,
  SeriesResult,
} from "lib/tests/cost/backpressure/types";
import {
  alternatingSteps,
  approvalBlock,
  formApproval,
  formDay,
  formWhatIf,
  scenarioInjection,
  scenarioInjections,
  scenarioPatch,
  SCENARIOS,
  whatIfDays,
  withoutWhatIf,
} from "lib/tests/cost/backpressure/whatif";
import { FETCHED_AT, goldenTrend } from "./fixture";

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
const functorch = series(R, "functorch|elastic_gpu");
const form = {
  kind: "step" as const,
  pct: 0.4,
  day: "2026-12-01",
  rampDays: 14,
  target: "series" as const,
};

describe("the form", () => {
  test("starts on an evaluated day: the default, else a week before the last observed", () => {
    const days = whatIfDays(R);
    expect(days[0]).toBe("2026-11-16");
    expect(days[days.length - 1]).toBe("2026-12-04");
    expect(formDay(days, R.nR - R.ev0, "2026-12-01")).toBe("2026-12-01");
    expect(formDay(days, R.nR - R.ev0, "2027-01-01")).toBe("2026-11-30");
  });

  test("a step on the series' owner, or on every tracked owner in its group", () => {
    expect(formWhatIf(R, functorch, form)).toEqual({
      injection: {
        grain: "capacity",
        group: "elastic_gpu",
        owner: "functorch",
        kind: "step",
        pct: 0.4,
        start: "2026-12-01",
      },
      hz: 0,
    });
    expect(
      formWhatIf(R, functorch, { ...form, target: "tracked" }).injection.owner
    ).toBe("*tracked");
    const clustered = series(R, "clustered|elastic_cpu");
    expect(formWhatIf(R, clustered, form).injection.owner).toBe("*untracked");
  });

  test("a ramp past the observed days brings the synthetic weeks it needs", () => {
    const { injection, hz } = formWhatIf(R, functorch, {
      ...form,
      kind: "ramp",
      rampDays: 28,
      day: "2026-11-24",
    });
    expect(injection.rampDays).toBe(28);
    expect(hz).toBeGreaterThanOrEqual(4);
    // A ramp that ends in the data needs none.
    expect(
      formWhatIf(R, functorch, {
        ...form,
        kind: "ramp",
        rampDays: 2,
        day: "2026-11-20",
      }).hz
    ).toBe(0);
  });

  test("approving growth: the series' owner and group on the day", () => {
    const a = formApproval(functorch, "2026-11-27");
    expect(a).toEqual({
      owner: "functorch",
      group: "elastic_gpu",
      day: "2026-11-27",
    });
    expect(approvalText(a, prep, functorch)).toBe("approved growth on Nov 27");
    expect(approvalText(a, prep, series(R, "nn|elastic_gpu"))).toBe(
      "approved growth on Nov 27 · functorch · elastic GPU"
    );
    // The approval closes the open Issue as approved and moves B.
    const S = run(prep, DEFAULT_PARAMS, { actions: [a] });
    const f = series(S, "functorch|elastic_gpu");
    const sustained = f.events.filter((e) =>
      ["open", "close", "rebase"].includes(e.type)
    );
    expect(sustained.map((e) => `${e.type}@${e.day}`)).toEqual([
      "open@2026-11-25",
      "close@2026-11-28",
      "rebase@2026-11-28",
    ]);
  });

  test("an approval needs an evaluated series, an evaluated day before the last, and a value", () => {
    expect(approvalBlock(R, functorch, "2026-11-27")).toBeNull();
    expect(approvalBlock(R, functorch, "2026-12-04")).toBe(
      "Approve on an evaluated day before Dec 4."
    );
    expect(approvalBlock(R, functorch, "2026-11-10")).toMatch(/^Approve on/);
    const un = R.series.find((s) => s.role === "unattributed")!;
    expect(approvalBlock(R, un, "2026-11-27")).toBe(
      "Only an evaluated series has a baseline to approve."
    );
  });

  test("removing a what-if keeps the rest; the synthetic weeks go with the last", () => {
    const j: Injection = scenarioInjection(SCENARIOS[2]);
    const a = formApproval(functorch, "2026-11-27");
    expect(
      withoutWhatIf(
        { injections: [j, j], approvals: [a], hz: 6 },
        { kind: "injection", index: 0 }
      )
    ).toEqual({ injections: [j], approvals: [a] });
    expect(
      withoutWhatIf(
        { injections: [j], approvals: [a], hz: 6 },
        { kind: "injection", index: 0 }
      )
    ).toEqual({ injections: [], approvals: [a], params: { hz: 0 } });
    expect(
      withoutWhatIf(
        { injections: [], approvals: [a], hz: 0 },
        { kind: "approval", index: 0 }
      )
    ).toEqual({ injections: [], approvals: [] });
  });
});

describe("scenarios", () => {
  test("six, each with a one-line description", () => {
    expect(SCENARIOS.map((s) => s.label)).toEqual([
      "Jump → sustained",
      "Surge only",
      "Organic creep",
      "One-day spike",
      "L4 shards",
      "Flapping owner",
    ]);
    for (const s of SCENARIOS) expect(s.description.length).toBeLessThan(90);
  });

  test("choosing one replaces the what-ifs, shows its rule and selects its series", () => {
    expect(scenarioPatch(prep, R, SCENARIOS[0])).toEqual({
      injections: [scenarioInjection(SCENARIOS[0])],
      approvals: [],
      params: { hz: 0 },
      rule: "surge",
      series: "core_tests|elastic_cpu",
    });
    expect(scenarioPatch(prep, R, SCENARIOS[2]).params).toEqual({ hz: 6 });
  });

  test("a machine's what-if at capacity grain selects the bucket's series, split by machine", () => {
    const p = scenarioPatch(prep, R, SCENARIOS[4]);
    expect(p.breakdown).toBe("machine");
    expect(p.injections?.[0]).toMatchObject({
      grain: "machine",
      group: "m:NVIDIA L4",
    });
  });

  test("groups that leave out its bucket go back to the elastic groups", () => {
    const cpuOnly = run(prep, DEFAULT_PARAMS, {
      selected: new Set(["elastic_gpu"]),
    });
    expect(scenarioPatch(prep, cpuOnly, SCENARIOS[0])).toMatchObject({
      groups: null,
      series: "core_tests|elastic_cpu",
    });
  });

  test("the jump scenario opens a surge Issue that a sustained one replaces", () => {
    const S = run(prep, DEFAULT_PARAMS, {
      injections: [scenarioInjection(SCENARIOS[0])],
    });
    const types = series(S, "core_tests|elastic_cpu").events.map((e) => e.type);
    expect(types[0]).toBe("surge");
    expect(types).toContain("open");
    expect(types).toContain("surge_close");
  });
});

describe("the flapping scenario", () => {
  const flapping = SCENARIOS.find((s) => s.id === "flapping")!;

  test("compounding steps hold each level, then return to the series' own", () => {
    const steps = alternatingSteps("2026-11-18", 3, [1.6, 0.6]);
    expect(steps.map((s) => s.start)).toEqual([
      "2026-11-18",
      "2026-11-21",
      "2026-11-24",
    ]);
    let level = 1;
    const levels = steps.map((s) => (level *= 1 + s.pct));
    expect(levels[0]).toBeCloseTo(1.6, 5);
    expect(levels[1]).toBeCloseTo(0.6, 5);
    expect(levels[2]).toBeCloseTo(1, 5);
  });

  test("choosing it adds every step and lets them into the Noise replay", () => {
    const p = scenarioPatch(prep, R, flapping);
    expect(p.injections).toEqual(scenarioInjections(flapping));
    expect(p.injections).toHaveLength(7);
    expect(p.noise).toEqual({ whatIfs: true });
    expect(p.series).toBe("core_tests|elastic_cpu");
    expect(p.rule).toBe("sustained");
  });

  test("its series opens and closes repeatedly", () => {
    const S = run(prep, DEFAULT_PARAMS, {
      injections: scenarioInjections(flapping),
    });
    const opens = series(S, "core_tests|elastic_cpu").events.filter(
      (e) => e.type === "open" || e.type === "surge"
    );
    expect(opens.length).toBeGreaterThanOrEqual(3);
  });
});

describe("the surge Try it", () => {
  test("an Issue open on the day: the latest earlier quiet weekday instead", () => {
    const days = R.days.slice(R.ev0, R.nR);
    expect(openIssueOn(functorch, R.days.indexOf("2026-12-01"))).toEqual({
      kind: "sustained",
      since: "2026-11-25",
    });
    const day = surgeTryDay(R, functorch, days, "2026-12-01");
    expect(day < "2026-11-24").toBe(true);
    expect(openIssueOn(functorch, R.days.indexOf(day))).toBeNull();
    expect(tryNote(R, functorch, "surge", day)).toBeNull();
    expect(tryNote(R, functorch, "surge", "2026-12-01")).toBe(
      "A sustained Issue is open from Nov 25: a breach on Dec 1 opens no new surge Issue."
    );
  });

  test("a quiet day is kept", () => {
    const days = R.days.slice(R.ev0, R.nR);
    const nn = series(R, "core_tests|elastic_cpu");
    expect(surgeTryDay(R, nn, days, "2026-12-01")).toBe("2026-12-01");
  });
});
