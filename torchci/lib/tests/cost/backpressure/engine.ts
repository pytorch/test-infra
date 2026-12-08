// The backpressure rules over owner x group x day push:main runner-hours.
// Per commit = Σ runner-hours ÷ Σ pushes to main, pooled over a window.
//
// Sustained: the `win`-day pooled value against the frozen baseline B (pooled
// over bw0..bw1) opens above B + A, A = max(pct × B, floor), on k of the
// last n checks, and closes after ck days in a row below B + close × A (or on
// an approved baseline change).
// Surge: each weekday, the last `sk` weekdays pooled against the `sref`
// calendar days before them fires when the rise is above max(sfrac × A,
// floor). It has no automatic close: a sustained Issue opening on the same
// series replaces it, and breaches while one is open add no new Issue.
// Floors come from the group's capacity bucket.
//
// Each series replays on its effective settings: the global ones, then its
// series override (RunOptions.overrides, the exact grain, group and owner).
//
// A pooled value needs every day of its window available and a positive
// push total; otherwise it is undefined, and an undefined value never opens,
// closes or counts toward a streak. Windows asked for outside the data
// replay nothing (RunResult.insufficient), never a substitute window.
//
// Both must agree (RunOptions.pair): the other split's answer is summed
// over the same tracked owners, long tail and labels, with the same
// what-ifs, and replayed on the same checks and effective settings against
// its own baseline and lines. An Issue opens only when both qualify on the
// same check: each over its own line, sustained on k of its own last n
// checks. Closes, surge updates and the values shown stay this answer's;
// a close clears both hit histories, and an approval rebases both or
// neither. A check this answer qualifies on and the paired one does not,
// or can't say (a missing day, a series not in it), opens nothing: runs of
// them are kept as "unconfirmed" events.
import { addDays, type Day } from "lib/api/tests/cost/contracts";
import type { TrendSplit } from "lib/api/tests/cost/windows";
import {
  defaultSelected,
  olKey,
  olLabel,
  olOwner,
} from "lib/tests/cost/backpressure/data";
import {
  type FlatEvent,
  type Grain,
  type Group,
  type Injection,
  isEligible,
  type OpenCounts,
  type PairCheck,
  type PairGap,
  type PairSeries,
  type Params,
  type Prepared,
  type Role,
  RULE_KEYS,
  type RuleKey,
  type RuleParams,
  type RunOptions,
  type RunResult,
  type SeriesOverride,
  type SeriesResult,
  type SimEvent,
  type Summary,
  type UnconfirmedOutcome,
} from "lib/tests/cost/backpressure/types";

export const CLUSTER = "clustered";

// The default settings, replayed on the default baseline week.
export const DEFAULT_PARAMS: Readonly<Params> = {
  bw0: "2026-11-09",
  bw1: "2026-11-15",
  ev0: "2026-11-16",
  ev1: null,
  pct: 0.25,
  fc: 0.5,
  fg: 0.25,
  win: 5,
  close: 0.8,
  k: 1,
  n: 1,
  ck: 1,
  sk: 2,
  swd: true,
  sref: 7,
  sfrac: 0.5,
  smin: 0,
  cut: 0.5,
  clu: "evaluate",
  hz: 0,
};

const count = (x: number, min: number) =>
  Math.max(min, Math.round(Number.isFinite(x) ? x : min));

// Defaults for what is missing (or undefined); day counts are whole and at
// least 1, and k is at most n.
export function resolveParams(params: Partial<Params> = {}): Params {
  const given = Object.fromEntries(
    Object.entries(params).filter(([, v]) => v !== undefined)
  );
  const P: Params = { ...DEFAULT_PARAMS, ...given };
  const n = count(P.n, 1);
  return {
    ...P,
    win: count(P.win, 1),
    n,
    k: Math.min(count(P.k, 1), n),
    ck: count(P.ck, 1),
    sk: count(P.sk, 1),
    sref: count(P.sref, 1),
    hz: count(P.hz, 0),
  };
}

// A series' effective settings: the global ones with its override's rule
// settings, normalized; `overridden` lists the settings that changed.
export function seriesParams(
  P: Params,
  override?: Partial<RuleParams> | null
): { P: Params; overridden: RuleKey[] } {
  if (!override) return { P, overridden: [] };
  const given: Partial<RuleParams> = {};
  for (const k of RULE_KEYS) {
    const v = override[k];
    if (typeof v === "number" && Number.isFinite(v)) given[k] = v;
  }
  const Q = resolveParams({ ...P, ...given });
  const overridden = RULE_KEYS.filter((k) => Q[k] !== P[k]);
  return { P: overridden.length ? Q : P, overridden };
}

// The overrides of one grain by series key; later ones win per setting.
export function overridesByKey(
  overrides: readonly SeriesOverride[] | undefined,
  grain: Grain
): Map<string, Partial<RuleParams>> {
  const m = new Map<string, Partial<RuleParams>>();
  for (const o of overrides ?? []) {
    if (o.grain !== grain) continue;
    const key = `${o.owner}|${o.group}`;
    m.set(key, { ...m.get(key), ...o.params });
  }
  return m;
}

