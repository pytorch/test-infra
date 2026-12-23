import type { Day, DayRange } from "lib/api/tests/cost/contracts";
import type {
  BucketGrowth,
  ClosedFrom,
  GrowthCalendar,
  GrowthOwner,
  GrowthRange,
} from "lib/tests/cost/growth";
import { dayLabel, rangeText } from "lib/tests/cost/select";
import { niceTicks } from "lib/tests/cost/ticks";

// What the Growth tab's components say and where they put it, as pure
// functions of growth.ts' answers: the words for values in h/commit, a rise
// and a percent, the owner picker's names and groups, the chart's y-axis,
// its day places and the baseline band's tab, and the direct labels at the
// lines' ends pushed apart so none overlaps. The components only draw.

const MINUS = "\u2212";
const WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
const DAY_MS = 86_400_000;

// Show's options as it names them.
export const RANGE_NAMES: Record<GrowthRange, string> = {
  30: "Last 30 days",
  90: "Last 90 days",
  180: "Last 180 days",
  365: "Last year",
};

// A value in h/commit, two decimals; a dash for none.
export function perCommitText(value: number | null | undefined): string {
  return value === null || value === undefined || !Number.isFinite(value)
    ? "—"
    : value.toFixed(2);
}

// A rise in h/commit with its sign: "+8.65 h", "−3.36 h".
export function riseText(rise: number): string {
  const r = Math.round(rise * 100) / 100;
  return `${r < 0 ? MINUS : "+"}${Math.abs(r).toFixed(2)} h`;
}

// A change in whole percent with its sign: "+17%", "−10%"; a dash for none.
export function pctText(pct: number | null | undefined): string {
  if (pct === null || pct === undefined || !Number.isFinite(pct)) return "—";
  const r = Math.round(pct);
  return `${r < 0 ? MINUS : "+"}${Math.abs(r)}%`;
}

// A value's change over the baseline in percent, null without a baseline.
export function pctOver(
  value: number | null | undefined,
  baseline: number | null | undefined
): number | null {
  if (value === null || value === undefined) return null;
  if (baseline === null || baseline === undefined || !(baseline > 0)) {
    return null;
  }
  return (value / baseline - 1) * 100;
}

// The smallest X that keeps a bucket closed, as the readout says it.
export function closedFromText(c: ClosedFrom | null, floor: number): string {
  if (c === null) return "—";
  switch (c.kind) {
    case "floor":
      return `any X (floor ${floor} h covers it)`;
    case "never":
      return "none (baseline 0)";
    case "growth":
      return `X ≥ ${c.wholePct}%`;
  }
}

// "Mon, Dec 21".
export function weekdayLabel(day: Day): string {
  const d = new Date(`${day}T00:00:00Z`);
  const month = d.toLocaleString("en-US", { month: "short", timeZone: "UTC" });
  return `${WEEKDAYS[d.getUTCDay()]}, ${month} ${d.getUTCDate()}`;
}

export function isWeekend(day: Day): boolean {
  const w = new Date(`${day}T00:00:00Z`).getUTCDay();
  return w === 0 || w === 6;
}

// The calendar indexes of its Mondays.
export function mondays(days: readonly Day[]): number[] {
  const out: number[] = [];
  days.forEach((d, i) => {
    if (new Date(`${d}T00:00:00Z`).getUTCDay() === 1) out.push(i);
  });
  return out;
}

// The chart's x ticks over the days drawn, step px a day: a rule on every
// Monday, each named while a week has room for its name (WEEK_LABEL_PX),
// every other one (back from the last) while two weeks do; else a rule on
// each month's first day, named by its month (its year too on the first
// one and on January), set from the rule rather than under the day.
const WEEK_LABEL_PX = 64;
const MONTHS = [
  "Jan",
  "Feb",
  "Mar",
  "Apr",
  "May",
  "Jun",
  "Jul",
  "Aug",
  "Sep",
  "Oct",
  "Nov",
  "Dec",
];
export interface AxisTick {
  index: number;
  label: string | null;
  month: boolean;
}

export function axisTicks(days: readonly Day[], step: number): AxisTick[] {
  if (step * 14 < WEEK_LABEL_PX) {
    const out: AxisTick[] = [];
    days.forEach((d, index) => {
      if (!d.endsWith("-01")) return;
      const m = Number(d.slice(5, 7)) - 1;
      const year = out.length === 0 || m === 0 ? ` ${d.slice(0, 4)}` : "";
      out.push({ index, label: `${MONTHS[m]}${year}`, month: true });
    });
    return out;
  }
  const every = step * 7 >= WEEK_LABEL_PX ? 1 : 2;
  const monday = mondays(days);
  return monday.map((index, k) => ({
    index,
    label: (monday.length - 1 - k) % every === 0 ? dayLabel(days[index]) : null,
    month: false,
  }));
}

