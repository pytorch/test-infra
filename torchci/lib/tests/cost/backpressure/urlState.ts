// The backpressure page's URL: every detector setting under its Params key
// with resolved dates, the hours' split, then the view (grain, tracked
// groups, rule, series, breakdown, the folds, the long-tail filter, the tab
// and the buckets tree), the what-ifs, the approved baseline changes, the
// series overrides, the series' verdicts and the Noise tab's settings.
// Defaults are left off, so a bare URL is the default replay, on occupancy.
// The page's one writer (useBpUrl) merges a tick's patches as the cost
// page's does.
import type { RawQuery } from "lib/api/parameters";
import { TREND_SPLITS, type TrendSplit } from "lib/api/tests/cost/windows";
import { decodePageQuery, pageUrlParams } from "lib/api/tests/pages/parameters";
import type { Verdict } from "lib/tests/cost/backpressure/advisor";
import {
  DEFAULT_PARAMS,
  resolveParams,
} from "lib/tests/cost/backpressure/engine";
import {
  DEFAULT_SPLIT,
  BACKPRESSURE_PAGE_PARAMETER_DEFINITIONS as DEFS,
} from "lib/tests/cost/backpressure/page";
import {
  type Approval,
  type Grain,
  GRAINS,
  type Injection,
  type InjectionKind,
  type Params,
  RULE_KEYS,
  type RuleKey,
  type RuleParams,
  type SeriesOverride,
} from "lib/tests/cost/backpressure/types";
import type { CostRouter } from "lib/tests/cost/urlState";
import { mergedUrlQuery } from "lib/tests/url";
import Router from "next/router";

export type Rule = "sustained" | "surge";
export type Breakdown = "none" | "machine" | "runner";
export const VIEWS = ["alerts", "noise", "buckets", "baseline"] as const;
export type View = (typeof VIEWS)[number];
// The buckets tree: capacity, machine, label, owner; or capacity, label,
// owner.
export const TREE_ORDERS = ["machine", "label"] as const;
export type TreeOrder = (typeof TREE_ORDERS)[number];
export const TREE_WINDOWS = ["baseline", "last5", "last28"] as const;
export type TreeWindow = (typeof TREE_WINDOWS)[number];

// A series' review (in the URL; a pasted finding's summary stays in
// memory). Unreviewed is the default and never written.
export type Reviewed = Exclude<Verdict, "unreviewed">;
export const REVIEWED: readonly Reviewed[] = [
  "nuisance",
  "expected_growth",
  "regression",
];
export interface SeriesVerdict {
  owner: string;
  group: string;
  verdict: Reviewed;
}

// Repeat activity: a series "fires twice a week" when `count` Issues open
// within `span` consecutive days.
export interface RepeatSettings {
  count: number;
  span: number;
}
export const DEFAULT_REPEAT: RepeatSettings = { count: 2, span: 7 };

// The Noise tab's days: settled observed days by default; provisional
// days, and the what-ifs with their synthetic weeks, by opt-in; and its
// rows: the series with repeat activity, or every eligible one.
export interface NoiseScope {
  provisional: boolean;
  whatIfs: boolean;
  all: boolean;
}

export interface BpQuery {
  params: Params; // ev1 null: through the last whole day
  split: TrendSplit; // the trend asked for: occupancy by default
  grain: Grain;
  groups: readonly string[] | null; // null: the grain's elastic groups
  rule: Rule;
  series: string; // "<owner>|<group id>"
  breakdown: Breakdown;
  settings: boolean;
  history: boolean;
  tail: boolean; // the long tail shown in the alert history
  individuals: boolean; // under-cutoff owners that would breach
  grains: boolean; // the detector results by grain
  compare: boolean; // the replay on both hours splits
  injections: readonly Injection[];
  approvals: readonly Approval[];
  tab: View;
  tree: TreeOrder;
  treeWindow: TreeWindow;
  overrides: readonly SeriesOverride[];
  verdicts: readonly SeriesVerdict[];
  repeat: RepeatSettings;
  noise: NoiseScope;
}

export const DEFAULT_SERIES = "functorch|elastic_gpu";
export { DEFAULT_SPLIT };
// A tracked-groups list that holds no group.
export const NO_GROUPS = "none";

