// The What-if popover's pure parts: the days a what-if can start on, a
// what-if or an approved baseline change from the popover's form (and why
// an approval can't apply), removing one, and the scenarios with what
// choosing one changes in the page's URL.
import { addDays, type Day } from "lib/api/tests/cost/contracts";
import { rampWeeks } from "lib/tests/cost/backpressure/card";
import { dayLabel } from "lib/tests/cost/backpressure/format";
import type {
  Approval,
  Grain,
  Injection,
  InjectionKind,
  Prepared,
  RunResult,
  SeriesResult,
} from "lib/tests/cost/backpressure/types";
import type {
  BpQueryPatch,
  Breakdown,
  Rule,
} from "lib/tests/cost/backpressure/urlState";
import { resolveSeries } from "lib/tests/cost/backpressure/view";

// "series": the series shown; "tracked": every tracked owner in its group.
export type WhatIfTarget = "series" | "tracked";

export interface WhatIfForm {
  kind: InjectionKind;
  pct: number; // +0.4 = +40%
  day: Day;
  rampDays: number;
  target: WhatIfTarget;
}

export const WHAT_IF_DEFAULTS = {
  kind: "step" as InjectionKind,
  pct: 0.4,
  rampDays: 14,
  day: "2026-12-01",
  target: "series" as WhatIfTarget,
};

export const KIND_LABELS: Record<InjectionKind, string> = {
  step: "Step",
  ramp: "Ramp",
  spike: "One-day spike",
};

// The days a what-if can start on: the evaluated days, synthetic ones too.
export const whatIfDays = (R: Pick<RunResult, "days" | "ev0" | "ev1">): Day[] =>
  R.ev0 < 0 || R.ev1 < R.ev0 ? [] : R.days.slice(R.ev0, R.ev1 + 1);

// The day a form starts on: the default when it can be chosen, else the
// last observed day's week before (or the first day).
export function formDay(days: readonly Day[], nR: number, wanted: Day): Day {
  if (days.includes(wanted)) return wanted;
  const observed = days.filter((_, k) => k < nR);
  return observed[Math.max(0, observed.length - 5)] ?? days[0] ?? wanted;
}

// The what-if the form describes on the series shown (its owner, or every
// tracked owner in its group), and the synthetic weeks the replay then
// needs: a ramp that runs past the observed days gets them, as Try it's.
export function formWhatIf(
  R: Pick<RunResult, "P" | "days" | "nR" | "grain">,
  rec: Pick<SeriesResult, "name" | "oi" | "g">,
  form: WhatIfForm
): { injection: Injection; hz: number } {
  const injection: Injection = {
    grain: R.grain,
    group: rec.g.id,
    owner:
      form.target === "tracked"
        ? "*tracked"
        : rec.oi < 0
        ? "*untracked"
        : rec.name,
    kind: form.kind,
    pct: form.pct,
    start: form.day,
  };
  if (form.kind !== "ramp") return { injection, hz: R.P.hz };
  injection.rampDays = form.rampDays;
  const last = R.days[R.nR - 1];
  const end = addDays(form.day, form.rampDays - 1 + R.P.win);
  const hz =
    last !== undefined && end > last
      ? Math.max(R.P.hz, rampWeeks(R, form.day, form.rampDays))
      : R.P.hz;
  return { injection, hz };
}

// "Approve growth on <day>": the series' baseline becomes its pooled value
// on that day from the day after.
export const formApproval = (
  rec: Pick<SeriesResult, "name" | "g">,
  day: Day
): Approval => ({ owner: rec.name, group: rec.g.id, day });

// Why growth can't be approved on `day` for the series: it isn't
// evaluated, the day is outside the evaluated days (or the last one, so
// nothing follows it), or it has no pooled value. Null when it can.
export function approvalBlock(
  R: Pick<RunResult, "P" | "days" | "ev0" | "ev1">,
  rec: Pick<SeriesResult, "role" | "roll">,
  day: Day
): string | null {
  if (rec.role === "clustered_display" || rec.role === "unattributed")
    return "Only an evaluated series has a baseline to approve.";
  const i = R.days.indexOf(day);
  if (i < R.ev0 || i >= R.ev1)
    return `Approve on an evaluated day before ${dayLabel(R.days[R.ev1])}.`;
  if (!Number.isFinite(rec.roll[i]))
    return `No ${R.P.win}-day pooled value on ${dayLabel(day)}.`;
  return null;
}

// The what-ifs and approvals after removing one; the synthetic weeks go
// with the last what-if.
export function withoutWhatIf(
  q: {
    injections: readonly Injection[];
    approvals: readonly Approval[];
    hz: number;
  },
  remove: { kind: "injection" | "approval"; index: number }
): BpQueryPatch {
  const injections = q.injections.filter(
    (_, k) => remove.kind !== "injection" || k !== remove.index
  );
  const approvals = q.approvals.filter(
    (_, k) => remove.kind !== "approval" || k !== remove.index
  );
  return {
    injections,
    approvals,
    ...(injections.length === 0 && q.hz > 0 ? { params: { hz: 0 } } : {}),
  };
}

