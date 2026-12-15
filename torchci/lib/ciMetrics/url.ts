// URL query encoding for Time Range (timeRange or startTime/stopTime) and
// Percentile (percentile). Defaults are omitted so the base URL is /metrics.

import {
  CUSTOM_TIME_RANGE,
  HOUR,
  Span,
  YEAR_TO_DATE,
} from "lib/ciMetrics/range";
import { Stat, STATS } from "lib/ciMetrics/stats";
import { UrlQuery } from "lib/tests/url";

export const RANGE_DAYS = [1, 3, 7, 14, 30, 90, 365] as const;

export const DEFAULT_DAYS = 7;
export const DEFAULT_STAT: Stat = "avg";

const YEAR_TO_DATE_WORD = "ytd";

export interface PageChoice {
  // Day count, YEAR_TO_DATE, or CUSTOM_TIME_RANGE (with `custom` set).
  days: number;
  custom: Span | null;
  stat: Stat;
}

const said = (value: string | string[] | undefined) =>
  Array.isArray(value) ? value[0] : value;

// UTC timestamp to the minute for URLs ("2026-12-01T08:00Z").
export function instantText(seconds: number): string {
  return `${new Date(seconds * 1000).toISOString().slice(0, 16)}Z`;
}

// Parses a UTC timestamp to epoch seconds; rejects missing zones and days a
// month does not have, which a browser would otherwise read as another time.
export function parseInstant(value: string | undefined): number | null {
  if (
    value === undefined ||
    !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?Z$/.test(value)
  ) {
    return null;
  }
  const seconds = Date.parse(value) / 1000;
  if (!Number.isFinite(seconds)) return null;
  return instantText(seconds) === `${value.slice(0, 16)}Z`
    ? Math.floor(seconds)
    : null;
}

// Decodes URL query into PageChoice, falling back to defaults. Named
// timeRange wins over startTime/stopTime; custom ranges are at least 1h.
export function choiceOfQuery(query: UrlQuery): PageChoice {
  const percentile = said(query.percentile);
  const stat = STATS.find((each) => each === percentile) ?? DEFAULT_STAT;
  const range = said(query.timeRange);
  if (range === YEAR_TO_DATE_WORD) {
    return { days: YEAR_TO_DATE, custom: null, stat };
  }
  const days = RANGE_DAYS.find((each) => String(each) === range);
  if (days !== undefined) return { days, custom: null, stat };
  const start = parseInstant(said(query.startTime));
  const stop = parseInstant(said(query.stopTime));
  if (start !== null && stop !== null && start < stop) {
    return {
      days: CUSTOM_TIME_RANGE,
      custom: { start: Math.min(start, stop - HOUR), stop },
      stat,
    };
  }
  return { days: DEFAULT_DAYS, custom: null, stat };
}

// Encodes PageChoice as query params; omitted/default keys are undefined so
// merging into the URL removes them.
export function queryOfChoice(choice: PageChoice): UrlQuery {
  const byHand = choice.days === CUSTOM_TIME_RANGE ? choice.custom : null;
  return {
    timeRange:
      byHand !== null ||
      choice.days === DEFAULT_DAYS ||
      choice.days === CUSTOM_TIME_RANGE
        ? undefined
        : choice.days === YEAR_TO_DATE
        ? YEAR_TO_DATE_WORD
        : String(choice.days),
    startTime: byHand === null ? undefined : instantText(byHand.start),
    stopTime: byHand === null ? undefined : instantText(byHand.stop),
    percentile: choice.stat === DEFAULT_STAT ? undefined : choice.stat,
  };
}

export function sameSpan(a: Span | null, b: Span | null): boolean {
  if (a === null || b === null) return a === b;
  return (
    instantText(a.start) === instantText(b.start) &&
    instantText(a.stop) === instantText(b.stop)
  );
}
