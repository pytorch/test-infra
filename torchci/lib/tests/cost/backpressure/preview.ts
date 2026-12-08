// The Issue previews' words as pure functions: what the sustained or surge
// Issue an event opens would say (a simulation: nothing is posted), from
// that event's own values and the settings in force; where it would route;
// and the runner labels that changed most over its window. Previews are
// for eligible series only (tracked owners and the clustered long tail);
// no text names a person.
import type { Day } from "lib/api/tests/cost/contracts";
import {
  checkedText,
  crossText,
  weekdayLabel,
} from "lib/tests/cost/backpressure/card";
import {
  hoursText,
  surgeReadout,
  sustainedReadout,
} from "lib/tests/cost/backpressure/chart";
import { olLabel, olOwner } from "lib/tests/cost/backpressure/data";
import { CLUSTER, floorOf } from "lib/tests/cost/backpressure/engine";
import {
  compareText,
  dayLabel,
  groupName,
  ownerName,
  pctText,
  perCommit,
  rangeText,
  rangeWithYear,
} from "lib/tests/cost/backpressure/format";
import {
  isEligible,
  type Params,
  type Prepared,
  type RunResult,
  type SeriesResult,
  type SimEvent,
} from "lib/tests/cost/backpressure/types";
import type { Token } from "lib/tests/cost/backpressure/view";

export type PreviewTab = "sustained" | "surge";

// Owners whose tests are C++: no label to route an Issue to.
export const CPP_OWNERS: ReadonlySet<string> = new Set([
  "cpp",
  "cpp-extensions",
]);

// Only eligible series would open Issues: an owner under the cutoff or an
// unattributed owner has no preview.
export const canPreview = (rec: Pick<SeriesResult, "role">): boolean =>
  isEligible(rec.role);

// Where an Issue would go: a label for the owner (the label itself
// unresolved), or Dev Infra for the clustered long tail and C++ owners.
// A value token is the owner as code.
export function routingText(name: string): Token[] {
  if (name === CLUSTER)
    return [
      {
        text: "Would route to Dev Infra: the clustered long tail has no single owner.",
      },
    ];
  if (CPP_OWNERS.has(name))
    return [
      { text: "Would route to Dev Infra: C++ owners (" },
      { text: name, value: true },
      { text: ") have no label." },
    ];
  return [
    { text: "Would route to a label for " },
    { text: name, value: true },
    { text: "." },
  ];
}

const dayMs = (day: Day) => Date.parse(`${day}T00:00:00Z`);

// The opening a tab shows: the one clicked when it is of the tab's rule,
// else the series' opening of that rule nearest the clicked day (the
// earlier on a tie). Null when the series has none.
export function previewEvent(
  rec: Pick<SeriesResult, "events">,
  tab: "sustained" | "surge",
  clicked: { type: string; day: Day }
): SimEvent | null {
  const type = tab === "sustained" ? "open" : "surge";
  const list = rec.events.filter((e) => e.type === type);
  const exact = list.find(
    (e) => e.type === clicked.type && e.day === clicked.day
  );
  if (exact) return exact;
  const at = dayMs(clicked.day);
  return (
    list
      .slice()
      .sort(
        (a, b) =>
          Math.abs(dayMs(a.day) - at) - Math.abs(dayMs(b.day) - at) || a.i - b.i
      )[0] ?? null
  );
}

export interface LabelChange {
  label: string;
  base: number; // h/commit over the reference days
  now: number; // over the Issue's days
  change: number;
}

const span = (from: number, to: number): number[] =>
  Array.from({ length: Math.max(0, to - from + 1) }, (_, k) => from + k);

// The series' runner labels whose h/commit changed most between two sets
// of days, each pooled over its own pushes (so they add up to the series'
// values): the largest rise first, at most `top`.
export function labelChanges(
  prep: Pick<Prepared, "labels" | "stride">,
  R: Pick<RunResult, "olX" | "pushes" | "untracked">,
  rec: Pick<SeriesResult, "oi" | "g">,
  base: readonly number[],
  now: readonly number[],
  top = 5
): LabelChange[] {
  const pushes = (days: readonly number[]) =>
    days.reduce((s, j) => s + (R.pushes[j] ?? 0), 0);
  const pb = pushes(base);
  const pn = pushes(now);
  if (!(pb > 0) || !(pn > 0)) return [];
  const owners = rec.oi >= 0 ? new Set([rec.oi]) : R.untracked;
  const acc = new Map<number, [number, number]>();
  for (const [key, a] of R.olX) {
    const l = olLabel(prep, key);
    if (!owners.has(olOwner(prep, key)) || !rec.g.labelSet.has(l)) continue;
    const v = acc.get(l) ?? [0, 0];
    for (const j of base) v[0] += a[j] ?? 0;
    for (const j of now) v[1] += a[j] ?? 0;
    acc.set(l, v);
  }
  return [...acc.entries()]
    .map(([l, [hb, hn]]) => ({
      label: prep.labels[l].name,
      base: hb / pb,
      now: hn / pn,
      change: hn / pn - hb / pb,
    }))
    .filter((c) => c.base > 0 || c.now > 0)
    .sort((a, b) => b.change - a.change || a.label.localeCompare(b.label))
    .slice(0, top);
}

