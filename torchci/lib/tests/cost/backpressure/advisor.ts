// The repeat-activity advisor (beyond the sustained and surge rules). An
// episode is one Issue opening, either rule; a surge Issue a sustained Issue
// replaces is the same episode. A series "fires twice a week" when `count` episodes
// open within `span` consecutive days. Rule-setting candidates, relative to
// a series' effective settings, are replayed against the current settings'
// episodes and kept only within the detection, recovery and coverage
// guards. Results are a replay fit on the evaluated days, not a validated
// recommendation: they are labelled so, and a candidate is marked
// "suggested" only for series reviewed as nuisance.
import { addDays, type Day } from "lib/api/tests/cost/contracts";
import {
  floorKey,
  isWeekday,
  run,
  seriesParams,
  surgeWindow,
} from "lib/tests/cost/backpressure/engine";
import {
  type Approval,
  type CloseWhy,
  type Grain,
  type Injection,
  isEligible,
  type Params,
  type Prepared,
  RULE_KEYS,
  type RuleParams,
  type RunOptions,
  type RunResult,
  type SeriesOverride,
  type SeriesResult,
} from "lib/tests/cost/backpressure/types";

export type IssueRule = "sustained" | "surge";

// A series' review, in memory: unreviewed until a finding or the owner says.
export type Verdict =
  | "unreviewed"
  | "nuisance"
  | "expected_growth"
  | "regression";

// ── Episodes ──

export interface Episode {
  key: string;
  rule: IssueRule; // the rule that opened it
  i0: number; // opened on
  day0: Day;
  sustainedAt: number | null; // the sustained opening (a handoff, or i0)
  i1: number | null; // closed on; null: still open at the end
  day1: Day | null;
  why: CloseWhy | null;
  provisional: boolean; // the opening's day
  synthetic: boolean;
}

// The series' episodes, in order: a surge Issue a sustained Issue replaces
// continues as that sustained Issue. Kept per series result (read-only).
const EPISODES = new WeakMap<object, readonly Episode[]>();
export function episodes(
  series: Pick<SeriesResult, "key" | "events">
): readonly Episode[] {
  const hit = EPISODES.get(series);
  if (hit) return hit;
  const out = episodesOf(series);
  EPISODES.set(series, out);
  return out;
}

function episodesOf(series: Pick<SeriesResult, "key" | "events">): Episode[] {
  const out: Episode[] = [];
  let cur: Episode | null = null;
  const start = (
    e: SeriesResult["events"][number],
    rule: IssueRule
  ): Episode => ({
    key: series.key,
    rule,
    i0: e.i,
    day0: e.day,
    sustainedAt: rule === "sustained" ? e.i : null,
    i1: null,
    day1: null,
    why: null,
    provisional: e.provisional,
    synthetic: e.synthetic,
  });
  for (const e of series.events) {
    if (e.type === "surge" && !cur) out.push((cur = start(e, "surge")));
    else if (e.type === "open") {
      if (cur && cur.sustainedAt === null) cur.sustainedAt = e.i;
      else out.push((cur = start(e, "sustained")));
    } else if (
      cur &&
      (e.type === "close" ||
        (e.type === "surge_close" && e.why !== "superseded by sustained Issue"))
    ) {
      cur.i1 = e.i;
      cur.day1 = e.day;
      cur.why = e.why ?? null;
      cur = null;
    }
  }
  return out;
}

// Weekday flags per day list (replays of one scope share their days).
const WEEKDAYS = new WeakMap<readonly Day[], boolean[]>();
function weekdays(days: readonly Day[]): boolean[] {
  let w = WEEKDAYS.get(days);
  if (!w) WEEKDAYS.set(days, (w = days.map(isWeekday)));
  return w;
}

// Which days count: settled observed days by default; provisional and
// synthetic days only by opt-in.
export interface Scope {
  provisional?: boolean;
  synthetic?: boolean;
}

const episodeInScope = (
  e: Pick<Episode, "provisional" | "synthetic">,
  scope: Scope
) =>
  (!e.provisional || !!scope.provisional) &&
  (!e.synthetic || !!scope.synthetic);

const dayInScope = (
  R: Pick<RunResult, "days" | "nR" | "provisionalFrom">,
  i: number,
  scope: Scope
) =>
  i >= R.nR
    ? !!scope.synthetic
    : !!scope.provisional || R.days[i] < R.provisionalFrom;

// Days open within the evaluated range (the close day not counted).
const openDays = (e: Episode, end: number) =>
  Math.max(0, (e.i1 ?? end + 1) - e.i0);

// ── Breach runs (surge activity, diagnostic) ──

export interface BreachRun {
  i0: number;
  i1: number;
  day0: Day;
  day1: Day;
  breaches: number;
  opened: boolean; // a breach in it opened a surge Issue
  covered: boolean; // every breach while a sustained Issue was open
  unknown: boolean; // it spans checks without a known outcome
}

