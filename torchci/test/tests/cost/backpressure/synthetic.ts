// Small /trend-shaped answers for the backpressure tests: a few owners on a
// few runner labels, day by day, with pushes to main.
import { addDays, type Day } from "lib/api/tests/cost/contracts";
import { type CostTrend, CostTrendSchema } from "lib/api/tests/cost/types";
import type { Capacity } from "lib/tests/cost/backpressure/types";

export interface Line {
  owner: string;
  label: string;
  hours: readonly number[] | ((_day: Day, _i: number) => number);
}

export interface Spec {
  start: Day; // the first day with data
  days: number;
  pushes: number | readonly number[];
  lines: readonly Line[];
  filling?: number; // trailing days still filling
}

export function dayList(start: Day, n: number): Day[] {
  return Array.from({ length: n }, (_, i) => addDays(start, i));
}

export function trendOf(spec: Spec): CostTrend {
  const total = spec.days + (spec.filling ?? 0);
  const days = dayList(spec.start, total);
  const owners = [...new Set(spec.lines.map((l) => l.owner))];
  const labels = [...new Set(spec.lines.map((l) => l.label))];
  const cells: [number, number, number, number, number][] = [];
  days.forEach((day, p) => {
    for (const line of spec.lines) {
      const h =
        typeof line.hours === "function"
          ? line.hours(day, p)
          : line.hours[p] ?? 0;
      if (h > 0)
        cells.push([
          p,
          owners.indexOf(line.owner),
          labels.indexOf(line.label),
          h,
          h,
        ]);
    }
  });
  cells.sort((a, b) => a[0] - b[0] || a[1] - b[1] || a[2] - b[2]);
  const pushes = days.map((_, i) =>
    typeof spec.pushes === "number" ? spec.pushes : spec.pushes[i] ?? 0
  );
  return CostTrendSchema.parse({
    repo: "pytorch/pytorch",
    rollup: "day",
    workflows: [],
    start: spec.start,
    end: addDays(spec.start, total),
    periods: days,
    owners,
    labels,
    cells,
    daily: {
      start: spec.start,
      days,
      filling: days.slice(spec.days),
      pushes,
      cells: [],
    },
    query_duration_ms: 0,
  });
}

// Test labels: "cpu*" elastic CPU, "gpu*" elastic GPU; anything else is
// looked up as usual.
export function testCapacity(fallback: (_l: string) => Capacity) {
  return (label: string): Capacity =>
    label.startsWith("cpu")
      ? { bucket: "elastic_cpu", source: "osdc", reason: "test" }
      : label.startsWith("gpu")
      ? { bucket: "elastic_gpu", source: "osdc", reason: "test" }
      : fallback(label);
}
