import { type ParameterDefinition, parameterSchema } from "lib/api/parameters";
import {
  type Attribution,
  ATTRIBUTIONS,
  type Day,
  type DayRange,
} from "lib/api/tests/cost/contracts";
import { decodePageQuery } from "lib/api/tests/pages/parameters";
import { CAPACITY_BUCKETS, type CapacityBucket } from "lib/tests/cost/capacity";
import {
  boundRange,
  DEFAULT_GROWTH_PCT,
  DEFAULT_GROWTH_RANGE,
  DEFAULT_GROWTH_WINDOW,
  type EnteredBaselines,
  GROWTH_RANGES,
  type GrowthRange,
  type GrowthWindow,
  isGrowthRange,
  isGrowthWindow,
  MAX_GROWTH_PCT,
  resolveBaseline,
} from "lib/tests/cost/growth";
import type { CostRouter } from "lib/tests/cost/urlState";
import { mergedUrlQuery, type UrlQuery } from "lib/tests/url";
import { z } from "zod/v4";

// The cost page's Growth tab, /tests/[organization]/[repo]/cost/growth, and
// its URL: the owner, the attribution, the pooled window, the baseline's
// first and last days, the growth allowed, the days shown, the buckets drawn
// and the baselines typed in, each left off at its default so a bare URL is
// the defaults and a link carries only the choices made. The owner's and the
// baseline's defaults come from the answer (growth.ts defaultOwner,
// defaultBaseline over the days shown), so the state holds null for them
// until a choice is made. An owner once named stays named, even the default's
// (Show and the window move the default), and typed baselines are written
// with the owner and attribution they were typed for, so they never pass to
// another; baseline days once set are written whole and kept until Reset
// (null), even on the default's days, so they stay put when Show moves the
// default. Nothing is checked against an answer here: an owner the data lacks
// stays in the URL (growth.ts resolveOwner). The definitions also list the
// page's parameters in /api/openapi.json, as the cost page's do.
export const GROWTH_PAGE_PATH = "/tests/{organization}/{repo}/cost/growth";

// The tab's path for a repository given as owner/name, with no parameters.
export function growthPagePath(repo: string): string {
  return `/tests/${repo}/cost/growth`;
}

// GROWTH_WINDOWS as the URL writes them.
const WINDOW_VALUES = [
  "3d",
  "5d",
  "7d",
] as const satisfies readonly `${GrowthWindow}d`[];
const DAY = /^\d{4}-\d{2}-\d{2}$/;

// The buckets as the URL names them: buckets=cpu,gpu,fixed,
// baseline=cpu:33.00,gpu:13.49.
export const BUCKET_PARAM: Record<CapacityBucket, string> = {
  elastic_cpu: "cpu",
  elastic_gpu: "gpu",
  fixed: "fixed",
};
const BUCKET_VALUES = ["cpu", "gpu", "fixed"] as const;
const bucketOf = (param: string): CapacityBucket | undefined =>
  CAPACITY_BUCKETS.find((b) => BUCKET_PARAM[b] === param);
const RANGE_VALUES = GROWTH_RANGES.map(String) as [string, ...string[]];
const ENTERED = /^(cpu|gpu|fixed):(\d+(?:\.\d+)?)$/;

// The tab's split of each test job's time among its files when the URL names
// none: test ratio, steadier day to day than the API's occupancy.
export const DEFAULT_GROWTH_ATTRIBUTION: Attribution = "test_ratio";

// The buckets drawn when the URL names none: the elastic two (fixed is for
// information only).
export const DEFAULT_GROWTH_BUCKETS: readonly CapacityBucket[] = [
  "elastic_cpu",
  "elastic_gpu",
];

