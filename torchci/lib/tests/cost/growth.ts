import {
  addDays,
  type Day,
  type DayRange,
  daysIn,
  MAX_TREND_DAYS,
} from "lib/api/tests/cost/contracts";
import type { CostTrend } from "lib/api/tests/cost/types";
import {
  type Capacity,
  CAPACITY_BUCKETS,
  type CapacityBucket,
  type CapacityLookup,
  capacityOf,
} from "lib/tests/cost/capacity";
import { isBucket as isPseudoOwner } from "lib/tests/cost/runnerHours";

// The cost page's Growth tab, as pure functions of one GET
// /api/tests/cost/trend answer (rollup=day): an owner's push:main
// runner-hours per commit in each capacity bucket (capacity.ts), pooled over
// the N days ending each day (their hours over their pushes, so a quiet
// weekend weighs as little as its few pushes), against a baseline pooled the
// same way over a range the reader picks, or typed in for a bucket, which
// then replaces the pooled one everywhere downstream. The open line is the
// baseline plus the larger of X% of it and the bucket's floor, the design
// doc's least rise worth an issue; a value above it exceeds projected growth,
// where an issue would open (close conditions are left out for now). Fixed
// capacity is for information only. The days shown (the last 30, 90, 180 or
// 365) bound the request, the default baseline and the peak, smallest X and
// days above. Days still filling, or missing from the daily totals, are in no
// pooled value, as the cost page leaves them out of its comparisons. The
// components only draw what these return.

// The pooled windows offered, in days: 5 is the doc's "averaged over the
// last 5 days".
export const GROWTH_WINDOWS = [3, 5, 7] as const;
export type GrowthWindow = (typeof GROWTH_WINDOWS)[number];
export const DEFAULT_GROWTH_WINDOW: GrowthWindow = 5;
export const isGrowthWindow = (n: unknown): n is GrowthWindow =>
  (GROWTH_WINDOWS as readonly unknown[]).includes(n);

// X, the growth allowed over the baseline, in whole percent: the doc's
// default threshold, and the most the page takes.
export const DEFAULT_GROWTH_PCT = 25;
export const MAX_GROWTH_PCT = 300;

// The default baseline: the first four weeks with data shown, the doc's
// window.
export const BASELINE_DAYS = 28;

// The days shown, Show's options, the last ending yesterday: 365 is "Last
// year".
export const GROWTH_RANGES = [30, 90, 180, 365] as const;
export type GrowthRange = (typeof GROWTH_RANGES)[number];
export const DEFAULT_GROWTH_RANGE: GrowthRange = 90;
export const isGrowthRange = (n: unknown): n is GrowthRange =>
  (GROWTH_RANGES as readonly unknown[]).includes(n);

// The least rise over the baseline that opens, in h/commit (the doc's
// minimum to open), and whether a bucket opens at all: fixed capacity is
// bought ahead, so its growth is shown for information only.
export const OPEN_FLOORS: Record<CapacityBucket, number> = {
  elastic_cpu: 0.5,
  elastic_gpu: 0.25,
  fixed: 0.5,
};
export const OPENS: Record<CapacityBucket, boolean> = {
  elastic_cpu: true,
  elastic_gpu: true,
  fixed: false,
};

// The days shown: the last range days through the answer's last day (end −
// 1, yesterday), both included; the first ones may be before the data.
export function shownRange(end: Day, range: number): DayRange {
  return { from: addDays(end, -range), to: addDays(end, -1) };
}

