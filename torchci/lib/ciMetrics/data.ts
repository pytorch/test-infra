// Shapes /metrics query rows into bucketed series and range figures.
// Queries bucket by the hour (UTC day past a month) or return events.

import { QUEUE_MIN_SECONDS, QUEUE_WARN_SECONDS } from "lib/ciMetrics/metrics";
import {
  bucketIndex,
  bucketSpan,
  bucketStarting,
  DAY,
  MetricsRange,
  parseQueryTime,
  rangeFraction,
} from "lib/ciMetrics/range";
import { Series } from "lib/ciMetrics/scale";
import {
  mean,
  quantileExact,
  roundHalfEven,
  Stat,
  STAT_LEVEL,
} from "lib/ciMetrics/stats";

const zeros = (n: number): number[] => Array.from({ length: n }, () => 0);
const nulls = (n: number): Series => Array.from({ length: n }, () => null);
const sum = (values: number[]) => values.reduce((total, x) => total + x, 0);

function indexOf(range: MetricsRange, value: string): number {
  return bucketIndex(range, parseQueryTime(value));
}

function sumsOf<Field extends string>(
  rows: ({ granularity_bucket: string } & Record<Field, number>)[],
  range: MetricsRange,
  fields: readonly Field[]
): Record<Field, number[]> {
  const sums = Object.fromEntries(
    fields.map((field) => [field, zeros(range.n)])
  ) as Record<Field, number[]>;
  for (const row of rows) {
    const i = indexOf(range, row.granularity_bucket);
    if (i < 0) continue;
    for (const field of fields) sums[field][i] += Number(row[field]);
  }
  return sums;
}

/* ── Commits red on main: what became of each commit ── */

interface CommitFateRow {
  granularity_bucket: string;
  red: number;
  flaky: number;
  pending: number;
  green: number;
  total: number;
}

export const FATES = ["green", "flaky", "red", "pending"] as const;
type Fate = (typeof FATES)[number];

interface CommitFates {
  series: Record<Fate, number[]>;
  total: Record<Fate, number> & { all: number };
}

export function commitFates(
  rows: CommitFateRow[],
  range: MetricsRange
): CommitFates {
  const series = sumsOf(rows, range, FATES);
  const total = {
    green: sum(series.green),
    flaky: sum(series.flaky),
    red: sum(series.red),
    pending: sum(series.pending),
    all: 0,
  };
  total.all = total.green + total.flaky + total.red + total.pending;
  return { series, total };
}

/* ── A share or a statistic per bucket, with what stands behind it ── */

export interface StatSeries {
  // Range figure and per-bucket values (null where empty).
  figure: number | null;
  values: Series;
  // Events behind each bucket's value and over the whole range.
  counts: number[];
  of: number;
}

export interface RateSeries extends StatSeries {
  // Matching events over the range (a share's k of n).
  hits: number;
}

function rateSeries(counts: number[], hits: number[]): RateSeries {
  const of = sum(counts);
  const k = sum(hits);
  return {
    figure: of ? (100 * k) / of : null,
    values: counts.map((count, i) => (count ? (100 * hits[i]) / count : null)),
    counts,
    of,
    hits: k,
  };
}

interface CommitRedRow {
  granularity_bucket: string;
  commits: number;
  broken_trunk_red: number;
  any_red: number;
}

// Matching master_commit_red_avg: broken trunk is red on the last attempt,
// flaky is red on any earlier attempt and not on the last.
export function commitRed(
  rows: CommitRedRow[],
  range: MetricsRange
): { red: RateSeries; flaky: RateSeries } {
  const { commits, broken_trunk_red, any_red } = sumsOf(rows, range, [
    "commits",
    "broken_trunk_red",
    "any_red",
  ]);
  return {
    red: rateSeries(commits, broken_trunk_red),
    flaky: rateSeries(
      commits,
      any_red.map((any, i) => any - broken_trunk_red[i])
    ),
  };
}

