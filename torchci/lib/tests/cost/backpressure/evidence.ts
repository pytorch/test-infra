// "What changed" for one event of one series, computed in memory: the
// before and after windows the rule compared, signed contributions to the
// per-commit change by runner label (and, for the clustered long tail, by
// member owner), the shape of the daily level after the event, and a
// calendar note. Evidence and hypotheses, never a root cause.
//
// Sustained: the baseline window (or the window an approval rebased on)
// against the series' pooled window ending on the event's day. Surge: the
// reference days against the checked weekdays.
import type { Day } from "lib/api/tests/cost/contracts";
import { olLabel, olOwner } from "lib/tests/cost/backpressure/data";
import {
  decompose,
  isWeekday,
  surgeWindow,
} from "lib/tests/cost/backpressure/engine";
import type {
  EventType,
  Params,
  Prepared,
  RunResult,
  SeriesResult,
  SimEvent,
} from "lib/tests/cost/backpressure/types";

export type EvidenceRule = "sustained" | "surge";

export interface WindowStats {
  days: Day[]; // ascending (the checked weekdays for surge)
  from: Day;
  to: Day;
  n: number;
  hours: number; // Σ push:main runner-hours
  pushes: number; // Σ pushes to main
  hoursPerDay: number;
  pushesPerDay: number;
  value: number; // Σ hours ÷ Σ pushes; NaN without pushes
  weekendShare: number; // the share of its days on a weekend
}

// A part's h/commit before and after (its hours over the window's pushes)
// and the difference; the parts and Other add up to the metric's change.
export interface Contribution {
  id: string;
  before: number;
  after: number;
  delta: number;
}

export type Shape = "step" | "spike" | "ramp" | "mixed" | "unknown" | "pending";

export interface ShapeEvidence {
  kind: Shape;
  pre: number; // h/commit over the baseline (or rebased) window
  level: number; // the rule's value at the event
  post: { day: Day; value: number }[]; // settled days after it, at most 5
  tol: number; // half the allowed rise in effect
}

export interface CalendarEvidence {
  pushDrop: number | null; // 1 - pushes/day after ÷ before; null from 0
  weekendBefore: number;
  weekendAfter: number;
  note: string | null; // "weekday / push-volume coincidence"
}

export interface WhatChanged {
  key: string;
  name: string;
  group: string;
  rule: EvidenceRule;
  type: EventType;
  day: Day;
  i: number;
  P: Params; // the series' effective settings
  before: WindowStats;
  after: WindowStats;
  change: number; // after.value - before.value
  hoursPerDayPct: number | null; // null from a zero baseline
  pushesPerDayPct: number | null;
  labels: Contribution[]; // the top runner labels, then "Other"
  owners: Contribution[] | null; // the clustered series: top members
  members: number; // the clustered series' member owners (else 1)
  shape: ShapeEvidence;
  calendar: CalendarEvidence;
}

export const OTHER = "Other";
export const POST_DAYS = 5;
export const PUSH_DROP = 0.25;
export const WEEKEND_SHIFT = 0.2;

const isWeekend = (day: Day) => !isWeekday(day);

function stats(
  R: Pick<RunResult, "days" | "pushes">,
  hours: ArrayLike<number>,
  idx: readonly number[]
): WindowStats {
  let h = 0;
  let p = 0;
  let weekend = 0;
  for (const j of idx) {
    h += hours[j];
    p += R.pushes[j];
    if (isWeekend(R.days[j])) weekend++;
  }
  const n = idx.length;
  return {
    days: idx.map((j) => R.days[j]),
    from: R.days[idx[0]],
    to: R.days[idx[n - 1]],
    n,
    hours: h,
    pushes: p,
    hoursPerDay: n ? h / n : NaN,
    pushesPerDay: n ? p / n : NaN,
    value: p > 0 ? h / p : NaN,
    weekendShare: n ? weekend / n : NaN,
  };
}

const range = (a: number, b: number) =>
  Array.from({ length: Math.max(0, b - a + 1) }, (_, k) => a + k);

