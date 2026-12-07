// The repeat-activity advisor (lib/tests/cost/backpressure/advisor.ts) on
// small synthetic answers (./synthetic.ts: 28 days from Monday 2026-11-02,
// 10 pushes a day, baseline 11-02..11-08, evaluated from 11-09; an owner
// at 1.0 h/commit on elastic CPU opens above 1.5 and closes below 1.4) and
// on the golden fixture (./fixture.ts).
import type { Day } from "lib/api/tests/cost/contracts";
import {
  advise,
  approvalPreview,
  breachRuns,
  breaker,
  candidatesFor,
  episodes,
  evaluate,
  repeat,
  type Verdict,
} from "lib/tests/cost/backpressure/advisor";
import { capacityOf } from "lib/tests/cost/backpressure/capacity";
import { prepare } from "lib/tests/cost/backpressure/data";
import { resolveParams, run } from "lib/tests/cost/backpressure/engine";
import type {
  Capacity,
  Params,
  RunResult,
} from "lib/tests/cost/backpressure/types";
import { FETCHED_AT, goldenTrend } from "./fixture";
import { type Line, testCapacity, trendOf } from "./synthetic";

const WINDOWS: Partial<Params> = {
  bw0: "2026-11-02",
  bw1: "2026-11-08",
  ev0: "2026-11-09",
};
// Every day settled unless a clock is given.
const LATE = Date.parse("2026-12-20T00:00:00Z");
const perCommit =
  (values: Record<string, number>) =>
  (day: Day): number =>
    10 * (values[day.slice(5)] ?? 1);
const prepOf = (lines: Line[], now = LATE) =>
  prepare(trendOf({ start: "2026-11-02", days: 28, pushes: 10, lines }), {
    capacity: testCapacity(capacityOf),
    now,
  });
const seriesOf = (R: RunResult, key: string) => {
  const s = R.series.find((x) => x.key === key);
  if (!s) throw new Error(`no series ${key}`);
  return s;
};

// a flaps: open 11-16, recovered 11-18, open 11-19, recovered 11-21.
const FLAP = perCommit({
  "11-16": 4,
  "11-17": 0.2,
  "11-18": 0.2,
  "11-19": 4,
  "11-20": 0.2,
  "11-21": 0.2,
});
const flapping: Line[] = [
  { owner: "a", label: "cpu", hours: FLAP },
  { owner: "big", label: "cpu", hours: () => 10 },
];
const A = "a|elastic_cpu";