export const GROWTH_PAGE_PARAMETER_DEFINITIONS = {
  owner: {
    encoding: "single",
    schema: z
      .string()
      .optional()
      .describe(
        "The test file owner shown, as GET /api/tests/cost/trend names it, a bucket such as unattributed:no_owner included. The owner with the most push:main runner-hours when absent."
      ),
  },
  attribution: {
    encoding: "single",
    schema: z
      .enum(ATTRIBUTIONS)
      .default(DEFAULT_GROWTH_ATTRIBUTION)
      .describe(
        "How each test job's runner time is split among its test files (Split by), as GET /api/tests/cost/trend takes it: test_ratio, by each file's share of the job's test time; occupancy, among the files running at each moment. test_ratio when absent. A new one drops the baselines typed in."
      ),
  },
  window: {
    encoding: "single",
    schema: z
      .enum(WINDOW_VALUES)
      .default(`${DEFAULT_GROWTH_WINDOW}d`)
      .describe(
        "The days each value pools: runner-hours over pushes to main across the N days ending that day."
      ),
  },
  from: {
    encoding: "single",
    schema: z
      .string()
      .regex(DAY, { error: "must be a UTC day, 2026-10-29" })
      .optional()
      .describe(
        "The baseline's first UTC day, written with to; it stays as the days shown change. The first day with data shown when absent."
      ),
  },
  to: {
    encoding: "single",
    schema: z
      .string()
      .regex(DAY, { error: "must be a UTC day, 2026-11-25" })
      .optional()
      .describe(
        "The baseline's last UTC day, included. The 28th day with data shown when absent (the baseline is then the first four weeks shown)."
      ),
  },
  growth: {
    encoding: "single",
    schema: z.coerce
      .number()
      .int()
      .min(0)
      .max(MAX_GROWTH_PCT)
      .optional()
      .describe(
        `X, the growth allowed over the baseline in whole percent, up to ${MAX_GROWTH_PCT}: the open line is the baseline plus the larger of X% of it and the bucket's floor (0.5 h/commit, 0.25 for elastic GPU). ${DEFAULT_GROWTH_PCT} when absent.`
      ),
  },
  range: {
    encoding: "single",
    schema: z
      .enum(RANGE_VALUES)
      .default(String(DEFAULT_GROWTH_RANGE))
      .describe(
        "The days shown, the last ending yesterday: 30, 90, 180 or 365. The peak, the smallest X that stays closed and the days above the open line cover these days only."
      ),
  },
  buckets: {
    encoding: "csv",
    schema: z
      .array(z.enum(BUCKET_VALUES))
      .optional()
      .describe(
        "The capacity buckets drawn, comma-separated: cpu (elastic CPU), gpu (elastic GPU), fixed. cpu,gpu when absent."
      ),
  },
  baseline: {
    encoding: "csv",
    schema: z
      .array(
        z
          .string()
          .regex(ENTERED, { error: "must be bucket:h/commit, cpu:33.00" })
      )
      .optional()
      .describe(
        "Baselines typed in, comma-separated bucket:h/commit pairs above 0 (cpu:33.00,gpu:13.49): each replaces its bucket's baseline pooled over from..to."
      ),
  },
} as const satisfies Record<string, ParameterDefinition>;

export const GrowthPageQuerySchema = parameterSchema(
  GROWTH_PAGE_PARAMETER_DEFINITIONS
);

// The tab's state as its URL says. owner, from and to are null for the
// answer's defaults; attribution is the split asked of the trend, window N
// (3, 5 or 7), growth X in whole percent, range the days shown; buckets the
// buckets drawn, in CAPACITY_BUCKETS order, never none; baselines the values
// typed in, h/commit to two decimals.
export interface GrowthQuery {
  owner: string | null;
  attribution: Attribution;
  window: GrowthWindow;
  from: Day | null;
  to: Day | null;
  growth: number;
  range: GrowthRange;
  buckets: CapacityBucket[];
  baselines: EnteredBaselines;
}

export const DEFAULT_GROWTH_QUERY: GrowthQuery = {
  owner: null,
  attribution: DEFAULT_GROWTH_ATTRIBUTION,
  window: DEFAULT_GROWTH_WINDOW,
  from: null,
  to: null,
  growth: DEFAULT_GROWTH_PCT,
  range: DEFAULT_GROWTH_RANGE,
  buckets: [...DEFAULT_GROWTH_BUCKETS],
  baselines: {},
};

// The defaults the answer sets (growth.ts defaultOwner, defaultBaseline):
// the owner typed baselines are written with when none is named, and a
// baseline day set's other; and the days a baseline may take
// (baselineBounds), when known.
export interface GrowthDefaults {
  owner: string | null;
  baseline: DayRange | null;
  bounds?: DayRange | null;
}

function isDay(text: string | undefined): text is Day {
  if (text === undefined || !DAY.test(text)) return false;
  const time = Date.parse(`${text}T00:00:00Z`);
  return !Number.isNaN(time) && new Date(time).toISOString().startsWith(text);
}

// A baseline as typed, in h/commit: a number above 0, to two decimals;
// null for anything else. The editor's field and the URL read the same way.
export function enteredBaselineValue(text: string): number | null {
  if (!/^\s*(\d+\.?\d*|\.\d+)\s*$/.test(text)) return null;
  const v = Math.round(Number(text) * 100) / 100;
  return Number.isFinite(v) && v > 0 ? v : null;
}

