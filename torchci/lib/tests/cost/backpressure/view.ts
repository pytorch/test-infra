// What the backpressure page shows of a replay, as pure functions: the
// trend it asks for, the date presets, the settings changed from the
// defaults, the detector's formula lines, the alert history's rows (eligible
// series, the long-tail visibility filter, the under-cutoff owners that
// would breach), the Issue counts split settled / provisional and observed
// / what-if, the series shown, the detector results by grain and the
// baseline freeze preview.
import { addDays, type Day, trendNeedDays } from "lib/api/tests/cost/contracts";
import {
  defaultSelected,
  olLabel,
  SETTLE_DAYS,
} from "lib/tests/cost/backpressure/data";
import { DEFAULT_PARAMS } from "lib/tests/cost/backpressure/engine";
import { pctText, perCommit } from "lib/tests/cost/backpressure/format";
import {
  type EventType,
  type FlatEvent,
  type Grain,
  isEligible,
  type Params,
  type Prepared,
  type RunResult,
  type SeriesResult,
  type SimEvent,
} from "lib/tests/cost/backpressure/types";
import {
  type RangeParams,
  type Rule,
  sameRange,
} from "lib/tests/cost/backpressure/urlState";

// ── The trend ──
// The first day the cost trend has data for.
export const DATA_START: Day = "2026-10-29";

// periods= of the page's one trend request: every day from DATA_START
// through yesterday (UTC), with the cost page's week of slack
// (trendNeedDays).
export const trendPeriods = (today: Day): number =>
  trendNeedDays(today, [{ from: DATA_START, to: DATA_START }]);

// ── Dates ──
export const DEFAULT_RANGE: RangeParams = {
  bw0: DEFAULT_PARAMS.bw0,
  bw1: DEFAULT_PARAMS.bw1,
  ev0: DEFAULT_PARAMS.ev0,
  ev1: null,
};
export const BASELINE_DAYS = 28;

export interface RangePreset {
  id: "default" | "latest";
  label: string;
  range: RangeParams | null; // null: not available yet
  availableOn: Day | null; // the UTC day it becomes available
  active: boolean;
}

// The latest 4-week baseline: 28 days from the default baseline start,
// moved on by whole weeks while a later window is settled, evaluated from
// the day after it through the last whole day. Until the first window is
// settled it isn't available: from the day its last day settles (at 21:30
// UTC).
export function latestFourWeeks(
  prep: Pick<Prepared, "provisionalFrom" | "lastWhole">
): { range: RangeParams | null; availableOn: Day } {
  const lastSettled = addDays(prep.provisionalFrom, -1);
  let range: RangeParams | null = null;
  for (let bw0 = DEFAULT_PARAMS.bw0; ; bw0 = addDays(bw0, 7)) {
    const bw1 = addDays(bw0, BASELINE_DAYS - 1);
    const ev0 = addDays(bw1, 1);
    if (bw1 > lastSettled || prep.lastWhole === null || ev0 > prep.lastWhole)
      break;
    range = { bw0, bw1, ev0, ev1: prep.lastWhole };
  }
  const firstEnd = addDays(DEFAULT_PARAMS.bw0, BASELINE_DAYS - 1);
  return { range, availableOn: addDays(firstEnd, SETTLE_DAYS) };
}

export function rangePresets(
  prep: Pick<Prepared, "provisionalFrom" | "lastWhole">,
  P: Params
): RangePreset[] {
  const latest = latestFourWeeks(prep);
  return [
    {
      id: "default",
      label: "Default replay",
      range: DEFAULT_RANGE,
      availableOn: null,
      active: sameRange(P, DEFAULT_RANGE),
    },
    {
      id: "latest",
      label: "Latest 4-week baseline",
      range: latest.range,
      availableOn: latest.range ? null : latest.availableOn,
      active: latest.range !== null && sameRange(P, latest.range),
    },
  ];
}

// The default baseline ends before the evaluation starts; an overlap
// is a retrospective replay.
export const overlapsEvaluation = (P: Params): boolean => P.bw1 >= P.ev0;

// ── Settings changed from the defaults ──
type ParamKey = keyof Params;
export const SETTINGS = {
  baseline: ["bw0", "bw1"],
  evaluate: ["ev0", "ev1"],
  pct: ["pct"],
  fc: ["fc"],
  fg: ["fg"],
  win: ["win"],
  close: ["close"],
  opens: ["k", "n"],
  ck: ["ck"],
  sk: ["sk"],
  swd: ["swd"],
  sref: ["sref"],
  sfrac: ["sfrac"],
  smin: ["smin"],
  cut: ["cut"],
  clu: ["clu"],
  hz: ["hz"],
} as const satisfies Record<string, readonly ParamKey[]>;
export type SettingId = keyof typeof SETTINGS;

