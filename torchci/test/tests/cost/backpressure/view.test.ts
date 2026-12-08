// What the backpressure page shows of a replay, on the golden fixture
// (./fixture.ts, the defaults' Issues: clustered CPU surge 11-17 and
// sustained 11-19..11-24, inductor GPU surge 11-18, functorch GPU sustained
// 11-25, nn GPU sustained 11-28): the date presets, the settings changed
// from the defaults, the formula lines, the alert history's rows and its
// long-tail visibility filter, the Issue counts split settled / provisional
// and observed / what-if, the series shown and the results by grain.
import { daysIn } from "lib/api/tests/cost/contracts";
import { prepare } from "lib/tests/cost/backpressure/data";
import { DEFAULT_PARAMS, run } from "lib/tests/cost/backpressure/engine";
import type {
  Capacity,
  Injection,
  Params,
  Prepared,
} from "lib/tests/cost/backpressure/types";
import {
  changedSettings,
  DATA_START,
  detectorLines,
  grainResult,
  groupBaselines,
  historyRows,
  inLongTail,
  latestFourWeeks,
  openingSplit,
  openPerDay,
  overlapsEvaluation,
  rangePresets,
  resolveSeries,
  sustainedSpans,
  trendPeriods,
  whatIfOf,
} from "lib/tests/cost/backpressure/view";
import { FETCHED_AT, goldenTrend } from "./fixture";

const CAPACITY: Record<string, Capacity> = {
  "elastic-cpu-runners": { bucket: "elastic_cpu", source: "osdc", reason: "" },
  "elastic-gpu-runners": { bucket: "elastic_gpu", source: "osdc", reason: "" },
};
const prep = prepare(goldenTrend(), {
  capacity: (l) => CAPACITY[l],
  now: FETCHED_AT,
});
const P: Params = { ...DEFAULT_PARAMS };
const R = run(prep, P);
const keys = (rows: { rec: { key: string } }[]) => rows.map((r) => r.rec.key);
const text = (tokens: { text: string }[]) => tokens.map((t) => t.text).join("");

describe("the trend asked for", () => {
  test("covers every day from the first with data through yesterday", () => {
    const today = "2026-12-06";
    const n = trendPeriods(today);
    expect(n).toBeGreaterThanOrEqual(
      daysIn({ from: DATA_START, to: "2026-12-05" })
    );
    expect(n).toBe(45);
  });
});

describe("date presets", () => {
  test("the latest 4-week baseline waits for its window to settle", () => {
    // Its first window, 11-09..12-06, settles at 21:30 UTC on 12-09.
    expect(prep.provisionalFrom).toBe("2026-12-03");
    expect(latestFourWeeks(prep)).toEqual({
      range: null,
      availableOn: "2026-12-09",
    });
    const presets = rangePresets(prep, P);
    expect(presets.map((p) => [p.id, p.active, p.availableOn])).toEqual([
      ["default", true, null],
      ["latest", false, "2026-12-09"],
    ]);
  });

  test("once settled it is the latest settled 4 weeks from the default baseline's Monday, with resolved dates", () => {
    expect(
      latestFourWeeks({
        provisionalFrom: "2026-12-07",
        lastWhole: "2026-12-09",
      }).range
    ).toEqual({
      bw0: "2026-11-09",
      bw1: "2026-12-06",
      ev0: "2026-12-07",
      ev1: "2026-12-09",
    });
    const later = latestFourWeeks({
      provisionalFrom: "2026-12-20",
      lastWhole: "2026-12-22",
    }).range!;
    expect(later).toEqual({
      bw0: "2026-11-16",
      bw1: "2026-12-13",
      ev0: "2026-12-14",
      ev1: "2026-12-22",
    });
    const presets = rangePresets(
      { provisionalFrom: "2026-12-20", lastWhole: "2026-12-22" },
      { ...P, ...later }
    );
    expect(presets.map((p) => p.active)).toEqual([false, true]);
  });

  test("a baseline reaching into the evaluation is a retrospective overlap", () => {
    expect(overlapsEvaluation(P)).toBe(false);
    expect(overlapsEvaluation({ ...P, bw1: "2026-11-16" })).toBe(true);
  });
});

