// The backpressure simulator's types: push:main runner-hours per commit by
// owner and group (capacity bucket, machine or runner label), replayed
// through the sustained and surge rules. Pure TypeScript, no runtime imports.
import type { Day } from "lib/api/tests/cost/contracts";
import type { TrendSplit } from "lib/api/tests/cost/windows";

export const BUCKETS = ["elastic_cpu", "elastic_gpu", "fixed"] as const;
export type Bucket = (typeof BUCKETS)[number];
export const isBucket = (x: unknown): x is Bucket =>
  (BUCKETS as readonly unknown[]).includes(x);

// Where a label's bucket came from (tools/torchci/capacity_map.py); unmapped:
// not in the map, read as fixed.
export type CapacitySource =
  | "osdc"
  | "osdc_reserved"
  | "scale_config"
  | "default"
  | "unmapped";
export interface Capacity {
  bucket: Bucket;
  source: CapacitySource;
  reason: string;
}

// environment: the cost dashboard's machine for the label's hours;
// estimated: guessed from the label's name (no reports in the window).
export type MachineSource = "environment" | "estimated";
export interface LabelMachine {
  machine: string;
  family: string;
  short: string;
  machineSource: MachineSource;
}

export interface LabelInfo extends Capacity, LabelMachine {
  name: string;
  cpu: boolean; // a CPU machine
}

export interface MachineInfo {
  name: string;
  family: string;
  short: string;
  bucket: Bucket; // its labels' bucket (the first label's, most runner-hours first)
  mixed: boolean; // its labels span several buckets
  estimated: boolean; // every label's machine is estimated
  cpu: boolean;
}

export const GRAINS = ["capacity", "machine", "runner"] as const;
export type Grain = (typeof GRAINS)[number];

// A series' group at one grain: ids are the bucket, "m:<machine>" or
// "l:<label>".
export interface Group {
  id: string;
  grain: Grain;
  name: string;
  short: string;
  family: string;
  bucket: Bucket;
  // A CPU group: sets a fixed group's floor. At capacity grain, the fixed
  // bucket is a CPU group when every one of its labels is on a CPU machine.
  cpu: boolean;
  labels: number[]; // indexes into Prepared.labels
  labelSet: ReadonlySet<number>;
}

// A /trend answer folded for the engine: whole days only, on a contiguous
// calendar. A day missing from the daily totals, or still filling, is not
// available (no pushes, and no pooled window may hold it); an available day
// with no pushes has no daily value but may sit inside a pooled window.
export interface Prepared {
  repo: string;
  end: Day; // the answer's end (exclusive)
  split: TrendSplit; // how the answer split each job's hours among its files
  days: Day[];
  pushes: number[];
  available: boolean[]; // per day: whole, with daily totals
  owners: string[];
  labels: LabelInfo[];
  machines: MachineInfo[];
  machinesFrom: "list" | "names"; // the cost answer's machines, or names only
  // Owner x label daily push:main hours (the endpoint's, unrounded), keyed
  // olKey(owner, label).
  ol: ReadonlyMap<number, Float64Array>;
  stride: number; // olKey = owner * stride + label
  grains: Record<Grain, Group[]>;
  firstDay: Day | null;
  lastWhole: Day | null;
  filling: Day[]; // days left out while still filling
  // The first day not yet settled when prepared (days on or after it may
  // still change): a day settles SETTLE_DAYS days after it, at 21:30 UTC.
  provisionalFrom: Day;
}

// The detector settings, keyed as in the page URL.
export interface Params {
  bw0: Day; // baseline window
  bw1: Day;
  ev0: Day; // evaluated range
  ev1: Day | null; // null: through the last whole day
  pct: number; // sustained: allowed rise, share of the baseline
  fc: number; // floor of the allowed rise, h/commit: CPU
  fg: number; // and GPU
  win: number; // sustained window, calendar days
  close: number; // closes below B + close * A
  k: number; // opens on k breaches of the last n evaluated days
  n: number;
  ck: number; // closes after ck days below the close line in a row
  sk: number; // surge: the last sk weekdays
  swd: boolean; // weekdays only
  sref: number; // against the sref calendar days before them
  sfrac: number; // fires above max(sfrac * A, floor)
  smin: number; // needs at least this many pushes in the sk days
  cut: number; // owners at or above this baseline h/commit get their own series
  clu: "evaluate" | "display"; // the clustered long tail
  hz: number; // synthetic weeks after the data
}

