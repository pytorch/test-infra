// The series card's charts as pure geometry: the days shown (with the
// lookback the first pooled value needs), nice ticks over a value range,
// SVG paths that break where a value is missing, right-edge labels spread
// apart, labels placed in the lane above the plot and clear of the plot's
// marks, the input windows behind one day's pooled value, and a series
// split into its top parts.
import {
  decompose,
  isWeekday,
  surgeWindow,
  sustainedWindow,
} from "lib/tests/cost/backpressure/engine";
import { groupName } from "lib/tests/cost/backpressure/format";
import type {
  Prepared,
  RunResult,
  SeriesResult,
} from "lib/tests/cost/backpressure/types";

// ── The days shown ──
export interface Viewport {
  i0: number; // first day shown
  i1: number; // last day shown (the last evaluated)
  firstFull: number; // the first day whose whole pooled window is shown
}

// From early enough that the first pooled value drawn (the baseline's
// first day, or the evaluation start when it comes first) has its whole
// window on the screen, through the last evaluated day. The rolling values
// themselves read days before i0 (the engine's lookback).
export function viewport(
  R: Pick<RunResult, "P" | "bw0" | "ev0" | "ev1" | "days">
): Viewport {
  const first = Math.min(R.bw0, R.ev0);
  const i0 = Math.max(0, first - (R.P.win - 1));
  const i1 = Math.max(i0, Math.min(R.ev1, R.days.length - 1));
  return { i0, i1, firstFull: Math.min(i1, i0 + R.P.win - 1) };
}

// ── The y-scale ──
const tidy = (v: number) => Number(v.toPrecision(12));

// Ticks in a round step (1, 2 or 5 × 10^k, as niceTicks) from at or below
// lo to at or past hi, about `target` steps; a flat range gets some room.
export function lineTicks(lo: number, hi: number, target = 4): number[] {
  if (!Number.isFinite(lo) || !Number.isFinite(hi)) return [0, 1];
  if (hi < lo) [lo, hi] = [hi, lo];
  if (hi - lo < 1e-9) {
    const pad = Math.max(0.05, Math.abs(hi) * 0.1);
    lo = Math.max(0, lo - pad);
    hi += pad;
  }
  const rough = (hi - lo) / target;
  const power = Math.pow(10, Math.floor(Math.log10(rough)));
  const step =
    [1, 2, 5, 10].map((m) => m * power).find((s) => s >= rough) ?? 10 * power;
  const ticks = [tidy(Math.floor(lo / step + 1e-9) * step)];
  while (ticks[ticks.length - 1] < hi - 1e-9)
    ticks.push(tidy(ticks[ticks.length - 1] + step));
  return ticks;
}

// A tick as the axis writes it: as many decimals as the step needs.
export function tickText(t: number, ticks: readonly number[]): string {
  const step = ticks.length > 1 ? ticks[1] - ticks[0] : 1;
  const decimals = Math.max(0, -Math.floor(Math.log10(step) + 1e-9));
  return t.toFixed(Math.min(3, decimals));
}

// The ticks over every finite value given; from 0 when asked (a stack).
export function domainTicks(
  values: Iterable<number>,
  fromZero = false
): number[] {
  let lo = Infinity;
  let hi = -Infinity;
  for (const v of values) {
    if (!Number.isFinite(v)) continue;
    lo = Math.min(lo, v);
    hi = Math.max(hi, v);
  }
  if (hi === -Infinity) return [0, 1];
  return lineTicks(fromZero ? 0 : lo, hi);
}

function* over(
  arr: ArrayLike<number>,
  from: number,
  to: number
): Generator<number> {
  for (let i = Math.max(0, from); i <= to && i < arr.length; i++) yield arr[i];
}