export const DEFAULT_BP_QUERY: BpQuery = {
  params: { ...DEFAULT_PARAMS },
  split: DEFAULT_SPLIT,
  grain: "capacity",
  groups: null,
  rule: "sustained",
  series: DEFAULT_SERIES,
  breakdown: "none",
  settings: false,
  history: false,
  tail: true,
  individuals: false,
  grains: false,
  compare: false,
  injections: [],
  approvals: [],
  tab: "alerts",
  tree: "machine",
  treeWindow: "baseline",
  overrides: [],
  verdicts: [],
  repeat: DEFAULT_REPEAT,
  noise: { provisional: false, whatIfs: false, all: false },
};

type ParamKey = keyof Params;
const PARAM_KEYS = Object.keys(DEFAULT_PARAMS) as ParamKey[];
const DAY_KEYS: readonly ParamKey[] = ["bw0", "bw1", "ev0", "ev1"];

const isDay = (s: string): boolean =>
  /^\d{4}-\d{2}-\d{2}$/.test(s) &&
  new Date(`${s}T00:00:00Z`).toISOString().slice(0, 10) === s;

// A number for the URL: no float noise ("0.3", not "0.30000000000000004").
const numberText = (v: number): string => String(Number(v.toPrecision(12)));

// ── What-ifs: <kind><signed percent>@<day>[/<ramp days>]|<group>|<owner> ──
const KINDS: readonly InjectionKind[] = ["step", "ramp", "spike"];

export const grainOfGroup = (group: string): Grain =>
  group.startsWith("m:")
    ? "machine"
    : group.startsWith("l:")
    ? "runner"
    : "capacity";

export function encodeInjection(j: Injection): string {
  const pct = numberText(j.pct * 100);
  const sign = j.pct >= 0 ? "+" : "";
  const ramp =
    j.kind === "ramp" && j.rampDays !== undefined ? `/${j.rampDays}` : "";
  return `${j.kind}${sign}${pct}@${j.start}${ramp}|${j.group}|${j.owner}`;
}

export function decodeInjection(text: string): Injection | null {
  const [head, group, ...owner] = text.split("|");
  const m =
    /^(step|ramp|spike)([+-]?\d+(?:\.\d+)?)@(\d{4}-\d{2}-\d{2})(?:\/(\d+))?$/.exec(
      head ?? ""
    );
  if (!m || !group || owner.length === 0 || !isDay(m[3])) return null;
  const kind = KINDS.find((k) => k === m[1])!;
  const pct = Number(m[2]) / 100;
  if (!Number.isFinite(pct) || pct <= -1) return null;
  const j: Injection = {
    grain: grainOfGroup(group),
    group,
    owner: owner.join("|"),
    kind,
    pct,
    start: m[3],
  };
  if (kind === "ramp" && m[4] !== undefined) j.rampDays = Number(m[4]);
  return j;
}

// ── Approved baseline changes: <day>|<group>|<owner> ──
export const encodeApproval = (a: Approval): string =>
  `${a.day}|${a.group}|${a.owner}`;

export function decodeApproval(text: string): Approval | null {
  const [day, group, ...owner] = text.split("|");
  if (!day || !isDay(day) || !group || owner.length === 0) return null;
  return { day, group, owner: owner.join("|") };
}

// ── Series overrides: <owner>|<group>|<grain>:<key>=<value>,…;… ──
// One parameter; the owner may hold "|" (the group and grain never do).
export function encodeOverrides(list: readonly SeriesOverride[]): string {
  return list
    .flatMap((o) => {
      const kv = RULE_KEYS.filter((k) => o.params[k] !== undefined)
        .map((k) => `${k}=${numberText(o.params[k]!)}`)
        .join(",");
      return kv ? [`${o.owner}|${o.group}|${o.grain}:${kv}`] : [];
    })
    .join(";");
}

export function decodeOverrides(text: string | undefined): SeriesOverride[] {
  if (!text) return [];
  return text.split(";").flatMap((item) => {
    const cut = item.lastIndexOf("|");
    const m = /^(capacity|machine|runner):(.+)$/.exec(item.slice(cut + 1));
    const head = item.slice(0, Math.max(0, cut));
    const at = head.lastIndexOf("|");
    if (cut < 0 || at <= 0 || !m) return [];
    const group = head.slice(at + 1);
    const owner = head.slice(0, at);
    if (!group || grainOfGroup(group) !== m[1]) return [];
    const params: Partial<RuleParams> = {};
    for (const pair of m[2].split(",")) {
      const [k, v] = pair.split("=");
      const key = RULE_KEYS.find((r) => r === k) as RuleKey | undefined;
      if (!key || v === undefined) continue;
      const parsed = DEFS[key].schema.safeParse(v);
      if (parsed.success && typeof parsed.data === "number")
        params[key] = parsed.data;
    }
    if (Object.keys(params).length === 0) return [];
    return [{ grain: m[1] as Grain, group, owner, params }];
  });
}