export interface PreviewRow {
  label: string;
  value: string;
  strong?: boolean;
  note?: string; // muted, after the value: "264 h ÷ 191 pushes"
}

export interface IssuePreview {
  kind: "sustained" | "surge";
  title: string;
  open: boolean; // still open on the last evaluated day
  state: string; // "Open since Wed Nov 25 · …"
  tags: string[];
  lead: string; // one sentence: why it opened
  rows: PreviewRow[];
  rule: string; // the rule in force, as the detector states it
  baseline: string; // "Baseline Nov 9 – 15, 2026 (frozen) · owners ≥ 0.50 h tracked"
  changes: LabelChange[];
  changeHeads: [string, string]; // the two sets of days compared
  closes: string[];
  routing: Token[];
}

const floorWord = (g: SeriesResult["g"], P: Params) =>
  `${perCommit(floorOf(g, P))} h ${
    g.bucket === "elastic_gpu" || (g.bucket === "fixed" && !g.cpu)
      ? "GPU"
      : "CPU"
  } floor`;

function tagsOf(e: SimEvent, kind: string, whatIf: boolean): string[] {
  return [
    "ci-cost",
    kind,
    whatIf ? "what-if" : null,
    e.synthetic ? "synthetic" : null,
    e.provisional ? "provisional" : null,
  ].filter((t): t is string => t !== null);
}

const whoText = (rec: Pick<SeriesResult, "name" | "g">) =>
  `${ownerName(rec.name)}: ${groupName(rec.g)}`;

const baselineText = (P: Params, rebased: boolean) =>
  `Baseline ${rangeWithYear(P.bw0, P.bw1)} (${
    rebased ? "approved change" : "frozen"
  }) · owners ≥ ${perCommit(P.cut)} h/commit tracked`;

// The sustained Issue opened by event e (an "open"): its title, whether it
// is still open, the pooled value over its window against the open line,
// the rule and baseline in force, the labels that grew most since the
// baseline, what closes it and where it would route.
export function sustainedPreview(
  prep: Pick<Prepared, "labels" | "stride">,
  R: RunResult,
  rec: SeriesResult,
  e: SimEvent,
  whatIf: boolean
): IssuePreview {
  const P = R.P;
  const B = e.B ?? rec.B;
  const A = e.A ?? rec.A;
  const v = e.v ?? NaN;
  const T = e.T ?? B + A;
  const floor = floorOf(rec.g, P);
  const w = sustainedReadout(R, rec, e.i);
  const from = w ? w.from : Math.max(0, e.i - P.win + 1);
  const window = rangeText({ from: R.days[from], to: e.day });
  const rise = v - B;
  const pct = B > 0 ? ` (+${pctText(rise / B)})` : "";
  const close = rec.events.find((x) => x.type === "close" && x.i > e.i);
  const win = `${P.win}-day`;
  const state = close
    ? `Opened ${weekdayLabel(e.day)} · closed ${weekdayLabel(close.day)}${
        close.why === "recovered"
          ? `: ${win} ${crossText(close.v, "<", close.T)}`
          : ` by an ${close.why}`
      }`
    : `Open since ${weekdayLabel(e.day)} · still open on ${dayLabel(
        R.days[R.ev1]
      )}`;
  const kn = P.k !== 1 || P.n !== 1;
  const [vt, Tt] = compareText(v, T);
  const share = P.pct * B;
  return {
    kind: "sustained",
    title: `[CI cost] ${whoText(rec)} runner-hours per commit up ${perCommit(
      rise
    )} h${pct} on its baseline`,
    open: !close,
    state,
    tags: tagsOf(e, "sustained", whatIf),
    lead: `The ${win} pooled h/commit (Σ runner-hours ÷ Σ main pushes) over ${window} exceeded the open line${
      kn ? `, on ${e.hits} of the last ${P.n} checks` : ""
    }.`,
    rows: [
      { label: "Baseline B", value: perCommit(B) },
      {
        label: `${win} pooled · ${window}`,
        value: vt,
        strong: true,
        note: w ? `${hoursText(w.hours)} ÷ ${w.pushes} pushes` : undefined,
      },
      {
        label: `Opens above · B + max(${pctText(P.pct)} × B, floor)`,
        value: Tt,
      },
      {
        label: "Allowed rise A",
        value: perCommit(A),
        note:
          share < floor
            ? `the ${floorWord(rec.g, P)} (${pctText(P.pct)} × B = ${perCommit(
                share
              )})`
            : `${pctText(P.pct)} × B (floor ${perCommit(floor)})`,
      },
      {
        label: `Closes below · B + ${pctText(P.close)} of the rise`,
        value: perCommit(B + P.close * A),
      },
    ],
    rule: `${win} pooled h/commit > B + max(${pctText(P.pct)} × B, ${floorWord(
      rec.g,
      P
    )})${kn ? ` on ${P.k} of ${P.n} checks` : ""} · closes below B + ${pctText(
      P.close
    )} of the rise${P.ck !== 1 ? ` for ${P.ck} days` : ""}`,
    baseline: baselineText(P, Math.abs(B - rec.B) > 1e-12),
    changes:
      R.bw0 >= 0
        ? labelChanges(prep, R, rec, span(R.bw0, R.bw1), span(from, e.i))
        : [],
    changeHeads: [`baseline ${rangeText({ from: P.bw0, to: P.bw1 })}`, window],
    closes: [
      `The ${win} pooled value falls below ${perCommit(
        B + P.close * A
      )} h/commit${P.ck !== 1 ? ` for ${P.ck} days in a row` : ""}, or`,
      "an approved baseline change resets B.",
    ],
    routing: routingText(rec.name),
  };
}