// What the sustained chart draws, for its scale: the pooled line (from the
// first day with its window shown), the daily dots unless stacked, the
// baseline, and the open, recovery and floor lines from the evaluation
// start.
export function sustainedTicks(
  R: Pick<RunResult, "ev0">,
  rec: Pick<
    SeriesResult,
    "roll" | "daily" | "baseL" | "openL" | "closeL" | "floor"
  >,
  vp: Viewport,
  stacked: boolean
): number[] {
  const { i0, i1, firstFull } = vp;
  const e0 = Math.max(i0, R.ev0);
  function* values() {
    yield* over(rec.roll, firstFull, i1);
    yield* over(rec.baseL, i0, i1);
    if (!stacked) yield* over(rec.daily, i0, i1);
    for (let i = e0; i <= i1; i++) {
      yield rec.openL[i];
      yield rec.closeL[i];
      yield rec.baseL[i] + rec.floor;
    }
  }
  return domainTicks(values(), stacked);
}

// What the surge chart draws: the checked value, the reference and the
// firing line where checked, and the daily dots unless stacked.
export function surgeTicks(
  rec: Pick<SeriesResult, "sW" | "sR" | "sthr" | "daily">,
  vp: Viewport,
  stacked: boolean
): number[] {
  const { i0, i1 } = vp;
  function* values() {
    for (let i = i0; i <= i1; i++) {
      if (!stacked) yield rec.daily[i];
      if (!Number.isFinite(rec.sW[i])) continue;
      yield rec.sW[i];
      yield rec.sR[i];
      yield rec.sR[i] + rec.sthr[i];
    }
  }
  return domainTicks(values(), stacked);
}

// ── Paths ──
const f1 = (v: number) => (Math.round(v * 10) / 10).toString();

// The runs of consecutive indexes from..to where ok holds.
export function runsOf(
  from: number,
  to: number,
  ok: (_i: number) => boolean
): [number, number][] {
  const runs: [number, number][] = [];
  let start = -1;
  for (let i = from; i <= to; i++) {
    if (ok(i)) {
      if (start < 0) start = i;
    } else if (start >= 0) {
      runs.push([start, i - 1]);
      start = -1;
    }
  }
  if (start >= 0) runs.push([start, to]);
  return runs;
}

// A line through (x(i), y(v[i])) for i in from..to, broken where v is
// missing.
export function linePath(
  v: ArrayLike<number>,
  from: number,
  to: number,
  x: (_i: number) => number,
  y: (_v: number) => number
): string {
  let d = "";
  let down = false;
  for (let i = from; i <= to; i++) {
    if (!Number.isFinite(v[i])) {
      down = false;
      continue;
    }
    d += `${down ? "L" : "M"}${f1(x(i))},${f1(y(v[i]))}`;
    down = true;
  }
  return d;
}

// A step line: v[i] held across day i's slot [left(i), left(i + 1)],
// broken where v is missing.
export function stepPath(
  v: ArrayLike<number>,
  from: number,
  to: number,
  left: (_i: number) => number,
  y: (_v: number) => number
): string {
  let d = "";
  let down = false;
  for (let i = from; i <= to; i++) {
    if (!Number.isFinite(v[i])) {
      down = false;
      continue;
    }
    const yy = f1(y(v[i]));
    d += `${down ? "L" : "M"}${f1(left(i))},${yy}L${f1(left(i + 1))},${yy}`;
    down = true;
  }
  return d;
}

// The area between two lines through day centers, one closed shape per
// run where both are known.
export function areaPath(
  upper: ArrayLike<number>,
  lower: ArrayLike<number>,
  from: number,
  to: number,
  x: (_i: number) => number,
  y: (_v: number) => number
): string {
  const ok = (i: number) =>
    Number.isFinite(upper[i]) && Number.isFinite(lower[i]);
  return runsOf(from, to, ok)
    .map(([a, b]) => {
      let d = "";
      for (let i = a; i <= b; i++)
        d += `${i === a ? "M" : "L"}${f1(x(i))},${f1(y(upper[i]))}`;
      for (let i = b; i >= a; i--) d += `L${f1(x(i))},${f1(y(lower[i]))}`;
      return `${d}Z`;
    })
    .join("");
}