describe("settings and the formula lines", () => {
  test("count the controls changed from the defaults", () => {
    expect(changedSettings(P)).toEqual([]);
    expect(
      changedSettings({ ...P, k: 2, n: 3, bw0: "2026-11-02", hz: 2 })
    ).toEqual(["baseline", "opens", "hz"]);
  });

  test("say the default rules, and mark what changed", () => {
    const base = detectorLines(P);
    expect(text(base.sustained)).toBe(
      "5-day pooled h/commit > B + max(25% × B, 0.50 h CPU · 0.25 h GPU) · closes below B + 80% of the rise"
    );
    expect(text(base.surge)).toBe(
      "last 2 UTC weekdays pooled vs the 7 days before > max(50% of the rise, floor)"
    );
    expect(text(base.tracking)).toContain("Σ runner-hours ÷ Σ main pushes");
    expect(
      [...base.sustained, ...base.surge, ...base.tracking].some(
        (t) => t.changed
      )
    ).toBe(false);

    const lines = detectorLines({ ...P, pct: 0.15, k: 2, n: 3, swd: false });
    expect(text(lines.sustained)).toContain("max(15% × B");
    expect(text(lines.sustained)).toContain(" on 2 of 3 checks");
    expect(text(lines.surge)).toContain("last 2 days pooled");
    expect(lines.sustained.filter((t) => t.changed).map((t) => t.text)).toEqual(
      ["15%", "2 of 3 checks"]
    );
  });
});

describe("alert history", () => {
  test("lists the eligible series with an opening of the rule, first opening first", () => {
    const sustained = historyRows(R, "sustained", {
      tail: true,
      individuals: false,
    });
    expect(keys(sustained.rows)).toEqual([
      "clustered|elastic_cpu",
      "functorch|elastic_gpu",
      "nn|elastic_gpu",
    ]);
    expect([sustained.shown, sustained.total]).toEqual([3, 3]);
    const surge = historyRows(R, "surge", { tail: true, individuals: false });
    expect(keys(surge.rows)).toEqual([
      "clustered|elastic_cpu",
      "inductor|elastic_gpu",
    ]);
  });

  test("owners under the cutoff that would breach are listed on request and never counted", () => {
    const h = historyRows(R, "sustained", { tail: true, individuals: true });
    const individual = h.rows.filter((r) => r.individual);
    expect(individual.map((r) => r.rec.name)).toEqual(["meta tensors"]);
    expect(individual.every((r) => r.rec.role === "under_cutoff")).toBe(true);
    expect([h.shown, h.total, h.individual]).toEqual([3, 3, 1]);
  });

  test("the long tail is the clustered series and the owners under the cutoff on the baseline", () => {
    for (const rec of R.series) {
      const member = rec.role === "clustered" || rec.role === "under_cutoff";
      expect([rec.key, inLongTail(R, rec)]).toEqual([rec.key, member]);
    }
    // A later baseline moves owners in or out of it.
    const later = run(prep, { ...P, bw0: "2026-11-16", bw1: "2026-11-22" });
    expect(later.untracked).not.toEqual(R.untracked);
  });

  test("hiding the long tail hides the cluster and its owners, and leaves the replay alone", () => {
    const before = JSON.stringify(R.summary);
    const h = historyRows(R, "sustained", { tail: false, individuals: true });
    expect(keys(h.rows)).toEqual(["functorch|elastic_gpu", "nn|elastic_gpu"]);
    expect([h.shown, h.total]).toEqual([2, 3]);
    expect(JSON.stringify(R.summary)).toBe(before);
  });

  test("counts the open sustained Issues and the new surge Issues per day", () => {
    const at = (rule: "sustained" | "surge", day: string) =>
      openPerDay(R, rule)[R.days.indexOf(day)];
    expect(at("sustained", "2026-11-19")).toBe(1);
    expect(at("sustained", "2026-11-24")).toBe(0); // the cluster closed
    expect(at("sustained", "2026-11-28")).toBe(2);
    expect(at("surge", "2026-11-17")).toBe(1);
    expect(at("surge", "2026-11-18")).toBe(1);
    const cluster = R.series.find((s) => s.key === "clustered|elastic_cpu")!;
    expect(
      sustainedSpans(cluster).map((s) => [s.open.day, s.close?.day])
    ).toEqual([["2026-11-19", "2026-11-24"]]);
  });

  test("with the long tail hidden, the daily counts follow the rows shown", () => {
    const shown = (rec: Parameters<typeof inLongTail>[1]) =>
      !inLongTail(R, rec);
    const at = (rule: "sustained" | "surge", day: string) =>
      openPerDay(R, rule, shown)[R.days.indexOf(day)];
    expect(at("sustained", "2026-11-19")).toBe(0);
    expect(at("sustained", "2026-11-28")).toBe(2);
    expect(at("surge", "2026-11-17")).toBe(0);
    expect(at("surge", "2026-11-18")).toBe(1);
  });
});