interface ForceMergeRow {
  granularity_bucket: string;
  total: number;
  with_failures_cnt: number;
  impatience_cnt: number;
}

export function forceMerges(
  rows: ForceMergeRow[],
  range: MetricsRange
): { failures: RateSeries; impatience: RateSeries } {
  const sums = sumsOf(rows, range, [
    "total",
    "with_failures_cnt",
    "impatience_cnt",
  ]);
  return {
    failures: rateSeries(sums.total, sums.with_failures_cnt),
    impatience: rateSeries(sums.total, sums.impatience_cnt),
  };
}

interface MergeRetryRow {
  granularity_bucket: string;
  prs: number;
  retried: number;
}

// Share of landings needing >1 merge attempt, in the landing's bucket
// (a reverted and re-landed PR counts each time).
export function mergeRetry(
  rows: MergeRetryRow[],
  range: MetricsRange
): RateSeries {
  const { prs, retried } = sumsOf(rows, range, ["prs", "retried"]);
  return rateSeries(prs, retried);
}

/* ── PR landing time: the page's Percentile of the merges ── */

// Row of pr_landing_time_historical; whole_range = 1 is the whole range.
export interface LandingTimeRow extends Record<Exclude<Stat, "avg">, number> {
  whole_range: number;
  bucket: string;
  prs: number;
  avg: number | null;
}

// Hours from first merge attempt to merge, in the merge's bucket.
// Unrounded: rounding a mean of seconds to 0.01h would format as "0.0s".
export function landingTime(
  rows: LandingTimeRow[],
  range: MetricsRange,
  stat: Stat
): StatSeries {
  const values = nulls(range.n);
  const counts = zeros(range.n);
  let figure: number | null = null;
  let of = 0;
  for (const row of rows) {
    const prs = Number(row.prs);
    // A range with no pull request still has its row, of nothing.
    if (!prs || row[stat] === null) continue;
    const value = Number(row[stat]);
    if (Number(row.whole_range) === 1) {
      figure = value;
      of = prs;
      continue;
    }
    const i = bucketStarting(range, parseQueryTime(row.bucket));
    if (i < 0) continue;
    values[i] = value;
    counts[i] = prs;
  }
  return { figure, values, counts, of };
}

interface LfRolloverRow {
  granularity_bucket: string;
  lf_jobs: number;
  jobs: number;
}

export function lfRollover(
  rows: LfRolloverRow[],
  range: MetricsRange
): RateSeries {
  const { jobs, lf_jobs } = sumsOf(rows, range, ["jobs", "lf_jobs"]);
  return rateSeries(jobs, lf_jobs);
}

/* ── Pushes to main: # commits, # reverts, and the time between pushes ── */

interface MainPushesRow {
  granularity_bucket: string;
  before_range: number;
  commits: number;
  reverts: number;
  pushes: number;
  first_push: string;
  last_push: string;
  longest_gap_s: number;
}

interface MainPushes {
  commits: number[];
  reverts: number[];
  totalCommits: number;
  totalReverts: number;
  totalPushes: number;
  // Longest gap without a push per bucket (seconds), including waits still
  // running at the bucket's end; null if no push is known before then.
  longestWait: Series;
}