// The same between two step lines, each day's slot flat.
export function stepAreaPath(
  upper: ArrayLike<number>,
  lower: ArrayLike<number>,
  from: number,
  to: number,
  left: (_i: number) => number,
  y: (_v: number) => number
): string {
  const ok = (i: number) =>
    Number.isFinite(upper[i]) && Number.isFinite(lower[i]);
  return runsOf(from, to, ok)
    .map(([a, b]) => {
      let d = "";
      for (let i = a; i <= b; i++) {
        const yy = f1(y(upper[i]));
        d += `${i === a ? "M" : "L"}${f1(left(i))},${yy}L${f1(
          left(i + 1)
        )},${yy}`;
      }
      for (let i = b; i >= a; i--) {
        const yy = f1(y(lower[i]));
        d += `L${f1(left(i + 1))},${yy}L${f1(left(i))},${yy}`;
      }
      return `${d}Z`;
    })
    .join("");
}

// Dotted connectors across the short gaps (a weekend) between runs where v
// is known: from each run's last day to the next run's first.
export function gapConnectors(
  v: ArrayLike<number>,
  from: number,
  to: number,
  x: (_i: number) => number,
  y: (_v: number) => number,
  maxGap = 3
): string {
  const runs = runsOf(from, to, (i) => Number.isFinite(v[i]));
  let d = "";
  for (let r = 1; r < runs.length; r++) {
    const a = runs[r - 1][1];
    const b = runs[r][0];
    if (b - a - 1 > maxGap) continue;
    d += `M${f1(x(a))},${f1(y(v[a]))}L${f1(x(b))},${f1(y(v[b]))}`;
  }
  return d;
}

// ── Labels at the right edge ──
// Label rows for wanted ys (any order), each at least `gap` from the next,
// kept within [min, max]; the same order back.
export function spreadLabels(
  ys: readonly number[],
  gap: number,
  min: number,
  max: number
): number[] {
  const order = ys.map((y, k) => ({ y, k })).sort((a, b) => a.y - b.y);
  const out = order.map((o) => Math.min(max, Math.max(min, o.y)));
  for (let j = 1; j < out.length; j++)
    out[j] = Math.max(out[j], out[j - 1] + gap);
  const over = out.length ? out[out.length - 1] - max : 0;
  if (over > 0) {
    out[out.length - 1] -= over;
    for (let j = out.length - 2; j >= 0; j--)
      out[j] = Math.min(out[j], out[j + 1] - gap);
  }
  const back = new Array<number>(ys.length);
  order.forEach((o, j) => (back[o.k] = out[j]));
  return back;
}

// About how wide an SVG label is at `size` px.
export const textWidth = (text: string, size = 11): number =>
  text.length * size * 0.56;

// ── Labels in the lane above the plot ──
// A mark at x with a label w wide.
export interface LaneItem {
  x: number;
  w: number;
}

export interface LanePlace {
  row: number;
  anchor: "start" | "end";
  tx: number; // the text's x
}

// Each mark's label in one of `rows` rows of the lane: after its mark, or
// before it when that would run past maxX; in the first row where it clears
// the label before it, else in the row that frees up first.
export function laneRows(
  items: readonly LaneItem[],
  maxX: number,
  rows = 2,
  pad = 8,
  gap = 6
): LanePlace[] {
  const ends = new Array<number>(rows).fill(-Infinity);
  const out = new Array<LanePlace>(items.length);
  const order = items
    .map((it, k) => ({ ...it, k }))
    .sort((a, b) => a.x - b.x || a.k - b.k);
  for (const it of order) {
    const after = it.x + pad + it.w <= maxX;
    const from = after ? it.x - pad : it.x - pad - it.w;
    const to = after ? it.x + pad + it.w : it.x + pad;
    let row = ends.findIndex((e) => from >= e + gap);
    if (row < 0) row = ends.indexOf(Math.min(...ends));
    ends[row] = Math.max(ends[row], to);
    out[it.k] = {
      row,
      anchor: after ? "start" : "end",
      tx: after ? it.x + pad : it.x - pad,
    };
  }
  return out;
}

