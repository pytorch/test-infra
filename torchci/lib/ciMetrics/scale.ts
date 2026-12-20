import { MetricUnit } from "lib/ciMetrics/format";

export type Series = (number | null)[];

// Status against a limit; "" where there is no limit or no value.
export type Level = "over" | "near" | "in" | "";

// Default yellow threshold: three quarters of the limit (see metrics.ts).
const NEAR = 0.75;

export function nearOf(limit: number | null): number | null {
  return limit === null ? null : NEAR * limit;
}

export function levelAt(
  value: number | null | undefined,
  limit: number | null | undefined,
  near: number | null | undefined = nearOf(limit ?? null)
): Level {
  if (limit === null || limit === undefined) return "";
  if (value === null || value === undefined) return "";
  if (value >= limit) return "over";
  return near !== null && near !== undefined && value >= near ? "near" : "in";
}

// Gridline steps; time lists end on whole days so doubling past the table
// stays on whole days.
const NICE: Record<MetricUnit, number[]> = {
  pct: [1, 2, 5, 10, 20, 25, 50],
  count: [1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000, 10000],
  h: [1 / 6, 0.25, 0.5, 1, 2, 4, 6, 12, 24, 48, 96],
  min: [1, 2, 5, 10, 15, 30, 60, 120, 240, 360, 720, 1440],
  s: [300, 600, 900, 1800, 3600, 7200, 14400, 21600, 43200, 86400],
};

// Round steps up to the first needing <= `most` gridlines. Beyond NICE,
// counts grow by 1/2/5 and times double.
function stepsTo(max: number, unit: MetricUnit, most: number): number[] {
  const found = NICE[unit].findIndex((step) => max / step <= most);
  if (found >= 0) return NICE[unit].slice(0, found + 1);
  const steps = [...NICE[unit]];
  const grow = unit === "count" ? [2, 2.5, 2] : [2];
  for (let k = 0; max / steps[steps.length - 1] > most; k++) {
    steps.push(steps[steps.length - 1] * grow[k % grow.length]);
  }
  return steps;
}

function niceStep(max: number, unit: MetricUnit, most = 4): number {
  const steps = stepsTo(max, unit, most);
  return steps[steps.length - 1];
}

export interface PlotScale {
  floor: number;
  top: number;
  // Drawn limit, or null if absent or far enough above to flatten the series.
  limit: number | null;
}

interface ScaleOptions {
  // Zoom around the series rather than anchoring the floor at 0.
  float?: boolean;
  limit?: number | null;
}

export function scaleOf(values: Series, options: ScaleOptions = {}): PlotScale {
  const drawn = values.filter(
    (value): value is number => value !== null && value !== undefined
  );
  let top = drawn.length ? Math.max(...drawn) : 1;
  let floor = 0;
  if (options.float && drawn.length) {
    const low = Math.min(...drawn);
    const pad = Math.max((top - low) * 0.25, top * 0.02, 1);
    floor = Math.max(0, low - pad);
    top += pad * 0.4;
  }
  const limit = options.limit ?? null;
  // A limit is drawn where reaching it does not press the series flat.
  const showLimit =
    limit !== null && limit <= Math.max(top, 1e-9) * 2.2 && limit > floor;
  if (showLimit) top = Math.max(top, limit * 1.12);
  if (!options.float) top = top <= 0 ? 1 : top * 1.1;
  return { floor, top, limit: showLimit ? limit : null };
}

// Scale for dot plots: covers p98, figure, and limit. Reaches the max dot
// if within 1.5x of that base; longer outliers sit on the top edge.
export function dotsScale(
  sorted: number[],
  figure: number | null,
  limit: number | null
): PlotScale {
  const longest = sorted.length ? sorted[sorted.length - 1] : 1;
  const p98 = sorted.length
    ? sorted[Math.min(sorted.length - 1, Math.floor(0.98 * sorted.length))]
    : 1;
  const base = Math.max(p98, figure ?? 0, limit ?? 0, 1e-9);
  return {
    floor: 0,
    top: longest <= base * 1.5 ? Math.max(longest, base) * 1.1 : base * 1.2,
    limit,
  };
}

// Gridlines: at most 4 steps, stepping finer if needed for at least 3 lines.
export function gridOf(scale: PlotScale, unit: MetricUnit): number[] {
  const linesOf = (step: number) => {
    const out: number[] = [];
    for (
      let value = Math.ceil(scale.floor / step - 1e-9) * step;
      value <= scale.top + 1e-9;
      value += step
    ) {
      out.push(value + 0);
    }
    return out;
  };
  const steps = stepsTo(scale.top - scale.floor, unit, 4);
  let lines = linesOf(steps[steps.length - 1]);
  for (let finer = steps.length - 2; lines.length < 3 && finer >= 0; finer--) {
    lines = linesOf(steps[finer]);
  }
  return lines;
}

export function gridFromZero(
  top: number,
  unit: MetricUnit,
  most = 4
): number[] {
  const step = niceStep(top, unit, most);
  const lines: number[] = [];
  for (let value = 0; value <= top + 1e-9; value += step) lines.push(value);
  return lines;
}

// Position on scale from floor, in percent.
export function scaleAt(scale: PlotScale, value: number): number {
  return ((value - scale.floor) / (scale.top - scale.floor)) * 100;
}