// The settings a series override may change; baseline windows, the cutoff
// and the long tail stay global.
export const RULE_KEYS = [
  "pct",
  "fc",
  "fg",
  "win",
  "close",
  "k",
  "n",
  "ck",
  "sk",
  "sref",
  "sfrac",
  "smin",
] as const;
export type RuleKey = (typeof RULE_KEYS)[number];
export type RuleParams = Pick<Params, RuleKey>;

// A series override: rule settings for one series, the exact (grain, group,
// owner); owner is an owner name or "clustered". Inactive when the scope
// holds no such series.
export interface SeriesOverride {
  grain: Grain;
  group: string;
  owner: string;
  params: Partial<RuleParams>;
}

export type InjectionKind = "step" | "ramp" | "spike";
// A what-if, kept on its own grain and group so it survives a grain change.
export interface Injection {
  grain: Grain;
  group: string;
  owner: string; // an owner, "*tracked" or "*untracked"
  kind: InjectionKind;
  pct: number; // +0.4 = +40%
  start: Day;
  rampDays?: number; // ramp: days to reach pct (default 14)
}

// An approved growth: the series' baseline becomes its value on `day` from
// the day after.
export interface Approval {
  owner: string;
  group: string;
  day: Day;
}

export interface RunOptions {
  grain?: Grain;
  selected?: ReadonlySet<string>; // group ids; default: the elastic groups
  injections?: readonly Injection[];
  actions?: readonly Approval[];
  // Series overrides: global settings, then the exact series' override.
  overrides?: readonly SeriesOverride[];
  // Replay only these series keys; tracking and clusters stay global.
  only?: ReadonlySet<string>;
  // A scenario, not part of the surge rule: a surge Issue is assumed reviewed
  // and closed this many weekdays after it opened (0: off, no automatic close).
  sreset?: number;
  // Both must agree: the other split's answer of the same days. An Issue
  // then opens only when the paired answer qualifies too, on the same check
  // and under the same rule, each on its own baseline and lines (PairCheck).
  // Tracking, the long tail, closes and the values shown stay this
  // answer's; the paired hours are summed over the same owners and labels.
  pair?: Prepared;
}

// tracked: an owner at or above the cutoff; clustered: the owners under it,
// summed (clustered_display: shown, not evaluated); under_cutoff: one owner
// under the cutoff, for inspection only (never counted or alerted);
// unattributed: an unattributed:* owner, shown with its values, never
// evaluated, clustered or counted.
export type Role =
  | "tracked"
  | "clustered"
  | "clustered_display"
  | "under_cutoff"
  | "unattributed";
export const isEligible = (role: Role): boolean =>
  role === "tracked" || role === "clustered";

export type EventType =
  | "open" // sustained Issue opened
  | "close" // sustained Issue closed
  | "rebase" // approved baseline change
  | "surge" // surge Issue opened
  | "surge_update" // surge breach while a surge Issue is open
  | "surge_covered" // surge breach while a sustained Issue is open
  | "surge_close" // surge Issue replaced by a sustained Issue
  // Both must agree: a run of checks the rule qualified on and the paired
  // answer did not (or could not say), at its first check; no Issue.
  | "unconfirmed";

export type CloseWhy =
  | "recovered"
  | "approved baseline change"
  | "superseded by sustained Issue"
  | "reviewed (scenario)"; // RunOptions.sreset

// Why the paired answer has no value: the series is not in it, or a day
// of the window is missing from it (not whole, or with other pushes than
// this answer's); baseline: the day is in its baseline window.
export type PairGap =
  | { kind: "absent" }
  | { kind: "missing" | "pushes"; day: Day; baseline: boolean };

// Both must agree: the paired answer's side of one check, on its own
// baseline and lines. ok: it qualifies (over its line on this check, and
// on k of its last n checks for sustained); null when it can't say (gap).
export interface PairCheck {
  ok: boolean | null;
  gap?: PairGap;
  v?: number; // sustained: the pooled value
  T?: number; // its line: B + A, or the surge margin
  B?: number;
  A?: number;
  hits?: number; // over its line among its last n checks
  rise?: number; // surge: checked value - reference
  vW?: number;
  vR?: number;
}

// What ended a run of unconfirmed checks: an Issue opened, the rule no
// longer qualified, an approved baseline change, or the evaluated days
// ended first.
export type UnconfirmedOutcome =
  | "opened"
  | "recovered"
  | "approved"
  | "unconfirmed";