// Runs of breaching checks over the evaluated weekdays (every day without
// swd): a quiet check ends a run; a check without a value, or out of scope,
// is unknown and neither ends nor starts one. Runs without an opening are
// suppressed activity: no new Issue. Under both must agree, a surge check
// the other split did not confirm still breaches (each of its checks).
export function breachRuns(
  R: Pick<RunResult, "P" | "days" | "nR" | "provisionalFrom" | "ev0" | "ev1">,
  series: Pick<SeriesResult, "events" | "rise">,
  scope: Scope = {}
): BreachRun[] {
  const weekday = weekdays(R.days);
  const breach = new Map<number, string[]>();
  const add = (i: number, type: string) =>
    breach.set(i, [...(breach.get(i) ?? []), type]);
  for (const e of series.events)
    if (
      e.type === "surge" ||
      e.type === "surge_update" ||
      e.type === "surge_covered"
    )
      add(e.i, e.type);
    else if (e.type === "unconfirmed" && e.rule === "surge")
      for (const i of e.checks ?? []) add(i, e.type);
  const out: BreachRun[] = [];
  let cur: BreachRun | null = null;
  for (let i = Math.max(0, R.ev0); i <= R.ev1; i++) {
    if (R.P.swd && !weekday[i]) continue;
    const known = dayInScope(R, i, scope) && Number.isFinite(series.rise[i]);
    const types = breach.get(i);
    if (!known) {
      if (cur) cur.unknown = true;
    } else if (types) {
      if (!cur)
        out.push(
          (cur = {
            i0: i,
            i1: i,
            day0: R.days[i],
            day1: R.days[i],
            breaches: 0,
            opened: false,
            covered: true,
            unknown: false,
          })
        );
      cur.i1 = i;
      cur.day1 = R.days[i];
      cur.breaches++;
      if (types.includes("surge")) cur.opened = true;
      if (!types.includes("surge_covered")) cur.covered = false;
    } else cur = null;
  }
  return out;
}

// ── Repeat activity ──

export interface RepeatOptions extends Scope {
  count?: number; // episodes ...
  span?: number; // ... within this many consecutive days
}
export const REPEAT = { count: 2, span: 7 } as const;

export interface Repeat {
  flag: boolean; // fires `count` times within `span` days
  count: number;
  span: number;
  episodes: Episode[]; // in scope
  max: number; // most episodes opened within any `span` days
  // The first busiest span: its first and last openings.
  window: { from: Day; to: Day; episodes: number } | null;
  surge: number; // episodes by the rule that opened them
  sustained: number;
  short: number; // recovered fewer than `win` days after opening
}

export function repeat(
  series: Pick<SeriesResult, "key" | "events" | "P">,
  opts: RepeatOptions = {}
): Repeat {
  const count = Math.max(1, Math.round(opts.count ?? REPEAT.count));
  const span = Math.max(1, Math.round(opts.span ?? REPEAT.span));
  const eps = episodes(series).filter((e) => episodeInScope(e, opts));
  let max = 0;
  let window: Repeat["window"] = null;
  eps.forEach((e, j) => {
    let n = 0;
    while (j + n < eps.length && eps[j + n].i0 <= e.i0 + span - 1) n++;
    if (n > max) {
      max = n;
      window = { from: e.day0, to: eps[j + n - 1].day0, episodes: n };
    }
  });
  return {
    flag: max >= count,
    count,
    span,
    episodes: eps,
    max,
    window,
    surge: eps.filter((e) => e.rule === "surge").length,
    sustained: eps.filter((e) => e.rule === "sustained").length,
    short: eps.filter(
      (e) =>
        e.why === "recovered" && e.i1 !== null && e.i1 - e.i0 < series.P.win
    ).length,
  };
}

// ── Candidates ──

export interface Candidate {
  id: string; // its settings, e.g. "ck=2,close=0.6"
  label: string;
  rule: IssueRule; // the rule it targets (both are replayed)
  params: Partial<RuleParams>;
}

const num = (v: number) => String(Number(v.toPrecision(12)));
const pctText = (v: number) => `${num(v * 100)}%`;

function candidate(
  rule: IssueRule,
  params: Partial<RuleParams>,
  label: string
): Candidate {
  const id = RULE_KEYS.filter((k) => params[k] !== undefined)
    .map((k) => `${k}=${num(params[k]!)}`)
    .join(",");
  return { id, label, rule, params };
}

