// The series card's words as pure functions: the sentence with the series'
// numbers, the surge Issue's lifecycle, the events list's rows and the
// chart's marks, the owner and group pickers' sections, the series' status
// tags, the breakdowns a grain allows, the "Try it" what-ifs (and the
// surge one's day: where it can open a new Issue) and the what-if chips.
import { addDays, type Day, daysIn } from "lib/api/tests/cost/contracts";
import { olLabel, olOwner } from "lib/tests/cost/backpressure/data";
import { CLUSTER, isWeekday } from "lib/tests/cost/backpressure/engine";
import {
  compareText,
  dayLabel,
  groupName,
  ownerName,
  pctText,
  perCommit,
  rangeText,
  riseText,
} from "lib/tests/cost/backpressure/format";
import {
  type Approval,
  type Bucket,
  type EventType,
  type FlatEvent,
  type Grain,
  type Group,
  type Injection,
  isEligible,
  type Params,
  type Prepared,
  type RunResult,
  type SeriesResult,
  type SimEvent,
} from "lib/tests/cost/backpressure/types";
import type { Breakdown, Rule } from "lib/tests/cost/backpressure/urlState";
import type { Token } from "lib/tests/cost/backpressure/view";

const WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
export const weekdayLabel = (day: Day): string =>
  `${WEEKDAYS[new Date(`${day}T00:00:00Z`).getUTCDay()]} ${dayLabel(day)}`;

const t = (text: string): Token => ({ text });
const b = (text: string): Token => ({ text, value: true });

// "last 2 weekdays" / "last 2 days": what the surge rule checks.
export const checkedText = (P: Pick<Params, "sk" | "swd">): string =>
  `last ${P.sk} ${P.swd ? "weekdays" : "days"}`;
export const signed = (v: number | undefined): string =>
  v !== undefined && v >= 0 ? `+${perCommit(v)}` : perCommit(v);

// ── The sentence ──
// The series' numbers for the rule shown: sustained, its baseline, allowed
// rise (and whether the share or the floor sets it), open and close lines;
// surge, the firing margin.
export function sentence(
  R: Pick<RunResult, "P">,
  rec: Pick<SeriesResult, "B" | "A" | "floor" | "floorBinds">,
  rule: Rule
): Token[] {
  const P = R.P;
  const share = `${pctText(P.pct)} × B`;
  if (rule === "sustained") {
    const rise = rec.floorBinds
      ? [
          t("A = floor "),
          b(`${perCommit(rec.A)} h`),
          t(` (${share} = ${perCommit(P.pct * rec.B)})`),
        ]
      : [
          t(`A = ${share} = `),
          b(`${perCommit(rec.A)} h`),
          t(` (floor ${perCommit(rec.floor)})`),
        ];
    const out = [
      t("B = "),
      b(`${perCommit(rec.B)} h`),
      t(` (${rangeText({ from: P.bw0, to: P.bw1 })}) · `),
      ...rise,
      t(` · opens when the ${P.win}-day pooled value > `),
      b(perCommit(rec.B + rec.A)),
    ];
    if (P.k !== 1 || P.n !== 1) out.push(t(` on ${P.k} of ${P.n} checks`));
    out.push(t(" · closes below "), b(perCommit(rec.B + P.close * rec.A)));
    if (P.ck !== 1) out.push(t(` for ${P.ck} days`));
    return out;
  }
  const margin = Math.max(P.sfrac * rec.A, rec.floor);
  const out = [
    t(
      `fires when the ${checkedText(P)}${
        P.swd ? " (UTC)" : ""
      }, pooled, exceed the ${P.sref}-day reference by more than `
    ),
    b(`${perCommit(margin)} h`),
    t(
      ` · margin = max(${pctText(P.sfrac)} × A, floor) = max(${perCommit(
        P.sfrac * rec.A
      )}, ${perCommit(rec.floor)}) · A = ${perCommit(rec.A)} h`
    ),
  ];
  if (P.smin > 0) out.push(t(` · at least ${P.smin} pushes`));
  return out;
}

