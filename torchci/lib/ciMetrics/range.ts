// Time ranges and bucket geometry for /metrics. Ranges end on a whole hour
// (UTC day past a month) so hourly/daily query rows sum cleanly into buckets.
// A range that reaches the present ends with the hour (day) in progress, so
// its last bucket holds what has happened so far.

export const HOUR = 3600;
export const DAY = 86400;

type QueryGranularity = "hour" | "day";

export interface MetricsRange {
  // [start, stop) in epoch seconds; `stop` is ahead of the present while the
  // range's last hour (day) is in progress.
  start: number;
  stop: number;
  days: number;
  granularity: QueryGranularity;
  // Bucket length (s) and count; aligned to stop, so the first may be short.
  step: number;
  n: number;
  // Trailing buckets that are not over yet: the one in progress, if any.
  open: number;
  // Rolling trend window in buckets and as a label.
  trendSteps: number;
  trendWords: string;
}

export const CUSTOM_TIME_RANGE = -1;
export const YEAR_TO_DATE = -2;

export function spanText(seconds: number) {
  const days = Math.floor(seconds / DAY);
  const hours = (seconds % DAY) / HOUR;
  return [days && `${days}d`, hours && `${hours}h`].filter(Boolean).join(" ");
}

// The menu and automatic defaults share the same ordered set of intervals.
const ROLLUPS = [
  { step: HOUR, maxDays: 1 },
  { step: 3 * HOUR, maxDays: 3 },
  { step: 6 * HOUR, maxDays: 7 },
  { step: 12 * HOUR, maxDays: 30 },
  { step: DAY, maxDays: 90 },
  { step: 7 * DAY, maxDays: Infinity },
];

export function bucketSeconds(days: number): number {
  return ROLLUPS.find(({ maxDays }) => days <= maxDays)!.step;
}

export function parseRollup(value: string | undefined): number | undefined {
  if (value === undefined) return undefined;
  return ROLLUPS.find(({ step }) => spanText(step) === value)?.step;
}

// The queue grid draws one cell per machine type per bucket. Keep manual
// rollups bounded while still allowing a year by day or two weeks by hour.
const MAX_MANUAL_BUCKETS = 400;

// The menu and shared links must agree. Always keep the automatic step,
// even for multi-year custom ranges, and never split a query row.
export function rollupSteps(
  range: Pick<MetricsRange, "start" | "stop" | "granularity">
) {
  const unit = range.granularity === "day" ? DAY : HOUR;
  const duration = range.stop - range.start;
  const automatic = bucketSeconds(duration / DAY);
  return ROLLUPS.map(({ step }) => step).filter(
    (step) =>
      step === automatic ||
      (step % unit === 0 &&
        step <= duration &&
        duration / step <= MAX_MANUAL_BUCKETS)
  );
}

// Smoothing span: evens out day/night swings (<=7d) and weekends (<=90d).
function trendSpan(days: number): number {
  if (days <= 1) return 6 * HOUR;
  if (days <= 7) return DAY;
  if (days <= 90) return 7 * DAY;
  return 28 * DAY;
}

// The end of the hour (UTC day) that `seconds` falls in.
const unitEnd = (seconds: number, unit: number) =>
  Math.floor(seconds / unit) * unit + unit;

// Snaps a range out to query granularity: the start down, and the stop up to
// the end of the hour (day) it falls in, the one in progress at the latest.
export function rangeBetween(
  startSeconds: number,
  stopSeconds: number,
  nowSeconds: number = stopSeconds,
  rollup?: number
): MetricsRange {
  const asked = Math.max(0, stopSeconds - startSeconds) / DAY;
  const granularity: QueryGranularity = asked > 31 ? "day" : "hour";
  const unit = granularity === "day" ? DAY : HOUR;
  const stop = Math.min(
    Math.ceil(stopSeconds / unit) * unit,
    unitEnd(nowSeconds, unit)
  );
  // A range holds a bucket at least.
  const start = Math.min(Math.floor(startSeconds / unit) * unit, stop - unit);
  const days = (stop - start) / DAY;
  const step =
    rollup !== undefined &&
    rollupSteps({ start, stop, granularity }).includes(rollup)
      ? rollup
      : bucketSeconds(days);
  // A one-bucket trend would just trace the data line.
  const trendSteps = Math.max(2, Math.round(trendSpan(days) / step));
  const n = Math.ceil((stop - start) / step);
  const open = Math.ceil((stop - nowSeconds) / step);
  return {
    start,
    stop,
    days,
    granularity,
    step,
    n,
    open: Math.max(0, Math.min(n, open)),
    trendSteps,
    trendWords: spanText(trendSteps * step),
  };
}

