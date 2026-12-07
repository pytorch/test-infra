// The Issue previews' words (lib/tests/cost/backpressure/preview.ts) on the
// golden fixture (./fixture.ts, defaults: functorch GPU sustained 11-25,
// inductor GPU surge 11-18, clustered CPU surge 11-17 replaced by its
// sustained Issue 11-19): who gets a preview, where it would route, the
// opening a tab shows, the runner labels that changed (adding up to the
// series' change), and the sustained and surge previews from the event's
// own values; plus the figures compared to the decimals that tell them
// apart (format.ts) and the chart's label placement (chart.ts).
import { laneRows, placeLabel } from "lib/tests/cost/backpressure/chart";
import { prepare } from "lib/tests/cost/backpressure/data";
import { DEFAULT_PARAMS, run } from "lib/tests/cost/backpressure/engine";
import {
  compareText,
  decimalsApart,
  riseText,
} from "lib/tests/cost/backpressure/format";
import {
  canPreview,
  labelChanges,
  previewEvent,
  routingText,
  surgePreview,
  sustainedPreview,
} from "lib/tests/cost/backpressure/preview";
import type {
  Capacity,
  RunResult,
  SeriesResult,
} from "lib/tests/cost/backpressure/types";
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
const text = (tokens: { text: string }[]) => tokens.map((t) => t.text).join("");
const span = (a: number, b: number) =>
  Array.from({ length: b - a + 1 }, (_, k) => a + k);

describe("who gets a preview and where it routes", () => {
  test("eligible series only", () => {
    expect(canPreview(series(R, "functorch|elastic_gpu"))).toBe(true);
    expect(canPreview(series(R, "clustered|elastic_cpu"))).toBe(true);
    expect(canPreview(series(R, "meta tensors|elastic_cpu"))).toBe(false);
    expect(canPreview(R.series.find((s) => s.role === "unattributed")!)).toBe(
      false
    );
  });

  test("a label for the owner; Dev Infra for the long tail and C++ owners", () => {
    expect(text(routingText("functorch"))).toBe(
      "Would route to a label for functorch."
    );
    expect(text(routingText("clustered"))).toBe(
      "Would route to Dev Infra: the clustered long tail has no single owner."
    );
    expect(text(routingText("cpp"))).toBe(
      "Would route to Dev Infra: C++ owners (cpp) have no label."
    );
    for (const name of ["functorch", "cpp", "clustered"])
      expect(text(routingText(name))).not.toContain("@");
  });
});

describe("the opening a tab shows", () => {
  const clu = series(R, "clustered|elastic_cpu");
  test("the one clicked, else the nearest of the tab's rule", () => {
    expect(
      previewEvent(clu, "surge", { type: "surge", day: "2026-11-17" })?.day
    ).toBe("2026-11-17");
    expect(
      previewEvent(clu, "sustained", { type: "surge", day: "2026-11-17" })?.day
    ).toBe("2026-11-19");
    expect(
      previewEvent(series(R, "functorch|elastic_gpu"), "surge", {
        type: "open",
        day: "2026-11-25",
      })
    ).toBeNull();
  });
});

describe("runner labels that changed", () => {
  test("pooled over each set's pushes: the parts add up to the series' values", () => {
    const f = series(R, "functorch|elastic_gpu");
    const e = f.events.find((x) => x.type === "open")!;
    const base = span(R.bw0, R.bw1);
    const now = span(e.i - 4, e.i);
    const changes = labelChanges(prep, R, f, base, now);
    expect(changes.map((c) => c.label)).toEqual(["elastic-gpu-runners"]);
    expect(changes[0].base).toBeCloseTo(f.B, 9);
    expect(changes[0].now).toBeCloseTo(e.v!, 9);
  });

  test("no pushes on either side: none", () => {
    const f = series(R, "functorch|elastic_gpu");
    expect(
      labelChanges(prep, { ...R, pushes: R.pushes.map(() => 0) }, f, [1], [2])
    ).toEqual([]);
  });
});