// The buckets as a set, in CAPACITY_BUCKETS order.
function bucketSet(buckets: Iterable<CapacityBucket>): CapacityBucket[] {
  const on = new Set(buckets);
  return CAPACITY_BUCKETS.filter((b) => on.has(b));
}

// A bucket chip's click: the bucket turned on or off, the last one on
// staying on.
export function toggleBucket(
  buckets: readonly CapacityBucket[],
  bucket: CapacityBucket
): CapacityBucket[] {
  const on = buckets.includes(bucket);
  if (on && bucketSet(buckets).length === 1) return bucketSet(buckets);
  return bucketSet(
    on ? buckets.filter((b) => b !== bucket) : [...buckets, bucket]
  );
}

// Each value as its parameter says, or its default when absent or
// malformed: window as 5d (or a bare 5), growth as a whole number in range,
// range as 90 (or 90d); buckets and baselines keep their valid parts, the
// last value of a bucket named twice. Typed baselines count only with the
// owner they were typed for: the default owner can change with the days
// fetched.
export function resolveGrowthQuery(url: UrlQuery): GrowthQuery {
  const asked = decodePageQuery(url, GROWTH_PAGE_PARAMETER_DEFINITIONS);
  const n = Number(/^(\d)d?$/.exec(asked.window ?? "")?.[1]);
  const growth = /^\d+$/.test(asked.growth ?? "") ? Number(asked.growth) : NaN;
  const range = Number(/^(\d+)d?$/.exec(asked.range ?? "")?.[1]);
  const buckets = bucketSet(
    (asked.buckets ?? []).flatMap((p) => bucketOf(p) ?? [])
  );
  const owner =
    asked.owner === undefined || asked.owner === "" ? null : asked.owner;
  const baselines: EnteredBaselines = {};
  for (const part of owner === null ? [] : asked.baseline ?? []) {
    const m = ENTERED.exec(part);
    const bucket = m === null ? undefined : bucketOf(m[1]);
    const v = m === null ? null : enteredBaselineValue(m[2]);
    if (bucket !== undefined && v !== null) baselines[bucket] = v;
  }
  return {
    owner,
    attribution:
      ATTRIBUTIONS.find((a) => a === asked.attribution) ??
      DEFAULT_GROWTH_ATTRIBUTION,
    window: isGrowthWindow(n) ? n : DEFAULT_GROWTH_WINDOW,
    from: isDay(asked.from) ? asked.from : null,
    to: isDay(asked.to) ? asked.to : null,
    growth: growth <= MAX_GROWTH_PCT ? growth : DEFAULT_GROWTH_PCT,
    range: isGrowthRange(range) ? range : DEFAULT_GROWTH_RANGE,
    buckets: buckets.length > 0 ? buckets : [...DEFAULT_GROWTH_BUCKETS],
    baselines,
  };
}

// The tab's URL parameters for a state, each left off (undefined, so a
// merge drops an older value) at its default. A named owner is always
// written; with typed baselines and none named, the default's is. A
// baseline day set is written with the other (the default's when unset), in
// order, both kept until Reset clears them: the default baseline is no
// days, so it moves with Show. With bounds, only their days within them are
// written, and none when wholly outside (drawn as the default); a day set
// without the default's other (before an answer is in) is brought within
// them.
export function growthUrlParams(
  query: GrowthQuery,
  defaults?: GrowthDefaults
): Record<keyof typeof GROWTH_PAGE_PARAMETER_DEFINITIONS, string | undefined> {
  const growth = Math.round(query.growth);
  const fallback = defaults?.baseline ?? null;
  let from = query.from ?? fallback?.from ?? null;
  let to = query.to ?? fallback?.to ?? null;
  if (from !== null && to !== null && from > to) [from, to] = [to, from];
  const bounds = defaults?.bounds ?? null;
  if (from !== null && to !== null && bounds !== null) {
    const kept = boundRange({ from, to }, bounds);
    from = kept?.from ?? null;
    to = kept?.to ?? null;
  } else if (bounds !== null) {
    const within = (d: Day | null): Day | null => {
      if (d === null) return null;
      if (d < bounds.from) return bounds.from;
      return d > bounds.to ? bounds.to : d;
    };
    from = within(from);
    to = within(to);
  }
  const pinned = query.from !== null || query.to !== null;
  const buckets = bucketSet(query.buckets);
  const baselines = CAPACITY_BUCKETS.flatMap((b) => {
    const v = query.baselines[b];
    return v !== undefined && Number.isFinite(v) && v > 0
      ? [`${BUCKET_PARAM[b]}:${v.toFixed(2)}`]
      : [];
  });
  const named = query.owner === null || query.owner === "" ? null : query.owner;
  const owner = named ?? (baselines.length > 0 ? defaults?.owner : null);
  return {
    owner: owner ?? undefined,
    attribution:
      query.attribution === DEFAULT_GROWTH_ATTRIBUTION
        ? undefined
        : query.attribution,
    window:
      query.window === DEFAULT_GROWTH_WINDOW ? undefined : `${query.window}d`,
    from: pinned && from !== null ? from : undefined,
    to: pinned && to !== null ? to : undefined,
    growth:
      growth === DEFAULT_GROWTH_PCT ||
      !(growth >= 0 && growth <= MAX_GROWTH_PCT)
        ? undefined
        : String(growth),
    range:
      query.range === DEFAULT_GROWTH_RANGE || !isGrowthRange(query.range)
        ? undefined
        : String(query.range),
    buckets:
      buckets.length === 0 || buckets.join() === DEFAULT_GROWTH_BUCKETS.join()
        ? undefined
        : buckets.map((b) => BUCKET_PARAM[b]).join(","),
    baseline: baselines.length === 0 ? undefined : baselines.join(","),
  };
}