// Whether each override holds a series of the replay (else it is inactive).
export const overrideActive = (
  R: Pick<RunResult, "grain" | "series">,
  o: SeriesOverride
): boolean =>
  o.grain === R.grain &&
  R.series.some((s) => s.key === `${o.owner}|${o.group}`);

export const dow = (day: Day): number =>
  new Date(`${day}T00:00:00Z`).getUTCDay();
export const isWeekday = (day: Day): boolean => {
  const w = dow(day);
  return w !== 0 && w !== 6;
};

function prefix(arr: ArrayLike<number>): Float64Array {
  const p = new Float64Array(arr.length + 1);
  for (let i = 0; i < arr.length; i++) p[i + 1] = p[i] + arr[i];
  return p;
}

// Elastic buckets their own floor; a fixed group the CPU floor on CPU
// machines (Group.cpu), else the GPU floor.
export const floorKey = (g: Pick<Group, "bucket" | "cpu">): "fc" | "fg" =>
  g.bucket === "elastic_cpu"
    ? "fc"
    : g.bucket === "elastic_gpu"
    ? "fg"
    : g.cpu
    ? "fc"
    : "fg";
export const floorOf = (g: Group, P: Params): number => P[floorKey(g)];

// The surge check's inputs on day i: the last sk weekdays (any days without
// swd) through i, newest first, and the sref calendar days before the oldest.
// Null on a day it doesn't check or without the history.
export function surgeWindow(
  weekday: readonly boolean[],
  i: number,
  P: Pick<Params, "sk" | "swd" | "sref">
): { checked: number[]; ref: [number, number] } | null {
  if (P.swd && !weekday[i]) return null;
  const checked: number[] = [];
  for (let j = i; j >= 0 && checked.length < P.sk; j--)
    if (!P.swd || weekday[j]) checked.push(j);
  if (checked.length < P.sk) return null;
  const r1 = checked[checked.length - 1] - 1;
  const r0 = r1 - P.sref + 1;
  return r0 < 0 ? null : { checked, ref: [r0, r1] };
}

// The sustained value's window on day i (the series' window length): Σ
// hours, Σ pushes, and whether every day of it is available.
export function sustainedWindow(
  R: Pick<RunResult, "P" | "pushes" | "available">,
  rec: Pick<SeriesResult, "hours"> & Partial<Pick<SeriesResult, "P">>,
  i: number
): {
  from: number;
  to: number;
  hours: number;
  pushes: number;
  whole: boolean;
} | null {
  const from = i - (rec.P ?? R.P).win + 1;
  if (from < 0 || i >= R.pushes.length) return null;
  let hours = 0;
  let pushes = 0;
  let whole = true;
  for (let j = from; j <= i; j++) {
    hours += rec.hours[j];
    pushes += R.pushes[j];
    whole &&= R.available[j];
  }
  return { from, to: i, hours, pushes, whole };
}

interface Draft {
  name: string;
  oi: number;
  g: Group;
  arr: Float64Array;
  role: Role;
}

const alertable = (owner: string) => !owner.startsWith("unattributed:");

const noOpens = (): OpenCounts => ({
  all: 0,
  settled: 0,
  provisional: 0,
  synthetic: 0,
});

// Why the windows asked for can't be replayed, or null.
function invalidWindows(
  P: Params,
  days: readonly Day[],
  nR: number,
  idx: { bw0: number; bw1: number; ev0: number; ev1: number },
  whole: (_i0: number, _i1: number) => boolean,
  pushes: (_i0: number, _i1: number) => number
): string | null {
  if (nR === 0) return "no whole days of data yet";
  const data = `the data (${days[0]}..${days[nR - 1]})`;
  const baseline = `baseline ${P.bw0}..${P.bw1}`;
  if (P.bw0 > P.bw1) return `${baseline} ends before it starts`;
  if (idx.bw0 < 0 || idx.bw1 < 0 || idx.bw1 >= nR)
    return `${baseline} is outside ${data}`;
  if (!whole(idx.bw0, idx.bw1))
    return `${baseline} has days missing from the daily totals`;
  if (!(pushes(idx.bw0, idx.bw1) > 0)) return `${baseline} has no pushes`;
  if (idx.ev0 < 0) return `evaluation start ${P.ev0} is outside ${data}`;
  if (idx.ev1 < 0) return `evaluation end ${P.ev1} is outside ${data}`;
  if (idx.ev0 > idx.ev1)
    return `evaluation ${P.ev0}..${days[idx.ev1]} ends before it starts`;
  return null;
}