// periods= of the tab's one trend request (costTrendDaysUrl, every
// workflow), end being today (UTC) before an answer is in: the days shown,
// or back to the earliest day needed when that is further (the baseline's
// first day; while the editor's Year to date value is computed, January 1
// of yearToDate's year, the last whole day's, so a filling January 1 still
// asks for the year before), plus the N − 1 days the first value pools, at
// most MAX_TREND_DAYS.
export function growthFetchDays(
  end: Day,
  ask: {
    range: number;
    window: number;
    from?: Day | null;
    to?: Day | null;
    yearToDate?: Day | null;
  }
): number {
  const last = addDays(end, -1);
  let back = ask.range;
  const reach = (day: Day | null | undefined) => {
    if (day && day <= last) {
      back = Math.max(back, daysIn({ from: day, to: last }));
    }
  };
  // The baseline as it is drawn (resolveBaseline): both days set, their
  // days within the bounds, none when wholly outside (the default's, which
  // the days shown hold); one set, it alone, brought within them.
  const bounds = baselineBounds(end);
  if (ask.from && ask.to) {
    reach(boundRange({ from: ask.from, to: ask.to }, bounds)?.from);
  } else {
    const day = ask.from || ask.to;
    if (day) reach(day < bounds.from ? bounds.from : day);
  }
  if (ask.yearToDate) reach(`${ask.yearToDate.slice(0, 4)}-01-01`);
  return Math.min(MAX_TREND_DAYS, back + Math.max(1, ask.window) - 1);
}

// The days a baseline may take: the longest Show's (the last year through
// yesterday), so the pill can always bring it into view.
export function baselineBounds(end: Day): DayRange {
  return shownRange(end, GROWTH_RANGES[GROWTH_RANGES.length - 1]);
}

// A range's days within the bounds, its ends put in order first; null when
// it has none there.
export function boundRange(range: DayRange, bounds: DayRange): DayRange | null {
  const [a, b] =
    range.from <= range.to ? [range.from, range.to] : [range.to, range.from];
  const from = a < bounds.from ? bounds.from : a;
  const to = b > bounds.to ? bounds.to : b;
  return from <= to ? { from, to } : null;
}

// The smallest Show that holds a baseline's first day (so all of it), else
// the longest: what the "◂ Baseline" pill widens Show to.
export function rangeIncluding(baseline: DayRange, end: Day): GrowthRange {
  return (
    GROWTH_RANGES.find((r) => shownRange(end, r).from <= baseline.from) ??
    GROWTH_RANGES[GROWTH_RANGES.length - 1]
  );
}

// Where a baseline lies against the days shown: wholly before them (a pill
// stands for it), starting before them (drawn cut off), or inside.
export function baselinePlace(
  baseline: DayRange,
  shown: DayRange
): "before" | "cut" | "inside" {
  if (baseline.to < shown.from) return "before";
  return baseline.from < shown.from ? "cut" : "inside";
}

// The answer's days from the first with an owner's hours through its last
// (end − 1), every one. pushes is 0 for a day missing from the daily totals;
// whole marks the days a pooled value may hold: in the daily totals and no
// longer filling. start is the answer's first day, with data or not (the
// request reached no further back), end its end (today, exclusive).
export interface GrowthCalendar {
  start: Day;
  end: Day;
  days: Day[];
  pushes: number[];
  totals: boolean[];
  filling: boolean[];
  whole: boolean[];
}

export function growthCalendar(trend: CostTrend): GrowthCalendar {
  if (trend.rollup !== "day") {
    throw new Error(`growth reads a rollup=day trend, not ${trend.rollup}`);
  }
  let first: number | null = null;
  for (const [period] of trend.cells) {
    if (first === null || period < first) first = period;
  }
  const days: Day[] = [];
  if (first !== null) {
    const last = addDays(trend.end, -1);
    for (let d = trend.periods[first]; d <= last; d = addDays(d, 1)) {
      days.push(d);
    }
  }
  const pushes = new Map(
    trend.daily.days.map((d, i) => [d, trend.daily.pushes[i] ?? 0])
  );
  const filling = new Set(trend.daily.filling);
  return {
    start: trend.start,
    end: trend.end,
    days,
    pushes: days.map((d) => pushes.get(d) ?? 0),
    totals: days.map((d) => pushes.has(d)),
    filling: days.map((d) => filling.has(d)),
    whole: days.map((d) => pushes.has(d) && !filling.has(d)),
  };
}

// Each period's index in the calendar, or -1 before it.
function calendarIndex(trend: CostTrend, calendar: GrowthCalendar): number[] {
  const at = new Map(calendar.days.map((d, i) => [d, i]));
  return trend.periods.map((p) => at.get(p) ?? -1);
}