// Whether two states are the same choices, as their URLs say.
export function sameGrowthQuery(a: GrowthQuery, b: GrowthQuery): boolean {
  return (
    JSON.stringify(growthUrlParams(a)) === JSON.stringify(growthUrlParams(b))
  );
}

export type GrowthQueryPatch = Partial<GrowthQuery>;
export type GrowthUrlWriter = (
  _patch: GrowthQueryPatch,
  _options?: { defaults?: GrowthDefaults; push?: boolean }
) => void;

// The tab's one URL writer, as the cost page's (urlState.ts costUrlWriter):
// patches made in one tick merge and are written once, on a microtask, from
// the query this writer last wrote while that write is in flight, else from
// the router's, so quick writes (a slider) never undo one another. A new
// owner or attribution clears the baselines typed in (they were the last
// owner's, or the last split's) unless the patch sets them. It replaces
// unless a patch asks to push; always shallow, never scrolling. Make one per
// page, over Next's Router singleton.
export function growthUrlWriter(router: CostRouter): GrowthUrlWriter {
  let pending: {
    patch: GrowthQueryPatch;
    defaults?: GrowthDefaults;
    push: boolean;
  } | null = null;
  let inFlight: { query: GrowthQuery } | null = null;
  const flush = () => {
    if (pending === null) return;
    const { patch, defaults, push } = pending;
    pending = null;
    const base = inFlight?.query ?? resolveGrowthQuery(router.query);
    const next = { ...base, ...patch };
    // One baseline end set alone: the other is the one drawn (the URL's
    // days in order and bounded, the default's when wholly outside), the
    // day its field shows, never the URL's raw day.
    if ((patch.from === undefined) !== (patch.to === undefined)) {
      const drawn = resolveBaseline(
        base,
        defaults?.baseline ?? null,
        defaults?.bounds
      );
      if (drawn !== null) {
        if (patch.from === undefined) next.from = drawn.from;
        else next.to = drawn.to;
      }
    }
    const ownerOf = (o: string | null) => o ?? defaults?.owner ?? null;
    if (
      patch.baselines === undefined &&
      ((patch.owner !== undefined &&
        ownerOf(patch.owner) !== ownerOf(base.owner)) ||
        (patch.attribution !== undefined &&
          patch.attribution !== base.attribution))
    ) {
      next.baselines = {};
    }
    const params = growthUrlParams(next, defaults);
    const token = { query: resolveGrowthQuery(params) };
    inFlight = token;
    const url = {
      pathname: router.pathname,
      query: mergedUrlQuery(router.query, params),
    };
    const options = { shallow: true, scroll: false };
    const done = push
      ? router.push(url, undefined, options)
      : router.replace(url, undefined, options);
    const settle = () => {
      if (inFlight === token) inFlight = null;
    };
    Promise.resolve(done).then(settle, settle);
  };
  return (patch, options = {}) => {
    if (pending === null) {
      pending = { patch: {}, push: false };
      queueMicrotask(flush);
    }
    pending = {
      patch: { ...pending.patch, ...patch },
      defaults: options.defaults ?? pending.defaults,
      push: pending.push || options.push === true,
    };
  };
}