export const isChanged = (P: Params, id: SettingId): boolean =>
  SETTINGS[id].some((k: ParamKey) => P[k] !== DEFAULT_PARAMS[k]);

export const changedSettings = (P: Params): SettingId[] =>
  (Object.keys(SETTINGS) as SettingId[]).filter((id) => isChanged(P, id));

// ── The detector's formula lines ──
export interface Token {
  text: string;
  value?: boolean; // a setting's value
  changed?: boolean; // ... changed from the default
}

const t = (text: string): Token => ({ text });
const v = (text: string, changed: boolean): Token => ({
  text,
  value: true,
  changed,
});

export function detectorLines(P: Params): {
  sustained: Token[];
  surge: Token[];
  tracking: Token[];
} {
  const d = DEFAULT_PARAMS;
  const ch = (k: ParamKey) => P[k] !== d[k];
  const sustained = [
    v(`${P.win}-day`, ch("win")),
    t(" pooled h/commit > B + max("),
    v(pctText(P.pct), ch("pct")),
    t(" × B, "),
    v(`${perCommit(P.fc)} h CPU`, ch("fc")),
    t(" · "),
    v(`${perCommit(P.fg)} h GPU`, ch("fg")),
    t(")"),
  ];
  if (P.k !== 1 || P.n !== 1)
    sustained.push(t(" on "), v(`${P.k} of ${P.n} checks`, true));
  sustained.push(
    t(" · closes below B + "),
    v(pctText(P.close), ch("close")),
    t(" of the rise")
  );
  if (P.ck !== 1) sustained.push(t(" for "), v(`${P.ck} days`, true));
  const surge = [
    t("last "),
    v(`${P.sk} ${P.swd ? "UTC weekdays" : "days"}`, ch("sk") || ch("swd")),
    t(" pooled vs the "),
    v(`${P.sref} days`, ch("sref")),
    t(" before > max("),
    v(`${pctText(P.sfrac)} of the rise`, ch("sfrac")),
    t(", floor)"),
  ];
  if (P.smin > 0) surge.push(t(" · at least "), v(`${P.smin} pushes`, true));
  const tracking = [
    t("h/commit = Σ runner-hours ÷ Σ main pushes · owners ≥ "),
    v(`${perCommit(P.cut)} h`, ch("cut")),
    t(" at baseline get a series, the rest one clustered long tail per group"),
  ];
  if (P.clu === "display") tracking.push(t(", "), v("display only", true));
  return { sustained, surge, tracking };
}

// ── Events ──
export const OPENING: Record<Rule, EventType> = {
  sustained: "open",
  surge: "surge",
};

export const eventId = (e: Pick<FlatEvent, "key" | "type" | "day">): string =>
  `${e.key}|${e.type}|${e.day}`;

// Whether an event depends on a what-if: on a synthetic day, or missing
// from the replay without the what-ifs (observed; null when there are
// none).
export function whatIfOf(
  observed: RunResult | null
): (_e: Pick<FlatEvent, "key" | "type" | "day" | "synthetic">) => boolean {
  const ids = observed ? new Set(observed.events.map(eventId)) : null;
  return (e) => e.synthetic || (ids !== null && !ids.has(eventId(e)));
}

export interface Split {
  all: number;
  settled: number;
  provisional: number;
  whatIf: number;
}

// The eligible series' openings of a rule: observed ones settled or
// provisional, and what-ifs apart.
export function openingSplit(
  R: RunResult,
  rule: Rule,
  whatIf: (_e: FlatEvent) => boolean
): Split {
  const split: Split = { all: 0, settled: 0, provisional: 0, whatIf: 0 };
  for (const e of R.events) {
    if (e.type !== OPENING[rule] || !isEligible(e.role)) continue;
    split.all++;
    if (whatIf(e)) split.whatIf++;
    else if (e.provisional) split.provisional++;
    else split.settled++;
  }
  return split;
}

// ── The alert history ──
// The clustered long tail and its member owners: those under the cutoff
// on the selected baseline over the selected groups.
export const inLongTail = (
  R: Pick<RunResult, "untracked">,
  rec: Pick<SeriesResult, "oi">
): boolean => rec.oi < 0 || R.untracked.has(rec.oi);