// ── A label inside the plot ──
export interface LabelSpot {
  x: number;
  anchor: "start" | "end";
}

// The first spot where a label w wide stays within lo..hi and crosses
// none of the x's to avoid (a dotted day rule); else the first that stays
// within; else the first.
export function placeLabel(
  spots: readonly LabelSpot[],
  w: number,
  avoid: readonly number[],
  lo: number,
  hi: number
): LabelSpot {
  const span = (s: LabelSpot) =>
    s.anchor === "start" ? [s.x, s.x + w] : [s.x - w, s.x];
  const inside = (s: LabelSpot) => {
    const [a, b] = span(s);
    return a >= lo && b <= hi;
  };
  const clear = (s: LabelSpot) => {
    const [a, b] = span(s);
    return avoid.every((x) => x < a - 3 || x > b + 3);
  };
  return (
    spots.find((s) => inside(s) && clear(s)) ?? spots.find(inside) ?? spots[0]
  );
}

// ── One day's pooled inputs ──
export interface SustainedReadout {
  from: number;
  to: number;
  hours: number;
  pushes: number;
  whole: boolean; // every day of the window available
  value: number; // NaN: a day not available, or no pushes in the window
}

export function sustainedReadout(
  R: Pick<RunResult, "P" | "pushes" | "available">,
  rec: Pick<SeriesResult, "hours">,
  i: number
): SustainedReadout | null {
  const w = sustainedWindow(R, rec, i);
  if (w === null) return null;
  return { ...w, value: w.whole && w.pushes > 0 ? w.hours / w.pushes : NaN };
}

export interface SurgeReadout {
  checked: number[]; // the checked days, oldest first
  ref: [number, number]; // the reference days
  hours: number; // over the checked days
  pushes: number;
  vW: number;
  vR: number;
  rise: number;
  T: number;
  fires: boolean;
}

// The surge check of day i, where the engine made one.
export function surgeReadout(
  R: Pick<RunResult, "P" | "days" | "pushes">,
  rec: Pick<SeriesResult, "hours" | "sW" | "sR" | "rise" | "sthr">,
  i: number
): SurgeReadout | null {
  if (!Number.isFinite(rec.sW[i])) return null;
  const w = surgeWindow(R.days.map(isWeekday), i, R.P);
  if (w === null) return null;
  let hours = 0;
  let pushes = 0;
  for (const j of w.checked) {
    hours += rec.hours[j];
    pushes += R.pushes[j];
  }
  return {
    checked: w.checked.slice().reverse(),
    ref: w.ref,
    hours,
    pushes,
    vW: rec.sW[i],
    vR: rec.sR[i],
    rise: rec.rise[i],
    T: rec.sthr[i],
    fires: rec.rise[i] > rec.sthr[i],
  };
}

// Why day i has no surge check.
export function surgeGap(
  R: Pick<RunResult, "P" | "days" | "ev0" | "ev1">,
  i: number
): string {
  if (i < R.ev0 || i > R.ev1) return "not evaluated";
  if (R.P.swd && !isWeekday(R.days[i])) return "weekend: not checked";
  return "insufficient history";
}

// Hours as a pooled readout writes them: "264 h", "1,204 h", "3.4 h".
export function hoursText(h: number): string {
  return h < 10
    ? `${h.toFixed(1)} h`
    : `${Math.round(h).toLocaleString("en-US")} h`;
}

// ── A series split into parts ──
export const TOP_PARTS = 5;

export interface Part {
  id: string;
  name: string;
  hours: Float64Array; // per day, the what-ifs applied
  other: boolean; // the rest, summed
  members: number; // parts summed (1 but for the rest)
  estimated: boolean; // a machine estimated from runner label names
  position: number; // color position among the top parts; -1: the rest
}

