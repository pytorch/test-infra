// The Noise view's words and rows as pure functions (beyond the sustained
// and surge rules): series overrides (their chip text, merging and removing one),
// the series' verdicts, the "fires twice a week" line, the validation and
// breaker lines, the fleet table's cells, and per series its episode
// marks, evidence summary and replay experiments.
import type { Day } from "lib/api/tests/cost/contracts";
import {
  type Advice,
  type ApprovalPreview,
  type Breaker,
  type Evaluation,
  type Repeat,
  type SeriesAdvice,
  type Verdict,
} from "lib/tests/cost/backpressure/advisor";
import { OTHER, type WhatChanged } from "lib/tests/cost/backpressure/evidence";
import {
  dayLabel,
  pctText,
  perCommit,
  rangeText,
} from "lib/tests/cost/backpressure/format";
import {
  type Grain,
  type Params,
  RULE_KEYS,
  type RuleKey,
  type RuleParams,
  type SeriesOverride,
} from "lib/tests/cost/backpressure/types";
import type {
  RepeatSettings,
  SeriesVerdict,
} from "lib/tests/cost/backpressure/urlState";

export const VERDICT_LABELS: Record<Verdict, string> = {
  unreviewed: "Unreviewed",
  nuisance: "Nuisance",
  expected_growth: "Expected growth",
  regression: "Regression",
};
export const VERDICT_ORDER: readonly Verdict[] = [
  "unreviewed",
  "nuisance",
  "expected_growth",
  "regression",
];

// ── Series overrides ──
export const overrideKey = (o: Pick<SeriesOverride, "owner" | "group">) =>
  `${o.owner}|${o.group}`;

// The override of one series at a grain: every entry for it merged, later
// ones winning per setting; null when it has none.
export function seriesOverride(
  overrides: readonly SeriesOverride[],
  grain: Grain,
  key: string
): SeriesOverride | null {
  const mine = overrides.filter(
    (o) => o.grain === grain && overrideKey(o) === key
  );
  if (mine.length === 0) return null;
  return {
    ...mine[mine.length - 1],
    params: Object.assign({}, ...mine.map((o) => o.params)),
  };
}

// The overrides with `o` merged into its series' entry (one per series).
export function withOverride(
  overrides: readonly SeriesOverride[],
  o: SeriesOverride
): SeriesOverride[] {
  const key = overrideKey(o);
  const same = (x: SeriesOverride) =>
    x.grain === o.grain && overrideKey(x) === key;
  const old = overrides.filter(same);
  const params = Object.assign({}, ...old.map((x) => x.params), o.params);
  return [...overrides.filter((x) => !same(x)), { ...o, params }];
}

// The overrides without a series' entry, or without one of its settings
// (k and n go together).
export function withoutOverride(
  overrides: readonly SeriesOverride[],
  o: Pick<SeriesOverride, "grain" | "group" | "owner">,
  setting?: RuleKey
): SeriesOverride[] {
  const key = overrideKey(o);
  return overrides.flatMap((x) => {
    if (x.grain !== o.grain || overrideKey(x) !== key) return [x];
    if (setting === undefined) return [];
    const drop: RuleKey[] =
      setting === "k" || setting === "n" ? ["k", "n"] : [setting];
    const params = { ...x.params };
    for (const k of drop) delete params[k];
    return Object.keys(params).length ? [{ ...x, params }] : [];
  });
}

export interface OverridePart {
  key: RuleKey; // "k" stands for k of n
  label: string; // the setting
  from: string; // the global value
  to: string; // the series' value
  phrase: string; // short, for the chip: "closes after 2 days below"
}

const days = (v: number) => `${v} ${v === 1 ? "day" : "days"}`;

// The settings an override changes, against the global settings.
export function overrideParts(
  params: Partial<RuleParams>,
  P: Params
): OverridePart[] {
  const Q: Params = { ...P, ...params };
  const out: OverridePart[] = [];
  for (const key of RULE_KEYS) {
    if (params[key] === undefined || key === "n") continue;
    if (key === "k") {
      if (Q.k === P.k && Q.n === P.n) continue;
      out.push({
        key,
        label: "Opens on",
        from: `${P.k} of ${P.n} checks`,
        to: `${Q.k} of ${Q.n} checks`,
        phrase: `opens on ${Q.k} of ${Q.n} checks`,
      });
      continue;
    }
    const v = Q[key];
    if (v === P[key]) continue;
    const say: Record<
      Exclude<RuleKey, "k" | "n">,
      [string, (_x: number) => string, (_x: number) => string]
    > = {
      pct: [
        "Allowed rise",
        (x) => `${pctText(x)} of B`,
        (x) => `allowed rise ${pctText(x)} of B`,
      ],
      fc: [
        "CPU floor",
        (x) => `${perCommit(x)} h`,
        (x) => `CPU floor ${perCommit(x)} h`,
      ],
      fg: [
        "GPU floor",
        (x) => `${perCommit(x)} h`,
        (x) => `GPU floor ${perCommit(x)} h`,
      ],
      win: ["Window", (x) => days(x), (x) => `${x}-day window`],
      close: [
        "Close line",
        (x) => `${pctText(x)} of the rise`,
        (x) => `closes below B + ${pctText(x)} of the rise`,
      ],
      ck: [
        "Closes after",
        (x) => `${days(x)} below`,
        (x) => `closes after ${days(x)} below`,
      ],
      sk: [
        "Surge window",
        (x) => `${x} weekdays`,
        (x) => `surge: last ${x} weekdays`,
      ],
      sref: [
        "Surge reference",
        (x) => days(x),
        (x) => `surge: ${x}-day reference`,
      ],
      sfrac: [
        "Surge fires above",
        (x) => `${pctText(x)} of the rise`,
        (x) => `surge: above ${pctText(x)} of the rise`,
      ],
      smin: [
        "Surge needs",
        (x) => `${x} pushes`,
        (x) => `surge: needs ${x} pushes`,
      ],
    };
    const [label, fmt, phrase] = say[key];
    out.push({ key, label, from: fmt(P[key]), to: fmt(v), phrase: phrase(v) });
  }
  return out;
}

