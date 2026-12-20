// Per-part SWR query hooks: parts fetch independently, deduplicate matching
// requests, shimmer on a new choice, and hold prior data across refreshes.

import { bucketIndex, MetricsRange, rangeParams } from "lib/ciMetrics/range";
import { Stat } from "lib/ciMetrics/stats";
import { useEffect, useMemo, useRef, useSyncExternalStore } from "react";
import useSWR from "swr";

export interface Selection {
  // Active series range; advances on the hour.
  range: MetricsRange;
  stat: Stat;
  // Stable key for the selected range; unchanged across hourly rollovers.
  choice: string;
  // Current whole hour (epoch s), distinct from a custom range's stop.
  now: number;
}

export const seriesParams = (range: MetricsRange) => ({
  ...rangeParams(range),
  granularity: range.granularity,
});

export const bucketParams = (range: MetricsRange) => ({
  ...rangeParams(range),
  bucketSeconds: range.step,
});

// Refresh every 5 minutes and on tab focus (throttled to 1 minute since
// each part fetches independently).
const REFRESH_MS = 5 * 60 * 1000;
const FOCUS_THROTTLE_MS = 60 * 1000;

// Response arrival time (epoch s) per rows array, for "ago" readings.
const answeredAt = new WeakMap<object, number>();

async function fetchRows(url: string): Promise<unknown[]> {
  const response = await fetch(url);
  if (!response.ok) {
    throw new Error(`The query failed (HTTP ${response.status}).`);
  }
  const rows = await response.json();
  if (!Array.isArray(rows)) {
    throw new Error("The query did not return rows.");
  }
  answeredAt.set(rows, Date.now() / 1000);
  return rows;
}

/* ── When the page last heard from the database ── */

let lastAnswer: number | null = null;
const listeners = new Set<() => void>();

function noteAnswer() {
  lastAnswer = Date.now();
  listeners.forEach((listener) => listener());
}

const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
};

// Reset on unmount so a later visit does not show a prior visit's time.
export function forgetLastAnswer() {
  lastAnswer = null;
  listeners.forEach((listener) => listener());
}

// Newest query response time across the page (epoch ms), or null.
export function useLastAnswer(): number | null {
  return useSyncExternalStore(
    subscribe,
    () => lastAnswer,
    () => null
  );
}

/* ── A query's rows, with what they were asked for ── */

interface Loaded<Row, Ctx> {
  rows: Row[];
  ctx: Ctx;
  // Response arrival time, in epoch seconds.
  at: number;
}

export interface PartStatus {
  ready: boolean;
  error: Error | undefined;
  retry: () => void;
}

interface QueryResult<Row, Ctx> extends PartStatus {
  loaded: Loaded<Row, Ctx> | undefined;
}

function queryUrl(query: string, params: object): string {
  return `/api/clickhouse/${encodeURIComponent(
    query
  )}?parameters=${encodeURIComponent(JSON.stringify(params))}`;
}

function useRows(query: string, params: object) {
  return useSWR<unknown[]>(queryUrl(query, params), fetchRows, {
    refreshInterval: REFRESH_MS,
    focusThrottleInterval: FOCUS_THROTTLE_MS,
    onSuccess: noteAnswer,
  });
}

export type Activity =
  | "tts_pull"
  | "tts_trunk"
  | "ttrs"
  | "load"
  | "failed"
  | "merge";

// SWR shares these two small snapshots across the charts. They never block
// the data, and a missing or failed snapshot is no evidence of pending work.
// Key jobs by the displayed range for PR eligibility and a fresh snapshot
// when the hour rolls over. Held charts still use their own bucket boundaries.
export function usePendingBuckets(range: MetricsRange, metric: Activity) {
  const { data, error } = useRows(
    metric === "merge"
      ? "ci_metrics_pending_merges"
      : "ci_metrics_pending_jobs",
    metric === "merge" ? {} : rangeParams(range)
  );
  return useMemo(() => {
    const buckets = new Set<number>();
    if (!data || error) return buckets;
    for (const row of data as { time: number; metric?: Activity }[]) {
      if (metric !== "merge" && row.metric !== metric) continue;
      const i = bucketIndex(range, Number(row.time));
      if (i >= 0) buckets.add(i);
    }
    return buckets;
  }, [data, error, metric, range]);
}

// Keeps `ctx` paired with `params`'s rows; holds prior rows only while `choice`
// is unchanged so a new choice shimmers.
export function useMetricsQuery<Row, Ctx>(
  query: string,
  params: object,
  ctx: Ctx,
  choice: string
): QueryResult<Row, Ctx> {
  const { data, error, mutate } = useRows(query, params);
  const fresh = useMemo<Loaded<Row, Ctx> | undefined>(
    () =>
      data === undefined
        ? undefined
        : {
            rows: data as Row[],
            ctx,
            at: answeredAt.get(data) ?? Date.now() / 1000,
          },
    [data, ctx]
  );
  const held = useRef<{ loaded: Loaded<Row, Ctx>; choice: string } | null>(
    null
  );
  useEffect(() => {
    if (fresh !== undefined) held.current = { loaded: fresh, choice };
  }, [fresh, choice]);
  const loaded =
    fresh ??
    (held.current !== null && held.current.choice === choice
      ? held.current.loaded
      : undefined);
  return {
    loaded,
    ready: loaded !== undefined,
    error: loaded === undefined ? error : undefined,
    retry: () => {
      void mutate();
    },
  };
}

export function useNowQuery<Row>(query: string, params: object) {
  return useMetricsQuery<Row, null>(query, params, null, "now");
}

// Range query + memoized `shape`; pass extra values `shape` reads in `deps`.
// `shape` is also told when the rows arrived (epoch s), for what a bucket in
// progress has to measure up to the present.
export function useRangeQuery<Row, View>(
  sel: Selection,
  query: string,
  params: object,
  shape: (_rows: Row[], _range: MetricsRange, _at: number) => View,
  deps: unknown[] = []
) {
  const result = useMetricsQuery<Row, MetricsRange>(
    query,
    params,
    sel.range,
    sel.choice
  );
  const loaded = result.loaded;
  const shaped = useMemo(
    () =>
      loaded
        ? { range: loaded.ctx, view: shape(loaded.rows, loaded.ctx, loaded.at) }
        : null,
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [loaded, ...deps]
  );
  return { ...result, shaped };
}

export function settled(...results: PartStatus[]): PartStatus {
  return {
    ready: results.every((result) => result.ready),
    error: results.find((result) => result.error !== undefined)?.error,
    retry: () => results.forEach((result) => result.error && result.retry()),
  };
}