// The part of a replay rule settings don't change: the days (with the
// synthetic horizon), tracking, the what-ifs and the owner x group hours.
// Kept per prepared answer for the last few scopes, so replays that differ
// only in rule settings (series overrides, advisor candidates) share it.
// Its arrays are shared between results: read-only.
type SurgeCheck = { checked: number[]; ref: [number, number]; pushes: number };
interface Stage {
  days: Day[];
  pushes: number[];
  available: boolean[];
  nR: number;
  add: number;
  src: number[]; // the real day each synthetic day repeats
  di: Map<Day, number>;
  pp: Float64Array; // prefix sums of pushes
  gaps: Float64Array; // ... and of days not available
  weekday: boolean[];
  core: Core | null; // computed on a valid baseline window
  surge: Map<string, (SurgeCheck | null)[]>;
  pairs: WeakMap<Prepared, PairCore>; // both must agree, by paired answer
}
// A what-if with its owners, labels and first day resolved.
type WhatIf = Injection & {
  labelSet: ReadonlySet<number>;
  owners: ReadonlySet<number>;
  s: number;
};
interface Core {
  ownerBaseline: Float64Array;
  tracked: Set<number>;
  untracked: Set<number>;
  olX: Map<number, Float64Array>;
  drafts: Draft[];
  whatIfs: WhatIf[];
}
// Both must agree: the paired answer on this replay's days (synthetic ones
// repeat the same days), per day why it can't give a value (null: it can),
// and its hours per evaluated series (null: the series is not in it).
interface PairCore {
  split: TrendSplit;
  gap: ("missing" | "pushes" | null)[];
  gaps: Float64Array; // prefix sums of days with a gap
  hours: Map<string, Float64Array | null>;
}
const STAGES = new WeakMap<Prepared, Map<string, Stage>>();
const STAGES_KEPT = 4;

function stageOf(
  prep: Prepared,
  P: Params,
  grain: Grain,
  groups: readonly Group[],
  injections: readonly Injection[]
): Stage {
  const key = JSON.stringify([
    P.hz,
    P.bw0,
    P.bw1,
    P.cut,
    P.clu,
    grain,
    groups.map((g) => g.id),
    injections,
  ]);
  let kept = STAGES.get(prep);
  if (!kept) STAGES.set(prep, (kept = new Map()));
  const hit = kept.get(key);
  if (hit) {
    kept.delete(key);
    kept.set(key, hit);
    return hit;
  }
  // Days, extended by a synthetic horizon: each added day repeats the latest
  // real day on the same weekday (within the last 14 days; else the last).
  const nR = prep.days.length;
  const add = nR ? P.hz * 7 : 0;
  const days = prep.days.slice();
  const pushes = prep.pushes.slice();
  const available = prep.available.slice();
  const src: number[] = [];
  for (let s = 0; s < add; s++) {
    const day = addDays(prep.days[nR - 1], s + 1);
    let j = nR - 1;
    for (let c = nR - 1; c >= Math.max(0, nR - 14); c--)
      if (dow(prep.days[c]) === dow(day)) {
        j = c;
        break;
      }
    src.push(j);
    days.push(day);
    pushes.push(prep.pushes[j]);
    available.push(prep.available[j]);
  }
  const st: Stage = {
    days,
    pushes,
    available,
    nR,
    add,
    src,
    di: new Map(days.map((d, i) => [d, i])),
    pp: prefix(pushes),
    gaps: prefix(available.map((a) => (a ? 0 : 1))),
    weekday: days.map(isWeekday),
    core: null,
    surge: new Map(),
    pairs: new WeakMap(),
  };
  kept.set(key, st);
  if (kept.size > STAGES_KEPT) kept.delete(kept.keys().next().value!);
  return st;
}

function coreOf(
  prep: Prepared,
  st: Stage,
  P: Params,
  groups: readonly Group[],
  injectionsAsked: readonly Injection[],
  bw0: number,
  bw1: number
): Core {
  if (st.core) return st.core;
  const { days, pp, di, nR, add, src } = st;
  const nD = days.length;

  // Tracking, on real hours: an owner's baseline per commit over the
  // selected groups. Every alertable owner with hours on them is tracked at
  // or above the cutoff, else in the long tail, a zero baseline included.
  const pB = pp[bw1 + 1] - pp[bw0];
  const selLabels = new Set(groups.flatMap((g) => g.labels));
  const ownerBaseline = new Float64Array(prep.owners.length);
  const present = new Set<number>();
  for (const [key, arr] of prep.ol) {
    const l = olLabel(prep, key);
    if (!selLabels.has(l)) continue;
    const oi = olOwner(prep, key);
    if (arr.some((h) => h > 0)) present.add(oi);
    let s = 0;
    for (let i = bw0; i <= bw1; i++) s += arr[i];
    ownerBaseline[oi] += s / pB;
  }
  const tracked = new Set<number>();
  const untracked = new Set<number>();
  prep.owners.forEach((name, oi) => {
    if (alertable(name) && present.has(oi))
      (ownerBaseline[oi] >= P.cut ? tracked : untracked).add(oi);
  });

  // Owner x label hours, extended, with the what-ifs applied per label (so
  // they survive a grain change).
  const whatIfs: WhatIf[] = injectionsAsked.map((j) => {
    const g = prep.grains[j.grain].find((x) => x.id === j.group);
    const owners: ReadonlySet<number> =
      j.owner === "*tracked"
        ? tracked
        : j.owner === "*untracked"
        ? untracked
        : new Set([prep.owners.indexOf(j.owner)]);
    return {
      ...j,
      labelSet: g ? g.labelSet : new Set<number>(),
      owners,
      s: di.has(j.start) ? di.get(j.start)! : -1,
    };
  });
  const olX = new Map<number, Float64Array>();
  for (const [key, arr] of prep.ol) {
    let a = arr;
    if (add) {
      a = new Float64Array(nD);
      a.set(arr);
      for (let s = 0; s < add; s++) a[nR + s] = arr[src[s]];
    }
    olX.set(
      key,
      withWhatIfs(a, a !== arr, olOwner(prep, key), olLabel(prep, key), whatIfs)
    );
  }

  // Owner x group.
  const byGroup = ownerGroups(prep, groups, olX, nD);
  const drafts: Draft[] = [];
  for (const g of groups) {
    const clu = new Float64Array(nD);
    for (const [oi, arr] of byGroup.get(g.id)!) {
      const name = prep.owners[oi];
      if (!alertable(name))
        drafts.push({ name, oi, g, arr, role: "unattributed" });
      else if (tracked.has(oi))
        drafts.push({ name, oi, g, arr, role: "tracked" });
      else if (untracked.has(oi)) {
        for (let i = 0; i < nD; i++) clu[i] += arr[i];
        drafts.push({ name, oi, g, arr, role: "under_cutoff" });
      }
    }
    if (untracked.size)
      drafts.push({
        name: CLUSTER,
        oi: -1,
        g,
        arr: clu,
        role: P.clu === "evaluate" ? "clustered" : "clustered_display",
      });
  }
  return (st.core = {
    ownerBaseline,
    tracked,
    untracked,
    olX,
    drafts,
    whatIfs,
  });
}