// `readAt` is when the rows were read (epoch s): the wait still running in a
// bucket in progress runs to then, not to the bucket's end.
export function mainPushes(
  rows: MainPushesRow[],
  range: MetricsRange,
  readAt: number = Infinity
): MainPushes {
  const { commits, reverts, pushes } = sumsOf(
    rows.filter((row) => Number(row.before_range) !== 1),
    range,
    ["commits", "reverts", "pushes"]
  );
  const longestWait = nulls(range.n);
  // Rows with a push, oldest first (last push before the range, then in-range).
  const held = rows
    .filter((row) => Number(row.pushes) > 0)
    .map((row) => ({
      before: Number(row.before_range) === 1,
      first: parseQueryTime(row.first_push),
      last: parseQueryTime(row.last_push),
      inner: Number(row.longest_gap_s),
    }))
    .sort((a, b) => a.first - b.first);
  let at = 0;
  let lastPush: number | null = null;
  for (let i = 0; i < range.n; i++) {
    const { to } = bucketSpan(range, i);
    let worst: number | null = null;
    const widen = (wait: number) => {
      worst = worst === null ? wait : Math.max(worst, wait);
    };
    for (; at < held.length && held[at].first < to; at++) {
      const row = held[at];
      if (!row.before) {
        // Wait ending at this row's first push, then waits within the row.
        if (lastPush !== null) widen(row.first - lastPush);
        widen(row.inner);
      }
      lastPush = row.last;
    }
    // The wait still running when the bucket ends, or now if it has not.
    const end = i >= range.n - range.open ? Math.min(to, readAt) : to;
    if (lastPush !== null) widen(end - lastPush);
    longestWait[i] = worst;
  }
  return {
    commits,
    reverts,
    totalCommits: sum(commits),
    totalReverts: sum(reverts),
    totalPushes: sum(pushes),
    longestWait,
  };
}

/* ── viable/strict lag: the page's Percentile of the readings ── */

// Row of strict_lag_sec_historical, in seconds; whole_range = 1 is the whole
// range.
export interface StrictLagRow extends Record<Exclude<Stat, "avg">, number> {
  whole_range: number;
  bucket: string;
  readings: number;
  avg: number | null;
}

interface StrictLag extends StatSeries {
  // The longest lag of the range, in hours.
  peak: number | null;
}

// Hours viable/strict trails main by, read every 10 minutes: the statistic
// of each bucket's readings and of the range's.
export function strictLag(
  rows: StrictLagRow[],
  range: MetricsRange,
  stat: Stat
): StrictLag {
  const values = nulls(range.n);
  const counts = zeros(range.n);
  let figure: number | null = null;
  let peak: number | null = null;
  let of = 0;
  for (const row of rows) {
    const readings = Number(row.readings);
    // A range with no reading still has its row, of nothing.
    if (!readings || row[stat] === null) continue;
    const value = Number(row[stat]) / 3600;
    if (Number(row.whole_range) === 1) {
      figure = value;
      peak = Number(row.p100) / 3600;
      of = readings;
      continue;
    }
    const i = bucketStarting(range, parseQueryTime(row.bucket));
    if (i < 0) continue;
    values[i] = value;
    counts[i] = readings;
  }
  return { figure, values, counts, of, peak };
}

/* ── # disabled tests ── */

export interface DisabledTestsRow {
  // A UTC date: "2026-12-09".
  day: string;
  count: number;
  new: number;
  deleted: number;
}

interface DisabledDay {
  day: string;
  added: number;
  removed: number;
}

export interface DisabledTests {
  // Latest daily count at each bucket's end.
  values: Series;
  // Newly disabled tests in each bucket's day(s); null if no whole day fits.
  addedAt: (number | null)[];
  // Totals over UTC days held from their start.
  added: number;
  removed: number;
  days: DisabledDay[];
}

const utcDay = (seconds: number) =>
  new Date(seconds * 1000).toISOString().slice(0, 10);

// Start one UTC day early so the range's first day has a prior count.
export function disabledTestsStart(range: MetricsRange): number {
  return Math.floor(range.start / DAY) * DAY - DAY;
}