// An owner in the picker: push:main runner-hours over the calendar's whole
// days, and per commit over the same days. Pseudo-owners (unattributed:*)
// are listed last.
export interface GrowthOwner {
  owner: string;
  pseudo: boolean;
  hours: number;
  perCommit: number | null;
}

// The owners with push:main hours, most first, pseudo-owners after the rest.
export function growthOwners(
  trend: CostTrend,
  calendar: GrowthCalendar
): GrowthOwner[] {
  const index = calendarIndex(trend, calendar);
  const hours = trend.owners.map(() => 0);
  for (const [period, owner, , , main] of trend.cells) {
    const i = index[period];
    if (i >= 0 && calendar.whole[i]) hours[owner] += main;
  }
  let pushes = 0;
  calendar.pushes.forEach((p, i) => {
    if (calendar.whole[i]) pushes += p;
  });
  return trend.owners
    .map((owner, o) => ({
      owner,
      pseudo: isPseudoOwner(owner),
      hours: hours[o],
      perCommit: pushes > 0 ? hours[o] / pushes : null,
    }))
    .filter((o) => o.hours > 0)
    .sort(
      (a, b) =>
        Number(a.pseudo) - Number(b.pseudo) ||
        b.hours - a.hours ||
        (a.owner < b.owner ? -1 : 1)
    );
}

// The owner shown when the URL names none: the one with the most push:main
// hours, a pseudo-owner only when there is nothing else.
export function defaultOwner(owners: readonly GrowthOwner[]): string | null {
  return (owners.find((o) => !o.pseudo) ?? owners[0])?.owner ?? null;
}

// The URL's owner, even one without push:main hours in these days (nothing
// is computed for it then: its typed baselines are never another owner's);
// the default when the URL names none.
export function resolveOwner(
  asked: string | null,
  owners: readonly GrowthOwner[]
): string | null {
  return asked ?? defaultOwner(owners);
}

// The picker's owners: these, then the one shown when it has no hours in
// these days, so it stays selected.
export function ownerChoices(
  owners: readonly GrowthOwner[],
  owner: string | null
): GrowthOwner[] {
  return owner === null || owners.some((o) => o.owner === owner)
    ? [...owners]
    : [
        ...owners,
        { owner, pseudo: isPseudoOwner(owner), hours: 0, perCommit: null },
      ];
}

// The days shown in a calendar: each of them, and offset, the calendar
// index of the first (negative when they begin before it), so shown day k
// is calendar day k + offset. dataFrom is the calendar's first day when the
// shown days begin before it (no owner data before it), else null.
export interface ShownDays {
  range: DayRange;
  days: Day[];
  offset: number;
  dataFrom: Day | null;
}

export function shownDays(calendar: GrowthCalendar, range: number): ShownDays {
  const r = shownRange(calendar.end, range);
  const days: Day[] = [];
  for (let d = r.from; d <= r.to; d = addDays(d, 1)) days.push(d);
  const offset = calendar.days.length - days.length;
  return {
    range: r,
    days,
    offset,
    dataFrom: offset < 0 && calendar.days.length > 0 ? calendar.days[0] : null,
  };
}

// The last whole day, null without one.
export function lastWholeDay(calendar: GrowthCalendar): Day | null {
  const i = calendar.whole.lastIndexOf(true);
  return i < 0 ? null : calendar.days[i];
}

// The default baseline: the first BASELINE_DAYS whole days shown (fewer
// when the data is younger), all the calendar's without shown; null
// without any.
export function defaultBaseline(
  calendar: GrowthCalendar,
  shown?: DayRange
): DayRange | null {
  const whole = calendar.days.filter(
    (d, i) =>
      calendar.whole[i] &&
      (shown === undefined || (d >= shown.from && d <= shown.to))
  );
  if (whole.length === 0) return null;
  return {
    from: whole[0],
    to: whole[Math.min(BASELINE_DAYS, whole.length) - 1],
  };
}