// The candidates for settings P: each a stricter version of one setting
// (none that weakens P), the pairs of the first four sustained families,
// and the surge ones. With a series (its group and allowed rise), the rise
// candidate is the one that sets A (the % or the floor), and surge firing
// margins the floor already sets are left out. Without one (a fleet
// default), both rise candidates are tried, the floors together.
export function candidatesFor(
  P: Params,
  series?: Pick<SeriesResult, "g" | "A" | "floor" | "floorBinds"> | null
): Candidate[] {
  const ck = [2, 3]
    .filter((v) => v > P.ck)
    .map((v) =>
      candidate("sustained", { ck: v }, `Close after ${v} days below`)
    );
  const close = [0.6, 0.5]
    .filter((v) => v < P.close)
    .map((v) =>
      candidate(
        "sustained",
        { close: v },
        `Close line at ${pctText(v)} of the rise`
      )
    );
  const kn =
    P.k < 2
      ? [candidate("sustained", { k: 2, n: 3 }, "Open on 2 of 3 checks")]
      : [];
  const win =
    P.win < 7 ? [candidate("sustained", { win: 7 }, "7-day window")] : [];
  const pct = [0.35, 0.5]
    .filter((v) => v > P.pct)
    .map((v) =>
      candidate("sustained", { pct: v }, `Allowed rise ${pctText(v)}`)
    );
  const floors = [1.5, 2].map((x) => {
    if (series) {
      const k = floorKey(series.g);
      const v = P[k] * x;
      return candidate(
        "sustained",
        k === "fc" ? { fc: v } : { fg: v },
        `Floor ×${num(x)} (${num(v)} h)`
      );
    }
    return candidate(
      "sustained",
      { fc: P.fc * x, fg: P.fg * x },
      `Floors ×${num(x)}`
    );
  });
  const rise = !series ? [...pct, ...floors] : series.floorBinds ? floors : pct;
  const families = [ck, close, kn, win];
  const pairs: Candidate[] = [];
  families.forEach((fa, a) =>
    families.slice(a + 1).forEach((fb) => {
      for (const x of fa)
        for (const y of fb)
          pairs.push(
            candidate(
              "sustained",
              { ...x.params, ...y.params },
              `${x.label} + ${y.label.charAt(0).toLowerCase()}${y.label.slice(
                1
              )}`
            )
          );
    })
  );
  const margin = (sfrac: number) =>
    series ? Math.max(sfrac * series.A, series.floor) : sfrac;
  const surge = [
    ...(P.sk < 3
      ? [candidate("surge", { sk: 3 }, "Surge: last 3 weekdays")]
      : []),
    ...[0.75, 1]
      .filter((v) => v > P.sfrac && margin(v) !== margin(P.sfrac))
      .map((v) =>
        candidate(
          "surge",
          { sfrac: v },
          `Surge: fires above ${pctText(v)} of the rise`
        )
      ),
    ...[60, 100]
      .filter((v) => v > P.smin)
      .map((v) => candidate("surge", { smin: v }, `Surge: needs ${v} pushes`)),
  ];
  const seen = new Set<string>();
  return [...ck, ...close, ...kn, ...win, ...rise, ...pairs, ...surge].filter(
    (c) => {
      if (seen.has(c.id)) return false;
      seen.add(c.id);
      return seriesParams(P, c.params).overridden.length > 0;
    }
  );
}

// ── Guards and evaluation ──

// Detection budgets in evaluated checks (sustained: available days; surge:
// available checked weekdays) and the recovery budget in days.
export const GUARDS = { sustained: 2, surge: 1, recovery: 2 } as const;

// An episode confirmed as a regression or expected growth: it stays a
// reference episode whatever the current settings do.
export interface ConfirmedEpisode {
  key: string;
  rule: IssueRule;
  day: Day;
}

export interface SeriesEvaluation {
  key: string;
  reference: number; // reference episodes
  covered: number; // freshly detected within the budget
  merged: number; // inside a candidate Issue already counted for another
  late: number; // detected beyond the budget
  lost: number; // not detected
  added: number; // candidate episodes matching no reference episode
  delays: { rule: IssueRule; checks: number; days: number }[];
  recoveries: { days: number; censored: boolean }[]; // after recovered refs
  lostIssues: Record<IssueRule, number>; // per rule, by opening
  newIssues: Record<IssueRule, number>;
  openDaysRef: number;
  openDays: number;
  ref: Repeat;
  cand: Repeat;
  pushGate: PushGate;
  violations: string[];
}

export interface PushGate {
  checks: number; // surge checks with whole windows
  skipped: number; // ... below the push minimum
  fraction: number;
}

export interface Evaluation {
  candidate: Candidate | null; // null: the current settings
  series: number;
  flagged: number; // series that fire twice a week with it
  quieted: string[]; // flagged now, not with it
  loud: string[]; // flagged with it, not now
  episodes: number;
  issues: Record<IssueRule, number>; // openings by rule
  suppressed: number; // breach runs without an opening
  reference: number;
  covered: number;
  merged: number;
  late: number;
  lost: number;
  added: number;
  lostIssues: Record<IssueRule, number>;
  newIssues: Record<IssueRule, number>;
  delay: { maxChecks: number; maxDays: number; medianDays: number };
  recovery: { maxDays: number; censored: number; over: number };
  addedOpenDays: number;
  pushGate: PushGate;
  valid: boolean; // every guard holds on every series
  violations: string[];
  cost: { detection: number; recovery: number; coverage: number };
  reduction: { flagged: number; max: number; episodes: number };
  bySeries: SeriesEvaluation[];
}