// The surge Issue's lifecycle: open with no automatic close, or replaced
// by the sustained Issue.
export function surgeStatus(
  rec: Pick<SeriesResult, "events" | "role">,
  individual: boolean
): string {
  if (rec.role === "unattributed") return "Unattributed: never alerted";
  const opens = rec.events.filter((e) => e.type === "surge");
  if (opens.length === 0)
    return individual ? "No surge breach" : "No surge Issue";
  const last = opens[opens.length - 1];
  const replaced = rec.events.find(
    (e) => e.type === "surge_close" && e.i >= last.i
  );
  const many = opens.length > 1 ? `${opens.length} surge Issues · ` : "";
  const day = dayLabel(last.day);
  if (individual)
    return `${many}Would open ${day} if tracked individually${
      replaced
        ? ` · would be replaced by a sustained Issue ${dayLabel(replaced.day)}`
        : ""
    }`;
  return replaced
    ? `${many}Opened ${day} · replaced by the sustained Issue ${dayLabel(
        replaced.day
      )}`
    : `${many}Surge Issue open since ${day} · no automatic close`;
}

// ── Events ──
export const RULE_EVENTS: Record<Rule, readonly EventType[]> = {
  sustained: ["open", "close", "rebase"],
  surge: ["surge", "surge_update", "surge_covered", "surge_close"],
};

// would: an owner under the cutoff's event, drawn hollow and neutral: it
// would happen if the owner were tracked on its own, and never does.
export type EventTone =
  | "sustained"
  | "recovery"
  | "surge"
  | "breach"
  | "would"
  | "plain";

export interface EventRow {
  i: number;
  day: Day;
  type: EventType;
  chip: string;
  tone: EventTone;
  reason: string;
  tags: string[];
}

// "1.38 > 1.37", "1.2203 > 1.2201": a value against the line it crossed.
export const crossText = (
  v: number | undefined,
  op: ">" | "<",
  T: number | undefined
): string => {
  const [a, b] = compareText(v, T);
  return `${a} ${op} ${b}`;
};

// One event as the list writes it: its chip and a short reason. An owner
// under the cutoff's are hollow (△ ▽ ◇) and neutral.
export function eventText(
  e: SimEvent,
  P: Params,
  individual: boolean
): Pick<EventRow, "chip" | "tone" | "reason"> {
  const win = `${P.win}-day`;
  switch (e.type) {
    case "open":
      return {
        chip: individual
          ? "△ Would open if tracked"
          : "▲ Sustained Issue opened",
        tone: individual ? "would" : "sustained",
        reason: `${win} ${crossText(e.v, ">", e.T)}${
          P.k !== 1 || P.n !== 1 ? ` · ${e.hits} of ${P.n} checks` : ""
        }`,
      };
    case "close":
      return {
        chip: individual
          ? "▽ Would close if tracked"
          : "▼ Sustained Issue closed",
        tone: individual ? "would" : "recovery",
        reason:
          e.why === "recovered"
            ? `${win} ${crossText(e.v, "<", e.T)}${
                P.ck !== 1 ? ` · ${P.ck} days below` : ""
              }`
            : e.why ?? "",
      };
    case "rebase":
      return {
        chip: "Baseline approved",
        tone: "plain",
        reason: `B ${perCommit(e.B)}`,
      };
    case "surge":
      return {
        chip: individual ? "◇ Would open if tracked" : "◆ Surge Issue opened",
        tone: individual ? "would" : "surge",
        reason: `${checkedText(P)} ${perCommit(e.vW)} vs ${perCommit(
          e.vR
        )} (${riseText(e.rise, e.T)})`,
      };
    case "surge_update":
    case "surge_covered":
      return {
        chip:
          e.type === "surge_update"
            ? "◇ Breach, surge Issue open"
            : "◇ Breach, sustained Issue open",
        tone: "breach",
        reason: `${riseText(e.rise, e.T)} · no new Issue`,
      };
    case "surge_close":
      return {
        chip: individual
          ? "Would be replaced by a sustained Issue"
          : "Replaced by the sustained Issue",
        tone: individual ? "would" : "plain",
        reason: "",
      };
    // Both must agree only (the split comparison): no Issue.
    case "unconfirmed":
      return {
        chip: "Not opened: both must qualify",
        tone: "breach",
        reason:
          e.pair?.ok === null
            ? "comparison unavailable · no Issue"
            : "the other split does not qualify · no Issue",
      };
  }
}