// The URL's from and to, each the default's when absent, in order; with
// bounds (baselineBounds), only their days within them, the default when
// none are.
export function resolveBaseline(
  asked: { from: Day | null; to: Day | null },
  fallback: DayRange | null,
  bounds?: DayRange | null
): DayRange | null {
  const from = asked.from ?? fallback?.from;
  const to = asked.to ?? fallback?.to;
  if (from === undefined || to === undefined) return null;
  const range = from <= to ? { from, to } : { from: to, to: from };
  return bounds ? boundRange(range, bounds) ?? fallback : range;
}

// One runner label of an owner: its capacity (source "unmapped" when the
// map lacks it, read as fixed), its push:main hours per calendar day, and
// their sum over the whole days.
export interface LabelHours {
  label: string;
  capacity: Capacity;
  hours: number[];
  total: number;
}

// An owner's push:main runner-hours per calendar day, by bucket and by
// runner label (most hours first).
export interface OwnerHours {
  owner: string;
  calendar: GrowthCalendar;
  hours: Record<CapacityBucket, number[]>;
  labels: LabelHours[];
}

export function ownerHours(
  trend: CostTrend,
  calendar: GrowthCalendar,
  owner: string,
  lookup: CapacityLookup = capacityOf
): OwnerHours {
  const n = calendar.days.length;
  const zeros = () => new Array<number>(n).fill(0);
  const hours = {
    elastic_cpu: zeros(),
    elastic_gpu: zeros(),
    fixed: zeros(),
  };
  const o = trend.owners.indexOf(owner);
  const index = calendarIndex(trend, calendar);
  const byLabel = new Map<number, number[]>();
  for (const [period, cellOwner, label, , main] of trend.cells) {
    const i = index[period];
    if (cellOwner !== o || i < 0) continue;
    let series = byLabel.get(label);
    if (series === undefined) byLabel.set(label, (series = zeros()));
    series[i] += main;
  }
  const labels: LabelHours[] = [];
  for (const [label, series] of byLabel) {
    const capacity = lookup(trend.labels[label]);
    const bucket = hours[capacity.bucket];
    let total = 0;
    series.forEach((h, i) => {
      bucket[i] += h;
      if (calendar.whole[i]) total += h;
    });
    labels.push({ label: trend.labels[label], capacity, hours: series, total });
  }
  labels.sort((a, b) => b.total - a.total || (a.label < b.label ? -1 : 1));
  return { owner, calendar, hours, labels };
}

// Baselines typed in, h/commit by bucket; a value not above 0 counts as
// none.
export type EnteredBaselines = Partial<Record<CapacityBucket, number>>;

// What the reader chose: N, the pooled days (GROWTH_WINDOWS); the baseline
// range, both days included (days outside the calendar count as no data;
// null for none); X, the growth allowed, in percent of the baseline; the
// days shown (shownDays' range), which the peak, the smallest X and the days
// above cover, all the calendar's when absent; and the baselines typed in.
export interface GrowthSettings {
  window: number;
  baseline: DayRange | null;
  growthPct: number;
  shown?: DayRange;
  entered?: EnteredBaselines;
}

// An entered baseline when it is one: a finite number above 0.
function enteredValue(v: number | undefined): number | null {
  return v !== undefined && Number.isFinite(v) && v > 0 ? v : null;
}

// One bucket of an owner pooled over a range's whole days: their hours over
// their pushes (null without a push), how many days and the first of them.
export interface Pooled {
  value: number | null;
  days: number;
  first: Day | null;
}

export function pooledOver(
  owner: OwnerHours,
  bucket: CapacityBucket,
  range: DayRange
): Pooled {
  const { days, pushes, whole } = owner.calendar;
  const hours = owner.hours[bucket];
  let h = 0;
  let p = 0;
  let n = 0;
  let first: Day | null = null;
  days.forEach((d, i) => {
    if (d < range.from || d > range.to || !whole[i]) return;
    h += hours[i];
    p += pushes[i];
    n++;
    first ??= d;
  });
  return { value: p > 0 ? h / p : null, days: n, first };
}

// How far over a line a value must be to count as over it, in h/commit:
// float noise (0.21 + 0.25 is 0.45999999999999996) never opens. The
// crossings, the floor's cover and the smallest X all use it.
export const GROWTH_TOLERANCE = 1e-9;
export const isOver = (value: number, line: number): boolean =>
  value > line + GROWTH_TOLERANCE;