export function disabledTests(
  rows: DisabledTestsRow[],
  range: MetricsRange
): DisabledTests {
  const byDay = new Map(rows.map((row) => [row.day, row]));
  // Latest daily row at or before a time (a day or two may be missing).
  const at = (seconds: number) => {
    for (let back = 0; back < 5; back++) {
      const row = byDay.get(utcDay(seconds - back * DAY));
      if (row) return row;
    }
    return null;
  };
  const values: Series = [];
  for (let i = 0; i < range.n; i++) {
    const row = at(bucketSpan(range, i).to - 1);
    values.push(row ? Number(row.count) : null);
  }
  // Daily rows are rewritten through the UTC day (until 23:49). Count a day's
  // changes only when the range holds it from UTC midnight.
  const firstDay = utcDay(range.start);
  const fromItsStart = range.start % DAY === 0;
  const lastDay = utcDay(range.stop - 1);
  const days = rows
    .filter(
      (row) =>
        (fromItsStart ? row.day >= firstDay : row.day > firstDay) &&
        row.day <= lastDay
    )
    .sort((a, b) => (a.day < b.day ? -1 : 1))
    .map((row) => ({
      day: row.day,
      added: Number(row.new),
      removed: Number(row.deleted),
    }));
  const dayOf = new Map(days.map((day) => [day.day, day]));
  const addedAt: (number | null)[] = [];
  for (let i = 0; i < range.n; i++) {
    const { from, to } = bucketSpan(range, i);
    if (range.step < DAY) {
      addedAt.push(dayOf.get(utcDay(to - 1))?.added ?? null);
      continue;
    }
    // A day or more a bucket: the days whose last second falls in it.
    let total: number | null = null;
    for (
      let end = Math.ceil((from + 1) / DAY) * DAY - 1;
      end < to;
      end += DAY
    ) {
      const day = dayOf.get(utcDay(end));
      if (day) total = (total ?? 0) + day.added;
    }
    addedAt.push(total);
  }
  return {
    values,
    addedAt,
    added: sum(days.map((day) => day.added)),
    removed: sum(days.map((day) => day.removed)),
    days,
  };
}

// Lookback window (UTC days) for the latest count; the query includes the
// stop day, and snapshots may miss a day or two.
export function newestDisabledWindow(nowSeconds: number): {
  start: number;
  stop: number;
} {
  const today = Math.floor(nowSeconds / DAY) * DAY;
  return { start: today - 5 * DAY, stop: today };
}

export function newestDisabledCount(rows: DisabledTestsRow[]): number | null {
  let newest: DisabledTestsRow | null = null;
  for (const row of rows) {
    if (newest === null || row.day > newest.day) newest = row;
  }
  return newest === null ? null : Number(newest.count);
}

/* ── Time to Red Signal: one dot a failure ── */

interface TtrsRow {
  start_time: string;
  ttrs_mins: number;
}

interface TtrsEvent {
  // Plot x in [0, 1] and bucket index.
  x: number;
  bucket: number;
  minutes: number;
}

export interface TtrsEvents {
  events: TtrsEvent[];
  count: number;
  // Range figure, computed the way ttrs_percentiles computes the KPI's.
  figure: (_stat: Stat) => number | null;
}

export function ttrsEvents(rows: TtrsRow[], range: MetricsRange): TtrsEvents {
  const events: TtrsEvent[] = [];
  // Include every returned row in the figure, even if start_time is outside.
  const sorted: number[] = [];
  for (const row of rows) {
    const at = parseQueryTime(row.start_time);
    const minutes = Number(row.ttrs_mins);
    sorted.push(minutes);
    const bucket = bucketIndex(range, at);
    if (bucket >= 0) {
      events.push({ x: rangeFraction(range, at), bucket, minutes });
    }
  }
  sorted.sort((a, b) => a - b);
  events.sort((a, b) => a.x - b.x);
  return {
    events,
    count: sorted.length,
    figure: (stat) => {
      const value =
        stat === "avg" ? mean(sorted) : quantileExact(sorted, STAT_LEVEL[stat]);
      // ttrs_percentiles rounds its percentile to the minute.
      return value === null ? null : roundHalfEven(value);
    },
  };
}

/* ── The two TTS charts ── */

export interface WorkflowDurationRow extends Record<Stat, number> {
  name: string;
  whole_range: number;
  bucket: string;
  runs: number;
}

// A bucket's statistic read from fewer runs than this is not drawn.
const MIN_RUNS = 3;