export const overrideText = (params: Partial<RuleParams>, P: Params): string =>
  overrideParts(params, P)
    .map((p) => p.phrase)
    .join(" · ");

// ── Verdicts ──
export function verdictsByKey(
  list: readonly SeriesVerdict[]
): Map<string, Verdict> {
  return new Map(list.map((v) => [`${v.owner}|${v.group}`, v.verdict]));
}

// The verdicts with one series' set (unreviewed: removed).
export function withVerdict(
  list: readonly SeriesVerdict[],
  owner: string,
  group: string,
  verdict: Verdict
): SeriesVerdict[] {
  const rest = list.filter((v) => v.owner !== owner || v.group !== group);
  return verdict === "unreviewed" ? rest : [...rest, { owner, group, verdict }];
}

// ── Lines ──
// "Fires twice a week" at the default; else "Fires 3 times in 14 days".
export const repeatName = (r: RepeatSettings): string =>
  r.count === 2 && r.span === 7
    ? "Fires twice a week"
    : `Fires ${r.count} times in ${r.span} days`;

// "Fires twice a week (3 Issues, Nov 16 – 22)": the busiest span.
export function repeatLine(rep: Repeat): string | null {
  if (!rep.flag || rep.window === null) return null;
  return `${repeatName(rep)} (${rep.window.episodes} Issues, ${rangeText({
    from: rep.window.from,
    to: rep.window.to,
  })})`;
}

export function validationText(v: Advice["validation"]): string {
  return v.settledDays < v.needed
    ? `${v.label} (${v.settledDays} of ${v.needed} settled days)`
    : `${v.label} (${v.settledDays} settled days)`;
}

// The breaker's statistic (the replay doesn't apply the breaker).
export function breakerText(b: Breaker): string {
  const most =
    b.maxDay === null
      ? "no opening"
      : `most openings on one day ${b.max} (${dayLabel(b.maxDay)})`;
  const trips =
    b.trips.length === 0
      ? "would not trip"
      : `would trip on ${b.trips.map(dayLabel).join(", ")}`;
  return `${most} · holds posting at ≥ ${b.threshold} (max(3, 10% of ${b.eligible} series)) · ${trips}`;
}

// ── The fleet table ──
export interface FleetCells {
  id: string | null; // null: the current settings
  label: string;
  params: Partial<RuleParams> | null;
  flagged: number;
  quieted: number;
  issues: { sustained: number; surge: number };
  suppressed: number;
  lost: number;
  added: number;
  delay: string;
  recovery: string;
  openDays: string;
  skips: string;
  valid: boolean;
  violations: string;
  suggested: boolean;
}

const signedInt = (n: number) => (n > 0 ? `+${n}` : n < 0 ? `−${-n}` : "0");

function delayText(e: Evaluation): string {
  return e.delay.maxChecks === 0 && e.delay.maxDays === 0
    ? "0"
    : `${e.delay.maxChecks} chk · ${e.delay.maxDays} d`;
}

export function fleetCells(adv: Advice): FleetCells[] {
  return adv.fleet.map((r) => ({
    id: r.candidate?.id ?? null,
    label: r.candidate?.label ?? "Current settings",
    params: r.candidate?.params ?? null,
    flagged: r.flagged,
    quieted: r.quieted.length,
    issues: r.issues,
    suppressed: r.suppressed,
    lost: r.lostIssues.sustained + r.lostIssues.surge,
    added: r.newIssues.sustained + r.newIssues.surge,
    delay: delayText(r),
    recovery: r.recovery.over ? `${r.recovery.over} late` : "ok",
    openDays: signedInt(r.addedOpenDays),
    skips: `${Math.round(r.pushGate.fraction * 100)}%`,
    valid: r.valid,
    violations: r.violations.join(" · "),
    suggested: r.suggested,
  }));
}