export const asFlat = (rec: SeriesResult, e: SimEvent): FlatEvent => ({
  ...e,
  key: rec.key,
  name: rec.name,
  g: rec.g,
  role: rec.role,
});

// The series' events of the rule shown, each tagged what-if, synthetic or
// provisional.
export function eventRows(
  R: Pick<RunResult, "P">,
  rec: SeriesResult,
  rule: Rule,
  whatIf: (_e: FlatEvent) => boolean
): EventRow[] {
  const individual = !isEligible(rec.role);
  return rec.events
    .filter((e) => RULE_EVENTS[rule].includes(e.type))
    .map((e) => ({
      i: e.i,
      day: e.day,
      type: e.type,
      ...eventText(e, R.P, individual),
      tags: [
        whatIf(asFlat(rec, e)) ? "what-if" : null,
        e.synthetic ? "synthetic" : null,
        e.provisional ? "provisional" : null,
      ].filter((x): x is string => x !== null),
    }));
}

// A chart's mark for an event: "opened Nov 25", "Nov 18: last 2 weekdays
// 0.88 vs 0.22 (+0.66 > 0.50)".
export function markText(
  e: SimEvent,
  P: Params,
  individual: boolean,
  whatIf: boolean
): string {
  const day = dayLabel(e.day);
  const tail = whatIf ? " · what-if" : "";
  switch (e.type) {
    case "open":
      return `${individual ? "would open" : "opened"} ${day}${tail}`;
    case "close":
      return `${individual ? "would close" : "closed"} ${day}${
        e.why === "approved baseline change" ? " (approved)" : ""
      }${tail}`;
    case "surge":
      return `${day}: ${checkedText(P)} ${perCommit(e.vW)} vs ${perCommit(
        e.vR
      )} (${riseText(e.rise, e.T)})${tail}`;
    case "surge_close":
      return `${day}: ${
        individual ? "would be replaced by a" : "replaced by the"
      } sustained Issue${tail}`;
    default:
      return `${day}${tail}`;
  }
}

// ── Pickers ──
export interface PickItem {
  id: string;
  label: string;
  detail?: string; // muted, at the right
  sustained?: number; // eligible Issues opened, per rule
  surge?: number;
  bucket?: Bucket;
  tag?: string; // "estimated"
}

export interface PickSection {
  heading: string | null;
  items: PickItem[];
}

const openings = (s: SeriesResult, type: "open" | "surge") =>
  s.events.filter((e) => e.type === type).length;