// The last `days` days, through the hour (day) in progress.
export function rangeOfLastDays(
  days: number,
  nowSeconds: number,
  rollup?: number
): MetricsRange {
  const stop = unitEnd(nowSeconds, days > 30 ? DAY : HOUR);
  return rangeBetween(stop - days * DAY, stop, nowSeconds, rollup);
}

// Start of the UTC year containing `nowSeconds` (epoch seconds).
export function yearStart(nowSeconds: number): number {
  return Date.UTC(new Date(nowSeconds * 1000).getUTCFullYear(), 0, 1) / 1000;
}

// From the UTC year's start through the hour (day) in progress.
export function rangeOfYearToDate(
  nowSeconds: number,
  rollup?: number
): MetricsRange {
  return rangeBetween(
    yearStart(nowSeconds),
    unitEnd(nowSeconds, HOUR),
    nowSeconds,
    rollup
  );
}

export interface Span {
  start: number;
  stop: number;
}

// Moves one end of `span` to `seconds`. Pushing an end past the other shifts
// the other to preserve length; clamped to <= nowSeconds and >= 1h.
export function moveSpanEnd(
  span: Span,
  end: "start" | "stop",
  seconds: number,
  nowSeconds: number
): Span {
  const length = span.stop - span.start;
  let start = end === "start" ? seconds : span.start;
  let stop = end === "stop" ? seconds : span.stop;
  if (stop - start < HOUR) {
    if (end === "start") stop = start + length;
    else start = stop - length;
  }
  stop = Math.min(stop, nowSeconds);
  start = Math.min(start, stop - HOUR);
  return { start, stop };
}

// Start of the first bucket if it were whole (may precede range.start).
export function rangeOrigin(range: MetricsRange): number {
  return range.stop - range.n * range.step;
}

// Position in [0, 1] across equal-width plotted buckets.
export function rangeFraction(range: MetricsRange, seconds: number): number {
  return (seconds - rangeOrigin(range)) / (range.n * range.step);
}

// The bucket a time falls in, or -1 outside the range.
export function bucketIndex(range: MetricsRange, seconds: number): number {
  if (seconds < range.start || seconds >= range.stop) return -1;
  return Math.floor((seconds - rangeOrigin(range)) / range.step);
}

// Bucket index for query-bucketed rows (`bucketSeconds`): queries count
// buckets back from `stop`, so bucket 0 starts at `rangeOrigin` (possibly
// before `range.start`). Returns -1 if outside the range.
export function bucketStarting(range: MetricsRange, seconds: number): number {
  const i = Math.round((seconds - rangeOrigin(range)) / range.step);
  return i >= 0 && i < range.n ? i : -1;
}

// A bucket's own span, [from, to): the first one starts with the range.
export function bucketSpan(
  range: MetricsRange,
  i: number
): { from: number; to: number } {
  const from = rangeOrigin(range) + i * range.step;
  return { from: Math.max(from, range.start), to: from + range.step };
}

// ClickHouse UTC timestamp to the millisecond, with no trailing Z.
export function queryTime(seconds: number): string {
  return new Date(seconds * 1000).toISOString().replace("Z", "");
}

export function rangeParams(range: MetricsRange): {
  startTime: string;
  stopTime: string;
} {
  return {
    startTime: queryTime(range.start),
    stopTime: queryTime(range.stop),
  };
}

// Parses ClickHouse UTC Date, DateTime, or DateTime64 strings to epoch
// seconds.
export function parseQueryTime(value: string): number {
  const text = value.length === 10 ? `${value}T00:00:00Z` : value;
  return Date.parse(text.endsWith("Z") ? text : `${text}Z`) / 1000;
}