// One owner x label's hours with the what-ifs on it applied (a copy unless
// `own`: the array is already this replay's).
function withWhatIfs(
  arr: Float64Array,
  own: boolean,
  oi: number,
  l: number,
  whatIfs: readonly WhatIf[]
): Float64Array {
  let a = arr;
  for (const j of whatIfs) {
    if (j.s < 0 || !j.owners.has(oi) || !j.labelSet.has(l)) continue;
    if (!own && a === arr) a = Float64Array.from(arr);
    for (let i = j.s; i < a.length; i++) {
      const f =
        j.kind === "step"
          ? j.pct
          : j.kind === "ramp"
          ? j.pct * Math.min(1, (i - j.s + 1) / Math.max(1, j.rampDays || 14))
          : i === j.s
          ? j.pct
          : 0;
      a[i] *= 1 + f;
    }
  }
  return a;
}

// Owner x label hours summed per selected group and owner.
function ownerGroups(
  prep: Prepared,
  groups: readonly Group[],
  ol: ReadonlyMap<number, Float64Array>,
  nD: number
): Map<string, Map<number, Float64Array>> {
  const byGroup = new Map(
    groups.map((g) => [g.id, new Map<number, Float64Array>()])
  );
  const labelGroups = new Map<number, string[]>();
  for (const g of groups)
    for (const l of g.labels) {
      if (!labelGroups.has(l)) labelGroups.set(l, []);
      labelGroups.get(l)!.push(g.id);
    }
  for (const [key, a] of ol) {
    const oi = olOwner(prep, key);
    const gs = labelGroups.get(olLabel(prep, key));
    if (!gs) continue;
    for (const gid of gs) {
      const m = byGroup.get(gid)!;
      let t = m.get(oi);
      if (!t) m.set(oi, (t = new Float64Array(nD)));
      for (let i = 0; i < nD; i++) t[i] += a[i];
    }
  }
  return byGroup;
}

// Both must agree: the paired answer folded onto this replay. Days are
// matched by date, owners and labels by name; a day it doesn't hold whole,
// or holds with other pushes than this answer's, has a gap (the pooled
// values use this answer's pushes). What-ifs apply per owner x label as
// here (wildcards on this replay's tracked owners and long tail), and the
// evaluated series sum the same owners: one owner's, or the long tail's. A
// series none of whose owners, or none of whose labels, the answer holds
// is not in it; an owner it holds without hours on the group is a zero.
function pairOf(
  prep: Prepared,
  st: Stage,
  core: Core,
  groups: readonly Group[],
  pair: Prepared
): PairCore {
  const hit = st.pairs.get(pair);
  if (hit) return hit;
  const { days, nR, src } = st;
  const nD = days.length;
  const at = new Map(pair.days.map((d, j) => [d, j]));
  // The paired answer's day for each day: a synthetic one repeats its
  // source day's.
  const real = (i: number) => (i < nR ? i : src[i - nR]);
  const jOf = days.map((_, i) => at.get(days[real(i)]) ?? -1);
  const gap = days.map((_, i) => {
    const j = jOf[i];
    if (j < 0 || !pair.available[j]) return "missing" as const;
    return pair.pushes[j] === prep.pushes[real(i)] ? null : ("pushes" as const);
  });
  const ownerAt = new Map(prep.owners.map((name, oi) => [name, oi]));
  const labelAt = new Map(prep.labels.map((L, l) => [L.name, l]));
  const owners = new Set<number>();
  const labels = new Set<number>();
  pair.owners.forEach((name) => {
    const oi = ownerAt.get(name);
    if (oi !== undefined) owners.add(oi);
  });
  pair.labels.forEach((L) => {
    const l = labelAt.get(L.name);
    if (l !== undefined) labels.add(l);
  });
  const ol = new Map<number, Float64Array>();
  for (const [key, arr] of pair.ol) {
    const oi = ownerAt.get(pair.owners[olOwner(pair, key)]);
    const l = labelAt.get(pair.labels[olLabel(pair, key)].name);
    if (oi === undefined || l === undefined) continue;
    const a = new Float64Array(nD);
    for (let i = 0; i < nD; i++) if (jOf[i] >= 0) a[i] = arr[jOf[i]];
    ol.set(olKey(prep, oi, l), withWhatIfs(a, true, oi, l, core.whatIfs));
  }
  const byGroup = ownerGroups(prep, groups, ol, nD);
  const hours = new Map<string, Float64Array | null>();
  for (const s of core.drafts) {
    if (s.role === "unattributed" || s.role === "clustered_display") continue;
    const members = s.oi >= 0 ? [s.oi] : [...core.untracked];
    const held =
      members.some((oi) => owners.has(oi)) &&
      s.g.labels.some((l) => labels.has(l));
    let a: Float64Array | null = null;
    if (held) {
      a = new Float64Array(nD);
      const m = byGroup.get(s.g.id)!;
      for (const oi of members) {
        const t = m.get(oi);
        if (t) for (let i = 0; i < nD; i++) a[i] += t[i];
      }
    }
    hours.set(`${s.name}|${s.g.id}`, a);
  }
  const out: PairCore = {
    split: pair.split,
    gap,
    gaps: prefix(gap.map((g) => (g ? 1 : 0))),
    hours,
  };
  st.pairs.set(pair, out);
  return out;
}