export interface HistoryRow {
  rec: SeriesResult;
  first: number; // the day index of its first opening
  individual: boolean; // under the cutoff: would breach if tracked alone
}

// The series with an opening of the rule: the eligible ones, and the
// under-cutoff owners when asked for. Hiding the long tail hides the
// clustered series and its owners; it never changes the replay. shown and
// total count eligible rows only; individual, the under-cutoff rows shown.
export function historyRows(
  R: RunResult,
  rule: Rule,
  opts: { tail: boolean; individuals: boolean }
): { rows: HistoryRow[]; shown: number; total: number; individual: number } {
  const type = OPENING[rule];
  const all: HistoryRow[] = [];
  for (const rec of R.series) {
    const first = rec.events.find((e) => e.type === type);
    if (!first) continue;
    const eligible = isEligible(rec.role);
    if (!eligible && rec.role !== "under_cutoff") continue;
    all.push({ rec, first: first.i, individual: !eligible });
  }
  const rows = all
    .filter((r) => !r.individual || opts.individuals)
    .filter((r) => opts.tail || !inLongTail(R, r.rec))
    .sort(
      (a, b) =>
        a.first - b.first ||
        Number(a.individual) - Number(b.individual) ||
        a.rec.name.localeCompare(b.rec.name) ||
        a.rec.g.id.localeCompare(b.rec.g.id)
    );
  return {
    rows,
    shown: rows.filter((r) => !r.individual).length,
    total: all.filter((r) => !r.individual).length,
    individual: rows.filter((r) => r.individual).length,
  };
}

// The eligible series' sustained Issues open on each day, or their new
// surge Issues; only the series shown when given (the long tail hidden).
export function openPerDay(
  R: RunResult,
  rule: Rule,
  shown: (_rec: SeriesResult) => boolean = () => true
): number[] {
  const out = new Array<number>(R.days.length).fill(0);
  for (const rec of R.series) {
    if (!isEligible(rec.role) || !shown(rec)) continue;
    if (rule === "surge") {
      for (const e of rec.events) if (e.type === "surge") out[e.i]++;
      continue;
    }
    for (const span of sustainedSpans(rec)) {
      const to = span.close ? span.close.i - 1 : R.days.length - 1;
      for (let i = span.open.i; i <= to; i++) out[i]++;
    }
  }
  return out;
}

export interface Span {
  open: SimEvent;
  close: SimEvent | null; // null: still open
}

export function sustainedSpans(rec: Pick<SeriesResult, "events">): Span[] {
  const spans: Span[] = [];
  let open: SimEvent | null = null;
  for (const e of rec.events) {
    if (e.type === "open") open = e;
    else if (e.type === "close" && open) {
      spans.push({ open, close: e });
      open = null;
    }
  }
  if (open) spans.push({ open, close: null });
  return spans;
}

// ── The series shown ──
const splitKey = (key: string): [string, string] => {
  const at = key.lastIndexOf("|");
  return at < 0 ? [key, ""] : [key.slice(0, at), key.slice(at + 1)];
};

const openings = (rec: SeriesResult) =>
  rec.events.filter((e) => e.type === "open" || e.type === "surge").length;

// The series asked for, else the same owner's in a group of the same
// bucket (a grain changed), the one with the most openings, else the first
// eligible opening's, else the first series.
export function resolveSeries(
  prep: Pick<Prepared, "grains">,
  R: RunResult,
  wanted: string
): SeriesResult | null {
  const shown = R.series.filter((s) => s.role !== "clustered_display");
  const exact = shown.find((s) => s.key === wanted);
  if (exact) return exact;
  const [owner, gid] = splitKey(wanted);
  const bucket = Object.values(prep.grains)
    .flat()
    .find((g) => g.id === gid)?.bucket;
  const same = shown.filter((s) => s.name === owner);
  const pool = same.filter((s) => s.g.bucket === bucket);
  const best = (pool.length ? pool : same)
    .slice()
    .sort((a, b) => openings(b) - openings(a) || b.B - a.B)[0];
  if (best) return best;
  const firstOpen = R.events.find(
    (e) => (e.type === "open" || e.type === "surge") && isEligible(e.role)
  );
  return (
    (firstOpen && shown.find((s) => s.key === firstOpen.key)) ??
    shown.find((s) => isEligible(s.role)) ??
    shown[0] ??
    null
  );
}