// The open line over a baseline: rise = max(X% × baseline, floor), and
// whether the floor set it.
export function openLine(
  baseline: number,
  growthPct: number,
  floor: number
): { rise: number; open: number; floorBinds: boolean } {
  const pctRise = (growthPct / 100) * baseline;
  const rise = Math.max(pctRise, floor);
  return { rise, open: baseline + rise, floorBinds: floor > pctRise };
}

// The smallest X that keeps a bucket closed on every day shown: any X when
// the floor already covers the peak rise; none when the baseline is 0 and
// the peak tops the floor; else pct, the peak rise in percent of the
// baseline, and wholePct, the least whole percent at or above it that keeps
// the peak value at or under the open line.
export type ClosedFrom =
  | { kind: "floor" }
  | { kind: "growth"; pct: number; wholePct: number }
  | { kind: "never" };

export function closedFrom(
  baseline: number,
  peakValue: number,
  floor: number
): ClosedFrom {
  if (!isOver(peakValue - baseline, floor)) return { kind: "floor" };
  if (!(baseline > 0)) return { kind: "never" };
  const pct = ((peakValue - baseline) / baseline) * 100;
  // Any X below floor(pct) leaves the peak over; the first that holds it.
  let wholePct = Math.max(0, Math.floor(pct));
  while (isOver(peakValue, openLine(baseline, wholePct, floor).open)) {
    wholePct++;
  }
  return { kind: "growth", pct, wholePct };
}

// A run of consecutive days, as calendar indexes, both included.
export interface DayRun {
  first: number;
  last: number;
}

export function runsOf(flags: readonly boolean[]): DayRun[] {
  const runs: DayRun[] = [];
  let first = -1;
  flags.forEach((flag, i) => {
    if (flag && first < 0) first = i;
    if (!flag && first >= 0) {
      runs.push({ first, last: i - 1 });
      first = -1;
    }
  });
  if (first >= 0) runs.push({ first, last: flags.length - 1 });
  return runs;
}

// One bucket of one owner over the calendar, in h/commit. daily is the
// day's hours over its pushes (null without pushes or daily totals; a day
// still filling has one, marked in calendar.filling). value is the N-day
// pooled value ending that day, null unless all N days are whole and hold a
// push. computed is the baseline pooled over the range's whole days
// (baselineDays of them), null without a push; baseline is the one used,
// the bucket's entered value when it has one (entered), else computed; null
// leaves open null and the comparison unavailable (no day above, no peak).
// above marks the shown days whose value is over the open line: the days it
// exceeds projected growth, runs their stretches. peak is the largest value −
// baseline shown, daysValued the shown days with a value, latest the last
// day with one, shown or not.
export interface BucketGrowth {
  bucket: CapacityBucket;
  opens: boolean;
  floor: number;
  daily: (number | null)[];
  value: (number | null)[];
  baseline: number | null;
  computed: number | null;
  entered: boolean;
  baselineDays: number;
  rise: number | null;
  open: number | null;
  floorBinds: boolean;
  above: boolean[];
  daysAbove: number;
  daysValued: number;
  runs: DayRun[];
  peak: { index: number; rise: number; pct: number | null } | null;
  latest: { index: number; value: number } | null;
  closedFrom: ClosedFrom | null;
}