// ── Verdicts: <verdict>|<group>|<owner> ──
export const encodeVerdict = (v: SeriesVerdict): string =>
  `${v.verdict}|${v.group}|${v.owner}`;

export function decodeVerdict(text: string): SeriesVerdict | null {
  const [verdict, group, ...owner] = text.split("|");
  const v = REVIEWED.find((r) => r === verdict);
  if (!v || !group || owner.length === 0) return null;
  return { verdict: v, group, owner: owner.join("|") };
}

// ── Reading ──
function readParams(asked: Record<string, string | string[] | undefined>) {
  const given: Partial<Record<ParamKey, unknown>> = {};
  for (const key of PARAM_KEYS) {
    const raw = asked[key];
    if (typeof raw !== "string") continue;
    if (DAY_KEYS.includes(key)) {
      if (isDay(raw)) given[key] = raw;
      continue;
    }
    if (key === "swd") {
      if (raw === "0" || raw === "1") given.swd = raw === "1";
      continue;
    }
    if (key === "clu") {
      if (raw === "evaluate" || raw === "display") given.clu = raw;
      continue;
    }
    const parsed = DEFS[key].schema.safeParse(raw);
    if (parsed.success && typeof parsed.data === "number")
      given[key] = parsed.data;
  }
  return resolveParams(given as Partial<Params>);
}

const readCount = (
  key: "nc" | "ns",
  raw: string | undefined,
  fallback: number
): number => {
  const parsed = DEFS[key].schema.safeParse(raw);
  return parsed.success && typeof parsed.data === "number"
    ? parsed.data
    : fallback;
};

export function resolveBpQuery(url: RawQuery): BpQuery {
  const asked = decodePageQuery(url, DEFS);
  const pick = <T extends string>(
    options: readonly T[],
    value: string | undefined,
    fallback: T
  ): T => options.find((o) => o === value) ?? fallback;
  const groups = asked.group?.filter((g) => g !== "");
  return {
    params: readParams(asked),
    split: pick(TREND_SPLITS, asked.split, DEFAULT_SPLIT),
    grain: pick(GRAINS, asked.grain, "capacity"),
    groups:
      groups === undefined || groups.length === 0
        ? null
        : groups.includes(NO_GROUPS)
        ? []
        : [...new Set(groups)],
    rule: pick(["sustained", "surge"] as const, asked.rule, "sustained"),
    series: asked.series || DEFAULT_SERIES,
    breakdown: pick(["none", "machine", "runner"] as const, asked.bd, "none"),
    settings: asked.settings === "1",
    history: asked.history === "1",
    tail: asked.tail !== "0",
    individuals: asked.ind === "1",
    grains: asked.grains === "1",
    compare: asked.cmp === "1",
    injections: (asked.wi ?? []).flatMap((w) => {
      const j = decodeInjection(w);
      return j ? [j] : [];
    }),
    approvals: (asked.ok ?? []).flatMap((w) => {
      const a = decodeApproval(w);
      return a ? [a] : [];
    }),
    tab: pick(VIEWS, asked.tab, "alerts"),
    tree: pick(TREE_ORDERS, asked.tree, "machine"),
    treeWindow: pick(TREE_WINDOWS, asked.twin, "baseline"),
    overrides: decodeOverrides(asked.ov),
    verdicts: (asked.vd ?? []).flatMap((w) => {
      const v = decodeVerdict(w);
      return v ? [v] : [];
    }),
    repeat: {
      count: readCount("nc", asked.nc, DEFAULT_REPEAT.count),
      span: readCount("ns", asked.ns, DEFAULT_REPEAT.span),
    },
    noise: {
      provisional: asked.np === "1",
      whatIfs: asked.nw === "1",
      all: asked.nall === "1",
    },
  };
}

// ── Writing ──
function paramText(key: ParamKey, P: Params): string | undefined {
  const v = P[key];
  if (v === DEFAULT_PARAMS[key]) return undefined;
  if (v === null) return undefined; // ev1: the last whole day
  if (typeof v === "boolean") return v ? "1" : "0";
  if (typeof v === "number") return numberText(v);
  return v;
}

