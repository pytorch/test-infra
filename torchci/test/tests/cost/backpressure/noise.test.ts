// The Noise view's pure parts (lib/tests/cost/backpressure/noise.ts) on
// the golden fixture (./fixture.ts): series overrides (merging, removing a
// setting, k and n together, the chip's words), verdicts, the "fires twice
// a week" line, the validation and breaker lines, the fleet table's cells,
// and the rows of a series made to flap (the Flapping owner scenario).
import { advise, type Breaker } from "lib/tests/cost/backpressure/advisor";
import { prepare } from "lib/tests/cost/backpressure/data";
import { DEFAULT_PARAMS } from "lib/tests/cost/backpressure/engine";
import { whatChanged } from "lib/tests/cost/backpressure/evidence";
import {
  breakerText,
  evidenceLine,
  fleetCells,
  noiseRows,
  overrideParts,
  overrideText,
  repeatLine,
  repeatName,
  seriesOverride,
  signedPct,
  validationText,
  verdictsByKey,
  withOverride,
  withVerdict,
  withoutOverride,
} from "lib/tests/cost/backpressure/noise";
import type {
  Capacity,
  SeriesOverride,
} from "lib/tests/cost/backpressure/types";
import {
  SCENARIOS,
  scenarioInjections,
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
const P = DEFAULT_PARAMS;
const FLAP = "core_tests|elastic_cpu";
const flapping = scenarioInjections(
  SCENARIOS.find((s) => s.id === "flapping")!
);

describe("series overrides", () => {
  const a: SeriesOverride = {
    grain: "capacity",
    group: "elastic_gpu",
    owner: "functorch",
    params: { ck: 2 },
  };

  test("one entry per series: merged, later settings winning", () => {
    const list = withOverride([a], { ...a, params: { close: 0.6, ck: 3 } });
    expect(list).toEqual([{ ...a, params: { ck: 3, close: 0.6 } }]);
    expect(seriesOverride(list, "capacity", "functorch|elastic_gpu")).toEqual(
      list[0]
    );
    expect(seriesOverride(list, "machine", "functorch|elastic_gpu")).toBeNull();
  });

  test("removing a setting keeps the rest; k and n go together; the last one removes it", () => {
    const list = [{ ...a, params: { ck: 2, k: 2, n: 3 } }];
    expect(withoutOverride(list, a, "k")).toEqual([
      { ...a, params: { ck: 2 } },
    ]);
    expect(withoutOverride(withoutOverride(list, a, "n"), a, "ck")).toEqual([]);
    expect(withoutOverride(list, a)).toEqual([]);
  });

  test("its words: the setting, global → series, and a phrase for the chip", () => {
    expect(overrideParts({ ck: 2, k: 2, n: 3, close: 0.6 }, P)).toEqual([
      {
        key: "close",
        label: "Close line",
        from: "80% of the rise",
        to: "60% of the rise",
        phrase: "closes below B + 60% of the rise",
      },
      {
        key: "k",
        label: "Opens on",
        from: "1 of 1 checks",
        to: "2 of 3 checks",
        phrase: "opens on 2 of 3 checks",
      },
      {
        key: "ck",
        label: "Closes after",
        from: "1 day below",
        to: "2 days below",
        phrase: "closes after 2 days below",
      },
    ]);
    // A setting equal to the global one says nothing.
    expect(overrideText({ ck: 1, win: 7 }, P)).toBe("7-day window");
  });
});

describe("verdicts", () => {
  test("set, replaced and cleared by unreviewed", () => {
    let list = withVerdict([], "nn", "elastic_gpu", "nuisance");
    list = withVerdict(list, "nn", "elastic_gpu", "regression");
    expect(verdictsByKey(list)).toEqual(
      new Map([["nn|elastic_gpu", "regression"]])
    );
    expect(withVerdict(list, "nn", "elastic_gpu", "unreviewed")).toEqual([]);
  });
});

describe("lines", () => {
  test("the repeat name follows its settings", () => {
    expect(repeatName({ count: 2, span: 7 })).toBe("Fires twice a week");
    expect(repeatName({ count: 3, span: 14 })).toBe("Fires 3 times in 14 days");
  });

  test("validation: not validated under 28 settled days", () => {
    expect(
      validationText({
        settledDays: 18,
        needed: 28,
        label: "replay fit · not validated",
      })
    ).toBe("replay fit · not validated (18 of 28 settled days)");
    expect(
      validationText({ settledDays: 30, needed: 28, label: "replay fit" })
    ).toBe("replay fit (30 settled days)");
  });

  test("the breaker's statistic and where it would trip", () => {
    const b: Breaker = {
      perDay: [],
      max: 6,
      maxDay: "2026-11-18",
      eligible: 50,
      threshold: 5,
      trips: ["2026-11-18"],
    };
    expect(breakerText(b)).toBe(
      "most openings on one day 6 (Nov 18) · holds posting at ≥ 5 (max(3, 10% of 50 series)) · would trip on Nov 18"
    );
    expect(breakerText({ ...b, max: 0, maxDay: null, trips: [] })).toBe(
      "no opening · holds posting at ≥ 5 (max(3, 10% of 50 series)) · would not trip"
    );
  });

  test("signed percents: n/a from a zero baseline", () => {
    expect(signedPct(0.256)).toBe("+26%");
    expect(signedPct(-0.2)).toBe("−20%");
    expect(signedPct(null)).toBe("n/a");
  });
});

describe("a series made to flap", () => {
  const verdicts = new Map([[FLAP, "nuisance" as const]]);
  const adv = advise(prep, P, {
    injections: flapping,
    whatIfs: true,
    verdicts,
  });
  const rows = noiseRows(adv);
  const row = rows.find((r) => r.key === FLAP)!;

  test("the default replay fires twice a week nowhere; the scenario does", () => {
    expect(advise(prep, P, { fleet: false }).flagged).toEqual([]);
    expect(adv.flagged).toContain(FLAP);
    expect(row.flagged).toBe(true);
    expect(repeatLine(row.repeat)).toMatch(
      /^Fires twice a week \(\d Issues, [A-Z][a-z]{2} \d+ – /
    );
  });

  test("its row: episodes, the latest opening and a summary", () => {
    expect(row.episodes.length).toBeGreaterThanOrEqual(2);
    const last = row.repeat.episodes[row.repeat.episodes.length - 1];
    expect(row.event).toEqual({
      type: last.rule === "surge" ? "surge" : "open",
      i: last.i0,
      day: last.day0,
    });
    expect(row.summary).toMatch(/^\d Issues \(\d sustained · \d surge\)/);
    expect(row.verdict).toBe("nuisance");
  });

  test("nuisance: ranked experiments, the best suggested, none weaker", () => {
    expect(row.experiments.length).toBeGreaterThan(0);
    const suggested = row.experiments.filter((e) => e.suggested);
    expect(suggested.length).toBeLessThanOrEqual(1);
    for (const e of suggested) {
      expect(e.valid).toBe(true);
      expect(e.flagged).toBe(false);
    }
  });

  test("the fleet table: the current settings first, then the candidates", () => {
    const cells = fleetCells(adv);
    expect(cells[0]).toMatchObject({ id: null, label: "Current settings" });
    expect(cells[0].flagged).toBe(adv.flagged.length);
    expect(cells.slice(1).every((c) => c.id !== null && c.params)).toBe(true);
    expect(cells.filter((c) => c.suggested).length).toBeLessThanOrEqual(1);
  });

  test("the evidence line: rates, the top labels and the shape", () => {
    const wc = whatChanged(adv.R, prep, FLAP, row.event!, { top: 3 });
    const line = evidenceLine(wc)!;
    expect(line.rates).toMatch(/^h\/day [+−]\d+% · pushes\/day [+−]\d+%$/);
    expect(line.top.length).toBeLessThanOrEqual(3);
    expect(line.top.every((t) => t.id !== "Other")).toBe(true);
    expect(["step", "spike", "ramp", "mixed", "unknown", "pending"]).toContain(
      line.shape
    );
    expect(evidenceLine(null)).toBeNull();
  });
});
