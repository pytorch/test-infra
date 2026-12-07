// The windows the cost page offers: the last whole UTC days, ending at the
// start of today. Plain constants, so the page and the endpoint share them.
export const COST_WINDOWS = ["1d", "3d", "7d"] as const;
export type CostWindow = (typeof COST_WINDOWS)[number];

// A week holds the busy weekdays and the quiet weekend both, so its daily
// average scales to a year without one day's skew.
export const DEFAULT_COST_WINDOW: CostWindow = "7d";

export const COST_WINDOW_DAYS: Record<CostWindow, number> = {
  "1d": 1,
  "3d": 3,
  "7d": 7,
};

export const COST_WINDOW_LABELS: Record<CostWindow, string> = {
  "1d": "1 day",
  "3d": "3 days",
  "7d": "7 days",
};

// The trend's rollups, each period a UTC day, a week from Monday or a
// calendar month, and how many each answer reaches back, the current period
// (through yesterday) included: six weeks of days, half a year of weeks, a
// year and a month of months. A period holds about as many owner and runner
// label cells as a day does, so every rollup's answer stays a few tens of
// thousands of cells (lib/api/tests/cost/query-validation.md).
export const TREND_ROLLUPS = ["day", "week", "month"] as const;
export type TrendRollup = (typeof TREND_ROLLUPS)[number];
export const DEFAULT_TREND_ROLLUP: TrendRollup = "day";

export const TREND_PERIODS: Record<TrendRollup, number> = {
  day: 42,
  week: 26,
  month: 13,
};

// The most periods a trend may ask for with periods=: day matches
// MAX_CHANGE_DAYS, so a year of daily bars (plus slack) fits in one answer.
export const TREND_MAX_PERIODS: Record<TrendRollup, number> = {
  day: 400,
  week: 60,
  month: 14,
};

// How the trend splits each test job's wall time among its test files:
// occupancy, each moment shared evenly by the files running then (the cost
// page's split), or test_ratio, by each file's share of the job's test time,
// which does not depend on the order tests run in. Both add up to the job's
// wall time.
export const TREND_SPLITS = ["occupancy", "test_ratio"] as const;
export type TrendSplit = (typeof TREND_SPLITS)[number];
export const DEFAULT_TREND_SPLIT: TrendSplit = "occupancy";

// How many days before today a trend's daily totals reach at least, so the
// page's presets (lib/tests/cost/select.ts presetRanges) know every day of
// their A and B, whatever the periods asked: month over month reaches
// furthest. With L = today − 2 (yesterday still filling) on a month's
// second-to-last day, B is the month before L's and A the one before that:
// on January 1, L = December 30 and A starts October 1, 92 days back
// (test/api/tests/cost/trend.test.ts checks every day of eight years). 28 vs
// 28 reaches 57 days back, week over week 21.
export const PRESET_LOOKBACK_DAYS = 92;