// The owners with a series shown, grouped: those with Issues (eligible
// series only), tracked owners, the clustered long tail, owners under the
// cutoff that would breach if tracked individually (never counted), the
// rest under the cutoff, and the unattributed owners (never alerted).
export function ownerSections(
  R: Pick<RunResult, "series" | "ownerBaseline" | "untracked" | "P">
): PickSection[] {
  const byOwner = new Map<string, SeriesResult[]>();
  for (const s of R.series) {
    if (s.role === "clustered_display") continue;
    if (!byOwner.has(s.name)) byOwner.set(s.name, []);
    byOwner.get(s.name)!.push(s);
  }
  type Ranked = { item: PickItem; w: number; first: number };
  const issues: Ranked[] = [];
  const tracked: Ranked[] = [];
  const clustered: Ranked[] = [];
  const would: Ranked[] = [];
  const under: Ranked[] = [];
  const unattributed: Ranked[] = [];
  for (const [name, list] of byOwner) {
    const oi = list[0].oi;
    const w = oi >= 0 ? R.ownerBaseline[oi] : 0;
    const eligible = list.some((s) => isEligible(s.role));
    const sustained = list.reduce((n, s) => n + openings(s, "open"), 0);
    const surge = list.reduce((n, s) => n + openings(s, "surge"), 0);
    const item: PickItem = {
      id: name,
      label: ownerName(name),
      detail:
        name === CLUSTER
          ? `${R.untracked.size} under the cutoff`
          : `${perCommit(w)} h/commit`,
    };
    const first = Math.min(
      ...list.flatMap((s) =>
        s.events
          .filter((e) => e.type === "open" || e.type === "surge")
          .map((e) => e.i)
      )
    );
    if (eligible && sustained + surge > 0)
      issues.push({ item: { ...item, sustained, surge }, w, first });
    else if (name === CLUSTER) clustered.push({ item, w, first });
    else if (eligible) tracked.push({ item, w, first });
    else if (list[0].role === "unattributed")
      unattributed.push({ item, w, first });
    else if (sustained + surge > 0) would.push({ item, w, first });
    else under.push({ item, w, first });
  }
  const byWeight = (a: Ranked, c: Ranked) =>
    c.w - a.w || a.item.label.localeCompare(c.item.label);
  const byFirst = (a: Ranked, c: Ranked) =>
    a.first - c.first || a.item.label.localeCompare(c.item.label);
  const sections: [string, Ranked[]][] = [
    ["Has Issues", issues.sort(byFirst)],
    ["Tracked", tracked.sort(byWeight)],
    ["Clustered long tail", clustered],
    ["Would breach if tracked individually", would.sort(byWeight)],
    [`Under the ${perCommit(R.P.cut)} h cutoff`, under.sort(byWeight)],
    ["Unattributed, never alerted", unattributed.sort(byWeight)],
  ];
  return sections
    .filter(([, items]) => items.length > 0)
    .map(([heading, items]) => ({
      heading: `${heading} (${items.length})`,
      items: items.map((r) => r.item),
    }));
}

// The owner's groups at the grain, with their baselines: one list at
// Capacity, by bucket at the finer grains.
export function groupSections(
  R: Pick<RunResult, "series" | "grain">,
  owner: string,
  estimated: ReadonlySet<string> = new Set()
): PickSection[] {
  const mine = R.series
    .filter((s) => s.name === owner && s.role !== "clustered_display")
    .sort((a, c) => c.B - a.B || a.g.id.localeCompare(c.g.id));
  const item = (s: SeriesResult): PickItem => ({
    id: s.key,
    label: groupName(s.g),
    detail: `B ${perCommit(s.B)}`,
    bucket: s.g.bucket,
    tag: estimated.has(s.g.id) ? "estimated" : undefined,
    ...(isEligible(s.role)
      ? { sustained: openings(s, "open"), surge: openings(s, "surge") }
      : {}),
  });
  if (R.grain === "capacity") return [{ heading: null, items: mine.map(item) }];
  const buckets: Bucket[] = ["elastic_cpu", "elastic_gpu", "fixed"];
  const names: Record<Bucket, string> = {
    elastic_cpu: "Elastic CPU",
    elastic_gpu: "Elastic GPU",
    fixed: "Fixed",
  };
  return buckets
    .map((bk) => ({
      heading: names[bk],
      items: mine.filter((s) => s.g.bucket === bk).map(item),
    }))
    .filter((s) => s.items.length > 0);
}

export const GRAIN_TITLES: Record<Grain, string> = {
  capacity: "Capacity",
  machine: "Machine",
  runner: "Runner label",
};

// ── Status tags ──
// The owners summed into a clustered series of group g: those under the
// cutoff with runner-hours on its labels.
export function clusterMembers(
  prep: Prepared,
  R: Pick<RunResult, "olX" | "untracked">,
  g: Pick<Group, "labelSet">
): number {
  const owners = new Set<number>();
  for (const [key, arr] of R.olX) {
    const oi = olOwner(prep, key);
    if (!R.untracked.has(oi) || !g.labelSet.has(olLabel(prep, key))) continue;
    if (arr.some((h) => h > 0)) owners.add(oi);
  }
  return owners.size;
}