// Evaluated checks in (a, b]: available days, and weekdays for the surge
// rule with swd.
function checkCounter(R: Pick<RunResult, "P" | "days" | "available">) {
  const n = R.days.length;
  const weekday = weekdays(R.days);
  const s = new Int32Array(n + 1);
  const w = new Int32Array(n + 1);
  for (let i = 0; i < n; i++) {
    s[i + 1] = s[i] + (R.available[i] ? 1 : 0);
    w[i + 1] = w[i] + (R.available[i] && (!R.P.swd || weekday[i]) ? 1 : 0);
  }
  return (rule: IssueRule, a: number, b: number) => {
    const [lo, hi] = a <= b ? [a, b] : [b, a];
    const p = rule === "sustained" ? s : w;
    return p[hi + 1] - p[lo + 1];
  };
}

export function pushGate(
  R: Pick<
    RunResult,
    "days" | "pushes" | "available" | "ev0" | "ev1" | "nR" | "provisionalFrom"
  >,
  P: Pick<Params, "sk" | "swd" | "sref" | "smin">,
  scope: Scope = {}
): PushGate {
  const weekday = weekdays(R.days);
  let checks = 0;
  let skipped = 0;
  for (let i = Math.max(0, R.ev0); i <= R.ev1; i++) {
    if (!dayInScope(R, i, scope)) continue;
    const w = surgeWindow(weekday, i, P);
    if (!w || !w.checked.every((j) => R.available[j])) continue;
    checks++;
    const p = w.checked.reduce((t, j) => t + R.pushes[j], 0);
    if (p < Math.max(1, P.smin)) skipped++;
  }
  return { checks, skipped, fraction: checks ? skipped / checks : 0 };
}

const OPENING: Record<IssueRule, string> = {
  sustained: "open",
  surge: "surge",
};
const RULES: readonly IssueRule[] = ["sustained", "surge"];
const zero = (): Record<IssueRule, number> => ({ sustained: 0, surge: 0 });

function evaluateSeries(
  R1: RunResult,
  ref: SeriesResult | undefined,
  cand: SeriesResult,
  checks: ReturnType<typeof checkCounter>,
  gate: (_P: Params) => PushGate,
  opts: EvaluateOptions
): SeriesEvaluation {
  const scope: Scope = opts;
  const end = R1.ev1;
  const refEps = ref
    ? episodes(ref).filter((e) => episodeInScope(e, scope))
    : [];
  // Confirmed episodes the current settings no longer open stay protected.
  for (const c of opts.confirmed ?? []) {
    const i = R1.days.indexOf(c.day);
    if (c.key !== cand.key || i < 0 || refEps.some((e) => e.i0 === i)) continue;
    refEps.push({
      key: c.key,
      rule: c.rule,
      i0: i,
      day0: c.day,
      sustainedAt: c.rule === "sustained" ? i : null,
      i1: null,
      day1: null,
      why: null,
      provisional: false,
      synthetic: false,
    });
  }
  refEps.sort((a, b) => a.i0 - b.i0);
  const candEps = episodes(cand).filter((e) => episodeInScope(e, scope));

  // Coverage: each reference episode by the first candidate Issue open on
  // or after its opening. One candidate opening detects one episode; an
  // Issue already counted that is still open only merges the next one.
  const used = new Set<number>();
  const late = new Set<number>();
  const assigned = new Map<number, Episode[]>();
  const assign = (c: number, e: Episode) =>
    assigned.set(c, [...(assigned.get(c) ?? []), e]);
  const out: SeriesEvaluation = {
    key: cand.key,
    reference: refEps.length,
    covered: 0,
    merged: 0,
    late: 0,
    lost: 0,
    added: 0,
    delays: [],
    recoveries: [],
    lostIssues: zero(),
    newIssues: zero(),
    openDaysRef: refEps.reduce((t, e) => t + openDays(e, end), 0),
    openDays: candEps.reduce((t, e) => t + openDays(e, end), 0),
    ref: repeat(ref ?? { ...cand, events: [] }, opts),
    cand: repeat(cand, opts),
    pushGate: gate(cand.P),
    violations: [],
  };
  for (const e of refEps) {
    const c = candEps.findIndex((x) => x.i1 === null || x.i1 > e.i0);
    if (c < 0) {
      out.lost++;
      continue;
    }
    const x = candEps[c];
    const delay = x.i0 > e.i0 ? checks(e.rule, e.i0, x.i0) : 0;
    if (delay > GUARDS[e.rule]) {
      // Too late to detect this one; it may still detect a later one.
      out.late++;
      late.add(c);
      out.delays.push({ rule: e.rule, checks: delay, days: x.i0 - e.i0 });
      continue;
    }
    assign(c, e);
    if (used.has(c)) out.merged++;
    else {
      used.add(c);
      out.covered++;
      out.delays.push({ rule: e.rule, checks: delay, days: x.i0 - e.i0 });
    }
  }
  candEps.forEach((x, c) => {
    const refs = assigned.get(c);
    if (!refs) {
      if (!late.has(c)) out.added++;
      return;
    }
    const last = refs[refs.length - 1];
    if (last.why !== "recovered" || last.i1 === null) return;
    out.recoveries.push(
      x.i1 === null
        ? { days: end + 1 - last.i1, censored: true }
        : { days: x.i1 - last.i1, censored: false }
    );
  });

  // Issues by rule: openings matched within the rule's budget either way.
  for (const rule of RULES) {
    const at = (s: SeriesResult | undefined) =>
      (s?.events ?? [])
        .filter((e) => e.type === OPENING[rule] && episodeInScope(e, scope))
        .map((e) => e.i);
    const a = at(ref);
    const b = at(cand);
    const taken = new Set<number>();
    for (const i of a) {
      const j = b.findIndex(
        (x, k) => !taken.has(k) && checks(rule, i, x) <= GUARDS[rule]
      );
      if (j < 0) out.lostIssues[rule]++;
      else taken.add(j);
    }
    out.newIssues[rule] += b.length - taken.size;
  }

  const over = out.recoveries.filter((r) => r.days > GUARDS.recovery).length;
  if (out.lost) out.violations.push(`${out.lost} lost`);
  if (out.late) out.violations.push(`${out.late} detected late`);
  if (out.added) out.violations.push(`${out.added} new`);
  if (over) out.violations.push(`${over} recover late`);
  return out;
}