const golden = prepare(goldenTrend(), {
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
// The default replay through the last settled day (12-02).
const SETTLED: Partial<Params> = { ev1: "2026-12-02" };

describe("episodes", () => {
  it("merges a surge Issue replaced by a sustained Issue into one", () => {
    const R = run(golden, SETTLED);
    const clu = episodes(seriesOf(R, "clustered|elastic_cpu"));
    expect(clu).toHaveLength(1);
    expect(clu[0]).toMatchObject({
      rule: "surge",
      day0: "2026-11-17",
      sustainedAt: R.days.indexOf("2026-11-19"),
      day1: "2026-11-24",
      why: "recovered",
    });
    const f = episodes(seriesOf(R, "functorch|elastic_gpu"));
    expect(f.map((e) => [e.rule, e.day0, e.day1])).toEqual([
      ["sustained", "2026-11-25", null],
    ]);
  });

  it("starts a new episode after a reviewed surge (scenario)", () => {
    const prep = prepOf([
      {
        owner: "g",
        label: "gpu",
        hours: perCommit({ "11-10": 2, "11-24": 2 }),
      },
    ]);
    const off = episodes(seriesOf(run(prep, WINDOWS), "g|elastic_gpu"));
    expect(off.map((e) => e.day0)).toEqual(["2026-11-10"]);
    const R = run(prep, WINDOWS, { sreset: 3 });
    const on = episodes(seriesOf(R, "g|elastic_gpu"));
    expect(on.map((e) => [e.day0, e.day1, e.why])).toEqual([
      ["2026-11-10", "2026-11-13", "reviewed (scenario)"],
      ["2026-11-24", "2026-11-27", "reviewed (scenario)"],
    ]);
    // Two episodes 14 days apart: repeat activity over 28 days, not a week.
    const s = seriesOf(R, "g|elastic_gpu");
    expect(repeat(s).flag).toBe(false);
    expect(repeat(s, { span: 28 }).flag).toBe(true);
  });
});

describe("repeat activity", () => {
  it("flags a series that fires twice within 7 days", () => {
    const R = run(prepOf(flapping), WINDOWS);
    const s = seriesOf(R, A);
    const r = repeat(s);
    expect(r).toMatchObject({
      flag: true,
      count: 2,
      span: 7,
      max: 2,
      window: { from: "2026-11-16", to: "2026-11-19", episodes: 2 },
      sustained: 2,
      surge: 0,
      short: 2, // both recovered within the 5-day window
    });
    expect(repeat(s, { span: 3 }).flag).toBe(false);
    expect(repeat(s, { count: 3 }).flag).toBe(false);
    expect(repeat(seriesOf(R, "big|elastic_cpu")).flag).toBe(false);
  });

  it("keeps covered breach runs as suppressed activity", () => {
    const R = run(prepOf(flapping), WINDOWS);
    const runs = breachRuns(R, seriesOf(R, A));
    expect(runs.map((r) => [r.day0, r.day1, r.opened, r.covered])).toEqual([
      ["2026-11-16", "2026-11-17", false, true],
      ["2026-11-19", "2026-11-20", false, true],
    ]);
  });

  it("reads provisional days as unknown: no opening counted, no recovery", () => {
    // Settled through 11-16 only: the 11-19 opening is provisional.
    const prep = prepOf(flapping, Date.parse("2026-11-20T00:00:00Z"));
    expect(prep.provisionalFrom).toBe("2026-11-17");
    const R = run(prep, WINDOWS);
    const s = seriesOf(R, A);
    expect(repeat(s).episodes.map((e) => e.day0)).toEqual(["2026-11-16"]);
    expect(repeat(s, { provisional: true }).flag).toBe(true);
    // The breach run of 11-16 meets unknown checks, never a quiet one.
    const runs = breachRuns(R, s);
    expect(runs).toHaveLength(1);
    expect([runs[0].day1, runs[0].unknown]).toEqual(["2026-11-16", true]);
  });
});

describe("candidates", () => {
  it("tightens each setting relative to the effective settings", () => {
    const ids = candidatesFor(resolveParams()).map((c) => c.id);
    expect(ids.slice(0, 10)).toEqual([
      "ck=2",
      "ck=3",
      "close=0.6",
      "close=0.5",
      "k=2,n=3",
      "win=7",
      "pct=0.35",
      "pct=0.5",
      "fc=0.75,fg=0.375",
      "fc=1,fg=0.5",
    ]);
    expect(ids).toContain("close=0.6,ck=2"); // pairs of the first four
    expect(ids.slice(-5)).toEqual([
      "sk=3",
      "sfrac=0.75",
      "sfrac=1",
      "smin=60",
      "smin=100",
    ]);
    // Already stricter: nothing that weakens it, nothing that repeats it.
    const strict = candidatesFor(
      resolveParams({ ck: 3, close: 0.5, k: 2, n: 3, win: 7, sk: 3 })
    ).map((c) => c.id);
    expect(strict.filter((id) => /^(ck|close|k|win|sk)=/.test(id))).toEqual([]);
  });

  it("picks the rise that sets A and drops surge margins the floor sets", () => {
    const R = run(prepOf(flapping), WINDOWS);
    const s = seriesOf(R, A); // B 1.0: the 0.5 floor sets A and the margin
    const ids = candidatesFor(s.P, s).map((c) => c.id);
    expect(ids).toContain("fc=0.75");
    expect(ids).toContain("fc=1");
    expect(ids.some((id) => id.startsWith("pct="))).toBe(false);
    expect(ids.some((id) => id.startsWith("sfrac="))).toBe(false);
    // A larger baseline: 25% of 4.0 sets A (1.0), and the surge margin.
    const big = run(
      prepOf([{ owner: "a", label: "cpu", hours: () => 40 }]),
      WINDOWS
    );
    const b = seriesOf(big, A);
    const bids = candidatesFor(b.P, b).map((c) => c.id);
    expect(bids).toEqual(expect.arrayContaining(["pct=0.35", "sfrac=0.75"]));
    expect(bids.some((id) => id.startsWith("fc="))).toBe(false);
  });
});

describe("guards", () => {
  const R0 = run(golden, SETTLED);

  it("rejects close 0.5: it keeps the cluster CPU opening but not its recovery", () => {
    const e = evaluate(R0, run(golden, { ...SETTLED, close: 0.5 }));
    const clu = e.bySeries.find((s) => s.key === "clustered|elastic_cpu")!;
    expect([clu.covered, clu.lost, clu.late]).toEqual([1, 0, 0]);
    // Recovered 11-24 under the defaults; still open on 12-02.
    expect(clu.recoveries).toEqual([{ days: 9, censored: true }]);
    expect(clu.violations).toEqual(["1 recover late"]);
    expect(e.valid).toBe(false);
  });

  it("reports 2 of 3 on functorch: a new surge Issue before the sustained one", () => {
    const e = evaluate(R0, run(golden, { ...SETTLED, k: 2, n: 3 }));
    const f = e.bySeries.find((s) => s.key === "functorch|elastic_gpu")!;
    // The episode still opens 11-25 (as a surge); sustained a check later.
    expect([f.covered, f.lost, f.added]).toEqual([1, 0, 0]);
    expect(f.newIssues).toEqual({ sustained: 0, surge: 1 });
    expect(f.lostIssues).toEqual({ sustained: 0, surge: 0 });
    expect(e.newIssues.surge).toBeGreaterThanOrEqual(1);
    expect(e.cost.coverage).toBeGreaterThan(0);
  });

  it("accepts close after 2 days below on the golden replay", () => {
    const e = evaluate(R0, run(golden, { ...SETTLED, ck: 2 }));
    expect(e.valid).toBe(true);
    expect([e.lost, e.late, e.added, e.recovery.over]).toEqual([0, 0, 0, 0]);
    expect(e.addedOpenDays).toBe(1); // the cluster closes 11-25
  });

  it("counts lost and late episodes on the detection budgets", () => {
    // Surge budget: 1 checked weekday. Without the surge (sk 3 + smin
    // high), the clustered CPU episode waits for the sustained Issue.
    const e = evaluate(R0, run(golden, { ...SETTLED, smin: 1000 }));
    const clu = e.bySeries.find((s) => s.key === "clustered|elastic_cpu")!;
    expect(clu.late).toBe(1);
    expect(clu.delays).toEqual([{ rule: "surge", checks: 2, days: 2 }]);
    expect(e.pushGate.fraction).toBe(1);
    expect(e.valid).toBe(false);
  });

  it("protects confirmed episodes the current settings no longer open", () => {
    const R = run(golden, SETTLED);
    // A tracked series without Issues, with a confirmed surge on 11-20.
    const quiet = R.series.find(
      (s) => s.role === "tracked" && episodes(s).length === 0
    )!;
    const e = evaluate(R, R, {
      confirmed: [{ key: quiet.key, rule: "surge", day: "2026-11-20" }],
    });
    const s = e.bySeries.find((x) => x.key === quiet.key)!;
    expect([s.reference, s.lost, s.violations]).toEqual([1, 1, ["1 lost"]]);
    expect(e.valid).toBe(false);
    // Detected too late: late, and the candidate Issue still counts for
    // the episode it does open on time.
    const nn = evaluate(R, R, {
      confirmed: [{ key: "nn|elastic_gpu", rule: "surge", day: "2026-11-20" }],
    }).bySeries.find((x) => x.key === "nn|elastic_gpu")!;
    expect([nn.reference, nn.late, nn.covered, nn.merged, nn.added]).toEqual([
      2, 1, 1, 0, 0,
    ]);
  });
});

describe("advise", () => {
  const nuisance = new Map<string, Verdict>([[A, "nuisance"]]);

  it("suggests a tuning only for a nuisance series, within the guards", () => {
    const prep = prepOf(flapping);
    const adv = advise(prep, WINDOWS, { verdicts: nuisance });
    expect(adv.flagged).toEqual([A]);
    const row = adv.perSeries.find((r) => r.key === A)!;
    expect(row.repeat.flag).toBe(true);
    expect(row.suppressed).toBe(2);
    const best = row.candidates.find((c) => c.candidate!.id === row.suggested)!;
    expect(best.valid).toBe(true);
    expect(best.bySeries[0].cand.flag).toBe(false);
    expect(best.bySeries[0].merged).toBe(1);
    // The fleet default quiets the one nuisance series within the guards.
    expect(adv.fleet[0].candidate).toBeNull();
    expect(adv.suggested).not.toBeNull();
    const fleet = adv.fleet.find((r) => r.suggested)!;
    expect([fleet.valid, fleet.nuisance, fleet.nuisanceQuieted]).toEqual([
      true,
      1,
      1,
    ]);
  });

  it("marks nothing for unreviewed series and keeps the rule for regressions", () => {
    const prep = prepOf(flapping);
    const unreviewed = advise(prep, WINDOWS);
    const row = unreviewed.perSeries.find((r) => r.key === A)!;
    expect(row.candidates.length).toBeGreaterThan(0);
    expect([row.verdict, row.suggested, unreviewed.suggested]).toEqual([
      "unreviewed",
      null,
      null,
    ]);
    expect(unreviewed.fleet.some((r) => r.suggested)).toBe(false);
    const reg = advise(prep, WINDOWS, {
      verdicts: new Map([[A, "regression" as Verdict]]),
    }).perSeries.find((r) => r.key === A)!;
    expect([reg.candidates, reg.suggested]).toEqual([[], null]);
  });

  it("replays the series overrides as each series' reference", () => {
    const prep = prepOf(flapping);
    const adv = advise(prep, WINDOWS, {
      overrides: [
        {
          grain: "capacity",
          group: "elastic_cpu",
          owner: "a",
          params: { ck: 2 },
        },
      ],
    });
    expect(adv.flagged).toEqual([]);
    expect(seriesOf(adv.R, A).P.ck).toBe(2);
  });

  it("previews an approval for expected growth on a settled plateau", () => {
    // A step to 2.2 from 11-16: surge 11-16, sustained 11-18.
    const lines: Line[] = [
      { owner: "a", label: "cpu", hours: (d) => (d >= "2026-11-16" ? 22 : 10) },
    ];
    const prep = prepOf(lines);
    const adv = advise(prep, WINDOWS, {
      all: true,
      verdicts: new Map([[A, "expected_growth" as Verdict]]),
    });
    const ap = adv.perSeries.find((r) => r.key === A)!.approval!;
    expect(ap).toMatchObject({
      ok: true,
      day: "2026-11-20", // the first whole 5-day window after the change
      effective: "2026-11-21",
      from: "2026-11-16",
      change: "2026-11-16",
      earliest: "2026-11-20",
      oldB: 1,
      oldA: 0.5,
    });
    expect(ap.B).toBeCloseTo(2.2, 10);
    expect(ap.A).toBeCloseTo(0.55, 10);
    const R = adv.R;
    const s = seriesOf(R, A);
    expect(approvalPreview(R, s, "2026-11-19").reason).toBe(
      "the window starts before the change"
    );
    // Not settled yet: provisional from 11-20.
    const early = run(
      prepOf(lines, Date.parse("2026-11-23T00:00:00Z")),
      WINDOWS
    );
    expect(
      approvalPreview(early, seriesOf(early, A), "2026-11-20").reason
    ).toBe("needs settled observed days");
    // A level still moving is no plateau.
    const ramp = run(
      prepOf([
        {
          owner: "a",
          label: "cpu",
          hours: (_d, i) => (i >= 14 ? 10 + 3 * (i - 13) : 10),
        },
      ]),
      WINDOWS
    );
    const r = seriesOf(ramp, A);
    const last = episodes(r)[0];
    expect(approvalPreview(ramp, r, ramp.days[last.i0 + 6]).reason).toBe(
      "not a plateau yet"
    );
  });

  it("selects on settled observed days and labels a short history", () => {
    const adv = advise(golden, {});
    expect(adv.scope).toMatchObject({
      ev0: "2026-11-16",
      ev1: "2026-12-02",
      provisional: false,
      synthetic: false,
      whatIfs: false,
    });
    expect(adv.validation).toEqual({
      settledDays: 17,
      needed: 28,
      label: "replay fit · not validated",
    });
    expect(advise(golden, {}, { provisional: true }).scope.ev1).toBe(
      "2026-12-04"
    );
    expect(adv.flagged).toEqual([]);
    expect(adv.fleet).toHaveLength(1 + candidatesFor(resolveParams()).length);
  });
});

describe("breaker", () => {
  it("counts openings per day against max(3, 10% of eligible series)", () => {
    const B = breaker(run(golden, SETTLED));
    expect([B.eligible, B.threshold, B.max, B.trips]).toEqual([50, 5, 1, []]);
    expect(B.perDay[0].day).toBe("2026-11-16");
  });

  it("trips on a day when many series open at once", () => {
    const owners = ["a", "b", "c", "d"];
    const R = run(
      prepOf(
        owners.map((owner, j) => ({
          owner,
          label: "cpu",
          hours: (d: Day) => (j < 3 && d >= "2026-11-16" ? 22 : 10),
        }))
      ),
      WINDOWS
    );
    const B = breaker(R);
    expect([B.eligible, B.threshold, B.max, B.maxDay, B.trips]).toEqual([
      4,
      3,
      3,
      "2026-11-16",
      ["2026-11-16", "2026-11-18"],
    ]);
  });
});