// The surge Issue opened by event e (a "surge"): its title, open (no
// automatic close) or replaced by the sustained Issue, the checked
// weekdays against the reference days before them, the rule in force, the
// labels that jumped most, and where it would route.
export function surgePreview(
  prep: Pick<Prepared, "labels" | "stride">,
  R: RunResult,
  rec: SeriesResult,
  e: SimEvent,
  whatIf: boolean
): IssuePreview {
  const P = R.P;
  const w = surgeReadout(R, rec, e.i);
  const checked = w ? w.checked : [e.i];
  const ref = w ? w.ref : ([e.i, e.i] as [number, number]);
  const refText = rangeText({ from: R.days[ref[0]], to: R.days[ref[1]] });
  const checkedDays = checked.map((j) => weekdayLabel(R.days[j])).join(", ");
  const replaced = rec.events.find(
    (x) => x.type === "surge_close" && x.i >= e.i
  );
  const until = replaced ? replaced.i : Infinity;
  const later = rec.events.filter(
    (x) => x.type === "surge_update" && x.i > e.i && x.i < until
  ).length;
  const repeats =
    later > 0
      ? ` · ${later} later breach${later > 1 ? "es" : ""} added no new Issue`
      : "";
  const state = replaced
    ? `Opened ${weekdayLabel(
        e.day
      )} · replaced by the sustained Issue ${weekdayLabel(
        replaced.day
      )}${repeats}`
    : `Open since ${weekdayLabel(e.day)} · no automatic close${repeats}`;
  const [rt, mt] = compareText(e.rise, e.T);
  const what = checkedText(P);
  return {
    kind: "surge",
    title: `[CI cost surge] ${whoText(
      rec
    )} runner-hours per commit jumped +${perCommit(e.rise)} h over the ${what}`,
    open: !replaced,
    state,
    tags: tagsOf(e, "surge", whatIf),
    lead: `The ${what}${P.swd ? " (UTC)" : ""}, pooled, exceeded the ${
      P.sref
    }-day reference before them by +${rt} h/commit, more than the ${mt} h margin.`,
    rows: [
      {
        label: `${P.sref}-day reference · ${refText}`,
        value: perCommit(e.vR),
      },
      {
        label: `Last ${P.sk} ${P.swd ? "weekdays" : "days"} · ${checkedDays}`,
        value: perCommit(e.vW),
        strong: true,
        note: w ? `${hoursText(w.hours)} ÷ ${w.pushes} pushes` : undefined,
      },
      { label: "Rise", value: `+${rt}`, strong: true },
      {
        label: `Fires above · reference + max(${pctText(P.sfrac)} × A, floor)`,
        value: `+${mt}`,
      },
    ],
    rule: `${what}${P.swd ? " (UTC)" : ""} pooled vs the ${
      P.sref
    } days before > max(${pctText(P.sfrac)} of the rise, ${floorWord(
      rec.g,
      P
    )})${P.smin > 0 ? ` · at least ${P.smin} pushes` : ""}`,
    baseline: baselineText(P, false),
    changes: labelChanges(prep, R, rec, span(ref[0], ref[1]), checked),
    changeHeads: [`reference ${refText}`, checkedDays],
    closes: [
      "No automatic close: a sustained Issue opening for this series replaces it.",
      "Repeated breaches add no new Issue while it is open.",
    ],
    routing: routingText(rec.name),
  };
}
