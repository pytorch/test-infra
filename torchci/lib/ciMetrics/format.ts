// Number, duration, axis, and local-clock formatting for /metrics.

import { durationDisplay } from "components/common/TimeUtils";
import { bucketSpan, MetricsRange, rangeOrigin } from "lib/ciMetrics/range";
import { Stat } from "lib/ciMetrics/stats";

// Storage unit (pct is 0..100; h/min/s are durations formatted via
// durationText).
export type MetricUnit = "pct" | "count" | "h" | "min" | "s";

const SECONDS_PER: Record<"h" | "min" | "s", number> = {
  h: 3600,
  min: 60,
  s: 1,
};

export const int = (x: number) => Math.round(x).toLocaleString("en-US");

export const counted = (count: number, words: string) =>
  `${int(count)} ${count === 1 ? words.replace(/s$/, "") : words}`;

export function withStat(label: string, stat?: Stat): string {
  if (!stat) return label;
  const name = stat === "avg" ? "average" : stat === "p100" ? "peak" : stat;
  return `${label} · ${name}`;
}

// Range length in words: hours under 24h, days from 24h up.
export function rangeWords(range: MetricsRange): string {
  const days = range.days;
  if (Number.isInteger(days)) return counted(days, "days");
  const hours = Math.round(days * 24);
  return hours < 24 ? counted(hours, "hours") : `${days.toFixed(1)} days`;
}

const missing = (value: number | null | undefined): value is null | undefined =>
  value === null || value === undefined || Number.isNaN(value);

// Duration via site-wide durationDisplay ("45.0s", "39.0m", "7.5h", "1.8d").
export function durationText(seconds: number | null | undefined): string {
  return missing(seconds) ? "—" : durationDisplay(Math.abs(seconds));
}

export function valueText(
  value: number | null | undefined,
  unit: MetricUnit
): string {
  if (missing(value)) return "—";
  switch (unit) {
    case "pct":
      return `${value.toFixed(1)}%`;
    case "count":
      return int(value);
    default:
      return durationText(value * SECONDS_PER[unit]);
  }
}

export interface FigureParts {
  digits: string;
  sign?: string;
  unit?: string;
}

export function durationFigure(
  seconds: number | null | undefined
): FigureParts | null {
  if (missing(seconds)) return null;
  const text = durationText(seconds);
  const unit = text.match(/[a-z]*$/i)?.[0] ?? "";
  return { digits: text.slice(0, text.length - unit.length), unit };
}

export function figureParts(
  value: number | null | undefined,
  unit: MetricUnit
): FigureParts | null {
  if (missing(value)) return null;
  if (unit === "pct") return { digits: value.toFixed(1), sign: "%" };
  if (unit === "count") return { digits: int(value) };
  return durationFigure(value * SECONDS_PER[unit]);
}

// Scale tick label; 0 stays plain "0", durations use durationText.
function axisLabel(value: number, unit: MetricUnit): string {
  if (unit === "pct") return `${value}%`;
  if (unit === "count") return int(value);
  // A gridline stands on a whole second.
  const seconds = Math.round(value * SECONDS_PER[unit]);
  return seconds === 0 ? "0" : durationText(seconds);
}

// Count scale labels: all in K or none.
export function axisLabels(lines: number[], unit: MetricUnit): string[] {
  if (unit !== "count") {
    return lines.map((value) => axisLabel(Number(value.toFixed(4)), unit));
  }
  const thousands = Math.max(...lines) >= 1e4;
  return lines.map((value) =>
    thousands && value !== 0
      ? `${Number((value / 1e3).toFixed(1))}K`
      : int(value)
  );
}

// Scaled count limits may not be whole.
export function limitLabel(value: number, unit: MetricUnit): string {
  return unit === "count" && !Number.isInteger(value)
    ? value.toFixed(1)
    : axisLabel(value, unit);
}

// Warning mark label: percentages to a tenth, and rounded to 4 places to
// absorb floating-point drift.
export function nearLabel(value: number, unit: MetricUnit): string {
  return limitLabel(Number(value.toFixed(unit === "pct" ? 1 : 4)), unit);
}

/* ── Time, on the viewer's clock ── */

export const dayText = (seconds: number) =>
  clockOf().day.format(seconds * 1000);
export const clockText = (seconds: number) =>
  clockOf().hourMinute.format(seconds * 1000);
export const momentText = (seconds: number) =>
  `${clockOf().weekday.format(seconds * 1000)}, ${clockText(seconds)}`;

export function zoneText(seconds: number): string {
  try {
    return (
      new Intl.DateTimeFormat("en-US", { timeZoneName: "short" })
        .formatToParts(seconds * 1000)
        .find((part) => part.type === "timeZoneName")?.value ?? ""
    );
  } catch (e) {
    return "";
  }
}

interface Clock {
  day: Intl.DateTimeFormat;
  weekday: Intl.DateTimeFormat;
  hour: Intl.DateTimeFormat;
  hourMinute: Intl.DateTimeFormat;
  fields: Intl.DateTimeFormat;
}