export interface EvaluateOptions extends RepeatOptions {
  candidate?: Candidate | null;
  keys?: ReadonlySet<string>; // the series compared (default: all eligible)
  confirmed?: readonly ConfirmedEpisode[];
}

const median = (xs: number[]) => {
  if (!xs.length) return 0;
  const s = [...xs].sort((a, b) => a - b);
  const m = s.length >> 1;
  return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2;
};

// A candidate replay (R1) against the reference replay (R0) on the
// eligible series of R1 (or `keys`).
export function evaluate(
  R0: RunResult,
  R1: RunResult,
  opts: EvaluateOptions = {}
): Evaluation {
  const checks = checkCounter(R1);
  const gates = new Map<string, PushGate>();
  const gate = (P: Params) => {
    const k = `${P.sk},${P.sref},${P.smin}`;
    if (!gates.has(k)) gates.set(k, pushGate(R1, P, opts));
    return gates.get(k)!;
  };
  const refs = new Map(R0.series.map((s) => [s.key, s]));
  const bySeries = R1.series
    .filter((s) => isEligible(s.role) && (!opts.keys || opts.keys.has(s.key)))
    .map((s) => evaluateSeries(R1, refs.get(s.key), s, checks, gate, opts));
  const sum = (f: (_s: SeriesEvaluation) => number) =>
    bySeries.reduce((t, s) => t + f(s), 0);
  const delays = bySeries.flatMap((s) => s.delays);
  const recoveries = bySeries.flatMap((s) => s.recoveries);
  const rule = (f: (_s: SeriesEvaluation) => Record<IssueRule, number>) => ({
    sustained: sum((s) => f(s).sustained),
    surge: sum((s) => f(s).surge),
  });
  const gated = bySeries.reduce(
    (t, s) => ({
      checks: t.checks + s.pushGate.checks,
      skipped: t.skipped + s.pushGate.skipped,
    }),
    { checks: 0, skipped: 0 }
  );
  const flaggedRef = bySeries.filter((s) => s.ref.flag).map((s) => s.key);
  const flagged = bySeries.filter((s) => s.cand.flag).map((s) => s.key);
  const lostIssues = rule((s) => s.lostIssues);
  const newIssues = rule((s) => s.newIssues);
  const over = recoveries.filter((r) => r.days > GUARDS.recovery).length;
  const violations = (
    [
      [sum((s) => s.lost), "lost"],
      [sum((s) => s.late), "detected late"],
      [sum((s) => s.added), "new"],
      [over, "recover late"],
    ] as const
  ).flatMap(([n, what]) => (n ? [`${n} ${what}`] : []));
  const breach = R1.series
    .filter((s) => isEligible(s.role) && (!opts.keys || opts.keys.has(s.key)))
    .flatMap((s) => breachRuns(R1, s, opts));
  return {
    candidate: opts.candidate ?? null,
    series: bySeries.length,
    flagged: flagged.length,
    quieted: flaggedRef.filter((k) => !flagged.includes(k)),
    loud: flagged.filter((k) => !flaggedRef.includes(k)),
    episodes: sum((s) => s.cand.episodes.length),
    issues: {
      sustained: sum(
        (s) => s.cand.episodes.filter((e) => e.sustainedAt !== null).length
      ),
      surge: sum((s) => s.cand.surge),
    },
    suppressed: breach.filter((r) => !r.opened).length,
    reference: sum((s) => s.reference),
    covered: sum((s) => s.covered),
    merged: sum((s) => s.merged),
    late: sum((s) => s.late),
    lost: sum((s) => s.lost),
    added: sum((s) => s.added),
    lostIssues,
    newIssues,
    delay: {
      maxChecks: Math.max(0, ...delays.map((d) => d.checks)),
      maxDays: Math.max(0, ...delays.map((d) => d.days)),
      medianDays: median(delays.map((d) => d.days)),
    },
    recovery: {
      maxDays: Math.max(0, ...recoveries.map((r) => r.days)),
      censored: recoveries.filter((r) => r.censored).length,
      over,
    },
    addedOpenDays: sum((s) => s.openDays - s.openDaysRef),
    pushGate: {
      ...gated,
      fraction: gated.checks ? gated.skipped / gated.checks : 0,
    },
    valid: violations.length === 0,
    violations,
    cost: {
      detection: delays.reduce((t, d) => t + Math.max(0, d.checks), 0),
      recovery: recoveries.reduce((t, r) => t + Math.max(0, r.days), 0),
      coverage:
        lostIssues.sustained +
        lostIssues.surge +
        newIssues.sustained +
        newIssues.surge,
    },
    reduction: {
      flagged: flaggedRef.length - flagged.length,
      max: sum((s) => s.ref.max - s.cand.max),
      episodes: sum((s) => s.ref.episodes.length - s.cand.episodes.length),
    },
    bySeries,
  };
}