export function bucketGrowth(
  owner: OwnerHours,
  bucket: CapacityBucket,
  settings: GrowthSettings
): BucketGrowth {
  const { days, pushes, totals, whole } = owner.calendar;
  const hours = owner.hours[bucket];
  const n = Math.max(1, Math.floor(settings.window));
  const floor = OPEN_FLOORS[bucket];
  const { shown } = settings;
  const isShown = (i: number) =>
    shown === undefined || (days[i] >= shown.from && days[i] <= shown.to);

  const daily = days.map((_, i) =>
    totals[i] && pushes[i] > 0 ? hours[i] / pushes[i] : null
  );
  const value = days.map((_, i) => {
    if (i < n - 1) return null;
    let h = 0;
    let p = 0;
    for (let j = i - n + 1; j <= i; j++) {
      if (!whole[j]) return null;
      h += hours[j];
      p += pushes[j];
    }
    return p > 0 ? h / p : null;
  });

  const pooled: Pooled =
    settings.baseline === null
      ? { value: null, days: 0, first: null }
      : pooledOver(owner, bucket, settings.baseline);
  const typed = enteredValue(settings.entered?.[bucket]);
  const baseline = typed ?? pooled.value;
  const line =
    baseline === null ? null : openLine(baseline, settings.growthPct, floor);

  const above = value.map(
    (v, i) => isShown(i) && v !== null && line !== null && isOver(v, line.open)
  );
  let peak: BucketGrowth["peak"] = null;
  let peakValue = 0;
  let latest: BucketGrowth["latest"] = null;
  let daysValued = 0;
  for (let index = 0; index < value.length; index++) {
    const v = value[index];
    if (v === null) continue;
    latest = { index, value: v };
    if (!isShown(index)) continue;
    daysValued++;
    if (baseline === null) continue;
    const rise = v - baseline;
    if (peak === null || rise > peak.rise) {
      peak = {
        index,
        rise,
        pct: baseline > 0 ? (rise / baseline) * 100 : null,
      };
      peakValue = v;
    }
  }

  return {
    bucket,
    opens: OPENS[bucket],
    floor,
    daily,
    value,
    baseline,
    computed: pooled.value,
    entered: typed !== null,
    baselineDays: pooled.days,
    rise: line?.rise ?? null,
    open: line?.open ?? null,
    floorBinds: line?.floorBinds ?? false,
    above,
    daysAbove: above.filter(Boolean).length,
    daysValued,
    runs: runsOf(above),
    peak,
    latest,
    closedFrom:
      baseline === null || peak === null
        ? null
        : closedFrom(baseline, peakValue, floor),
  };
}

// The three buckets of an owner, in CAPACITY_BUCKETS order.
export function ownerGrowth(
  owner: OwnerHours,
  settings: GrowthSettings
): BucketGrowth[] {
  return CAPACITY_BUCKETS.map((b) => bucketGrowth(owner, b, settings));
}

// A value the baseline editor offers to fill its field with: the bucket
// pooled over range, "Year to date" (January 1 of the last whole day's
// year through it), "Last 28 days" (the 28 days ending on the last whole
// day) or "Selected range" (the baseline range, the bucket's computed
// baseline). days counts the whole days pooled; dataFrom is the first of
// them when later than range.from (the data begins after it: "data from
// Oct 29"); complete is false when the answer starts after range.from, so
// days before its start were not asked for (growthFetchDays' yearToDate).
export type BaselineShortcutKind = "ytd" | "last28" | "selected";
export interface BaselineShortcut extends Pooled {
  kind: BaselineShortcutKind;
  name: string;
  range: DayRange;
  dataFrom: Day | null;
  complete: boolean;
}

export const LAST_DAYS_SHORTCUT = 28;

export function baselineShortcuts(
  owner: OwnerHours,
  bucket: CapacityBucket,
  selected: DayRange
): BaselineShortcut[] {
  const { calendar } = owner;
  const last = lastWholeDay(calendar) ?? addDays(calendar.end, -1);
  const shortcut = (
    kind: BaselineShortcutKind,
    name: string,
    range: DayRange
  ): BaselineShortcut => {
    const pooled = pooledOver(owner, bucket, range);
    return {
      kind,
      name,
      range,
      ...pooled,
      dataFrom:
        pooled.first !== null && pooled.first > range.from
          ? pooled.first
          : null,
      complete: calendar.start <= range.from,
    };
  };
  return [
    shortcut("ytd", "Year to date", {
      from: `${last.slice(0, 4)}-01-01`,
      to: last,
    }),
    shortcut("last28", `Last ${LAST_DAYS_SHORTCUT} days`, {
      from: addDays(last, 1 - LAST_DAYS_SHORTCUT),
      to: last,
    }),
    shortcut("selected", "Selected range", selected),
  ];
}
