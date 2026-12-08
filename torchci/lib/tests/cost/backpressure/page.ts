// The backpressure simulator page, /tests/[organization]/[repo]/cost/
// backpressure: the two backpressure rules (sustained growth and
// surge) replayed in the browser on push:main runner-hours per commit from
// GET /api/tests/cost/trend. The page reads and writes its URL
// with these definitions (decodePageQuery, pageUrlParams; urlState.ts) and
// the API document lists the page from them. Zod and the registry only: the
// page imports this module into the browser.
import { type ParameterDefinition, parameterSchema } from "lib/api/parameters";
import {
  DEFAULT_TREND_SPLIT,
  TREND_SPLITS,
  type TrendSplit,
} from "lib/api/tests/cost/windows";
import { z } from "zod/v4";

export const BACKPRESSURE_PAGE_PATH =
  "/tests/{organization}/{repo}/cost/backpressure";

export function backpressurePagePath(repo: string): string {
  return `/tests/${repo}/cost/backpressure`;
}

// The simulator's hours split: occupancy, the cost page's (here, so the
// page's definitions and its URL state share it without a cycle).
export const DEFAULT_SPLIT: TrendSplit = DEFAULT_TREND_SPLIT;

const DAY = /^\d{4}-\d{2}-\d{2}$/;

function day(description: string) {
  return {
    encoding: "single",
    schema: z
      .string()
      .regex(DAY, { error: "must be a UTC day, 2026-11-16" })
      .optional()
      .describe(description),
  } as const satisfies ParameterDefinition;
}

function amount(min: number, max: number, description: string) {
  return {
    encoding: "single",
    schema: z.coerce
      .number()
      .min(min)
      .max(max)
      .optional()
      .describe(description),
  } as const satisfies ParameterDefinition;
}

function count(min: number, max: number, description: string) {
  return {
    encoding: "single",
    schema: z.coerce
      .number()
      .int()
      .min(min)
      .max(max)
      .optional()
      .describe(description),
  } as const satisfies ParameterDefinition;
}

function flag(fallback: "0" | "1", description: string) {
  return {
    encoding: "single",
    schema: z.enum(["0", "1"]).default(fallback).describe(description),
  } as const satisfies ParameterDefinition;
}