// Workflow TTS in seconds, matching workflow_duration_percentile / _avg:
// case-insensitive name match, max across distinct spellings, no min-runs
// limit on the range figure. Buckets require MIN_RUNS; undrawn buckets still
// record their run count for readouts.
export function workflowTts(
  rows: WorkflowDurationRow[],
  range: MetricsRange,
  workflow: string,
  stat: Stat
): StatSeries {
  const mine = rows.filter((row) => row.name.toLowerCase() === workflow);
  let figure: number | null = null;
  let runs = 0;
  const values = nulls(range.n);
  const counts = zeros(range.n);
  for (const row of mine) {
    const value = Number(row[stat]);
    const rowRuns = Number(row.runs);
    if (Number(row.whole_range) === 1) {
      runs += rowRuns;
      if (figure === null || value > figure) figure = value;
      continue;
    }
    const i = bucketStarting(range, parseQueryTime(row.bucket));
    if (i < 0) continue;
    if (rowRuns < MIN_RUNS) {
      if (values[i] === null) counts[i] = Math.max(counts[i], rowRuns);
      continue;
    }
    const held = values[i];
    if (held === null || value > held) {
      values[i] = value;
      counts[i] = rowRuns;
    }
  }
  return { figure, values, counts, of: runs };
}

/* ── Workflow load ── */

export interface WorkflowLoadRow {
  bucket: string;
  name: string;
  seconds: number;
}

// Job hours by workflow, the largest first.
export interface WorkflowLoad {
  workflows: { name: string; total: number; series: number[] }[];
  total: number;
}

export function workflowLoad(
  rows: WorkflowLoadRow[],
  range: MetricsRange
): WorkflowLoad {
  const byName = new Map<string, number[]>();
  for (const row of rows) {
    const i = bucketStarting(range, parseQueryTime(row.bucket));
    if (i < 0) continue;
    if (!byName.has(row.name)) byName.set(row.name, zeros(range.n));
    byName.get(row.name)![i] += Number(row.seconds) / 3600;
  }
  const workflows = Array.from(byName, ([name, series]) => ({
    name,
    total: sum(series),
    series,
  })).sort((a, b) => b.total - a.total || (a.name < b.name ? -1 : 1));
  return { workflows, total: sum(workflows.map((flow) => flow.total)) };
}

/* ── Queue times historical: a row a machine type ── */

// Row of queue_waits_historical: what the jobs waiting for a machine type did
// in a bucket, from job records. Each group comes with its number of jobs,
// the longest any of them had waited (seconds), and that job's repository.
export interface QueueWaitRow {
  bucket: string;
  machine_type: string;
  // Jobs a runner took in the bucket.
  started: number;
  started_s: number;
  started_repo: string;
  // Jobs that ended in the bucket and that no runner had taken.
  never_started: number;
  never_started_s: number;
  never_started_repo: string;
  // Jobs still waiting when the bucket ended.
  queued: number;
  queued_s: number;
  queued_repo: string;
}

export interface QueueGridRow {
  name: string;
  // The longest wait of each bucket, in hours; 0 where no job waited.
  hours: number[];
  // What is behind it: the bucket's row, null where the type had no job.
  cells: (QueueWaitRow | null)[];
}

interface QueueGrid {
  // Machine types where a job waited an hour or more in the range, plus the
  // count of those that queued but never for an hour.
  rows: QueueGridRow[];
  calm: number;
}

const QUEUED_HOURS = QUEUE_MIN_SECONDS / 3600;
const LONG_HOURS = QUEUE_WARN_SECONDS / 3600;