describe("the previews", () => {
  test("sustained: the event's own values, the rule in force, what closes it", () => {
    const f = series(R, "functorch|elastic_gpu");
    const e = f.events.find((x) => x.type === "open")!;
    const p = sustainedPreview(prep, R, f, e, false);
    expect(p.kind).toBe("sustained");
    expect(p.title).toMatch(
      /^\[CI cost\] functorch: elastic GPU runner-hours per commit up 0\.\d\d h \(\+\d+(\.\d)?%\) on its baseline$/
    );
    expect(p.open).toBe(true);
    expect(p.state).toBe("Open since Wed Nov 25 · still open on Dec 4");
    expect(p.tags).toEqual(["ci-cost", "sustained"]);
    expect(p.lead).toContain("over Nov 21 – 25 exceeded the open line");
    expect(p.rows.map((r) => [r.label, r.value])).toEqual([
      ["Baseline B", "1.10"],
      ["5-day pooled · Nov 21 – 25", "1.38"],
      ["Opens above · B + max(25% × B, floor)", "1.37"],
      ["Allowed rise A", "0.27"],
      ["Closes below · B + 80% of the rise", "1.32"],
    ]);
    expect(p.rows[1].note).toBe("264 h ÷ 191 pushes");
    expect(p.rule).toBe(
      "5-day pooled h/commit > B + max(25% × B, 0.25 h GPU floor) · closes below B + 80% of the rise"
    );
    expect(p.baseline).toBe(
      "Baseline Nov 9 – 15, 2026 (frozen) · owners ≥ 0.50 h/commit tracked"
    );
    expect(p.closes[0]).toContain("falls below 1.32 h/commit");
  });

  test("sustained: a closed Issue says when and why", () => {
    const clu = series(R, "clustered|elastic_cpu");
    const e = clu.events.find((x) => x.type === "open")!;
    const p = sustainedPreview(prep, R, clu, e, true);
    expect(p.open).toBe(false);
    expect(p.state).toMatch(
      /^Opened Thu Nov 19 · closed Tue Nov 24: 5-day [\d.]+ < [\d.]+$/
    );
    expect(p.tags).toContain("what-if");
  });

  test("sustained: k of n in the lead and the rule", () => {
    const S = run(prep, { ...DEFAULT_PARAMS, k: 2, n: 3 });
    const f = series(S, "functorch|elastic_gpu");
    const e = f.events.find((x) => x.type === "open")!;
    expect(e.day).toBe("2026-11-26");
    const p = sustainedPreview(prep, S, f, e, false);
    expect(p.lead).toMatch(/, on 2 of the last 3 checks\.$/);
    expect(p.rule).toContain("on 2 of 3 checks");
  });

  test("surge: the checked weekdays against the reference, replaced by the sustained Issue", () => {
    const clu = series(R, "clustered|elastic_cpu");
    const e = clu.events.find((x) => x.type === "surge")!;
    const p = surgePreview(prep, R, clu, e, false);
    expect(p.title).toMatch(
      /^\[CI cost surge\] clustered long tail: elastic CPU runner-hours per commit jumped \+0\.\d\d h over the last 2 weekdays$/
    );
    expect(p.open).toBe(false);
    expect(p.state).toMatch(
      /^Opened Tue Nov 17 · replaced by the sustained Issue Thu Nov 19/
    );
    expect(p.rows[0].label).toBe("7-day reference · Nov 9 – 15");
    expect(p.rows[1].label).toBe("Last 2 weekdays · Mon Nov 16, Tue Nov 17");
    expect(p.changeHeads).toEqual([
      "reference Nov 9 – 15",
      "Mon Nov 16, Tue Nov 17",
    ]);
    expect(p.closes[0]).toBe(
      "No automatic close: a sustained Issue opening for this series replaces it."
    );
  });

  test("surge: still open, with later breaches that add none", () => {
    const ind = series(R, "inductor|elastic_gpu");
    const e = ind.events.find((x) => x.type === "surge")!;
    const p = surgePreview(prep, R, ind, e, false);
    expect(p.open).toBe(true);
    expect(p.state).toMatch(/^Open since Wed Nov 18 · no automatic close/);
    expect(p.rows.find((r) => r.label === "Rise")?.value).toBe("+1.54");
  });
});

describe("figures compared", () => {
  test("two decimals, or as many as tell them apart", () => {
    expect(decimalsApart(1.3812, 1.3701)).toBe(2);
    expect(decimalsApart(1.2203, 1.2201)).toBe(4);
    expect(decimalsApart(1, 1)).toBe(2);
    expect(decimalsApart(NaN, 1)).toBe(2);
    expect(compareText(1.2203, 1.2201)).toEqual(["1.2203", "1.2201"]);
    expect(compareText(0.8504, 0.8496)).toEqual(["0.8504", "0.8496"]);
    expect(riseText(1.5432, 1.4701)).toBe("+1.54 > 1.47");
    expect(riseText(-0.1, 0.25)).toBe("-0.10 > 0.25");
  });
});

describe("label placement", () => {
  test("the lane: after the mark, before it near the edge, a second row when they'd touch", () => {
    const placed = laneRows(
      [
        { x: 100, w: 200 },
        { x: 150, w: 100 },
        { x: 950, w: 200 },
      ],
      1000
    );
    expect(placed[0]).toEqual({ row: 0, anchor: "start", tx: 108 });
    expect(placed[1].row).toBe(1);
    expect(placed[2]).toEqual({ row: 0, anchor: "end", tx: 942 });
  });

  test("in the plot: the first spot inside that crosses no rule to avoid", () => {
    const spots = [
      { x: 300, anchor: "end" as const },
      { x: 400, anchor: "start" as const },
    ];
    expect(placeLabel(spots, 150, [200], 0, 1000)).toEqual(spots[1]);
    expect(placeLabel(spots, 150, [], 0, 1000)).toEqual(spots[0]);
    expect(placeLabel(spots, 350, [], 0, 1000)).toEqual(spots[1]);
  });
});