// The URL parameters for a query: each under its name, left off at its
// default.
export function bpUrlParams(q: BpQuery) {
  const flag = (on: boolean) => (on ? "1" : "0");
  const params = Object.fromEntries(
    PARAM_KEYS.map((key) => [key, paramText(key, q.params)])
  ) as Record<ParamKey, string | undefined>;
  return pageUrlParams(
    {
      ...params,
      split: q.split,
      grain: q.grain,
      group:
        q.groups === null
          ? undefined
          : q.groups.length === 0
          ? [NO_GROUPS]
          : [...q.groups],
      rule: q.rule,
      series: q.series === DEFAULT_SERIES ? undefined : q.series,
      bd: q.breakdown,
      settings: flag(q.settings),
      history: flag(q.history),
      tail: flag(q.tail),
      ind: flag(q.individuals),
      grains: flag(q.grains),
      cmp: flag(q.compare),
      wi: q.injections.map(encodeInjection),
      ok: q.approvals.map(encodeApproval),
      tab: q.tab,
      tree: q.tree,
      twin: q.treeWindow,
      ov: encodeOverrides(q.overrides) || undefined,
      vd: q.verdicts.map(encodeVerdict),
      nc:
        q.repeat.count === DEFAULT_REPEAT.count
          ? undefined
          : String(q.repeat.count),
      ns:
        q.repeat.span === DEFAULT_REPEAT.span
          ? undefined
          : String(q.repeat.span),
      np: flag(q.noise.provisional),
      nw: flag(q.noise.whatIfs),
      nall: flag(q.noise.all),
    },
    DEFS
  );
}

// ── The writer ──
export type BpQueryPatch = Partial<
  Omit<BpQuery, "params" | "noise" | "repeat">
> & {
  params?: Partial<Params>;
  noise?: Partial<NoiseScope>;
  repeat?: Partial<RepeatSettings>;
};

export type BpUrlWriter = (
  _patch: BpQueryPatch,
  _how?: "push" | "replace"
) => void;

function mergePatch(a: BpQueryPatch, b: BpQueryPatch): BpQueryPatch {
  const { params: ap, noise: an, repeat: ar, ...aRest } = a;
  const { params: bp, noise: bn, repeat: br, ...bRest } = b;
  const merged: BpQueryPatch = { ...aRest, ...bRest };
  if (ap !== undefined || bp !== undefined) merged.params = { ...ap, ...bp };
  if (an !== undefined || bn !== undefined) merged.noise = { ...an, ...bn };
  if (ar !== undefined || br !== undefined) merged.repeat = { ...ar, ...br };
  return merged;
}

export function applyBpPatch(base: BpQuery, patch: BpQueryPatch): BpQuery {
  const { params, noise, repeat, ...rest } = patch;
  return {
    ...base,
    ...rest,
    params: resolveParams({ ...base.params, ...params }),
    noise: { ...base.noise, ...noise },
    repeat: { ...base.repeat, ...repeat },
  };
}

// The page's one URL writer, as the cost page's (costUrlWriter): patches
// made in one tick merge and are written once, on a microtask, each write
// starting from the query last written while that write is in flight, else
// from the router's query; shallow, never scrolling.
export function bpUrlWriter(router: CostRouter): BpUrlWriter {
  let pending: { patch: BpQueryPatch; push: boolean } | null = null;
  let inFlight: { query: BpQuery } | null = null;
  const flush = () => {
    if (pending === null) return;
    const { patch, push } = pending;
    pending = null;
    const base = inFlight?.query ?? resolveBpQuery(router.query);
    const params = bpUrlParams(applyBpPatch(base, patch));
    const token = { query: resolveBpQuery(params) };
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
  return (patch, how = "replace") => {
    if (pending === null) {
      pending = { patch: {}, push: false };
      queueMicrotask(flush);
    }
    pending = {
      patch: mergePatch(pending.patch, patch),
      push: pending.push || how === "push",
    };
  };
}

let shared: BpUrlWriter | null = null;

export function useBpUrl(): BpUrlWriter {
  if (shared === null) shared = bpUrlWriter(Router as unknown as CostRouter);
  return shared;
}

// The detector's dates as the URL carries them: resolved days, ev1 null
// for the last whole day.
export type RangeParams = Pick<Params, "bw0" | "bw1" | "ev0" | "ev1">;
export const sameRange = (a: RangeParams, b: RangeParams): boolean =>
  a.bw0 === b.bw0 && a.bw1 === b.bw1 && a.ev0 === b.ev0 && a.ev1 === b.ev1;