// A bucket's wait is the longest of its three groups: a job counts whether a
// runner took it or not, and the cell's readout tables the three.
//
// Rows whose jobs have been queued an hour or more now lead, the longest
// first (as the live table orders them); then by the latest bucket that held
// an hour's wait, and by that wait.
export function queueGrid(
  rows: QueueWaitRow[],
  range: MetricsRange
): QueueGrid {
  const byName = new Map<string, QueueGridRow>();
  for (const row of rows) {
    const i = bucketStarting(range, parseQueryTime(row.bucket));
    if (i < 0) continue;
    let held = byName.get(row.machine_type);
    if (!held) {
      held = {
        name: row.machine_type,
        hours: zeros(range.n),
        cells: Array.from({ length: range.n }, () => null),
      };
      byName.set(row.machine_type, held);
    }
    held.hours[i] =
      Math.max(
        Number(row.started_s),
        Number(row.never_started_s),
        Number(row.queued_s)
      ) / 3600;
    held.cells[i] = row;
  }
  const long = (row: QueueGridRow) =>
    row.hours.some((value) => value >= LONG_HOURS);
  const queued = Array.from(byName.values()).filter((row) =>
    row.hours.some((value) => value >= QUEUED_HOURS)
  );
  const lastLong = (row: QueueGridRow) => {
    for (let i = range.n - 1; i >= 0; i--) {
      if (row.hours[i] >= LONG_HOURS) return i;
    }
    return -1;
  };
  // Seconds its jobs have queued so far, where that is an hour or more: those
  // still waiting in the bucket in progress.
  const longNow = (row: QueueGridRow) => {
    const queued =
      range.open > 0 ? Number(row.cells[range.n - 1]?.queued_s ?? 0) : 0;
    return queued >= QUEUE_WARN_SECONDS ? queued : 0;
  };
  const shown = queued.filter(long).sort((a, b) => {
    const last = lastLong(a);
    return (
      longNow(b) - longNow(a) ||
      lastLong(b) - last ||
      b.hours[last] - a.hours[last] ||
      (a.name < b.name ? -1 : 1)
    );
  });
  return { rows: shown, calm: queued.length - shown.length };
}

/* ── Job time-to-signal and Job duration ── */

// Row of tts_* or job_duration_* queries; figures in seconds.
export interface JobFigureRow {
  name: string;
  count: number;
  tts_sec?: number;
  duration_sec?: number;
}

export interface JobFigures {
  name: string;
  // On all branches, and on pushes to main only (null where main has none).
  all: number;
  allRuns: number;
  main: number | null;
  mainRuns: number;
}

// Joins all-branch and main rows, keeping all's order (figure * runs).
export function jobFigures(
  all: JobFigureRow[],
  main: JobFigureRow[],
  field: "tts_sec" | "duration_sec"
): JobFigures[] {
  const onMain = new Map(main.map((row) => [row.name, row]));
  return all.map((row) => {
    const other = onMain.get(row.name);
    return {
      name: row.name,
      all: Number(row[field]),
      allRuns: Number(row.count),
      main: other ? Number(other[field]) : null,
      mainRuns: other ? Number(other.count) : 0,
    };
  });
}

/* ── Failed Jobs Log Classifications ── */

interface LogCapturesRow {
  num: number;
  example: string;
  captures: string[];
  // [bucket start (Unix time), jobs] for each bucket that holds a job.
  buckets: [number, number][];
}

export interface LogCapture {
  captures: string[];
  example: string;
  count: number;
  series: number[];
}

interface LogCaptures {
  rows: LogCapture[];
  series: number[];
  total: number;
}

export function logCaptures(
  rows: LogCapturesRow[],
  range: MetricsRange
): LogCaptures {
  const total = zeros(range.n);
  const out = rows.map((row) => {
    const series = zeros(range.n);
    for (const [start, jobs] of row.buckets ?? []) {
      const i = bucketStarting(range, Number(start));
      if (i < 0) continue;
      series[i] += Number(jobs);
      total[i] += Number(jobs);
    }
    return {
      captures: row.captures ?? [],
      example: row.example ?? "",
      count: Number(row.num),
      series,
    };
  });
  return { rows: out, series: total, total: sum(out.map((row) => row.count)) };
}