const pct = (after: number, before: number) =>
  before > 0 && Number.isFinite(after) ? after / before - 1 : null;

// Signed contributions: each part's hours over each window's pushes; the
// top `top` by size, then Other so they add up to the change exactly.
export function contributions(
  parts: ReadonlyMap<string, ArrayLike<number>>,
  before: readonly number[],
  after: readonly number[],
  pushesBefore: number,
  pushesAfter: number,
  top = 5
): Contribution[] {
  if (!(pushesBefore > 0) || !(pushesAfter > 0)) return [];
  const sum = (a: ArrayLike<number>, idx: readonly number[]) =>
    idx.reduce((t, j) => t + a[j], 0);
  let hb = 0;
  let ha = 0;
  const all = [...parts].map(([id, a]) => {
    const b = sum(a, before);
    const f = sum(a, after);
    hb += b;
    ha += f;
    return {
      id,
      before: b / pushesBefore,
      after: f / pushesAfter,
      delta: f / pushesAfter - b / pushesBefore,
    };
  });
  all.sort(
    (x, y) => Math.abs(y.delta) - Math.abs(x.delta) || (x.id < y.id ? -1 : 1)
  );
  const shown = all.slice(0, top);
  if (all.length <= top) return shown;
  const total = ha / pushesAfter - hb / pushesBefore;
  const b = hb / pushesBefore - shown.reduce((t, c) => t + c.before, 0);
  const a = ha / pushesAfter - shown.reduce((t, c) => t + c.after, 0);
  const d = total - shown.reduce((t, c) => t + c.delta, 0);
  return [...shown, { id: OTHER, before: b, after: a, delta: d }];
}

// The shape of the daily h/commit after the event against the pre level:
// pending with fewer than 3 settled days after it; spike when it is back
// within the tolerance; ramp when it keeps rising by more than the
// tolerance; step when it stays above; else mixed.
export function shapeOf(
  pre: number,
  level: number,
  post: readonly number[],
  tol: number
): Shape {
  if (!Number.isFinite(pre) || !Number.isFinite(level) || !(tol > 0))
    return "unknown";
  if (post.length < 3) return "pending";
  const m = post.length;
  const mean = post.reduce((t, v) => t + v, 0) / m;
  // Least-squares slope per day.
  const xm = (m - 1) / 2;
  let sxy = 0;
  let sxx = 0;
  post.forEach((v, x) => {
    sxy += (x - xm) * (v - mean);
    sxx += (x - xm) * (x - xm);
  });
  const rise = (sxy / sxx) * (m - 1);
  const above = post.filter((v) => v > pre + tol).length;
  const near = post.filter((v) => Math.abs(v - pre) <= tol).length;
  if (Math.abs(mean - pre) <= tol && near * 2 >= m) return "spike";
  if (mean - pre > tol && rise > tol) return "ramp";
  if (mean - pre > tol && above >= m - 1) return "step";
  return "mixed";
}

const SURGE_TYPES: readonly EventType[] = [
  "surge",
  "surge_update",
  "surge_covered",
];