// The top parts of a series by runner-hours over the days shown, then the
// rest summed. The top parts keep the order of their entities (machines and
// labels most runner-hours first), so a part keeps its color from series
// to series.
export function breakdownParts(
  prep: Prepared,
  R: RunResult,
  rec: SeriesResult,
  sub: "machine" | "runner",
  vp: Viewport
): Part[] {
  const parts = decompose(prep, R, rec, sub);
  const rank = (id: string) =>
    sub === "machine"
      ? prep.machines.findIndex((m) => m.name === id)
      : prep.labels.findIndex((l) => l.name === id);
  const name = (id: string) => {
    if (sub === "runner") return id;
    const g = prep.grains.machine.find((x) => x.id === `m:${id}`);
    return g ? groupName(g) : id;
  };
  const weighed = [...parts.entries()]
    .map(([id, hours]) => {
      let w = 0;
      for (let i = vp.i0; i <= vp.i1; i++) w += hours[i];
      return { id, hours, w };
    })
    .filter((p) => p.w > 0)
    .sort((a, b) => b.w - a.w || a.id.localeCompare(b.id));
  const top = weighed
    .slice(0, TOP_PARTS)
    .sort((a, b) => rank(a.id) - rank(b.id) || a.id.localeCompare(b.id));
  const rest = weighed.slice(TOP_PARTS);
  const out: Part[] = top.map((p, k) => ({
    id: p.id,
    name: name(p.id),
    hours: p.hours,
    other: false,
    members: 1,
    estimated:
      sub === "machine" &&
      prep.machines.some((m) => m.name === p.id && m.estimated),
    position: k,
  }));
  if (rest.length) {
    const hours = new Float64Array(R.days.length);
    for (const p of rest)
      for (let i = 0; i < hours.length; i++) hours[i] += p.hours[i];
    out.push({
      id: "*other",
      name: `other (${rest.length})`,
      hours,
      other: true,
      members: rest.length,
      estimated: false,
      position: -1,
    });
  }
  return out;
}

// Each part's pooled share of the series' value per day, on the shared
// pushes so the parts add up to it: sustained, its win-day pooled hours
// where the series has a value; surge, its hours over the checked
// weekdays, on checked days only.
export function partValues(
  R: Pick<RunResult, "P" | "days" | "pushes" | "available">,
  rec: Pick<SeriesResult, "hours" | "sW" | "sR" | "rise" | "sthr">,
  parts: readonly Pick<Part, "hours">[],
  rule: "sustained" | "surge"
): Float64Array[] {
  const n = R.days.length;
  const out = parts.map(() => new Float64Array(n).fill(NaN));
  for (let i = 0; i < n; i++) {
    let days: number[];
    if (rule === "sustained") {
      const w = sustainedWindow(R, rec, i);
      if (w === null || !w.whole) continue;
      days = [];
      for (let j = i - R.P.win + 1; j <= i; j++) days.push(j);
    } else {
      const w = surgeReadout(R, rec, i);
      if (w === null) continue;
      days = w.checked;
    }
    let pushes = 0;
    for (const j of days) pushes += R.pushes[j];
    if (!(pushes > 0)) continue;
    parts.forEach((p, k) => {
      let h = 0;
      for (const j of days) h += p.hours[j];
      out[k][i] = h / pushes;
    });
  }
  return out;
}

// The parts stacked: each part's lower and upper edge per day.
export function stackValues(
  values: readonly Float64Array[]
): { lower: Float64Array; upper: Float64Array }[] {
  if (values.length === 0) return [];
  const n = values[0].length;
  let base = new Float64Array(n);
  return values.map((v) => {
    const upper = new Float64Array(n);
    for (let i = 0; i < n; i++) upper[i] = base[i] + v[i];
    const lower = base;
    base = upper;
    return { lower, upper };
  });
}