export interface SimEvent {
  type: EventType;
  i: number; // day index
  day: Day;
  synthetic: boolean;
  provisional: boolean;
  v?: number; // sustained value on the day
  T?: number; // the line it crossed
  B?: number;
  A?: number;
  hits?: number; // breaches among the last n checks (open)
  why?: CloseWhy;
  rise?: number; // surge: checked value - reference
  vW?: number; // surge: the last sk weekdays, pooled
  vR?: number; // surge: the reference days, pooled
  pair?: PairCheck; // both must agree: the paired answer on this check
  // unconfirmed: the rule it qualified under; the days its first check
  // pooled (surge: the checked weekdays, and the reference days); its
  // checks (day indexes) and how many of them had no paired value; what
  // ended it, and when (the last evaluated day while still unconfirmed).
  rule?: "sustained" | "surge";
  window?: { from: Day; to: Day };
  ref?: { from: Day; to: Day };
  checks?: number[];
  unknown?: number;
  outcome?: UnconfirmedOutcome;
  until?: Day;
}

// Both must agree: one series' paired values, as SeriesResult has its own.
export interface PairSeries {
  split: TrendSplit;
  absent: boolean; // not in the paired answer: every check unknown
  B: number; // before any approval
  A: number;
  hours: Float64Array;
  daily: Float64Array;
  roll: Float64Array;
  baseL: Float64Array;
  openL: Float64Array;
  closeL: Float64Array;
  sW: Float64Array;
  sR: Float64Array;
  rise: Float64Array;
  sthr: Float64Array;
  // Approvals applied to neither answer: no paired value on the day.
  notApplied: { day: Day; gap: PairGap }[];
}

export interface SeriesResult {
  key: string; // "<owner>|<group id>"
  name: string;
  oi: number; // owner index; -1 for the clustered series
  g: Group;
  role: Role;
  P: Params; // the series' effective settings (global + its override)
  overridden: readonly RuleKey[]; // the settings its override changes
  B: number; // baseline and allowed rise before any approval
  A: number;
  floor: number;
  floorBinds: boolean; // the floor, not pct * B, sets A
  hours: Float64Array; // push:main hours per day
  daily: Float64Array; // h/commit per day (NaN: no pushes)
  // win-day pooled h/commit (NaN: insufficient history, a day of the window
  // not available, or no pushes in it)
  roll: Float64Array;
  baseL: Float64Array;
  openL: Float64Array;
  closeL: Float64Array;
  sW: Float64Array; // surge: checked value (NaN where not checked)
  sR: Float64Array; // surge: reference
  rise: Float64Array;
  sthr: Float64Array;
  latest: number; // roll on the last evaluated day
  headroomPct: number; // (latest - B) / A
  open: boolean; // a sustained Issue is open on the last evaluated day
  surgeOpen: boolean;
  events: SimEvent[];
  pair?: PairSeries; // both must agree: evaluated series only
}

export interface FlatEvent extends SimEvent {
  key: string;
  name: string;
  g: Group;
  role: Role;
}

export interface OpenCounts {
  all: number;
  settled: number;
  provisional: number;
  synthetic: number;
}

export interface Summary {
  sustained: OpenCounts; // eligible series only
  surge: OpenCounts;
  underCutoffSustained: number;
  underCutoffSurge: number;
  trackedOwners: number;
  untrackedOwners: number;
  // Series evaluated: eligible, tracked, and tracked with the floor setting
  // A; and the eligible ones evaluated from B = 0 (the floor alone).
  seriesEvaluated: number;
  trackedSeries: number;
  floorBinds: number;
  zeroBaseline: number;
}

export interface RunResult {
  P: Params; // the global settings; each series carries its own
  sreset: number; // RunOptions.sreset (0: off)
  pair: TrendSplit | null; // both must agree: the paired answer's split
  grain: Grain;
  groups: Group[];
  days: Day[]; // with the synthetic horizon
  pushes: number[];
  available: boolean[];
  nR: number; // real days; days[nR..] are synthetic
  provisionalFrom: Day; // Prepared.provisionalFrom
  // Day indexes of the windows asked for; -1 for a day outside the data.
  bw0: number;
  bw1: number;
  ev0: number;
  ev1: number;
  // Why nothing was replayed: a window outside the data or out of order, or
  // a baseline window not whole or without pushes. Null when replayed.
  insufficient: string | null;
  ownerBaseline: Float64Array; // per owner, over the selected groups
  // The alertable owners with hours on the selected groups, at or above
  // the cutoff and under it.
  tracked: ReadonlySet<number>;
  untracked: ReadonlySet<number>;
  series: SeriesResult[];
  events: FlatEvent[];
  summary: Summary;
  olX: ReadonlyMap<number, Float64Array>; // owner x label hours with what-ifs
}