describe("Issue counts", () => {
  const observed = whatIfOf(null);

  test("split settled from provisional", () => {
    expect(openingSplit(R, "sustained", observed)).toEqual({
      all: 3,
      settled: 3,
      provisional: 0,
      whatIf: 0,
    });
    // With days from 11-26 provisional, nn's 11-28 opening is.
    const early: Prepared = { ...prep, provisionalFrom: "2026-11-26" };
    expect(openingSplit(run(early, P), "sustained", observed)).toEqual({
      all: 3,
      settled: 2,
      provisional: 1,
      whatIf: 0,
    });
  });

  test("count a what-if's openings apart from the observed ones", () => {
    const jump: Injection = {
      grain: "capacity",
      group: "elastic_cpu",
      owner: "core_tests",
      kind: "step",
      pct: 0.4,
      start: "2026-12-01",
    };
    const W = run(prep, P, { injections: [jump] });
    const whatIf = whatIfOf(R);
    const sustained = openingSplit(W, "sustained", whatIf);
    const surge = openingSplit(W, "surge", whatIf);
    expect([sustained.settled, sustained.provisional]).toEqual([3, 0]);
    expect([surge.settled, surge.provisional]).toEqual([2, 0]);
    expect(sustained.whatIf + surge.whatIf).toBeGreaterThan(0);
    const tagged = W.events.filter(whatIf);
    expect(tagged.length).toBeGreaterThan(0);
    expect(tagged.every((e) => e.name === "core_tests")).toBe(true);
  });

  test("count synthetic days' events as what-ifs", () => {
    const S = run(prep, { ...P, hz: 2 });
    const all = [
      ...S.events.filter((e) => e.type === "open" || e.type === "surge"),
    ];
    const synthetic = all.filter(
      (e) => e.synthetic && e.role !== "under_cutoff"
    );
    const split = [
      openingSplit(S, "sustained", observed),
      openingSplit(S, "surge", observed),
    ];
    expect(split[0].whatIf + split[1].whatIf).toBe(synthetic.length);
  });
});

describe("the series shown", () => {
  test("is the one asked for, else the same owner's in the same bucket, else the first opening's", () => {
    expect(resolveSeries(prep, R, "functorch|elastic_gpu")?.key).toBe(
      "functorch|elastic_gpu"
    );
    // A runner-label key from another grain: the owner's series with an Issue.
    expect(resolveSeries(prep, R, "functorch|l:elastic-gpu-runners")?.key).toBe(
      "functorch|elastic_gpu"
    );
    expect(resolveSeries(prep, R, "nobody|elastic_cpu")?.key).toBe(
      "clustered|elastic_cpu"
    );
  });
});

describe("groups and grains", () => {
  test("a group's baseline is its labels' push:main hours over the baseline's pushes", () => {
    const b = groupBaselines(prep, P);
    expect(b.get("elastic_cpu")).toBeGreaterThan(0);
    expect(b.get("elastic_cpu")).toBeCloseTo(b.get("l:elastic-cpu-runners")!);
    expect(b.get("fixed")).toBe(0);
  });

  test("the results by grain count series, affected owners and openings", () => {
    expect(grainResult(R)).toEqual({
      grain: "capacity",
      groups: 2,
      series: 50,
      owners: 4,
      sustained: 3,
      surge: 2,
    });
  });
});