// ── Groups ──
export function selectedGroups(
  prep: Prepared,
  grain: Grain,
  groups: readonly string[] | null
): Set<string> {
  if (groups === null) return defaultSelected(prep, grain);
  const known = new Set(prep.grains[grain].map((g) => g.id));
  return new Set(groups.filter((id) => known.has(id)));
}

export const sameSet = (
  a: ReadonlySet<string>,
  b: ReadonlySet<string>
): boolean => a.size === b.size && [...a].every((x) => b.has(x));

// Every group's push:main h/commit over the baseline window, all owners;
// none unless the window is in the data with every day available.
export function groupBaselines(
  prep: Prepared,
  P: Pick<Params, "bw0" | "bw1">
): Map<string, number> {
  const i0 = prep.days.indexOf(P.bw0);
  const i1 = prep.days.indexOf(P.bw1);
  const out = new Map<string, number>();
  if (i0 < 0 || i1 < i0) return out;
  if (prep.available.slice(i0, i1 + 1).some((a) => !a)) return out;
  let pushes = 0;
  for (let i = i0; i <= i1; i++) pushes += prep.pushes[i];
  const byLabel = new Float64Array(prep.labels.length);
  for (const [key, arr] of prep.ol) {
    let s = 0;
    for (let i = i0; i <= i1; i++) s += arr[i];
    byLabel[olLabel(prep, key)] += s;
  }
  for (const groups of Object.values(prep.grains))
    for (const g of groups) {
      const h = g.labels.reduce((s, l) => s + byLabel[l], 0);
      out.set(g.id, pushes > 0 ? h / pushes : NaN);
    }
  return out;
}

// ── Detector results by grain ──
export interface GrainResult {
  grain: Grain;
  groups: number;
  series: number; // eligible series evaluated
  owners: number; // eligible owners with an opening (the long tail is one)
  sustained: number;
  surge: number;
}

export function grainResult(R: RunResult): GrainResult {
  const opened = R.events.filter(
    (e) => isEligible(e.role) && (e.type === "open" || e.type === "surge")
  );
  return {
    grain: R.grain,
    groups: R.groups.length,
    series: R.series.filter((s) => isEligible(s.role)).length,
    owners: new Set(opened.map((e) => e.name)).size,
    sustained: R.summary.sustained.all,
    surge: R.summary.surge.all,
  };
}

// ── The baseline freeze preview ──
export type ElasticBucket = "elastic_cpu" | "elastic_gpu";
export const ELASTIC: readonly ElasticBucket[] = ["elastic_cpu", "elastic_gpu"];

export interface FreezeCell {
  B: number;
  A: number;
  open: number; // B + A
  close: number; // B + close × A
  floorBinds: boolean; // the floor, not pct × B, sets A
  pct: number; // the series' share of B (its override's, if any)
}

export interface FreezeRow {
  owner: string; // the owner, or CLUSTER for the long tail
  clustered: boolean;
  cells: Partial<Record<ElasticBucket, FreezeCell>>;
}

// What freezing the baseline would store, per owner × elastic bucket: the
// eligible series of a capacity-grain replay (tracked owners by their
// largest B, then the clustered long tail), each with B, the allowed rise,
// the open and close lines and whether the floor sets the rise.
export function freezeRows(
  R: Pick<RunResult, "grain" | "series">
): FreezeRow[] {
  if (R.grain !== "capacity") return [];
  const rows = new Map<string, FreezeRow>();
  for (const s of R.series) {
    const bucket = s.g.id;
    if (
      !isEligible(s.role) ||
      (bucket !== "elastic_cpu" && bucket !== "elastic_gpu")
    )
      continue;
    let row = rows.get(s.name);
    if (!row)
      rows.set(
        s.name,
        (row = { owner: s.name, clustered: s.oi < 0, cells: {} })
      );
    row.cells[bucket] = {
      B: s.B,
      A: s.A,
      open: s.B + s.A,
      close: s.B + s.P.close * s.A,
      floorBinds: s.floorBinds,
      pct: s.P.pct,
    };
  }
  const top = (r: FreezeRow) =>
    Math.max(...ELASTIC.map((b) => r.cells[b]?.B ?? -Infinity));
  return [...rows.values()].sort(
    (a, b) =>
      Number(a.clustered) - Number(b.clustered) ||
      top(b) - top(a) ||
      a.owner.localeCompare(b.owner)
  );
}