// The owner as the picker names it: a pseudo-owner by what it holds.
export function ownerName(owner: string): string {
  return owner.startsWith("unattributed:")
    ? `Unattributed · ${owner.slice("unattributed:".length).replace(/_/g, " ")}`
    : owner;
}

// The owner picker's groups, in its order: the owners with at least half an
// hour per commit, the long tail under it, the pseudo-owners, then an owner
// the URL names without hours in these days (growth.ts ownerChoices).
export const LONG_TAIL_PER_COMMIT = 0.5;
export function ownerGroup(o: GrowthOwner): string {
  if (!(o.hours > 0)) return "No push:main hours in these days";
  if (o.pseudo) return "Unattributed (pseudo-owners)";
  return (o.perCommit ?? 0) >= LONG_TAIL_PER_COMMIT
    ? "Owners"
    : `Long tail · under ${LONG_TAIL_PER_COMMIT} h/commit`;
}

// The y-axis ticks for the buckets drawn: from 0 to a round step past the
// largest daily ratio, pooled value and open line among them, the days from
// calendar index first on (the days shown).
export function chartTicks(
  drawn: readonly BucketGrowth[],
  first = 0
): number[] {
  let max = 0;
  const top = (v: number | null, i: number) => {
    if (i >= first && v !== null && v > max) max = v;
  };
  for (const g of drawn) {
    g.daily.forEach(top);
    g.value.forEach(top);
    if (g.open !== null && g.open > max) max = g.open;
  }
  return niceTicks(max > 0 ? max * 1.03 : 1);
}

// Days from `from` to `day`: 0 on from, negative before it.
export function dayOffset(from: Day, day: Day): number {
  return Math.round(
    (Date.parse(`${day}T00:00:00Z`) - Date.parse(`${from}T00:00:00Z`)) / DAY_MS
  );
}

// The baseline band's tab, longest first: it shortens when the plot is too
// narrow for it.
export function baselineTabTexts(baseline: DayRange): string[] {
  const days = dayOffset(baseline.from, baseline.to) + 1;
  return [
    `Baseline · ${rangeText(baseline)} · ${days} d`,
    `Baseline · ${days} d`,
    "Baseline",
  ];
}

// A tick's words: as few decimals as the step needs.
export function tickText(value: number, step: number): string {
  const whole = (v: number) => Math.abs(v - Math.round(v)) < 1e-9;
  const decimals = whole(step) ? 0 : whole(step * 10) ? 1 : 2;
  return value.toFixed(decimals);
}

// A direct label at a line's end: it wants to sit at y and spans above
// (y − above) to below (y + below).
export interface PlacedLabel {
  y: number;
  above: number;
  below: number;
}

// The labels pushed apart, gap px between them, kept within [top, bottom]:
// down past the one above, then up under the one below and the bottom, then
// down again from the top if they ran over it. Returns their new y's in
// the order given.
export function placeLabels(
  labels: readonly PlacedLabel[],
  top: number,
  bottom: number,
  gap = 4
): number[] {
  const order = labels
    .map((l, i) => ({ ...l, i }))
    .sort((a, b) => a.y - b.y || a.i - b.i);
  for (let k = 1; k < order.length; k++) {
    const p = order[k - 1];
    const c = order[k];
    const min = p.y + p.below + gap + c.above;
    if (c.y < min) c.y = min;
  }
  for (let k = order.length - 1; k >= 0; k--) {
    const c = order[k];
    const limit =
      k === order.length - 1
        ? bottom - c.below
        : order[k + 1].y - order[k + 1].above - gap - c.below;
    if (c.y > limit) c.y = limit;
  }
  if (order.length > 0 && order[0].y - order[0].above < top) {
    let y = top;
    for (const c of order) {
      if (c.y - c.above < y) c.y = y + c.above;
      y = c.y + c.below + gap;
    }
  }
  const out = new Array<number>(labels.length);
  for (const c of order) out[c.i] = c.y;
  return out;
}

// The pushes over the N days ending day i (fewer at the calendar's start).
export function windowPushes(
  calendar: GrowthCalendar,
  i: number,
  n: number
): { first: number; pushes: number } {
  const first = Math.max(0, i - n + 1);
  let pushes = 0;
  for (let j = first; j <= i; j++) pushes += calendar.pushes[j];
  return { first, pushes };
}