export function whatChanged(
  R: RunResult,
  prep: Prepared,
  seriesKey: string,
  event: Pick<SimEvent, "type" | "i">,
  opts: { top?: number } = {}
): WhatChanged | null {
  const rec = R.series.find((s) => s.key === seriesKey);
  if (!rec || event.i < 0 || event.i >= R.days.length) return null;
  const P = rec.P;
  const i = event.i;
  const rule: EvidenceRule = SURGE_TYPES.includes(event.type)
    ? "surge"
    : "sustained";

  // The baseline in effect: the window an approval rebased on, else bw.
  const rebase = rec.events.filter((e) => e.type === "rebase" && e.i <= i);
  const pre =
    rebase.length > 0
      ? range(
          rebase[rebase.length - 1].i - P.win,
          rebase[rebase.length - 1].i - 1
        )
      : range(R.bw0, R.bw1);
  let beforeIdx: number[];
  let afterIdx: number[];
  if (rule === "surge") {
    const w = surgeWindow(R.days.map(isWeekday), i, P);
    if (!w) return null;
    beforeIdx = range(w.ref[0], w.ref[1]);
    afterIdx = [...w.checked].sort((a, b) => a - b);
  } else {
    if (i - P.win + 1 < 0) return null;
    beforeIdx = pre;
    afterIdx = range(i - P.win + 1, i);
  }
  if (!beforeIdx.length || beforeIdx[0] < 0) return null;
  const before = stats(R, rec.hours, beforeIdx);
  const after = stats(R, rec.hours, afterIdx);
  const top = opts.top ?? 5;

  const labels = contributions(
    decompose(prep, R, rec, "runner"),
    beforeIdx,
    afterIdx,
    before.pushes,
    after.pushes,
    top
  );
  // The clustered series: its member owners' hours on the group's labels.
  let owners: Contribution[] | null = null;
  const members = rec.oi >= 0 ? 1 : R.untracked.size;
  if (rec.oi < 0) {
    const byOwner = new Map<string, Float64Array>();
    for (const [key, a] of R.olX) {
      const oi = olOwner(prep, key);
      if (!R.untracked.has(oi) || !rec.g.labelSet.has(olLabel(prep, key)))
        continue;
      const name = prep.owners[oi];
      let t = byOwner.get(name);
      if (!t) byOwner.set(name, (t = new Float64Array(a.length)));
      for (let j = 0; j < a.length; j++) t[j] += a[j];
    }
    owners = contributions(
      byOwner,
      beforeIdx,
      afterIdx,
      before.pushes,
      after.pushes,
      top
    );
  }

  // Shape on the daily level: pre = the baseline in effect, post = up to
  // POST_DAYS settled observed days after the event with a value.
  const preStats = stats(R, rec.hours, pre);
  const post: ShapeEvidence["post"] = [];
  for (let j = i + 1; j < R.nR && post.length < POST_DAYS; j++) {
    if (R.days[j] >= R.provisionalFrom) break;
    if (R.available[j] && Number.isFinite(rec.daily[j]))
      post.push({ day: R.days[j], value: rec.daily[j] });
  }
  const tol = 0.5 * (rec.openL[i] - rec.baseL[i]);
  const shape: ShapeEvidence = {
    kind: shapeOf(
      preStats.value,
      after.value,
      post.map((p) => p.value),
      tol
    ),
    pre: preStats.value,
    level: after.value,
    post,
    tol,
  };

  // Calendar: a push-volume dip, or (sustained) a different weekend mix.
  // The surge rule compares weekdays with calendar days by design.
  const pushDrop =
    before.pushesPerDay > 0
      ? 1 - after.pushesPerDay / before.pushesPerDay
      : null;
  const shifted =
    rule === "sustained" &&
    Math.abs(after.weekendShare - before.weekendShare) >= WEEKEND_SHIFT;
  const calendar: CalendarEvidence = {
    pushDrop,
    weekendBefore: before.weekendShare,
    weekendAfter: after.weekendShare,
    note:
      (pushDrop !== null && pushDrop >= PUSH_DROP) || shifted
        ? "weekday / push-volume coincidence"
        : null,
  };

  return {
    key: rec.key,
    name: rec.name,
    group: rec.g.id,
    rule,
    type: event.type,
    day: R.days[i],
    i,
    P,
    before,
    after,
    change: after.value - before.value,
    hoursPerDayPct: pct(after.hoursPerDay, before.hoursPerDay),
    pushesPerDayPct: pct(after.pushesPerDay, before.pushesPerDay),
    labels,
    owners,
    members,
    shape,
    calendar,
  };
}

// The series' event an Issue opened with on `day` (or the first event that
// day), for callers holding a day.
export const eventOn = (
  rec: Pick<SeriesResult, "events">,
  day: Day
): SimEvent | undefined =>
  rec.events.find(
    (e) => e.day === day && (e.type === "open" || e.type === "surge")
  ) ?? rec.events.find((e) => e.day === day);
