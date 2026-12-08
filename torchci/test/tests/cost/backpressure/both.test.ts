// Both must agree (lib/tests/cost/backpressure/engine.ts, RunOptions.pair):
// occupancy's replay that opens an Issue only when the test-time share of
// the same owners and labels qualifies too, on the same check. Small
// synthetic answers (./synthetic.ts) as in engine.test.ts: 28 days from
// Monday 2026-11-02, 10 pushes a day, baseline 11-02..11-08, evaluated
// from 11-09; 10 h a day reads 1.0 h/commit, and on elastic CPU opens above
// 1.5 and closes below 1.4 (the 0.5 floor). Then the real answers of both
// splits (./fixture.ts splitTrend) at capacity grain.
import type { Day } from "lib/api/tests/cost/contracts";
import type { CostTrend } from "lib/api/tests/cost/types";
import { breachRuns } from "lib/tests/cost/backpressure/advisor";
import { capacityOf } from "lib/tests/cost/backpressure/capacity";
import {
  compareSplits,
  notOpenedText,
  unconfirmedText,
} from "lib/tests/cost/backpressure/compare";
import { prepare } from "lib/tests/cost/backpressure/data";
import { DEFAULT_PARAMS, run } from "lib/tests/cost/backpressure/engine";
import type {
  Capacity,
  Injection,
  Params,
  Prepared,
  RunOptions,
  RunResult,
  SimEvent,
} from "lib/tests/cost/backpressure/types";
import { isEligible } from "lib/tests/cost/backpressure/types";
import {
  FETCHED_AT,
  goldenTrend,
  SPLITS_FETCHED_AT,
  splitTrend,
} from "./fixture";
import { type Line, testCapacity, trendOf } from "./synthetic";

const START = "2026-11-02"; // a Monday
const DAYS = 28; // through Sunday 11-29
const WINDOWS: Partial<Params> = {
  bw0: "2026-11-02",
  bw1: "2026-11-08",
  ev0: "2026-11-09",
};
// No surge where a test is about the sustained rule.
const NO_SURGE: Partial<Params> = { sfrac: 100 };

// hours a day: `before` until `from`, then `after` (through `to`, if given).
const step =
  (from: Day, after: number, before = 10, to?: Day) =>
  (day: Day) =>
    day >= from && (to === undefined || day <= to) ? after : before;
// hours a day from h/commit values on some days (10 pushes), `base`
// elsewhere.
const perCommit =
  (values: Record<string, number>, base = 1) =>
  (day: Day): number =>
    10 * (values[day.slice(5)] ?? base);

const capacity = testCapacity(capacityOf);
const prep = (trend: CostTrend) => prepare(trend, { capacity });
const trend = (lines: Line[]) =>
  trendOf({ start: START, days: DAYS, pushes: 10, lines });
const shareOf = (t: CostTrend): CostTrend => ({ ...t, split: "test_ratio" });

// Occupancy alone, the test-time share alone, and both must agree.
function replay(
  occupancy: Line[],
  share: Line[] | CostTrend,
  params: Partial<Params> = {},
  opts: RunOptions = {}
) {
  const P = { ...WINDOWS, ...params };
  const occ = prep(trend(occupancy));
  const tr = prep(Array.isArray(share) ? shareOf(trend(share)) : share);
  return {
    occ,
    tr,
    alone: run(occ, P, opts),
    share: run(tr, P, opts),
    both: run(occ, P, { ...opts, pair: tr }),
  };
}

// "MM-DD type" of one series' events, unconfirmed runs with their rule.
const events = (R: RunResult, key: string, types?: string[]) =>
  R.events
    .filter((e) => e.key === key && (!types || types.includes(e.type)))
    .map(
      (e) =>
        `${e.day.slice(5)} ${e.type}${
          e.type === "unconfirmed" ? ` ${e.rule}` : ""
        }`
    );
const ISSUES = ["open", "close", "surge", "surge_close"];
const seriesOf = (R: RunResult, key: string) => {
  const s = R.series.find((x) => x.key === key);
  if (!s) throw new Error(`no series ${key}`);
  return s;
};
const unconfirmed = (R: RunResult, key: string, rule?: string) =>
  seriesOf(R, key).events.filter(
    (e) => e.type === "unconfirmed" && (!rule || e.rule === rule)
  );
