// The two hours splits compared (lib/tests/cost/backpressure/compare.ts):
// the golden replay on occupancy against the same days as the test-time
// share might split them (./fixture.ts shareTrend): each split's counts as
// the alert history counts them, a row per series with an Issue under
// either split, rows that differ first, and the series tracked under one
// split only.
import { historyNote } from "components/tests/cost/backpressure/AlertHistory";
import {
  compareSplits,
  countsText,
  NOT_TRACKED,
  openingsText,
  otherSplit,
  trackedNote,
} from "lib/tests/cost/backpressure/compare";
import { prepare } from "lib/tests/cost/backpressure/data";
import { DEFAULT_PARAMS, run } from "lib/tests/cost/backpressure/engine";
import type { SimEvent } from "lib/tests/cost/backpressure/types";
import { openingSplit } from "lib/tests/cost/backpressure/view";
import { FETCHED_AT, goldenTrend, shareTrend } from "./fixture";

// Runner labels the capacity map puts in elastic CPU and elastic GPU.
const LABELS = ["mt-l-x86iavx512-16-128", "mt-l-x86aavx2-11-41-l4"];
const occupancy = run(
  prepare(goldenTrend(LABELS), { now: FETCHED_AT }),
  DEFAULT_PARAMS
);
const share = run(
  prepare(shareTrend(LABELS), { now: FETCHED_AT }),
  DEFAULT_PARAMS
);
const compared = compareSplits({ occupancy, test_ratio: share });

const ev = (type: SimEvent["type"], day: string, why?: SimEvent["why"]) =>
  ({ type, day, i: 0, synthetic: false, provisional: false, why } as SimEvent);

describe("the splits compared", () => {
  test("the other split", () => {
    expect(otherSplit("occupancy")).toBe("test_ratio");
    expect(otherSplit("test_ratio")).toBe("occupancy");
  });

  test("each split's counts are the alert history's", () => {
    expect(compared.counts).toEqual({
      occupancy: { sustained: 3, surge: 2, series: 50 },
      test_ratio: { sustained: 2, surge: 2, series: 50 },
    });
    expect(countsText(compared.counts.occupancy)).toBe(
      "3 sustained · 2 surge Issues · 50 series"
    );
    for (const R of [occupancy, share]) {
      const all = () => false;
      const splits = {
        sustained: openingSplit(R, "sustained", all),
        surge: openingSplit(R, "surge", all),
      };
      const c = compareSplits({ occupancy: R, test_ratio: R }).counts.occupancy;
      expect(historyNote(R, splits)).toContain(countsText(c));
      expect([c.sustained, c.surge, c.series]).toEqual([
        R.summary.sustained.all,
        R.summary.surge.all,
        R.summary.seriesEvaluated,
      ]);
    }
  });

  test("a row per series with an Issue under either split, those that differ first", () => {
    expect(
      compared.rows.map((r) => [
        r.key,
        r.cells.occupancy.text,
        r.cells.test_ratio.text,
        r.differs,
      ])
    ).toEqual([
      [
        "clustered|elastic_cpu",
        "Surge Nov 17 → Sustained Nov 19, closed Nov 24",
        "Surge Nov 19",
        true,
      ],
      ["meta tensors|elastic_cpu", NOT_TRACKED, "Sustained Nov 17", true],
      ["functorch|elastic_gpu", "Sustained Nov 25", "—", true],
      ["inductor|elastic_gpu", "Surge Nov 18", "Surge Nov 18", false],
      ["nn|elastic_gpu", "Sustained Nov 28", "Sustained Nov 28", false],
    ]);
    // Each row's first opening under either split orders it.
    expect(compared.rows.map((r) => r.first)).toEqual([
      "2026-11-17",
      "2026-11-17",
      "2026-11-25",
      "2026-11-18",
      "2026-11-28",
    ]);
  });

  test("a series tracked under one split only is marked; the counts say how many", () => {
    const meta = compared.rows.find(
      (r) => r.key === "meta tensors|elastic_cpu"
    )!;
    expect(meta.only).toBe("test_ratio");
    expect(meta.cells.occupancy).toEqual({ tracked: false, text: NOT_TRACKED });
    expect(meta.rec.name).toBe("meta tensors");
    expect(compared.rows.filter((r) => r.only !== null)).toEqual([meta]);
    // scatter & gather ops falls under the cutoff on the test-time share;
    // meta tensors rises over it: two series each (CPU and GPU).
    expect(compared.trackedOnly).toEqual({ occupancy: 2, test_ratio: 2 });
    expect(trackedNote(compared)).toBe(
      "Series tracked under only one split are marked “not tracked” under the other (the cutoff applies to each split's own hours): 2 under occupancy only, 2 under test-time share only."
    );
    // Tracked under one split only, without an Issue: no row is marked.
    const quiet = {
      ...compared,
      rows: compared.rows.filter((r) => r.only === null),
      trackedOnly: { occupancy: 2, test_ratio: 0 },
    };
    expect(trackedNote(quiet)).toBe(
      "Series tracked under only one split (the cutoff applies to each split's own hours): 2 under occupancy only, none with an Issue."
    );
  });

  test("the same replay twice differs nowhere", () => {
    const same = compareSplits({ occupancy, test_ratio: occupancy });
    expect(same.rows.map((r) => r.key)).toEqual([
      "clustered|elastic_cpu",
      "inductor|elastic_gpu",
      "functorch|elastic_gpu",
      "nn|elastic_gpu",
    ]);
    expect(same.rows.every((r) => !r.differs && r.only === null)).toBe(true);
    expect(same.trackedOnly).toEqual({ occupancy: 0, test_ratio: 0 });
    expect(trackedNote(same)).toBeNull();
  });

  test("a series' Issues in words", () => {
    expect(openingsText({ events: [] })).toBe("—");
    // Breaches while an Issue is open add nothing.
    expect(
      openingsText({
        events: [
          ev("surge", "2026-11-18"),
          ev("surge_update", "2026-11-19"),
          ev("open", "2026-11-20"),
          ev("surge_close", "2026-11-20", "superseded by sustained Issue"),
          ev("surge_covered", "2026-11-23"),
          ev("close", "2026-11-25", "recovered"),
          ev("surge", "2026-12-01"),
        ],
      })
    ).toBe("Surge Nov 18 → Sustained Nov 20, closed Nov 25 · Surge Dec 1");
    expect(
      openingsText({
        events: [
          ev("open", "2026-11-20"),
          ev("close", "2026-11-24", "recovered"),
          ev("surge", "2026-11-27"),
          ev("surge_close", "2026-12-01", "reviewed (scenario)"),
        ],
      })
    ).toBe("Sustained Nov 20, closed Nov 24 · Surge Nov 27, closed Dec 1");
  });
});
