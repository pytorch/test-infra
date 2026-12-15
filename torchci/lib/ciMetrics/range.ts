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
  // Bucket label after "by"/"per" ("hour", "6 hours", "day", "week").
  word: string;
  // Bucket length (s) and count; aligned to stop, so the first may be short.
  step: number;
  n: number;
  // Trailing buckets whose jobs may still be running.
  fill: number;
  // Trailing buckets that are not over yet: the one in progress, if any.
  open: number;
  // Rolling trend window in buckets and as a label.
  trendSteps: number;
  trendWords: string;
}

export const CUSTOM_TIME_RANGE = -1;
export const YEAR_TO_DATE = -2;

// Trailing hours still filling: trunk runs take the longest, with a third
// of first-attempt successes taking over 4h and two in a hundred over 6h.
const FILL_HOURS = 6;

export function bucketSeconds(days: number): number {
  if (days <= 1) return HOUR;
  if (days <= 3) return 3 * HOUR;
  if (days <= 7) return 6 * HOUR;
  if (days <= 30) return 12 * HOUR;
  if (days <= 90) return DAY;
  return 7 * DAY;
}

export function bucketWord(stepSeconds: number): string {
  if (stepSeconds === HOUR) return "hour";
  if (stepSeconds === DAY) return "day";
  if (stepSeconds === 7 * DAY) return "week";
  return stepSeconds % DAY === 0
    ? `${stepSeconds / DAY} days`
    : `${stepSeconds / HOUR} hours`;
}

// Smoothing span: evens out day/night swings (<=7d) and weekends (<=90d).
function trendSpan(days: number): { seconds: number; words: string } {
  if (days <= 1) return { seconds: 6 * HOUR, words: "6h" };
  if (days <= 7) return { seconds: DAY, words: "1d" };
  if (days <= 90) return { seconds: 7 * DAY, words: "7d" };
  return { seconds: 28 * DAY, words: "28d" };
}

// The end of the hour (UTC day) that `seconds` falls in.
const unitEnd = (seconds: number, unit: number) =>
  Math.floor(seconds / unit) * unit + unit;

// Snaps a range out to query granularity: the start down, and the stop up to
// the end of the hour (day) it falls in, the one in progress at the latest.
// `nowSeconds` determines `fill` and `open` (a range that ended hours ago
// has nothing still filling).
export function rangeBetween(
  startSeconds: number,
  stopSeconds: number,
  nowSeconds: number = stopSeconds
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
  const step = bucketSeconds(Math.round(days * 24) / 24);
  const span = trendSpan(days);
  const n = Math.ceil((stop - start) / step);
  const filling = Math.ceil((stop - (nowSeconds - FILL_HOURS * HOUR)) / step);
  const open = Math.ceil((stop - nowSeconds) / step);
  return {
    start,
    stop,
    days,
    granularity,
    word: bucketWord(step),
    step,
    n,
    fill: Math.max(0, Math.min(n, filling)),
    open: Math.max(0, Math.min(n, open)),
    trendSteps: Math.max(1, Math.round(span.seconds / step)),
    trendWords: span.words,
  };
}

// The last `days` days, through the hour (day) in progress.
export function rangeOfLastDays(
  days: number,
  nowSeconds: number
): MetricsRange {
  const stop = unitEnd(nowSeconds, days > 30 ? DAY : HOUR);
  return rangeBetween(stop - days * DAY, stop, nowSeconds);
}

// Start of the UTC year containing `nowSeconds` (epoch seconds).
export function yearStart(nowSeconds: number): number {
  return Date.UTC(new Date(nowSeconds * 1000).getUTCFullYear(), 0, 1) / 1000;
}

// From the UTC year's start through the hour (day) in progress.
export function rangeOfYearToDate(nowSeconds: number): MetricsRange {
  return rangeBetween(
    yearStart(nowSeconds),
    unitEnd(nowSeconds, HOUR),
    nowSeconds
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