// Both must agree: one series' paired side, replayed on this answer's
// checks and pushes with the series' effective settings and floor: its
// own baseline, allowed rise, lines, surge margin and hit history.
interface PairSide {
  rec: PairSeries;
  lines: (_i: number) => void;
  // Why an approval on day ai can't rebase it (null: it can), and the
  // rebase.
  rebaseGap: (_ai: number) => PairGap | null;
  rebase: (_ai: number) => void;
  sustained: (_i: number) => PairCheck; // on each sustained check
  surge: (_i: number, _w: SurgeCheck) => PairCheck; // on each surge check
  reset: () => void; // clears its hit history
}

function pairSide(
  pc: PairCore,
  arr: Float64Array | null,
  st: Pick<Stage, "days" | "pushes" | "pp" | "gaps">,
  Q: Params,
  floor: number,
  bw0: number,
  bw1: number
): PairSide {
  const { days, pushes, pp } = st;
  const nD = days.length;
  const ph = arr ? prefix(arr) : null;
  const whole = (i0: number, i1: number) =>
    st.gaps[i1 + 1] - st.gaps[i0] === 0 && pc.gaps[i1 + 1] - pc.gaps[i0] === 0;
  // The first gap in i0..i1 (the series' absence first).
  const gapIn = (i0: number, i1: number): PairGap => {
    if (!arr) return { kind: "absent" };
    for (let j = Math.max(0, i0); j <= i1; j++) {
      const kind = pc.gap[j];
      if (kind) return { kind, day: days[j], baseline: false };
    }
    return { kind: "missing", day: days[i1], baseline: false };
  };
  const pooled = (i0: number, i1: number) => {
    const p = pp[i1 + 1] - pp[i0];
    return ph && whole(i0, i1) && p > 0 ? (ph[i1 + 1] - ph[i0]) / p : NaN;
  };
  let B = pooled(bw0, bw1);
  const Aof = (b: number) => Math.max(Q.pct * b, floor);
  let A = Aof(B);
  const g0 = gapIn(bw0, bw1);
  const baseGap: PairGap =
    g0.kind === "absent" ? g0 : { ...g0, baseline: true };
  const nan = () => new Float64Array(nD).fill(NaN);
  const rec: PairSeries = {
    split: pc.split,
    absent: !arr,
    B,
    A,
    hours: arr ?? new Float64Array(nD),
    daily: nan(),
    roll: nan(),
    baseL: new Float64Array(nD),
    openL: new Float64Array(nD),
    closeL: new Float64Array(nD),
    sW: nan(),
    sR: nan(),
    rise: nan(),
    sthr: nan(),
    notApplied: [],
  };
  const { daily, roll, sW, sR, rise, sthr } = rec;
  for (let i = 0; i < nD; i++) {
    if (arr && pushes[i] > 0 && !pc.gap[i]) daily[i] = arr[i] / pushes[i];
    if (i - Q.win + 1 >= 0) roll[i] = pooled(i - Q.win + 1, i);
  }
  const hist: boolean[] = [];
  return {
    rec,
    lines: (i) => {
      rec.baseL[i] = B;
      rec.openL[i] = B + A;
      rec.closeL[i] = B + Q.close * A;
    },
    rebaseGap: (ai) =>
      Number.isFinite(roll[ai]) ? null : gapIn(ai - Q.win + 1, ai),
    rebase: (ai) => {
      B = roll[ai];
      A = Aof(B);
      hist.length = 0;
    },
    sustained: (i) => {
      const v = roll[i];
      if (!Number.isFinite(B)) return { ok: null, gap: baseGap };
      const line = { T: B + A, B, A };
      if (!Number.isFinite(v))
        return { ok: null, gap: gapIn(i - Q.win + 1, i), ...line };
      const cond = v > B + A;
      hist.push(cond);
      if (hist.length > Q.n) hist.shift();
      const hits = hist.filter(Boolean).length;
      return { ok: cond && hits >= Q.k, v, ...line, hits };
    },
    surge: (i, w) => {
      if (!arr) return { ok: null, gap: gapIn(i, i) };
      const missing = w.checked.find((j) => pc.gap[j]);
      if (missing !== undefined)
        return { ok: null, gap: gapIn(missing, missing) };
      const vR = pooled(w.ref[0], w.ref[1]);
      if (!Number.isFinite(vR))
        return { ok: null, gap: gapIn(w.ref[0], w.ref[1]) };
      if (!Number.isFinite(A)) return { ok: null, gap: baseGap };
      let hW = 0;
      for (const j of w.checked) hW += arr[j];
      sW[i] = hW / w.pushes;
      sR[i] = vR;
      rise[i] = sW[i] - vR;
      sthr[i] = Math.max(Q.sfrac * A, floor);
      return {
        ok: rise[i] > sthr[i],
        rise: rise[i],
        T: sthr[i],
        vW: sW[i],
        vR,
      };
    },
    reset: () => {
      hist.length = 0;
    },
  };
}