export const BACKPRESSURE_PAGE_PARAMETER_DEFINITIONS = {
  bw0: day(
    "First day of the baseline window B is pooled over. 2026-11-09 when absent (a fixed reference week, so a bare link always uses the same baseline)."
  ),
  bw1: day("Last day of the baseline window. 2026-11-15 when absent."),
  ev0: day("First day the rules are replayed on. 2026-11-16 when absent."),
  ev1: day(
    "Last day the rules are replayed on. The last whole day of the trend when absent."
  ),
  pct: amount(
    0,
    10,
    "Sustained: the allowed rise as a share of the baseline, 0.25 when absent. The allowed rise A = max(pct × B, the floor)."
  ),
  fc: amount(
    0,
    50,
    "The floor of the allowed rise for CPU groups, in runner-hours per commit; 0.5 when absent."
  ),
  fg: amount(
    0,
    50,
    "The floor of the allowed rise for GPU groups, in runner-hours per commit; 0.25 when absent."
  ),
  win: count(
    1,
    56,
    "Sustained: the calendar days pooled into one value, 5 when absent."
  ),
  close: amount(
    0,
    1,
    "Sustained: an open Issue closes below B + close × A; 0.8 when absent."
  ),
  k: count(
    1,
    28,
    "Sustained: opens on k breaches of the last n checks; 1 when absent."
  ),
  n: count(1, 28, "Sustained: the checks k is counted over; 1 when absent."),
  ck: count(
    1,
    28,
    "Sustained: closes after this many days below the close line in a row; 1 when absent."
  ),
  sk: count(
    1,
    10,
    "Surge: the last sk weekdays (days, with swd=0) pooled; 2 when absent."
  ),
  swd: flag("1", "Surge: 1 checks weekdays only (the default), 0 every day."),
  sref: count(
    1,
    56,
    "Surge: the calendar days before the checked days they are compared with; 7 when absent."
  ),
  sfrac: amount(
    0,
    10,
    "Surge: fires when the rise is above max(sfrac × A, the floor); 0.5 when absent."
  ),
  smin: count(
    0,
    100000,
    "Surge: the pushes the checked days need, 0 when absent."
  ),
  cut: amount(
    0,
    100,
    "Owners whose baseline over the tracked groups is at least this many runner-hours per commit get their own series; the rest are summed into one clustered long tail per group. 0.5 when absent."
  ),
  clu: {
    encoding: "single",
    schema: z
      .enum(["evaluate", "display"])
      .default("evaluate")
      .describe(
        "The clustered long tail: evaluate (the default) or display, shown and not evaluated."
      ),
  },
  hz: count(
    0,
    26,
    "Synthetic weeks after the data, each day repeating the latest real day on its weekday; 0 when absent."
  ),
  split: {
    encoding: "single",
    schema: z
      .enum(TREND_SPLITS)
      .default(DEFAULT_SPLIT)
      .describe(
        "How each job's runner-hours are split among its test files: occupancy, each moment shared by the files running then, as the cost page splits them (the default); or test_ratio, by each file's share of the job's test time."
      ),
  },
  grain: {
    encoding: "single",
    schema: z
      .enum(["capacity", "machine", "runner"])
      .default("capacity")
      .describe(
        "What a series groups runner labels by: capacity (elastic CPU, elastic GPU, fixed; the default), machine or runner label."
      ),
  },
  group: {
    encoding: "repeat",
    schema: z
      .array(z.string())
      .optional()
      .describe(
        "The tracked groups of the grain, repeated: elastic_cpu, elastic_gpu, fixed, m:<machine> or l:<runner label>; none for no group. The grain's elastic groups when absent."
      ),
  },
  rule: {
    encoding: "single",
    schema: z
      .enum(["sustained", "surge"])
      .default("sustained")
      .describe("The rule the alert history and the series show."),
  },
  series: {
    encoding: "single",
    schema: z
      .string()
      .optional()
      .describe(
        "The series shown, <owner>|<group>: functorch|elastic_gpu when absent; clustered for the long tail."
      ),
  },
  bd: {
    encoding: "single",
    schema: z
      .enum(["none", "machine", "runner"])
      .default("none")
      .describe("What the series is broken down by."),
  },
  settings: flag("0", "1 opens the detector settings."),
  history: flag("0", "1 opens the alert history."),
  tail: flag(
    "1",
    "0 hides the clustered long tail and its owners from the alert history; the replay is unchanged."
  ),
  ind: flag(
    "0",
    "1 lists the owners under the cutoff that would breach if tracked individually; never counted."
  ),
  grains: flag("0", "1 opens the detector results by grain."),
  cmp: flag(
    "0",
    "1 opens the comparison of the two hours splits: the same replay on the other split's trend."
  ),
  wi: {
    encoding: "repeat",
    schema: z
      .array(z.string())
      .optional()
      .describe(
        "What-ifs, repeated: <kind><percent>@<day>[/<ramp days>]|<group>|<owner>, as step+40@2026-12-01|elastic_cpu|core_tests; kind is step, ramp or spike, and owner may be *tracked or *untracked."
      ),
  },
  ok: {
    encoding: "repeat",
    schema: z
      .array(z.string())
      .optional()
      .describe(
        "Approved baseline changes (what-ifs), repeated: <day>|<group>|<owner>, as 2026-12-01|elastic_gpu|functorch; the series' baseline becomes its pooled value on that day from the day after, and an open sustained Issue closes as approved. The clustered long tail's owner is clustered."
      ),
  },
  tab: {
    encoding: "single",
    schema: z
      .enum(["alerts", "noise", "buckets", "baseline"])
      .default("alerts")
      .describe(
        "The view: alerts (the replay), noise (series that fire repeatedly, with replay experiments), buckets (what goes into each capacity bucket) or baseline (a read-only freeze preview)."
      ),
  },
  tree: {
    encoding: "single",
    schema: z
      .enum(["machine", "label"])
      .default("machine")
      .describe(
        "The buckets view's tree: machine (capacity, machine, runner label, owner) or label (capacity, runner label, owner)."
      ),
  },
  twin: {
    encoding: "single",
    schema: z
      .enum(["baseline", "last5", "last28"])
      .default("baseline")
      .describe(
        "The buckets view's days: the baseline window, or the last 5 or 28 whole days."
      ),
  },
  ov: {
    encoding: "single",
    schema: z
      .string()
      .optional()
      .describe(
        "Series overrides: <owner>|<group>|<grain>:<setting>=<value>,… separated by ;, as functorch|elastic_gpu|capacity:ck=2. Rule settings only (pct, fc, fg, win, close, k, n, ck, sk, sref, sfrac, smin), on that exact series; inactive while the series isn't replayed."
      ),
  },
  vd: {
    encoding: "repeat",
    schema: z
      .array(z.string())
      .optional()
      .describe(
        "Series reviews, repeated: <verdict>|<group>|<owner>, verdict nuisance, expected_growth or regression; unreviewed when absent. They gate the Noise view's experiments."
      ),
  },
  nc: count(
    1,
    10,
    "A series fires repeatedly when this many Issues open within ns days; 2 when absent."
  ),
  ns: count(
    1,
    28,
    "The consecutive days nc Issues must open within; 7 when absent."
  ),
  np: flag("0", "1 adds provisional days to the Noise view's replay."),
  nw: flag(
    "0",
    "1 adds the what-ifs and their synthetic weeks to the Noise view's replay."
  ),
  nall: flag("0", "1 lists every eligible series in the Noise view."),
} as const satisfies Record<string, ParameterDefinition>;

export const BackpressurePageQuerySchema = parameterSchema(
  BACKPRESSURE_PAGE_PARAMETER_DEFINITIONS
);
