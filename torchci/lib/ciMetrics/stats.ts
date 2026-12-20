import { Series } from "lib/ciMetrics/scale";

export const STATS = ["avg", "p50", "p90", "p95", "p99", "p100"] as const;
export type Stat = (typeof STATS)[number];

export const STAT_LEVEL: Record<Exclude<Stat, "avg">, number> = {
  p50: 0.5,
  p90: 0.9,
  p95: 0.95,
  p99: 0.99,
  p100: 1,
};

// ClickHouse quantileExact(level): element at floor(Float32(level) * count)
// (last element at level 1). Narrowing via Math.fround matches ClickHouse's
// Float32 parameter where level * count is whole (e.g. 0.95 * 20).
export function quantileExact(sorted: number[], level: number): number | null {
  if (!sorted.length) return null;
  const at =
    level < 1
      ? Math.floor(Math.fround(level) * sorted.length)
      : sorted.length - 1;
  return sorted[Math.min(sorted.length - 1, at)];
}

export function mean(values: number[]): number | null {
  if (!values.length) return null;
  return values.reduce((sum, value) => sum + value, 0) / values.length;
}

// ClickHouse round() on Float: round half to even (16.5 -> 16, 17.5 -> 18).
export function roundHalfEven(value: number): number {
  const floor = Math.floor(value);
  const rest = value - floor;
  if (rest < 0.5) return floor;
  if (rest > 0.5) return floor + 1;
  return floor % 2 === 0 ? floor : floor + 1;
}

// Trailing weighted mean over up to `steps` buckets (shorter at the start).
// Returns null for any point whose total weight is below `least`.
export function trendOf(
  series: Series,
  weights: number[] | null,
  steps: number,
  least: number = 0
): Series {
  return series.map((_, i) => {
    let sum = 0;
    let weight = 0;
    for (let j = Math.max(0, i - steps + 1); j <= i; j++) {
      const value = series[j];
      const by = weights ? weights[j] : 1;
      if (value === null || value === undefined || !by) continue;
      sum += value * by;
      weight += by;
    }
    return weight && weight >= least ? sum / weight : null;
  });
}
