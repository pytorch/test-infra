// SVG paths in an `n` x 100 viewBox (one unit per bucket, stretched to fit).
// Points sit at bucket centers (i + 0.5) to align with columns; each run
// extends half a bucket past its ends so continuous lines span edge to edge.

import { PlotScale, Series } from "lib/ciMetrics/scale";

// Y coordinate in [0, 100] from the top of the box.
export function yOf(scale: PlotScale, value: number): number {
  return 100 - ((value - scale.floor) / (scale.top - scale.floor)) * 100;
}

interface LinePaths {
  // `points` holds isolated single-bucket values between gaps.
  line: string;
  area: string;
  points: string;
}

interface LineOptions {
  // Hold each bucket's level across its width, then step vertically.
  step?: boolean;
  // Connect straight across null gaps instead of breaking the line.
  bridge?: boolean;
}

export function linePaths(
  series: Series,
  scale: PlotScale,
  { step = false, bridge = false }: LineOptions = {}
): LinePaths {
  let line = "";
  let area = "";
  let points = "";
  let run: [number, string][] = [];
  const flush = () => {
    if (!run.length) return;
    if (step) {
      const from = run[0][0] - 0.5;
      let d = `M${from} ${run[0][1]}`;
      run.forEach((point, k) => {
        d += `H${point[0] + 0.5}`;
        if (k + 1 < run.length) d += `V${run[k + 1][1]}`;
      });
      line += d;
      area += `${d}V100H${from}Z`;
    } else if (run.length === 1) {
      points += `M${run[0][0]} ${run[0][1]}h0`;
    } else {
      const first = run[0];
      const last = run[run.length - 1];
      const from = first[0] - 0.5;
      const through = run.map((p) => `${p[0]} ${p[1]}`).join("L");
      const d = `M${from} ${first[1]}L${through}L${last[0] + 0.5} ${last[1]}`;
      line += d;
      area += `${d}V100H${from}Z`;
    }
    run = [];
  };
  series.forEach((value, i) => {
    if (value === null || value === undefined) {
      if (!bridge) flush();
    } else {
      run.push([i + 0.5, yOf(scale, value).toFixed(2)]);
    }
  });
  flush();
  return { line, area, points };
}

// Stacked shares, ordered from the baseline up. Keep each band's upper
// edge for its stroke and trace its lower edge backwards to close the fill.
// Empty buckets break the stack; an isolated bucket gets its full width.
export function sharePaths(parts: number[][], totals: number[]) {
  const reached = totals.map(() => 0);
  return parts.map((counts) => {
    let area = "";
    let edge = "";
    const dots: Series = totals.map(() => null);
    const upper: string[] = [];
    const lower: string[] = [];
    totals.forEach((total, i) => {
      if (!total) return;
      const below = reached[i];
      const above = below + counts[i];
      reached[i] = above;
      const y = (count: number) => (100 * (total - count)) / total;
      // Mark only visible interior boundaries, once per boundary.
      if (counts[i] && above < total) dots[i] = y(above);

      const point = (x: number, move: boolean) => {
        const top = `${x} ${y(above).toFixed(2)}`;
        upper.push(top);
        lower.push(`${x} ${y(below).toFixed(2)}`);
        edge += (move ? "M" : "L") + top;
      };
      if (!totals[i - 1]) point(i, true);
      // Skip strokes lying flat on the baseline (nothing in the band).
      point(i + 0.5, !above && !reached[i - 1]);
      if (!totals[i + 1]) {
        point(i + 1, !above);
        area += `M${upper.join("L")}L${lower.reverse().join("L")}Z`;
        upper.length = lower.length = 0;
      }
    });
    return { area, edge, dots };
  });
}

interface Band {
  level: "in" | "near" | "over";
  top: number;
  bottom: number;
}

// Clip bands (top-down in box units) for over/near/in; overshoot [-40, 140]
// keeps strokes on the plot edges from clipping.
export function bandsOf(split: number, nearAt: number | null): Band[] {
  if (nearAt === null) {
    return [
      { level: "in", top: split, bottom: 140 },
      { level: "over", top: -40, bottom: split },
    ];
  }
  return [
    { level: "in", top: nearAt, bottom: Math.max(140, nearAt + 1) },
    { level: "near", top: split, bottom: Math.max(split, nearAt) },
    { level: "over", top: -40, bottom: split },
  ];
}