const reduces = (e: Evaluation) =>
  e.reduction.flagged > 0 ||
  (e.reduction.flagged === 0 &&
    (e.reduction.max > 0 || e.reduction.episodes > 0));

// Valid candidates that reduce repeat activity first, by detection,
// recovery and coverage cost, then by the reduction; then the rest.
export function rank(evals: readonly Evaluation[]): Evaluation[] {
  const key = (e: Evaluation) => [
    e.valid ? 0 : 1,
    reduces(e) ? 0 : 1,
    e.cost.detection,
    e.cost.recovery,
    e.cost.coverage,
    -e.reduction.flagged,
    -e.reduction.max,
    -e.reduction.episodes,
    e.addedOpenDays,
  ];
  return evals
    .map((e, i) => ({ e, i, k: key(e) }))
    .sort((a, b) => {
      for (let j = 0; j < a.k.length; j++)
        if (a.k[j] !== b.k[j]) return a.k[j] - b.k[j];
      return a.i - b.i;
    })
    .map(({ e }) => e);
}

// ── Approval preview (expected growth) ──

export interface ApprovalPreview {
  ok: boolean;
  reason: string | null; // why it can't be approved on `day`
  day: Day;
  effective: Day; // the new baseline applies from the day after
  from: Day; // the plateau: the series' window ending on `day`
  to: Day;
  B: number; // the new baseline and allowed rise
  A: number;
  floorBinds: boolean;
  oldB: number;
  oldA: number;
  change: Day | null; // the latest episode opening on or before `day`
  earliest: Day | null; // the first day a whole window follows it
}

// Approving growth on `day`: the new B is the series' pooled value there
// (the engine's approval). It needs a settled, observed plateau of at least
// `win` days after the change: every day of the window after the latest
// episode's opening, settled, and a daily level drifting less than A / 2.
export function approvalPreview(
  R: Pick<
    RunResult,
    "days" | "nR" | "provisionalFrom" | "available" | "ev0" | "ev1"
  >,
  series: SeriesResult,
  day: Day
): ApprovalPreview {
  const P = series.P;
  const i = R.days.indexOf(day);
  const from = i - P.win + 1;
  const B = i >= 0 ? series.roll[i] : NaN;
  const A = Math.max(P.pct * B, series.floor);
  // The change: the opening of the latest episode on or before `day`.
  const opened = episodes(series).filter((e) => e.i0 <= i);
  const change = opened.length ? opened[opened.length - 1] : null;
  const earliest =
    change && change.i0 + P.win - 1 < R.days.length
      ? R.days[change.i0 + P.win - 1]
      : null;
  const fail = (reason: string): ApprovalPreview => ({
    ok: false,
    reason,
    day,
    effective: addDays(day, 1),
    from: from >= 0 ? R.days[from] : day,
    to: day,
    B,
    A,
    floorBinds: P.pct * B < series.floor,
    oldB: series.B,
    oldA: series.A,
    change: change?.day0 ?? null,
    earliest,
  });
  if (i < 0 || i < R.ev0 || i > R.ev1)
    return fail("outside the evaluated range");
  if (!change) return fail("no opening to approve");
  if (from < change.i0) return fail("the window starts before the change");
  for (let j = from; j <= i; j++)
    if (!R.available[j] || j >= R.nR || R.days[j] >= R.provisionalFrom)
      return fail("needs settled observed days");
  if (!Number.isFinite(B)) return fail("no pooled value");
  // A plateau: the daily level drifts less than half the new rise across
  // the window (least squares).
  const pts: [number, number][] = [];
  for (let j = from; j <= i; j++)
    if (Number.isFinite(series.daily[j])) pts.push([j, series.daily[j]]);
  if (pts.length >= 2) {
    const xm = pts.reduce((t, [x]) => t + x, 0) / pts.length;
    const ym = pts.reduce((t, [, y]) => t + y, 0) / pts.length;
    let sxy = 0;
    let sxx = 0;
    for (const [x, y] of pts) {
      sxy += (x - xm) * (y - ym);
      sxx += (x - xm) * (x - xm);
    }
    if (Math.abs((sxy / sxx) * (i - from)) > A / 2)
      return fail("not a plateau yet");
  }
  return { ...fail(""), ok: true, reason: null };
}