const clocks = new Map<string, Clock>();

function clockOf(zone?: string): Clock {
  const key = zone ?? "";
  let clock = clocks.get(key);
  if (!clock) {
    const of = (options: Intl.DateTimeFormatOptions) =>
      new Intl.DateTimeFormat("en-US", { ...options, timeZone: zone });
    clock = {
      day: of({ month: "short", day: "numeric" }),
      weekday: of({ weekday: "short", month: "short", day: "numeric" }),
      hour: of({ hour: "numeric" }),
      hourMinute: of({ hour: "numeric", minute: "2-digit" }),
      fields: of({
        year: "numeric",
        month: "numeric",
        day: "numeric",
        hour: "numeric",
        minute: "numeric",
        hourCycle: "h23",
      }),
    };
    clocks.set(key, clock);
  }
  return clock;
}

// Bucket time label in `zone` (viewer's zone if omitted). Includes minutes
// for time zones offset from UTC by fractions of an hour.
export function bucketText(
  range: MetricsRange,
  i: number,
  zone?: string
): string {
  const { from, to } = bucketSpan(range, i);
  const clock = clockOf(zone);
  const fieldsOf = (date: Date) => {
    const parts = clock.fields.formatToParts(date);
    const part = (type: string) =>
      parts.find((each) => each.type === type)?.value ?? "";
    return {
      date: `${part("year")}-${part("month")}-${part("day")}`,
      hour: Number(part("hour")),
      minute: Number(part("minute")),
    };
  };
  const hourOf = (date: Date) =>
    (fieldsOf(date).minute === 0 ? clock.hour : clock.hourMinute).format(date);
  const atMidnight = (date: Date) => {
    const fields = fieldsOf(date);
    return fields.hour === 0 && fields.minute === 0;
  };
  const start = new Date(from * 1000);
  const end = new Date(to * 1000);
  const last = new Date(to * 1000 - 1);
  const day = clock.weekday.format(start);
  if (range.step >= 86400) {
    if (!(atMidnight(start) && atMidnight(end))) {
      return `${day}, ${hourOf(start)} – ${clock.day.format(end)}, ${hourOf(
        end
      )}`;
    }
    return to - from <= 86400 ? day : `${day} – ${clock.day.format(last)}`;
  }
  if (to - from === 3600) return `${day}, ${hourOf(start)}`;
  const sameDay = fieldsOf(start).date === fieldsOf(last).date;
  return sameDay
    ? `${day}, ${hourOf(start)} – ${hourOf(end)}`
    : `${day}, ${hourOf(start)} – ${clock.day.format(end)}, ${hourOf(end)}`;
}

/* ── A range's calendar: where the day names stand, and the weekends ── */

interface CalendarTick {
  // Position across the range, 0 to 1.
  at: number;
  label: string;
}

export interface RangeCalendar {
  ticks: CalendarTick[];
  // Each weekend as [from, to], 0 to 1.
  weekends: [number, number][];
}

function tickEvery(days: number): number {
  if (days <= 7) return 1;
  if (days <= 14) return 2;
  if (days <= 30) return 5;
  if (days <= 90) return 14;
  if (days <= 180) return 30;
  return 60;
}

// Local-midnight ticks (6h ticks for <= 1d) and weekend bands (buckets < 1w).
export function rangeCalendar(range: MetricsRange): RangeCalendar {
  const startMs = rangeOrigin(range) * 1000;
  const spanMs = range.n * range.step * 1000;
  const ticks: CalendarTick[] = [];
  const weekends: [number, number][] = [];
  const clock = clockOf();
  const first = new Date(startMs);
  first.setHours(0, 0, 0, 0);
  if (range.days <= 1) {
    for (
      const t = new Date(first);
      t.getTime() < startMs + spanMs;
      t.setHours(t.getHours() + 6)
    ) {
      if (t.getTime() <= startMs) continue;
      ticks.push({
        at: (t.getTime() - startMs) / spanMs,
        label: t.getHours() === 0 ? clock.day.format(t) : clock.hour.format(t),
      });
    }
    return { ticks, weekends };
  }
  const every = tickEvery(range.days);
  let index = 0;
  for (
    const t = new Date(first);
    t.getTime() < startMs + spanMs;
    t.setDate(t.getDate() + 1)
  ) {
    const at = (t.getTime() - startMs) / spanMs;
    if (range.step < 7 * 86400) {
      if (t.getDay() === 6) {
        const end = new Date(t);
        end.setDate(end.getDate() + 2);
        weekends.push([
          Math.max(0, at),
          Math.min(1, (end.getTime() - startMs) / spanMs),
        ]);
      } else if (t.getDay() === 0 && at <= 0) {
        const end = new Date(t);
        end.setDate(end.getDate() + 1);
        weekends.push([0, Math.min(1, (end.getTime() - startMs) / spanMs)]);
      }
    }
    if (at > 0 && index++ % every === 0 && at < 0.985) {
      ticks.push({ at, label: clock.day.format(t) });
    }
  }
  return { ticks, weekends };
}
