// The golden fixture as a /trend answer: capacity_days.json (the push:main
// runner-hours of every owner on elastic CPU and elastic GPU runners per
// day, 2026-10-29..12-04, unrounded, summed per bucket) rebuilt with one
// runner label per bucket, plus a filling day (12-05) whose hours would
// open everything and must be left out. The labels default to two test
// names; the page test passes real labels the capacity map puts in each
// bucket. FETCHED_AT is when the answer was fetched (end 2026-12-06): days
// from 12-03 were still provisional.
import { type CostTrend, CostTrendSchema } from "lib/api/tests/cost/types";
import type { TrendSplit } from "lib/api/tests/cost/windows";
import FIXTURE from "./capacity_days.json";
import SPLITS from "./capacity_splits.json";
import { dayList } from "./synthetic";

export const LABELS = ["elastic-cpu-runners", "elastic-gpu-runners"];
export const FILLING = "2026-12-05";
export const FETCHED_AT = Date.parse("2026-12-06T03:26:00Z");
export { FIXTURE };

export function goldenTrend(labels: readonly string[] = LABELS): CostTrend {
  const start = "2026-10-27"; // periods start before the first day with data
  const periods = dayList(start, 40);
  const cells: number[][] = [];
  for (const [owner, bucket, hours] of FIXTURE.rows as [
    number,
    number,
    number[]
  ][])
    hours.forEach((h, j) => {
      if (h > 0)
        cells.push([periods.indexOf(FIXTURE.days[j]), owner, bucket, h, h]);
    });
  // A day still filling, with hours that would open everything.
  cells.push([periods.indexOf(FILLING), 0, 0, 1e5, 1e5]);
  cells.sort((a, b) => a[0] - b[0] || a[1] - b[1] || a[2] - b[2]);
  return CostTrendSchema.parse({
    repo: "pytorch/pytorch",
    rollup: "day",
    workflows: [],
    start,
    end: FIXTURE.end,
    periods,
    owners: FIXTURE.owners,
    labels: [...labels],
    cells,
    daily: {
      start: "2026-01-01",
      days: [...FIXTURE.days, FILLING],
      filling: [FILLING],
      pushes: [...FIXTURE.pushes, 35],
      cells: [],
    },
    query_duration_ms: 0,
  });
}

// The golden answer as the test-time share might split it: each day and
// runner label keeps its hours, some moving between owners. From Nov 20
// functorch gives 15% of its hours to unattributed:no_owner; scatter &
// gather ops gives 20% to core_tests (under the cutoff, no longer
// tracked); meta tensors takes twice its hours from core_tests (over the
// cutoff, tracked).
export function shareTrend(labels: readonly string[] = LABELS): CostTrend {
  const t = goldenTrend(labels);
  const o = (name: string) => t.owners.indexOf(name);
  const byKey = new Map<string, Map<number, [number, number]>>();
  for (const [p, owner, label, h, m] of t.cells) {
    const key = `${p}|${label}`;
    if (!byKey.has(key)) byKey.set(key, new Map());
    byKey.get(key)!.set(owner, [h, m]);
  }
  const move = (
    cell: Map<number, [number, number]>,
    from: number,
    to: number,
    share: (_h: [number, number]) => number
  ) => {
    const f = cell.get(from);
    const g = cell.get(to) ?? [0, 0];
    if (!f) return;
    const x = Math.min(1, share(f));
    const dh = f[0] * x;
    const dm = f[1] * x;
    cell.set(from, [f[0] - dh, f[1] - dm]);
    cell.set(to, [g[0] + dh, g[1] + dm]);
  };
  for (const [key, cell] of byKey) {
    const day = t.periods[Number(key.split("|")[0])];
    if (day >= "2026-11-20")
      move(cell, o("functorch"), o("unattributed:no_owner"), () => 0.15);
    move(cell, o("scatter & gather ops"), o("core_tests"), () => 0.2);
    const meta = cell.get(o("meta tensors"));
    if (meta)
      move(
        cell,
        o("core_tests"),
        o("meta tensors"),
        (ct) => (2 * meta[1]) / ct[1]
      );
  }
  const cells: [number, number, number, number, number][] = [];
  for (const [key, cell] of byKey) {
    const [p, label] = key.split("|").map(Number);
    for (const [owner, [h, m]] of cell)
      if (h > 0) cells.push([p, owner, label, h, m]);
  }
  cells.sort((a, b) => a[0] - b[0] || a[1] - b[1] || a[2] - b[2]);
  return { ...t, split: "test_ratio", cells };
}

// Both splits of one later answer: capacity_splits.json holds the push:main
// runner-hours per owner, elastic bucket and day, 2026-10-29..12-06, of a
// pytorch/pytorch /api/tests/cost/trend?rollup=day&periods=60 answer under
// each split (end 2026-12-07, the same days and pushes), summed per bucket
// from the endpoint's hours. Rebuilt as a /trend answer per split, one
// label per bucket (LABELS by default). SPLITS_FETCHED_AT: days from 12-04
// were still provisional.
export const SPLITS_FETCHED_AT = Date.parse("2026-12-07T04:26:00Z");
export { SPLITS };

export function splitTrend(
  split: TrendSplit,
  labels: readonly string[] = LABELS
): CostTrend {
  const start = "2026-10-08";
  const periods = dayList(start, 60);
  const cells: number[][] = [];
  for (const [owner, bucket, hours] of SPLITS[split] as [
    number,
    number,
    number[]
  ][])
    hours.forEach((h, j) => {
      if (h > 0)
        cells.push([periods.indexOf(SPLITS.days[j]), owner, bucket, h, h]);
    });
  cells.sort((a, b) => a[0] - b[0] || a[1] - b[1] || a[2] - b[2]);
  return CostTrendSchema.parse({
    repo: "pytorch/pytorch",
    rollup: "day",
    workflows: [],
    split,
    start,
    end: SPLITS.end,
    periods,
    owners: SPLITS.owners,
    labels: [...labels],
    cells,
    daily: {
      start: "2026-01-01",
      days: SPLITS.days,
      filling: [],
      pushes: SPLITS.pushes,
      cells: [],
    },
    query_duration_ms: 0,
  });
}