// ── Breaker (posting hold; the statistic only) ──

export interface Breaker {
  perDay: { day: Day; openings: number }[]; // evaluated days
  max: number;
  maxDay: Day | null;
  eligible: number;
  threshold: number; // max(3, 10% of eligible series)
  trips: Day[]; // days with openings at or above it
}

export const breakerThreshold = (eligible: number): number =>
  Math.max(3, Math.ceil(0.1 * eligible));

// Issue openings (sustained and surge, eligible series) per evaluated day.
export function breaker(R: RunResult): Breaker {
  const perDay: Breaker["perDay"] = [];
  if (R.insufficient === null)
    for (let i = R.ev0; i <= R.ev1; i++)
      perDay.push({ day: R.days[i], openings: 0 });
  for (const e of R.events)
    if ((e.type === "open" || e.type === "surge") && isEligible(e.role)) {
      const d = perDay[e.i - R.ev0];
      if (d) d.openings++;
    }
  const eligible = R.summary.seriesEvaluated;
  const threshold = breakerThreshold(eligible);
  let max = 0;
  let maxDay: Day | null = null;
  for (const d of perDay)
    if (d.openings > max) {
      max = d.openings;
      maxDay = d.day;
    }
  return {
    perDay,
    max,
    maxDay,
    eligible,
    threshold,
    trips: perDay.filter((d) => d.openings >= threshold).map((d) => d.day),
  };
}

// ── Advise ──

export const VALIDATION_DAYS = 28;

export interface AdviseOptions extends RepeatOptions {
  grain?: Grain;
  selected?: ReadonlySet<string>;
  overrides?: readonly SeriesOverride[];
  actions?: readonly Approval[];
  injections?: readonly Injection[];
  sreset?: number;
  whatIfs?: boolean; // include the what-ifs (and with synthetic, the horizon)
  verdicts?: ReadonlyMap<string, Verdict>; // by series key
  confirmed?: readonly ConfirmedEpisode[];
  all?: boolean; // per-series rows for every eligible series
  keep?: ReadonlySet<string>; // series keys always given a row
  fleet?: boolean; // the fleet table (default true)
  // Per-series candidates: every row's (default), none, or these keys'.
  candidates?: boolean | ReadonlySet<string>;
}

export interface FleetRow extends Evaluation {
  nuisance: number; // flagged nuisance series now
  nuisanceQuieted: number;
  suggested: boolean;
}

export interface SeriesAdvice {
  key: string;
  name: string;
  group: string;
  role: SeriesResult["role"];
  verdict: Verdict;
  repeat: Repeat;
  runs: BreachRun[];
  suppressed: number;
  candidates: Evaluation[]; // ranked; none for a regression
  suggested: string | null; // a candidate id, nuisance series only
  approval: ApprovalPreview | null; // expected growth only
}

export interface Advice {
  R: RunResult; // the reference replay: the current effective settings
  scope: { ev0: Day | null; ev1: Day | null } & Required<Scope> & {
      whatIfs: boolean;
    };
  validation: { settledDays: number; needed: number; label: string };
  count: number;
  span: number;
  flagged: string[]; // series keys that fire twice a week
  fleet: FleetRow[]; // the current settings, then the candidates ranked
  suggested: string | null; // a fleet candidate id
  perSeries: SeriesAdvice[];
  breaker: Breaker;
}