// The surge checks by day for settings Q, shared by the series with the
// same ones: whole windows only, with their pushes.
function surgeChecks(st: Stage, Q: Params): (SurgeCheck | null)[] {
  const k = `${Q.sk},${Q.sref},${Q.swd}`;
  let c = st.surge.get(k);
  if (!c) {
    c = st.days.map((_, i) => {
      const w = surgeWindow(st.weekday, i, Q);
      if (!w || !w.checked.every((j) => st.available[j])) return null;
      return { ...w, pushes: w.checked.reduce((t, j) => t + st.pushes[j], 0) };
    });
    st.surge.set(k, c);
  }
  return c;
}

export function run(
  prep: Prepared,
  params: Partial<Params> = {},
  opts: RunOptions = {}
): RunResult {
  const P = resolveParams(params);
  const sreset = count(opts.sreset ?? 0, 0);
  const grain = opts.grain ?? "capacity";
  const selected = opts.selected ?? defaultSelected(prep, grain);
  const groups = prep.grains[grain].filter((g) => selected.has(g.id));
  const st = stageOf(prep, P, grain, groups, opts.injections ?? []);
  const { days, pushes, available, nR, add, di, pp, gaps, weekday } = st;
  const nD = days.length;
  // Every day of i0..i1 available.
  const whole = (i0: number, i1: number) => gaps[i1 + 1] - gaps[i0] === 0;

  // The windows asked for, exactly: the evaluation end defaults to the last
  // whole day (the horizon's last day with synthetic weeks).
  const at = (day: Day) => di.get(day) ?? -1;
  const bw0 = at(P.bw0);
  const bw1 = at(P.bw1);
  const ev0 = at(P.ev0);
  const ev1 = add ? nD - 1 : P.ev1 === null ? nR - 1 : at(P.ev1);
  const insufficient = invalidWindows(
    P,
    days,
    nR,
    { bw0, bw1, ev0, ev1 },
    whole,
    (i0, i1) => pp[i1 + 1] - pp[i0]
  );
  const base = {
    P,
    sreset,
    pair: opts.pair?.split ?? null,
    grain,
    groups,
    days,
    pushes,
    available,
    nR,
    provisionalFrom: prep.provisionalFrom,
  };
  const windows = { bw0, bw1, ev0, ev1 };
  if (insufficient !== null)
    return {
      ...base,
      ...windows,
      insufficient,
      ownerBaseline: new Float64Array(prep.owners.length),
      tracked: new Set(),
      untracked: new Set(),
      series: [],
      events: [],
      summary: {
        sustained: noOpens(),
        surge: noOpens(),
        underCutoffSustained: 0,
        underCutoffSurge: 0,
        trackedOwners: 0,
        untrackedOwners: 0,
        seriesEvaluated: 0,
        trackedSeries: 0,
        floorBinds: 0,
        zeroBaseline: 0,
      },
      olX: new Map(),
    };
  const core = coreOf(prep, st, P, groups, opts.injections ?? [], bw0, bw1);
  const { ownerBaseline, tracked, untracked, olX, drafts } = core;

  const pairing = opts.pair ? pairOf(prep, st, core, groups, opts.pair) : null;
  const only = opts.only;
  const blank = new Float64Array(nD).fill(NaN);
  const actions = opts.actions ?? [];
  const overrides = overridesByKey(opts.overrides, grain);
  const series: SeriesResult[] = [];
  const events: FlatEvent[] = [];
  for (const s of drafts) {
    const key = `${s.name}|${s.g.id}`;
    if (only && !only.has(key)) continue;
    // A series needs some hours. The baseline window is whole with pushes,
    // so B is defined; from B = 0 the floor is the allowed rise.
    if (!s.arr.some((h) => h > 0)) continue;
    const { P: Q, overridden } = seriesParams(P, overrides.get(key));
    const checks = surgeChecks(st, Q);
    const ph = prefix(s.arr);
    const pooled = (i0: number, i1: number) => {
      const p = pp[i1 + 1] - pp[i0];
      return whole(i0, i1) && p > 0 ? (ph[i1 + 1] - ph[i0]) / p : NaN;
    };
    let B = pooled(bw0, bw1);
    const floor = floorOf(s.g, Q);
    const Aof = (b: number) => Math.max(Q.pct * b, floor);
    let A = Aof(B);
    const B0 = B;
    const A0 = A;
    const nan = () => blank.slice();
    const daily = nan();
    const roll = nan();
    const baseL = new Float64Array(nD);
    const openL = new Float64Array(nD);
    const closeL = new Float64Array(nD);
    const sW = nan();
    const sR = nan();
    const rise = nan();
    const sthr = nan();
    for (let i = 0; i < nD; i++) {
      if (pushes[i] > 0) daily[i] = s.arr[i] / pushes[i];
      if (i - Q.win + 1 >= 0) roll[i] = pooled(i - Q.win + 1, i);
    }
    // Display-only and unattributed series get their values, no events.
    const evaluated =
      s.role !== "clustered_display" && s.role !== "unattributed";
    const ev: Omit<SimEvent, "day" | "synthetic" | "provisional">[] = [];
    // Both must agree: the paired side, and the runs of unconfirmed checks
    // still going per rule.
    const two =
      pairing && evaluated
        ? pairSide(
            pairing,
            pairing.hours.get(key) ?? null,
            st,
            Q,
            floor,
            bw0,
            bw1
          )
        : null;
    type Pending = (typeof ev)[number];
    const pending: Record<"sustained" | "surge", Pending | null> = {
      sustained: null,
      surge: null,
    };
    const unconfirmed = (
      rule: "sustained" | "surge",
      e: Omit<Pending, "type">
    ) => {
      const cur = pending[rule];
      const unknown = e.pair?.ok === null ? 1 : 0;
      if (cur) {
        cur.checks!.push(e.i);
        cur.unknown! += unknown;
      } else {
        const first = { ...e, type: "unconfirmed" as const, rule, unknown };
        ev.push((pending[rule] = { ...first, checks: [e.i] }));
      }
    };
    const settle = (
      rule: "sustained" | "surge",
      i: number,
      outcome: UnconfirmedOutcome
    ) => {
      const cur = pending[rule];
      if (!cur) return;
      cur.outcome = outcome;
      cur.until = days[i];
      pending[rule] = null;
    };
    let sOpen = false;
    let surgeOpen = false;
    let surgeAge = 0; // weekdays a surge Issue has been open (sreset)
    let closeStreak = 0;
    const hist: boolean[] = [];
    const approvals = actions
      .filter((a) => a.owner === s.name && a.group === s.g.id && di.has(a.day))
      .map((a) => di.get(a.day)!);
    for (let i = 0; i < nD; i++) {
      // An approval takes effect the day after, inside the evaluated range
      // only; the new lines start with no breaches or recoveries.
      for (const ai of approvals) {
        if (ai + 1 !== i || i < ev0 || i > ev1) continue;
        if (!Number.isFinite(roll[ai])) continue;
        // Both must agree: both baselines from the same window, or neither.
        const gap = two?.rebaseGap(ai);
        if (two && gap) {
          two.rec.notApplied.push({ day: days[ai], gap });
          continue;
        }
        B = roll[ai];
        A = Aof(B);
        two?.rebase(ai);
        settle("sustained", i, "approved");
        settle("surge", i, "approved");
        if (sOpen) {
          sOpen = false;
          ev.push({ type: "close", i, why: "approved baseline change" });
        }
        hist.length = 0;
        closeStreak = 0;
        ev.push({ type: "rebase", i, B });
      }
      baseL[i] = B;
      openL[i] = B + A;
      closeL[i] = B + Q.close * A;
      two?.lines(i);
      if (i < ev0 || i > ev1) continue;
      // The review scenario closes a surge Issue before the day's checks,
      // so a breach that day opens a new one.
      if (evaluated && surgeOpen && sreset > 0 && weekday[i])
        if (++surgeAge >= sreset) {
          surgeOpen = false;
          ev.push({ type: "surge_close", i, why: "reviewed (scenario)" });
        }
      if (evaluated) {
        // A missing value is no check: it neither opens nor closes, and it
        // breaks a recovery streak.
        if (!Number.isFinite(roll[i])) closeStreak = 0;
        else {
          const cond = roll[i] > B + A;
          hist.push(cond);
          if (hist.length > Q.n) hist.shift();
          const pair = two?.sustained(i);
          if (!sOpen) {
            const hits = hist.filter(Boolean).length;
            const e = {
              i,
              v: roll[i],
              T: B + A,
              B,
              A,
              hits,
              ...(pair ? { pair } : {}),
            };
            if (cond && hits >= Q.k && pair && !pair.ok)
              unconfirmed("sustained", {
                ...e,
                window: { from: days[i - Q.win + 1], to: days[i] },
              });
            else if (cond && hits >= Q.k) {
              sOpen = true;
              closeStreak = 0;
              ev.push({ type: "open", ...e });
              settle("sustained", i, "opened");
              settle("surge", i, "opened");
              if (surgeOpen) {
                surgeOpen = false;
                ev.push({
                  type: "surge_close",
                  i,
                  why: "superseded by sustained Issue",
                });
              }
            } else settle("sustained", i, "recovered");
          } else if (roll[i] < B + Q.close * A) {
            if (++closeStreak >= Q.ck) {
              sOpen = false;
              ev.push({
                type: "close",
                i,
                v: roll[i],
                T: B + Q.close * A,
                why: "recovered",
              });
              hist.length = 0;
              two?.reset();
            }
          } else closeStreak = 0;
        }
      }
      const w = checks[i];
      if (!w || w.pushes < Math.max(1, Q.smin)) continue;
      const pW = w.pushes;
      let hW = 0;
      for (const j of w.checked) hW += s.arr[j];
      const vR = pooled(w.ref[0], w.ref[1]);
      if (!Number.isFinite(vR)) continue;
      sW[i] = hW / pW;
      sR[i] = vR;
      rise[i] = sW[i] - sR[i];
      sthr[i] = Math.max(Q.sfrac * A, floor);
      const pair = two?.surge(i, w);
      if (evaluated && rise[i] > sthr[i]) {
        const e = {
          i,
          rise: rise[i],
          T: sthr[i],
          vW: sW[i],
          vR: sR[i],
          ...(pair ? { pair } : {}),
        };
        if (sOpen) ev.push({ type: "surge_covered", ...e });
        else if (surgeOpen) ev.push({ type: "surge_update", ...e });
        else if (pair && !pair.ok) {
          const last = w.checked.length - 1;
          unconfirmed("surge", {
            ...e,
            window: { from: days[w.checked[last]], to: days[i] },
            ref: { from: days[w.ref[0]], to: days[w.ref[1]] },
          });
        } else {
          surgeOpen = true;
          surgeAge = 0;
          ev.push({ type: "surge", ...e });
          settle("surge", i, "opened");
        }
      } else settle("surge", i, "recovered");
    }
    // Runs still unconfirmed when the evaluated days end.
    if (ev1 >= 0) {
      settle("sustained", ev1, "unconfirmed");
      settle("surge", ev1, "unconfirmed");
    }
    const done: SimEvent[] = ev.map((e) => {
      const synthetic = e.i >= nR;
      return {
        ...e,
        day: days[e.i],
        synthetic,
        provisional: !synthetic && days[e.i] >= prep.provisionalFrom,
      };
    });
    const rec: SeriesResult = {
      key,
      name: s.name,
      oi: s.oi,
      g: s.g,
      role: s.role,
      P: Q,
      overridden,
      B: B0,
      A: A0,
      floor,
      floorBinds: Q.pct * B0 < floor,
      hours: s.arr,
      daily,
      roll,
      baseL,
      openL,
      closeL,
      sW,
      sR,
      rise,
      sthr,
      latest: roll[ev1],
      headroomPct: (roll[ev1] - B0) / A0,
      open: sOpen,
      surgeOpen,
      events: done,
      ...(two ? { pair: two.rec } : {}),
    };
    series.push(rec);
    for (const e of done)
      events.push({ ...e, key: rec.key, name: s.name, g: s.g, role: s.role });
  }
  events.sort((a, b) => a.i - b.i || a.name.localeCompare(b.name));

  const opens = (type: "open" | "surge"): OpenCounts => {
    const es = events.filter((e) => e.type === type && isEligible(e.role));
    return {
      all: es.length,
      settled: es.filter((e) => !e.provisional && !e.synthetic).length,
      provisional: es.filter((e) => e.provisional).length,
      synthetic: es.filter((e) => e.synthetic).length,
    };
  };
  const underCutoff = (type: "open" | "surge") =>
    events.filter((e) => e.type === type && e.role === "under_cutoff").length;
  const eligible = series.filter((r) => isEligible(r.role));
  const trackedSeries = eligible.filter((r) => r.role === "tracked");
  const summary: Summary = {
    sustained: opens("open"),
    surge: opens("surge"),
    underCutoffSustained: underCutoff("open"),
    underCutoffSurge: underCutoff("surge"),
    trackedOwners: tracked.size,
    untrackedOwners: untracked.size,
    seriesEvaluated: eligible.length,
    trackedSeries: trackedSeries.length,
    floorBinds: trackedSeries.filter((r) => r.floorBinds).length,
    zeroBaseline: eligible.filter((r) => !(r.B > 0)).length,
  };
  return {
    ...base,
    ...windows,
    insufficient: null,
    ownerBaseline,
    tracked,
    untracked,
    series,
    events,
    summary,
    olX,
  };
}

// One series split into a finer grain: pooled per commit adds up exactly
// (the parts share the pushes). Hours per day by machine or runner label.
export function decompose(
  prep: Prepared,
  R: RunResult,
  rec: SeriesResult,
  sub: "machine" | "runner"
): Map<string, Float64Array> {
  const owners = rec.oi >= 0 ? new Set([rec.oi]) : R.untracked;
  const parts = new Map<string, Float64Array>();
  for (const [key, a] of R.olX) {
    const l = olLabel(prep, key);
    if (!owners.has(olOwner(prep, key)) || !rec.g.labelSet.has(l)) continue;
    const L = prep.labels[l];
    const id = sub === "machine" ? L.machine : L.name;
    let t = parts.get(id);
    if (!t) parts.set(id, (t = new Float64Array(a.length)));
    for (let i = 0; i < a.length; i++) t[i] += a[i];
  }
  return parts;
}