export function statusTags(
  rec: Pick<SeriesResult, "role" | "events" | "g" | "B">,
  members: number
): string[] {
  const tags: string[] = [];
  if (rec.role === "clustered")
    tags.push(`sum of ${members} owners · routes to Dev Infra`);
  if (rec.role === "under_cutoff")
    tags.push(
      rec.events.some((e) => e.type === "open" || e.type === "surge")
        ? "under the cutoff · would breach if tracked individually"
        : "under the cutoff · inspection only"
    );
  if (rec.role === "unattributed") tags.push("unattributed · never alerted");
  if (rec.g.bucket === "fixed") tags.push("fixed: not alerted by default");
  if (isEligible(rec.role) && !(rec.B > 0))
    tags.push("baseline 0 · the floor is its allowed rise");
  return tags;
}

// ── Breakdowns ──
// The finer grains a series can be split by.
export function breakdownChoices(grain: Grain): Breakdown[] {
  if (grain === "capacity") return ["none", "machine", "runner"];
  if (grain === "machine") return ["none", "runner"];
  return ["none"];
}

export const effectiveBreakdown = (grain: Grain, bd: Breakdown): Breakdown =>
  breakdownChoices(grain).includes(bd) ? bd : "none";

// ── What-ifs ──
const pctSigned = (f: number) => `${f >= 0 ? "+" : ""}${pctText(f)}`;

export const isTarget = (
  j: Pick<Injection, "group" | "owner">,
  rec: Pick<SeriesResult, "name" | "oi" | "g">
): boolean =>
  j.group === rec.g.id &&
  (j.owner === rec.name || (j.owner === "*untracked" && rec.oi < 0));

// "Approved growth on Dec 1", with its owner and group when they aren't
// the series shown.
export function approvalText(
  a: Approval,
  prep: Pick<Prepared, "grains">,
  rec: Pick<SeriesResult, "name" | "oi" | "g"> | null
): string {
  const what = `approved growth on ${dayLabel(a.day)}`;
  if (rec !== null && isTarget(a, rec)) return what;
  const g = Object.values(prep.grains)
    .flat()
    .find((x) => x.id === a.group);
  return `${what} · ${ownerName(a.owner)} · ${g ? groupName(g) : a.group}`;
}

// "+40% from Dec 1", "+30% ramp over 28 days from Nov 24", "+100% spike on
// Dec 2", with its owner and group when they aren't the series shown.
export function whatIfText(
  j: Injection,
  prep: Pick<Prepared, "grains">,
  rec: Pick<SeriesResult, "name" | "oi" | "g"> | null
): string {
  const day = dayLabel(j.start);
  const what =
    j.kind === "step"
      ? `${pctSigned(j.pct)} from ${day}`
      : j.kind === "ramp"
      ? `${pctSigned(j.pct)} ramp over ${j.rampDays ?? 14} days from ${day}`
      : `${pctSigned(j.pct)} spike on ${day}`;
  if (rec !== null && isTarget(j, rec)) return what;
  const g = prep.grains[j.grain].find((x) => x.id === j.group);
  const owner =
    j.owner === "*tracked"
      ? "every tracked owner"
      : j.owner === "*untracked"
      ? ownerName(CLUSTER)
      : ownerName(j.owner);
  return `${what} · ${owner} · ${g ? groupName(g) : j.group}`;
}

// The days a "Try it" can start on: the evaluated observed days.
export const tryDays = (R: Pick<RunResult, "days" | "ev0" | "nR">): Day[] =>
  R.days.slice(R.ev0, R.nR);

// The day wanted when it can be chosen, else `back` days before the last.
export function tryDay(days: readonly Day[], wanted: Day, back: number): Day {
  if (days.includes(wanted)) return wanted;
  return days[Math.max(0, days.length - back)] ?? wanted;
}