export function advise(
  prep: Prepared,
  params: Partial<Params>,
  opts: AdviseOptions = {}
): Advice {
  const scope: Required<Scope> = {
    provisional: !!opts.provisional,
    synthetic: !!opts.synthetic,
  };
  const whatIfs = !!opts.whatIfs;
  const count = Math.max(1, Math.round(opts.count ?? REPEAT.count));
  const span = Math.max(1, Math.round(opts.span ?? REPEAT.span));
  const rep: RepeatOptions = { ...scope, count, span };
  // Settled observed days by default: the evaluation ends on the last
  // settled day, without synthetic weeks or what-ifs.
  const lastWhole = prep.lastWhole;
  const lastSettled = addDays(prep.provisionalFrom, -1);
  const given = params.ev1 ?? lastWhole;
  const P: Partial<Params> = {
    ...params,
    hz: scope.synthetic ? params.hz : 0,
    ev1:
      scope.provisional || given === null || given <= lastSettled
        ? params.ev1 ?? null
        : lastSettled,
  };
  const base: RunOptions = {
    grain: opts.grain,
    selected: opts.selected,
    overrides: opts.overrides,
    actions: opts.actions,
    injections: whatIfs ? opts.injections : [],
    sreset: opts.sreset,
  };
  const R = run(prep, P, base);
  const eligible = R.series.filter((s) => isEligible(s.role));
  const ok = R.insufficient === null;
  let settledDays = 0;
  if (ok)
    for (let i = R.ev0; i <= R.ev1 && i < R.nR; i++)
      if (R.available[i] && R.days[i] < R.provisionalFrom) settledDays++;
  const verdict = (key: string): Verdict =>
    opts.verdicts?.get(key) ?? "unreviewed";
  const evalOpts: EvaluateOptions = { ...rep, confirmed: opts.confirmed };

  const current = evaluate(R, R, evalOpts);
  const flagged = current.bySeries.filter((s) => s.ref.flag).map((s) => s.key);
  const nuisance = flagged.filter((k) => verdict(k) === "nuisance");

  // Fleet: each candidate as the default for every eligible series.
  const fleet: FleetRow[] = [];
  let suggested: string | null = null;
  // Membership is global, so a fleet replay needs the eligible series only.
  const only = new Set(eligible.map((s) => s.key));
  if (ok && opts.fleet !== false) {
    const row = (e: Evaluation): FleetRow => ({
      ...e,
      nuisance: nuisance.length,
      nuisanceQuieted: e.quieted.filter((k) => nuisance.includes(k)).length,
      suggested: false,
    });
    const rows = rank(
      candidatesFor(R.P).map((c) =>
        evaluate(R, run(prep, { ...P, ...c.params }, { ...base, only }), {
          ...evalOpts,
          candidate: c,
        })
      )
    ).map(row);
    const pick = rows.find(
      (r) =>
        r.valid &&
        nuisance.length > 0 &&
        r.nuisanceQuieted * 2 >= nuisance.length
    );
    if (pick) {
      pick.suggested = true;
      suggested = pick.candidate!.id;
    }
    fleet.push(row(current), ...rows);
  }

  // Per series: candidates as the series' override, replaying that series.
  const perSeries: SeriesAdvice[] = [];
  const grain = R.grain;
  for (const s of ok ? eligible : []) {
    const repeatS = repeat(s, rep);
    if (
      !opts.all &&
      !opts.keep?.has(s.key) &&
      !repeatS.flag &&
      repeatS.episodes.length < count
    )
      continue;
    const v = verdict(s.key);
    const runs = breachRuns(R, s, scope);
    const keys = new Set([s.key]);
    const want = opts.candidates ?? true;
    const candidates =
      v === "regression" ||
      want === false ||
      (want !== true && !want.has(s.key))
        ? []
        : rank(
            candidatesFor(s.P, s).map((c) => {
              const ov: SeriesOverride = {
                grain,
                group: s.g.id,
                owner: s.name,
                params: c.params,
              };
              const R1 = run(prep, P, {
                ...base,
                overrides: [...(opts.overrides ?? []), ov],
                only: keys,
              });
              return evaluate(R, R1, { ...evalOpts, keys, candidate: c });
            })
          );
    const best =
      v === "nuisance"
        ? candidates.find(
            (e) => e.valid && reduces(e) && !e.bySeries[0]?.cand.flag
          )
        : undefined;
    let approval: ApprovalPreview | null = null;
    if (v === "expected_growth") {
      const last = repeatS.episodes[repeatS.episodes.length - 1];
      for (let i = last ? last.i0 : R.ev0; i <= R.ev1; i++) {
        approval = approvalPreview(R, s, R.days[i]);
        if (approval.ok) break;
      }
    }
    perSeries.push({
      key: s.key,
      name: s.name,
      group: s.g.id,
      role: s.role,
      verdict: v,
      repeat: repeatS,
      runs,
      suppressed: runs.filter((r) => !r.opened).length,
      candidates,
      suggested: best?.candidate?.id ?? null,
      approval,
    });
  }
  perSeries.sort(
    (a, b) =>
      Number(b.repeat.flag) - Number(a.repeat.flag) ||
      b.repeat.max - a.repeat.max ||
      b.repeat.episodes.length - a.repeat.episodes.length ||
      a.key.localeCompare(b.key)
  );

  return {
    R,
    scope: {
      ev0: ok ? R.days[R.ev0] : null,
      ev1: ok ? R.days[R.ev1] : null,
      ...scope,
      whatIfs,
    },
    validation: {
      settledDays,
      needed: VALIDATION_DAYS,
      label:
        settledDays < VALIDATION_DAYS
          ? "replay fit · not validated"
          : "replay fit",
    },
    count,
    span,
    flagged,
    fleet,
    suggested,
    perSeries,
    breaker: breaker(R),
  };
}