const at = (R: RunResult, day: Day) => R.days.indexOf(day);
const daysOf = (R: RunResult, idx: number[] | undefined) =>
  (idx ?? []).map((i) => R.days[i].slice(5));
const A = "a|elastic_cpu";

describe("both must agree, synthetic", () => {
  test("a reorder step (occupancy over, test-time share flat): one grouped unconfirmed run, then recovered", () => {
    const { alone, both } = replay(
      [
        {
          owner: "a",
          label: "cpu",
          hours: step("2026-11-16", 22, 10, "2026-11-22"),
        },
      ],
      [{ owner: "a", label: "cpu", hours: () => 10 }]
    );
    expect(events(alone, A, ISSUES)).toEqual([
      "11-16 surge",
      "11-18 open",
      "11-18 surge_close",
      "11-26 close",
    ]);
    expect(events(both, A, ISSUES)).toEqual([]);
    expect(seriesOf(both, A).open).toBe(false);
    // One record per run of consecutive unconfirmed checks; it ends when
    // occupancy is no longer over its open line (11-25: 1.48).
    const [sus] = unconfirmed(both, A, "sustained");
    expect(unconfirmed(both, A, "sustained")).toHaveLength(1);
    expect(sus).toMatchObject({
      day: "2026-11-18",
      rule: "sustained",
      T: 1.5,
      B: 1,
      A: 0.5,
      hits: 1,
      window: { from: "2026-11-14", to: "2026-11-18" },
      unknown: 0,
      outcome: "recovered",
      until: "2026-11-25",
      provisional: false,
      synthetic: false,
    });
    expect(sus.v).toBeCloseTo(1.72, 10);
    expect(daysOf(both, sus.checks)).toEqual([
      "11-18",
      "11-19",
      "11-20",
      "11-21",
      "11-22",
      "11-23",
      "11-24",
    ]);
    // Both values, both baselines and lines.
    expect(sus.pair).toEqual({
      ok: false,
      v: 1,
      T: 1.5,
      B: 1,
      A: 0.5,
      hits: 0,
    });
    const [sur] = unconfirmed(both, A, "surge");
    expect(sur).toMatchObject({
      day: "2026-11-16",
      window: { from: "2026-11-13", to: "2026-11-16" },
      ref: { from: "2026-11-06", to: "2026-11-12" },
      outcome: "recovered",
    });
    expect(sur.pair).toMatchObject({ ok: false, rise: 0, T: 0.5 });
    expect(unconfirmedText(sus, both.P, "test_ratio")).toBe(
      "test-time share 1.00 vs its line 1.50 (Nov 18)"
    );
    expect(unconfirmedText(sur, both.P, "test_ratio")).toBe(
      "test-time share rise +0.00 vs its line 0.50 (Nov 16)"
    );
    expect(notOpenedText(seriesOf(alone, A), seriesOf(both, A))).toBe(
      "Not opened: test-time share rise +0.00 vs its line 0.50 (Nov 16); test-time share 1.00 vs its line 1.50 (Nov 18)"
    );
  });

  test("the advisor's breach runs still see the occupancy surge breaches", () => {
    const { alone, both } = replay(
      [
        {
          owner: "a",
          label: "cpu",
          hours: step("2026-11-16", 22, 10, "2026-11-22"),
        },
      ],
      [{ owner: "a", label: "cpu", hours: () => 10 }]
    );
    const runs = (R: RunResult) =>
      breachRuns(R, seriesOf(R, A)).map((r) => [
        r.day0,
        r.day1,
        r.breaches,
        r.opened,
      ]);
    const alone1 = runs(alone);
    expect(alone1.length).toBeGreaterThan(0);
    // The same breaching checks; none of them opened anything.
    expect(runs(both)).toEqual(alone1.map(([d0, d1, n]) => [d0, d1, n, false]));
  });

  test("an unconfirmed run that opens later, when the test-time share catches up", () => {
    const { both } = replay(
      [{ owner: "a", label: "cpu", hours: step("2026-11-16", 22) }],
      [{ owner: "a", label: "cpu", hours: step("2026-11-20", 22) }],
      NO_SURGE
    );
    // The test-time share's 5-day value passes 1.5 on 11-22 (1.72).
    expect(events(both, A, ISSUES)).toEqual(["11-22 open"]);
    const [u] = unconfirmed(both, A);
    expect([u.day, u.outcome, u.until, u.checks?.length]).toEqual([
      "2026-11-18",
      "opened",
      "2026-11-22",
      4,
    ]);
    const open = seriesOf(both, A).events.find((e) => e.type === "open")!;
    expect(open.pair?.ok).toBe(true);
    expect(open.pair?.v).toBeCloseTo(1.72, 10);
  });

  test("a run still unconfirmed when the evaluated days end", () => {
    const { both } = replay(
      [{ owner: "a", label: "cpu", hours: step("2026-11-16", 22) }],
      [{ owner: "a", label: "cpu", hours: () => 10 }],
      NO_SURGE
    );
    const [u] = unconfirmed(both, A);
    expect([u.day, u.outcome, u.until]).toEqual([
      "2026-11-18",
      "unconfirmed",
      "2026-11-29",
    ]);
  });

  test("real growth in both opens on the same check as occupancy alone", () => {
    const { alone, both } = replay(
      [{ owner: "a", label: "cpu", hours: step("2026-11-16", 22) }],
      [{ owner: "a", label: "cpu", hours: step("2026-11-16", 22) }]
    );
    expect(events(both, A, ISSUES)).toEqual(events(alone, A, ISSUES));
    expect(events(both, A, ISSUES)).toEqual([
      "11-16 surge",
      "11-18 open",
      "11-18 surge_close",
    ]);
    expect(unconfirmed(both, A)).toEqual([]);
    // The values shown stay occupancy's; the pair rides along.
    const s = seriesOf(both, A);
    expect(s.roll).toEqual(seriesOf(alone, A).roll);
    expect(s.events.find((e) => e.type === "surge")!.pair).toMatchObject({
      ok: true,
      T: 0.5,
    });
  });

  test("mixed growth: each crosses its own line from its own baseline, so it opens", () => {
    // Occupancy 1.0 → 1.6 (line 1.5); the test-time share 0.6 → 1.15 (its
    // line 0.6 + 0.5 = 1.1).
    const { both } = replay(
      [{ owner: "a", label: "cpu", hours: step("2026-11-16", 16) }],
      [{ owner: "a", label: "cpu", hours: step("2026-11-16", 11.5, 6) }],
      NO_SURGE
    );
    expect(events(both, A, ISSUES)).toEqual(["11-20 open"]);
    const open = seriesOf(both, A).events.find((e) => e.type === "open")!;
    expect(open.pair).toMatchObject({ ok: true, B: 0.6, A: 0.5 });
    expect(open.pair!.T).toBeCloseTo(1.1, 10);
    expect(open.pair!.v).toBeCloseTo(1.15, 10);
  });

  test("proportional growth on a small GPU series crosses only occupancy's line (the floor): it stays unconfirmed", () => {
    // The known miss: baselines 0.40 and 0.10, the 0.25 GPU floor sets
    // both lines (0.65 and 0.35); doubling both gives 0.80 and 0.20. (Its
    // CPU hours keep the owner tracked.)
    const G = "a|elastic_gpu";
    const cpu = { owner: "a", label: "cpu", hours: () => 10 };
    const { alone, both } = replay(
      [cpu, { owner: "a", label: "gpu", hours: step("2026-11-16", 8, 4) }],
      [cpu, { owner: "a", label: "gpu", hours: step("2026-11-16", 2, 1) }],
      NO_SURGE
    );
    expect(seriesOf(both, G).role).toBe("tracked");
    expect(events(alone, G, ISSUES)).toEqual(["11-19 open"]);
    expect(events(both, G, ISSUES)).toEqual([]);
    const [u] = unconfirmed(both, G);
    expect(u.pair).toMatchObject({ ok: false, B: 0.1, A: 0.25 });
    expect(u.pair!.T).toBeCloseTo(0.35, 10);
    expect(u.outcome).toBe("unconfirmed");
  });

  test("values just above and just below each line", () => {
    const occ = (h: number) => [
      { owner: "a", label: "cpu", hours: step("2026-11-16", h) },
    ];
    const opens = (o: number, t: number) =>
      events(replay(occ(o), occ(t), NO_SURGE).both, A, ["open"]);
    // 5-day values from 11-20: h / 10.
    expect(opens(15.0001, 15.0001)).toEqual(["11-20 open"]);
    expect(opens(15.0001, 14.9999)).toEqual([]);
    expect(opens(14.9999, 15.0001)).toEqual([]);
    // Exactly on the line is not over it.
    expect(opens(15, 15.0001)).toEqual([]);
    const { both } = replay(occ(15.0001), occ(14.9999), NO_SURGE);
    expect(unconfirmedText(unconfirmed(both, A)[0], both.P, "test_ratio")).toBe(
      "test-time share 1.49999 vs its line 1.50000 (Nov 20)"
    );
  });

  test("k of n counts each split's own checks: occupancy over on checks 1 and 3, the test-time share on 2 and 3, opens on check 3", () => {
    const P = { ...NO_SURGE, win: 1, k: 2, n: 3 };
    const { alone, share, both } = replay(
      [
        {
          owner: "a",
          label: "cpu",
          hours: perCommit({ "11-10": 1.6, "11-12": 1.6 }),
        },
      ],
      [
        {
          owner: "a",
          label: "cpu",
          hours: perCommit({ "11-11": 1.6, "11-12": 1.6 }),
        },
      ],
      P
    );
    expect(events(alone, A, ["open"])).toEqual(["11-12 open"]);
    expect(events(share, A, ["open"])).toEqual(["11-12 open"]);
    // One check over both lines at once (11-12): each still qualifies.
    expect(events(both, A, ["open"])).toEqual(["11-12 open"]);
    const open = seriesOf(both, A).events.find((e) => e.type === "open")!;
    expect([open.hits, open.pair?.hits]).toEqual([2, 2]);
  });

  test("k of n: the test-time share's own count not yet met reads as such", () => {
    const P = { ...NO_SURGE, win: 1, k: 2, n: 3 };
    const { both } = replay(
      [
        {
          owner: "a",
          label: "cpu",
          hours: perCommit({ "11-10": 1.6, "11-11": 1.6 }),
        },
      ],
      [{ owner: "a", label: "cpu", hours: perCommit({ "11-11": 1.6 }) }],
      P
    );
    expect(events(both, A)).toEqual(["11-11 unconfirmed sustained"]);
    const [u] = unconfirmed(both, A);
    expect(unconfirmedText(u, both.P, "test_ratio")).toBe(
      "test-time share over its line on 1 of 3 checks (Nov 11)"
    );
  });

  test("closes on occupancy's close line only", () => {
    // Both step up from 11-16; the test-time share falls back from 11-19,
    // occupancy from 11-22.
    const { alone, both } = replay(
      [
        {
          owner: "a",
          label: "cpu",
          hours: step("2026-11-16", 22, 10, "2026-11-21"),
        },
      ],
      [
        {
          owner: "a",
          label: "cpu",
          hours: step("2026-11-16", 22, 10, "2026-11-18"),
        },
      ],
      { ...NO_SURGE, k: 2, n: 3 }
    );
    // Occupancy alone: 2 of 3 from 11-19; closes once its 5-day value is
    // below 1.4 (11-24: 1.48, 11-25: 1.24).
    expect(events(alone, A, ISSUES)).toEqual(["11-19 open", "11-25 close"]);
    // The test-time share is over on 11-18..11-20 (1.72), so both qualify
    // on 11-19; its fall from 11-21 closes nothing.
    expect(events(both, A, ISSUES)).toEqual(["11-19 open", "11-25 close"]);
    const s = seriesOf(both, A);
    expect(s.pair!.roll[at(both, "2026-11-21")]).toBeCloseTo(1.48, 10);
    expect(s.pair!.roll[at(both, "2026-11-23")]).toBeLessThan(1.4);
  });

  test("a close clears both hit histories", () => {
    // Daily values (win 1), 2 of 3. Occupancy closes on 11-12 and is over
    // again from 11-13; the test-time share's 11-12 check would still
    // count on 11-14 if its history were kept.
    const P = { ...NO_SURGE, win: 1, k: 2, n: 3 };
    const over = (days: string[]) =>
      perCommit(Object.fromEntries(days.map((d) => [d, 1.6])));
    const { both } = replay(
      [
        {
          owner: "a",
          label: "cpu",
          hours: over(["11-10", "11-11", "11-13", "11-14", "11-15"]),
        },
      ],
      [
        {
          owner: "a",
          label: "cpu",
          hours: over(["11-10", "11-11", "11-12", "11-14", "11-15"]),
        },
      ],
      P
    );
    expect(events(both, A, [...ISSUES, "unconfirmed"])).toEqual([
      "11-11 open",
      "11-12 close",
      "11-14 unconfirmed sustained",
      "11-15 open",
      "11-16 close",
    ]);
    const [u] = unconfirmed(both, A);
    expect([u.hits, u.pair?.hits, u.outcome]).toEqual([2, 1, "opened"]);
  });

  test("a surge Issue is replaced only when the sustained rule qualifies under both", () => {
    // Occupancy steps up from Monday 11-16; the test-time share jumps on
    // 11-16 and 11-17 only, then steps up from 11-23.
    const shareHours = (d: Day) =>
      d === "2026-11-16" || d === "2026-11-17" || d >= "2026-11-23" ? 22 : 10;
    const { alone, both } = replay(
      [{ owner: "a", label: "cpu", hours: step("2026-11-16", 22) }],
      [{ owner: "a", label: "cpu", hours: shareHours }]
    );
    expect(events(alone, A, ISSUES)).toEqual([
      "11-16 surge",
      "11-18 open",
      "11-18 surge_close",
    ]);
    // The surge opens on both; occupancy's sustained value qualifies from
    // 11-18 and the test-time share's from 11-25 (1.72): the surge stays
    // open until then, its later breaches updates.
    expect(events(both, A, [...ISSUES, "surge_update", "unconfirmed"])).toEqual(
      [
        "11-16 surge",
        "11-17 surge_update",
        "11-18 unconfirmed sustained",
        "11-18 surge_update",
        "11-19 surge_update",
        "11-20 surge_update",
        "11-23 surge_update",
        "11-25 open",
        "11-25 surge_close",
      ]
    );
    const [u] = unconfirmed(both, A);
    expect([u.outcome, u.until]).toEqual(["opened", "2026-11-25"]);
    // An update carries the comparison, and needs no confirmation.
    const update = seriesOf(both, A).events.find(
      (e) => e.type === "surge_update" && e.day === "2026-11-19"
    )!;
    expect(update.pair?.ok).toBe(false);
  });

  test("missing paired data is unknown: no opening, the gap said, no fallback to occupancy", () => {
    // The test-time share answer has no 11-17.
    const t = shareOf(
      trend([{ owner: "a", label: "cpu", hours: step("2026-11-16", 22) }])
    );
    const gap: CostTrend = {
      ...t,
      daily: {
        ...t.daily,
        days: t.daily.days.filter((d) => d !== "2026-11-17"),
        pushes: t.daily.pushes!.filter(
          (_, i) => t.daily.days[i] !== "2026-11-17"
        ),
      },
    };
    const { alone, both } = replay(
      [{ owner: "a", label: "cpu", hours: step("2026-11-16", 22) }],
      gap,
      NO_SURGE
    );
    expect(events(alone, A, ISSUES)).toEqual(["11-18 open"]);
    // Unknown while the 5-day window holds 11-17 (11-18..11-21); both
    // qualify once it doesn't.
    expect(events(both, A, ISSUES)).toEqual(["11-22 open"]);
    const [u] = unconfirmed(both, A);
    expect(u.pair).toMatchObject({
      ok: null,
      gap: { kind: "missing", day: "2026-11-17", baseline: false },
    });
    expect([u.checks?.length, u.unknown, u.outcome]).toEqual([4, 4, "opened"]);
    expect(unconfirmedText(u, both.P, "test_ratio")).toBe(
      "comparison unavailable (test-time share missing Nov 17) (Nov 18)"
    );
  });

  test("a series not in the paired answer, other pushes and a missing baseline day are unknown; a zero baseline is valid", () => {
    const occ = [
      { owner: "a", label: "cpu", hours: step("2026-11-16", 22) },
      { owner: "b", label: "cpu", hours: step("2026-11-16", 22) },
    ];
    // b is not in the test-time share answer.
    const absent = replay(
      occ,
      [{ owner: "a", label: "cpu", hours: () => 10 }],
      NO_SURGE
    );
    expect(events(absent.both, "b|elastic_cpu", ISSUES)).toEqual([]);
    expect(seriesOf(absent.both, "b|elastic_cpu").pair!.absent).toBe(true);
    expect(unconfirmed(absent.both, "b|elastic_cpu")[0].pair).toEqual({
      ok: null,
      gap: { kind: "absent" },
    });
    // The test-time share counts other pushes on 11-17.
    const t = shareOf(trend(occ));
    const pushed: CostTrend = {
      ...t,
      daily: {
        ...t.daily,
        pushes: t.daily.pushes!.map((p, i) =>
          t.daily.days[i] === "2026-11-17" ? p + 1 : p
        ),
      },
    };
    const other = replay(occ, pushed, NO_SURGE);
    expect(unconfirmed(other.both, A)[0].pair!.gap).toEqual({
      kind: "pushes",
      day: "2026-11-17",
      baseline: false,
    });
    // A baseline day missing: every check unknown, said as the baseline's.
    const base: CostTrend = {
      ...t,
      daily: {
        ...t.daily,
        days: t.daily.days.filter((d) => d !== "2026-11-04"),
        pushes: t.daily.pushes!.filter(
          (_, i) => t.daily.days[i] !== "2026-11-04"
        ),
      },
    };
    const noBase = replay(occ, base, NO_SURGE);
    expect(events(noBase.both, A, ISSUES)).toEqual([]);
    expect(Number.isNaN(seriesOf(noBase.both, A).pair!.B)).toBe(true);
    const [u] = unconfirmed(noBase.both, A);
    expect(u.pair!.gap).toEqual({
      kind: "missing",
      day: "2026-11-04",
      baseline: true,
    });
    expect(unconfirmedText(u, noBase.both.P, "test_ratio")).toBe(
      "comparison unavailable (test-time share missing Nov 4 in its baseline) (Nov 18)"
    );
    // a holds no test-time share hours in the baseline week: B = 0, the
    // floor sets its line (0.5), and it opens once over it.
    const zero = replay(
      occ.slice(0, 1),
      [{ owner: "a", label: "cpu", hours: step("2026-11-16", 10, 0) }],
      NO_SURGE
    );
    expect(events(zero.both, A, ISSUES)).toEqual(["11-18 open"]);
    expect(seriesOf(zero.both, A).pair).toMatchObject({ B: 0, A: 0.5 });
  });

  test("an approval rebases both baselines from the same window, or neither", () => {
    const lines = [{ owner: "a", label: "cpu", hours: step("2026-11-16", 22) }];
    const shareLines = [
      { owner: "a", label: "cpu", hours: step("2026-11-16", 20) },
    ];
    const actions = [{ owner: "a", group: "elastic_cpu", day: "2026-11-20" }];
    const { both } = replay(lines, shareLines, NO_SURGE, { actions });
    expect(events(both, A, [...ISSUES, "rebase"])).toEqual([
      "11-18 open",
      "11-21 close",
      "11-21 rebase",
    ]);
    const s = seriesOf(both, A);
    const i = at(both, "2026-11-21");
    expect(s.baseL[i]).toBeCloseTo(2.2, 10);
    expect(s.pair!.baseL[i]).toBeCloseTo(2.0, 10);
    expect(s.pair!.openL[i]).toBeCloseTo(2.5, 10);
    expect(s.pair!.notApplied).toEqual([]);

    // The test-time share has no 11-18: its 5-day value on 11-20 is
    // missing, so neither baseline moves, and why is kept.
    const t = shareOf(trend(shareLines));
    const gap: CostTrend = {
      ...t,
      daily: {
        ...t.daily,
        days: t.daily.days.filter((d) => d !== "2026-11-18"),
        pushes: t.daily.pushes!.filter(
          (_, i) => t.daily.days[i] !== "2026-11-18"
        ),
      },
    };
    const neither = replay(lines, gap, NO_SURGE, { actions }).both;
    expect(events(neither, A, ["rebase"])).toEqual([]);
    const n = seriesOf(neither, A);
    expect(n.baseL[i]).toBe(1);
    expect(n.pair!.baseL[i]).toBe(1);
    expect(n.pair!.notApplied).toEqual([
      {
        day: "2026-11-20",
        gap: { kind: "missing", day: "2026-11-18", baseline: false },
      },
    ]);
    expect(
      compareSplits({ occupancy: neither, test_ratio: neither }, neither).both!
        .notApplied
    ).toEqual(["a · elastic CPU Nov 20 (test-time share missing Nov 18)"]);
  });

  test("a what-if applies to both answers per owner and label, wildcards on occupancy's cohort", () => {
    // b is tracked on occupancy (1.0 h/commit) and under the cutoff on the
    // test-time share (0.4, its line 0.9).
    const occ = [
      { owner: "a", label: "cpu", hours: () => 10 },
      { owner: "b", label: "cpu", hours: () => 10 },
    ];
    const share = [
      { owner: "a", label: "cpu", hours: () => 10 },
      { owner: "b", label: "cpu", hours: () => 4 },
    ];
    const injections: Injection[] = [
      {
        grain: "capacity",
        group: "elastic_cpu",
        owner: "*tracked",
        kind: "step",
        pct: 2,
        start: "2026-11-16",
      },
    ];
    const {
      alone,
      share: S,
      both,
    } = replay(occ, share, NO_SURGE, {
      injections,
    });
    expect(S.tracked.size).toBe(1);
    expect(events(alone, A, ["open"])).toEqual(["11-17 open"]);
    expect(events(alone, "b|elastic_cpu", ["open"])).toEqual(["11-17 open"]);
    // The test-time share's a and b are both tripled (b as one of
    // occupancy's tracked owners): a opens with occupancy; b once its
    // test-time share passes 0.9 (11-19: 1.04).
    expect(events(both, A, ["open"])).toEqual(["11-17 open"]);
    expect(events(both, "b|elastic_cpu", ["open", "unconfirmed"])).toEqual([
      "11-17 unconfirmed sustained",
      "11-19 open",
    ]);
    const b = seriesOf(both, "b|elastic_cpu").pair!;
    expect(b.hours[at(both, "2026-11-15")]).toBe(4);
    expect(b.hours[at(both, "2026-11-16")]).toBe(12);
  });

  test("synthetic weeks repeat the same days in both answers", () => {
    const { both } = replay(
      [{ owner: "a", label: "cpu", hours: () => 10 }],
      [{ owner: "a", label: "cpu", hours: () => 7 }],
      { hz: 1 }
    );
    const p = seriesOf(both, A).pair!;
    expect(both.days.length).toBe(DAYS + 7);
    expect([...p.hours.slice(DAYS)]).toEqual(Array(7).fill(7));
  });

  test("without a pair, nothing changes", () => {
    const lines = [{ owner: "a", label: "cpu", hours: step("2026-11-16", 22) }];
    const P = prep(trend(lines));
    const R = run(P, WINDOWS);
    expect(R.pair).toBeNull();
    expect(R.series.every((s) => s.pair === undefined)).toBe(true);
    expect(R.events.every((e) => e.pair === undefined)).toBe(true);
    expect(R.events.some((e) => e.type === "unconfirmed")).toBe(false);
    // Paired with itself, it opens the same Issues on the same days.
    const self = run(P, WINDOWS, { pair: P });
    const kept = (x: RunResult) =>
      x.events
        .filter((e) => e.type !== "unconfirmed")
        .map(({ pair: _p, ...e }) => e);
    expect(kept(self)).toEqual(kept(R));
    expect(self.pair).toBe("occupancy");
  });
});