// The surge "Try it"'s day: the one wanted when no Issue is open on it,
// else the latest weekday before it with none open on it or the day after
// (a jump there can open a new surge Issue), else the one wanted.
export function surgeTryDay(
  R: Pick<RunResult, "days">,
  rec: Pick<SeriesResult, "events">,
  days: readonly Day[],
  wanted: Day
): Day {
  const quiet = (d: Day) => {
    const i = R.days.indexOf(d);
    return openIssueOn(rec, i) === null && openIssueOn(rec, i + 1) === null;
  };
  if (
    days.includes(wanted) &&
    openIssueOn(rec, R.days.indexOf(wanted)) === null
  )
    return wanted;
  for (let k = days.indexOf(wanted) - 1; k >= 0; k--) {
    const d = days[k];
    if (isWeekday(d) && quiet(d)) return d;
  }
  return wanted;
}

export const TRY = {
  surge: { pct: 0.4, day: "2026-12-01", back: 4 },
  sustained: { pct: 0.3, day: "2026-11-24", back: 11, rampDays: 28 },
} as const;

// The synthetic weeks a ramp needs to play out: past its last step by a
// whole pooled window; at least one.
export function rampWeeks(
  R: Pick<RunResult, "P" | "days" | "nR">,
  start: Day,
  rampDays: number
): number {
  const last = R.days[R.nR - 1];
  const end = addDays(start, rampDays - 1 + R.P.win);
  if (last === undefined || end <= last) return 1;
  return Math.max(1, Math.ceil((daysIn({ from: last, to: end }) - 1) / 7));
}

// The one what-if a "Try it" applies to the series shown: a jump (surge)
// or a ramp with the synthetic weeks it needs (sustained).
export function tryWhatIf(
  R: Pick<RunResult, "P" | "days" | "nR" | "grain">,
  rec: Pick<SeriesResult, "name" | "oi" | "g">,
  rule: Rule,
  input: { pct: number; day: Day; rampDays: number }
): { injections: Injection[]; hz: number } {
  const base = {
    grain: R.grain,
    group: rec.g.id,
    owner: rec.oi < 0 ? "*untracked" : rec.name,
    pct: input.pct,
    start: input.day,
  };
  if (rule === "surge")
    return { injections: [{ ...base, kind: "step" }], hz: R.P.hz };
  return {
    injections: [{ ...base, kind: "ramp", rampDays: input.rampDays }],
    hz: Math.max(R.P.hz, rampWeeks(R, input.day, input.rampDays)),
  };
}

// The Issue open on day i of a series, if any: a sustained Issue from its
// open through the day before it closes; else a surge Issue from its
// opening until a sustained Issue replaces it.
export function openIssueOn(
  rec: Pick<SeriesResult, "events">,
  i: number
): { kind: Rule; since: Day } | null {
  let sustained: SimEvent | null = null;
  let surge: SimEvent | null = null;
  for (const e of rec.events) {
    if (e.i > i) break;
    if (e.type === "open") sustained = e;
    else if (e.type === "close") sustained = null;
    else if (e.type === "surge") surge = e;
    else if (e.type === "surge_close") surge = null;
  }
  if (sustained) return { kind: "sustained", since: sustained.day };
  if (surge) return { kind: "surge", since: surge.day };
  return null;
}

// Why a "Try it" on day `day` opens nothing new: an Issue is already open
// there. Null when none is.
export function tryNote(
  R: Pick<RunResult, "days">,
  rec: Pick<SeriesResult, "events">,
  rule: Rule,
  day: Day
): string | null {
  const open = openIssueOn(rec, R.days.indexOf(day));
  if (open === null) return null;
  const which = `A ${open.kind} Issue is open from ${dayLabel(open.since)}`;
  return rule === "surge"
    ? `${which}: a breach on ${dayLabel(day)} opens no new surge Issue.`
    : open.kind === "sustained"
    ? `${which}: a ramp keeps it open rather than opening another.`
    : null;
}

// How synthetic days are made, when any are shown.
export function syntheticNote(
  R: Pick<RunResult, "days" | "nR">
): string | null {
  if (R.nR >= R.days.length || R.nR === 0) return null;
  return `Days after ${dayLabel(
    R.days[R.nR - 1]
  )} are synthetic: each repeats the latest observed day on the same weekday.`;
}