// ── Scenarios ──
export interface Scenario {
  id: string;
  label: string;
  description: string; // one line: what to look for
  owner: string;
  grain: Grain;
  group: string;
  rule: Rule; // the rule it shows
  hz: number; // synthetic weeks
  what: Pick<Injection, "kind" | "pct" | "start" | "rampDays">;
  // More what-ifs on the same series, applied in order (they compound).
  more?: Pick<Injection, "kind" | "pct" | "start" | "rampDays">[];
  // It demos the Noise view: its what-ifs enter the Noise replay.
  noise?: boolean;
}

// Steps that hold the series at each level for `days` days, from `start`,
// as compounding what-ifs; the last returns it to its own level.
export function alternatingSteps(
  start: Day,
  days: number,
  levels: readonly number[]
): Pick<Injection, "kind" | "pct" | "start">[] {
  const out: Pick<Injection, "kind" | "pct" | "start">[] = [];
  let level = 1;
  [...levels, 1].forEach((next, k) => {
    out.push({
      kind: "step",
      pct: Number((next / level - 1).toPrecision(6)),
      start: addDays(start, k * days),
    });
    level = next;
  });
  return out;
}

const FLAPPING = alternatingSteps(
  "2026-11-18",
  3,
  [1.6, 0.6, 1.6, 0.6, 1.6, 0.6]
);

export const SCENARIOS: readonly Scenario[] = [
  {
    id: "jump",
    label: "Jump → sustained",
    description:
      "+40% from Dec 1: surge opens, then the sustained Issue replaces it.",
    owner: "core_tests",
    grain: "capacity",
    group: "elastic_cpu",
    rule: "surge",
    hz: 0,
    what: { kind: "step", pct: 0.4, start: "2026-12-01" },
  },
  {
    id: "surge-only",
    label: "Surge only",
    description:
      "+40% from Dec 1 on a series that ran under B: surge, no sustained.",
    owner: "decompositions",
    grain: "capacity",
    group: "elastic_cpu",
    rule: "surge",
    hz: 0,
    what: { kind: "step", pct: 0.4, start: "2026-12-01" },
  },
  {
    id: "creep",
    label: "Organic creep",
    description:
      "+30% over 28 days: no jump for surge; sustained opens in synthetic weeks.",
    owner: "core_tests",
    grain: "capacity",
    group: "elastic_cpu",
    rule: "sustained",
    hz: 6,
    what: { kind: "ramp", pct: 0.3, start: "2026-11-24", rampDays: 28 },
  },
  {
    id: "spike",
    label: "One-day spike",
    description:
      "+100% on Dec 2 lifts the 5-day value briefly; minimum opens 2 of 3 ignores it.",
    owner: "core_tests",
    grain: "capacity",
    group: "elastic_cpu",
    rule: "sustained",
    hz: 0,
    what: { kind: "spike", pct: 1, start: "2026-12-02" },
  },
  {
    id: "l4",
    label: "L4 shards",
    description:
      "+60% on NVIDIA L4 only: elastic GPU opens; its machine breakdown shows L4.",
    owner: "core_tests",
    grain: "machine",
    group: "m:NVIDIA L4",
    rule: "sustained",
    hz: 0,
    what: { kind: "step", pct: 0.6, start: "2026-12-01" },
  },
  {
    id: "flapping",
    label: "Flapping owner",
    description:
      "+60% / −40% every 3 days from Nov 18: fires twice a week; see Noise.",
    owner: "core_tests",
    grain: "capacity",
    group: "elastic_cpu",
    rule: "sustained",
    hz: 0,
    what: FLAPPING[0],
    more: FLAPPING.slice(1),
    noise: true,
  },
];

export const scenarioInjection = (sc: Scenario): Injection => ({
  grain: sc.grain,
  group: sc.group,
  owner: sc.owner,
  ...sc.what,
});

// Every what-if of a scenario, in order.
export const scenarioInjections = (sc: Scenario): Injection[] =>
  [sc.what, ...(sc.more ?? [])].map((what) => ({
    grain: sc.grain,
    group: sc.group,
    owner: sc.owner,
    ...what,
  }));

// What choosing a scenario changes: its what-if replaces the what-ifs and
// approvals, with its synthetic weeks; it shows its rule and selects its
// series at the grain tracked (the same owner in the same bucket at
// another grain), split by machine when a machine's what-if is seen at
// capacity grain. When the groups tracked leave out its bucket, they go
// back to the grain's elastic groups. A Noise demo also lets its what-ifs
// into the Noise replay.
export function scenarioPatch(
  prep: Pick<Prepared, "grains">,
  R: RunResult,
  sc: Scenario
): BpQueryPatch {
  const wanted = `${sc.owner}|${sc.group}`;
  const bucket = prep.grains[sc.grain].find((g) => g.id === sc.group)?.bucket;
  const tracked = R.groups.some((g) =>
    R.grain === sc.grain ? g.id === sc.group : g.bucket === bucket
  );
  const breakdown: Breakdown | undefined =
    sc.grain === "machine" && R.grain === "capacity" ? "machine" : undefined;
  return {
    injections: scenarioInjections(sc),
    approvals: [],
    params: { hz: sc.hz },
    rule: sc.rule,
    series: (tracked && resolveSeries(prep, R, wanted)?.key) || wanted,
    ...(tracked ? {} : { groups: null }),
    ...(breakdown ? { breakdown } : {}),
    ...(sc.noise ? { noise: { whatIfs: true } } : {}),
  };
}