// ── Real answers ──

const CAPACITY: Record<string, Capacity> = {
  "elastic-cpu-runners": { bucket: "elastic_cpu", source: "osdc", reason: "" },
  "elastic-gpu-runners": { bucket: "elastic_gpu", source: "osdc", reason: "" },
};
const real = (split: "occupancy" | "test_ratio"): Prepared =>
  prepare(splitTrend(split), {
    capacity: (l) => CAPACITY[l],
    now: SPLITS_FETCHED_AT,
  });

// "MM-DD type owner / group" for the eligible openings and closes.
const issues = (R: RunResult) =>
  R.events
    .filter(
      (e) => ["open", "close", "surge"].includes(e.type) && isEligible(e.role)
    )
    .map((e) => `${e.day.slice(5)} ${e.type} ${e.name} / ${e.g.id}`);

describe("both must agree on the real answers (capacity grain, defaults)", () => {
  const occ = real("occupancy");
  const tr = real("test_ratio");
  const alone = run(occ, DEFAULT_PARAMS);
  const share = run(tr, DEFAULT_PARAMS);
  const both = run(occ, DEFAULT_PARAMS, { pair: tr });

  test("the answers: the same days and pushes, the owners in another order", () => {
    expect([occ.firstDay, occ.lastWhole, occ.provisionalFrom]).toEqual([
      "2026-10-29",
      "2026-12-06",
      "2026-12-04",
    ]);
    expect(tr.days).toEqual(occ.days);
    expect(tr.pushes).toEqual(occ.pushes);
    expect(tr.split).toBe("test_ratio");
  });

  test("occupancy alone opens 5; the test-time share alone 1; both must agree 2, on the long tail", () => {
    expect(issues(alone)).toEqual([
      "11-17 surge clustered / elastic_cpu",
      "11-18 surge inductor / elastic_gpu",
      "11-19 open clustered / elastic_cpu",
      "11-24 close clustered / elastic_cpu",
      "11-25 open functorch / elastic_gpu",
      "11-28 open nn / elastic_gpu",
      "12-06 close nn / elastic_gpu",
    ]);
    expect(issues(share)).toEqual(["11-17 surge clustered / elastic_cpu"]);
    expect(issues(both)).toEqual([
      "11-17 surge clustered / elastic_cpu",
      "11-19 open clustered / elastic_cpu",
      "11-24 close clustered / elastic_cpu",
    ]);
    // The tracked owners are occupancy's.
    expect(both.tracked).toEqual(alone.tracked);
    expect(share.tracked.size).toBe(alone.tracked.size - 1);
  });

  test("the long tail's sustained check on 11-19 passes both lines", () => {
    const open = seriesOf(both, "clustered|elastic_cpu").events.find(
      (e) => e.type === "open"
    )!;
    expect(open.v).toBeCloseTo(5.2878, 3);
    expect(open.T).toBeCloseTo(5.2631, 3);
    expect(open.pair!.v).toBeCloseTo(4.8382, 3);
    expect(open.pair!.T).toBeCloseTo(4.8085, 3);
    expect(open.pair!.v! > open.pair!.T!).toBe(true);
  });

  test("functorch, nn and the inductor surge stay unconfirmed, each with why", () => {
    const runs = both.events
      .filter((e) => e.type === "unconfirmed" && isEligible(e.role))
      .map(
        (e: SimEvent & { name?: string }) =>
          `${e.day.slice(5)} ${e.rule} ${e.name} → ${
            e.outcome
          } ${e.until?.slice(5)}`
      );
    expect(runs).toEqual([
      "11-18 surge inductor → recovered 11-19",
      "11-25 sustained functorch → unconfirmed 12-06",
      "11-25 surge functorch → recovered 11-26",
      "11-28 sustained nn → recovered 12-02",
    ]);
    const why = (key: string) =>
      notOpenedText(seriesOf(alone, key), seriesOf(both, key));
    expect(why("functorch|elastic_gpu")).toBe(
      "Not opened: test-time share 1.23 vs its line 1.39 (Nov 25)"
    );
    expect(why("nn|elastic_gpu")).toBe(
      "Not opened: test-time share 1.08 vs its line 1.23 (Nov 28)"
    );
    expect(why("inductor|elastic_gpu")).toBe(
      "Not opened: test-time share rise +1.54 vs its line 1.56 (Nov 18)"
    );
  });

  test("the panel's rows and counts", () => {
    const c = compareSplits({ occupancy: alone, test_ratio: share }, both);
    expect(c.both!.counts).toEqual({ sustained: 1, surge: 1, series: 50 });
    expect(
      c.rows.map((r) => [r.key, r.both!.text, r.both!.reason ?? null])
    ).toEqual([
      [
        "clustered|elastic_cpu",
        "Surge Nov 17 → Sustained Nov 19, closed Nov 24",
        null,
      ],
      [
        "inductor|elastic_gpu",
        "—",
        "Not opened: test-time share rise +1.54 vs its line 1.56 (Nov 18)",
      ],
      [
        "functorch|elastic_gpu",
        "—",
        "Not opened: test-time share 1.23 vs its line 1.39 (Nov 25)",
      ],
      [
        "nn|elastic_gpu",
        "—",
        "Not opened: test-time share 1.08 vs its line 1.23 (Nov 28)",
      ],
    ]);
  });
});

// The golden fixture paired with itself never fires on a provisional
// mismatch: kept as a guard that the clock reads the same.
test("the golden fixture paired with itself opens what it opens alone", () => {
  const P = prepare(goldenTrend(), {
    capacity: (l) => CAPACITY[l],
    now: FETCHED_AT,
  });
  const opened = (R: RunResult) => issues(R);
  expect(opened(run(P, DEFAULT_PARAMS, { pair: P }))).toEqual(
    opened(run(P, DEFAULT_PARAMS))
  );
});