// ── Per series ──
export interface ExperimentCells {
  id: string;
  label: string;
  params: Partial<RuleParams>;
  issues: [number, number]; // episodes now → with it
  busiest: [number, number]; // most in `span` days now → with it
  flagged: boolean; // still fires repeatedly with it
  delay: string;
  valid: boolean;
  violations: string;
  suggested: boolean;
}

export function experimentCells(sa: SeriesAdvice, top = 5): ExperimentCells[] {
  return sa.candidates.slice(0, top).map((e) => {
    const s = e.bySeries[0];
    return {
      id: e.candidate!.id,
      label: e.candidate!.label,
      params: e.candidate!.params,
      issues: [s?.ref.episodes.length ?? 0, s?.cand.episodes.length ?? 0],
      busiest: [s?.ref.max ?? 0, s?.cand.max ?? 0],
      flagged: !!s?.cand.flag,
      delay: delayText(e),
      valid: e.valid,
      violations: e.violations.join(" · "),
      suggested: e.candidate!.id === sa.suggested,
    };
  });
}

export interface EpisodeMark {
  i: number; // opened on
  end: number | null; // closed on; null: open at the end
  rule: "sustained" | "surge";
  handoff: number | null; // a surge Issue replaced by the sustained one
}

export interface NoiseRow {
  key: string;
  name: string;
  group: string;
  verdict: Verdict;
  flagged: boolean;
  repeat: Repeat;
  summary: string;
  episodes: EpisodeMark[];
  runs: { i0: number; i1: number }[]; // suppressed surge breach runs
  // The latest episode's opening: the event the evidence and brief use.
  event: { type: "open" | "surge"; i: number; day: Day } | null;
  experiments: ExperimentCells[];
  approval: ApprovalPreview | null;
}

// The opening event of a series' latest episode in scope.
export function latestOpening(rep: Repeat): NoiseRow["event"] {
  const e = rep.episodes[rep.episodes.length - 1];
  if (!e) return null;
  return { type: e.rule === "surge" ? "surge" : "open", i: e.i0, day: e.day0 };
}

const plural = (n: number, one: string, many = `${one}s`) =>
  `${n} ${n === 1 ? one : many}`;

export function rowSummary(sa: SeriesAdvice, win: number): string {
  const r = sa.repeat;
  const parts = [
    `${plural(r.episodes.length, "Issue")} (${r.sustained} sustained · ${
      r.surge
    } surge)`,
  ];
  if (r.window && r.max >= 2)
    parts.push(
      `${r.max} within ${r.span} days, ${rangeText({
        from: r.window.from,
        to: r.window.to,
      })}`
    );
  if (r.short) parts.push(`${r.short} closed within ${win} days`);
  if (sa.suppressed) parts.push(plural(sa.suppressed, "suppressed surge run"));
  return parts.join(" · ");
}

export function noiseRows(adv: Advice): NoiseRow[] {
  return adv.perSeries.map((sa) => ({
    key: sa.key,
    name: sa.name,
    group: sa.group,
    verdict: sa.verdict,
    flagged: sa.repeat.flag,
    repeat: sa.repeat,
    summary: rowSummary(
      sa,
      adv.R.series.find((s) => s.key === sa.key)?.P.win ?? adv.R.P.win
    ),
    episodes: sa.repeat.episodes.map((e) => ({
      i: e.i0,
      end: e.i1,
      rule: e.rule,
      handoff:
        e.rule === "surge" && e.sustainedAt !== null ? e.sustainedAt : null,
    })),
    runs: sa.runs.filter((r) => !r.opened).map((r) => ({ i0: r.i0, i1: r.i1 })),
    event: latestOpening(sa.repeat),
    experiments: experimentCells(sa),
    approval: sa.approval,
  }));
}

// ── Evidence, in a line ──
export interface EvidenceLine {
  rates: string; // "h/day +32% · pushes/day −5%"
  top: { id: string; delta: string }[]; // the top runner labels
  shape: string;
  calendar: string | null;
}

export const signedPct = (v: number | null): string =>
  v === null ? "n/a" : `${v >= 0 ? "+" : "−"}${Math.abs(Math.round(v * 100))}%`;
export const signedPerCommit = (v: number): string =>
  Number.isFinite(v) ? `${v >= 0 ? "+" : "−"}${perCommit(Math.abs(v))}` : "–";

export function evidenceLine(
  wc: WhatChanged | null,
  top = 3
): EvidenceLine | null {
  if (!wc) return null;
  return {
    rates: `h/day ${signedPct(wc.hoursPerDayPct)} · pushes/day ${signedPct(
      wc.pushesPerDayPct
    )}`,
    top: wc.labels
      .filter((c) => c.id !== OTHER)
      .slice(0, top)
      .map((c) => ({ id: c.id, delta: signedPerCommit(c.delta) })),
    shape: wc.shape.kind,
    calendar: wc.calendar.note,
  };
}
