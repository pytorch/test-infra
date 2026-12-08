// The agent brief for one trigger: a Markdown prompt holding the evidence,
// an investigation checklist, the allowed read-only sources, the Finding
// schema the agent returns, and a fenced JSON snapshot of the inputs
// (reproducible: its hash is FNV-1a over the canonical JSON). The page
// only copies it; it never runs an agent. parseFinding validates a pasted
// Finding against the same schema.
import type { Day } from "lib/api/tests/cost/contracts";
import type { TrendSplit } from "lib/api/tests/cost/windows";
import { CAPACITY_MAP } from "lib/tests/cost/backpressure/capacity";
import { olLabel, olOwner } from "lib/tests/cost/backpressure/data";
import {
  type Contribution,
  whatChanged,
  type WhatChanged,
} from "lib/tests/cost/backpressure/evidence";
import { SPLIT_NAMES } from "lib/tests/cost/backpressure/format";
import {
  type Approval,
  type Injection,
  type Params,
  type Prepared,
  RULE_KEYS,
  type RunResult,
  type SeriesOverride,
  type SimEvent,
} from "lib/tests/cost/backpressure/types";

// ── Finding (the agent's answer) ──

const DAY = { type: "string", pattern: "^\\d{4}-\\d{2}-\\d{2}$" } as const;
const TEXT = { type: "string", minLength: 1 } as const;
const LEVEL = { enum: ["low", "medium", "high"] } as const;

export const FINDING_SCHEMA = {
  title: "Finding",
  type: "object",
  required: [
    "trigger",
    "verdict",
    "confidence",
    "summary",
    "facts",
    "hypotheses",
    "open_questions",
    "next_evidence",
  ],
  additionalProperties: false,
  properties: {
    trigger: {
      type: "object",
      required: ["series", "rule", "opened", "window"],
      additionalProperties: false,
      properties: {
        series: TEXT, // "<owner>|<group id>"
        rule: { enum: ["sustained", "surge"] },
        opened: DAY,
        window: {
          type: "object",
          required: ["from", "to"],
          additionalProperties: false,
          properties: { from: DAY, to: DAY },
        },
      },
    },
    verdict: { enum: ["nuisance", "expected_growth", "regression", "unknown"] },
    confidence: LEVEL,
    summary: TEXT,
    facts: {
      type: "array",
      items: {
        type: "object",
        required: ["claim", "source"],
        additionalProperties: false,
        properties: { claim: TEXT, source: TEXT },
      },
    },
    hypotheses: {
      type: "array",
      items: {
        type: "object",
        required: ["claim", "support", "confidence"],
        additionalProperties: false,
        properties: { claim: TEXT, support: TEXT, confidence: LEVEL },
      },
    },
    open_questions: { type: "array", items: TEXT },
    next_evidence: { type: "array", items: TEXT },
  },
} as const;

export type Level = "low" | "medium" | "high";
export interface Finding {
  trigger: {
    series: string;
    rule: "sustained" | "surge";
    opened: Day;
    window: { from: Day; to: Day };
  };
  verdict: "nuisance" | "expected_growth" | "regression" | "unknown";
  confidence: Level;
  summary: string;
  facts: { claim: string; source: string }[];
  hypotheses: { claim: string; support: string; confidence: Level }[];
  open_questions: string[];
  next_evidence: string[];
}

// The subset of JSON Schema FINDING_SCHEMA uses.
interface Schema {
  type?: "object" | "array" | "string";
  enum?: readonly string[];
  required?: readonly string[];
  additionalProperties?: boolean;
  properties?: Readonly<Record<string, Schema>>;
  items?: Schema;
  pattern?: string;
  minLength?: number;
}

function check(v: unknown, s: Schema, path: string, errors: string[]): void {
  const at = path || "the finding";
  if (s.enum) {
    if (typeof v !== "string" || !s.enum.includes(v))
      errors.push(`${at}: one of ${s.enum.join(", ")}`);
    return;
  }
  if (s.type === "string") {
    if (typeof v !== "string") errors.push(`${at}: a string`);
    else if (s.minLength && v.trim().length < s.minLength)
      errors.push(`${at}: empty`);
    else if (s.pattern && !new RegExp(s.pattern).test(v))
      errors.push(`${at}: YYYY-MM-DD`);
    return;
  }
  if (s.type === "array") {
    if (!Array.isArray(v)) errors.push(`${at}: a list`);
    else v.forEach((x, i) => check(x, s.items ?? {}, `${path}[${i}]`, errors));
    return;
  }
  if (s.type === "object") {
    if (typeof v !== "object" || v === null || Array.isArray(v)) {
      errors.push(`${at}: an object`);
      return;
    }
    const o = v as Record<string, unknown>;
    for (const k of s.required ?? [])
      if (!(k in o)) errors.push(`${path ? `${path}.` : ""}${k}: missing`);
    for (const [k, x] of Object.entries(o)) {
      const sub = s.properties?.[k];
      if (sub) check(x, sub, path ? `${path}.${k}` : k, errors);
      else if (s.additionalProperties === false)
        errors.push(`${path ? `${path}.` : ""}${k}: not in the schema`);
    }
  }
}

export type Parsed =
  | { ok: true; finding: Finding }
  | { ok: false; errors: string[] };

// The JSON to read: the fenced blocks first, then the whole text, then the
// outermost braces.
function jsonCandidates(text: string): string[] {
  const fenced = [...text.matchAll(/```[a-zA-Z]*\s*\n([\s\S]*?)```/g)].map(
    (m) => m[1]
  );
  const a = text.indexOf("{");
  const b = text.lastIndexOf("}");
  return [...fenced, text, ...(a >= 0 && b > a ? [text.slice(a, b + 1)] : [])];
}

// A pasted Finding (bare or in a fenced block), checked against the schema
// and, given `series`, the trigger it is for.
export function parseFinding(
  text: string,
  expect: { series?: string } = {}
): Parsed {
  let value: unknown = undefined;
  for (const c of jsonCandidates(text)) {
    try {
      const v = JSON.parse(c.trim());
      if (typeof v === "object" && v !== null && !Array.isArray(v)) {
        value = v;
        break;
      }
    } catch {
      // not this one
    }
  }
  if (value === undefined) return { ok: false, errors: ["no JSON object"] };
  const errors: string[] = [];
  check(value, FINDING_SCHEMA as Schema, "", errors);
  const finding = value as Finding;
  if (
    !errors.length &&
    expect.series !== undefined &&
    finding.trigger.series !== expect.series
  )
    errors.push(
      `trigger.series: ${finding.trigger.series}, not ${expect.series}`
    );
  return errors.length ? { ok: false, errors } : { ok: true, finding };
}

// ── Snapshot ──

// JSON with sorted keys, no whitespace; non-finite numbers are null.
export function canonical(v: unknown): string {
  if (v === null || v === undefined) return "null";
  if (typeof v === "number")
    return Number.isFinite(v) ? JSON.stringify(v) : "null";
  if (typeof v === "string" || typeof v === "boolean") return JSON.stringify(v);
  if (Array.isArray(v)) return `[${v.map(canonical).join(",")}]`;
  if (typeof v === "object") {
    const o = v as Record<string, unknown>;
    return `{${Object.keys(o)
      .filter((k) => o[k] !== undefined)
      .sort()
      .map((k) => `${JSON.stringify(k)}:${canonical(o[k])}`)
      .join(",")}}`;
  }
  return "null";
}

// FNV-1a, 32-bit, over the UTF-16 code units; 8 hex digits.
export function fnv1a(text: string): string {
  let h = 0x811c9dc5;
  for (let i = 0; i < text.length; i++) {
    h ^= text.charCodeAt(i);
    h = Math.imul(h, 0x01000193) >>> 0;
  }
  return h.toString(16).padStart(8, "0");
}

export const SOURCES = [
  "This snapshot (a /api/tests/cost/trend answer: push:main runner-hours by owner, runner label and UTC day, and pushes to main per day).",
  "Read-only ClickHouse queries on the CI tables (no writes).",
  "The git history of a local checkout of the repo (git fetch is fine; no push, no branch switches).",
] as const;

export const CHECKLIST = [
  "Ownership changes: test-file owner headers, the owner table.",
  "New or moved test files.",
  "Slower tests.",
  "Added shards or jobs.",
  "Runner migrations (mt-/lf- twin labels).",
  "Reruns and retries.",
  "Push-volume calendar effects.",
] as const;

export interface BriefInput {
  R: RunResult;
  prep: Prepared;
  seriesKey: string;
  event: Pick<SimEvent, "type" | "i">;
  evidence?: WhatChanged | null; // computed when left out
  approvals?: readonly Approval[];
  injections?: readonly Injection[];
  overrides?: readonly SeriesOverride[];
  capacity?: { version: number; ci_infra_sha: string };
}

export interface Brief {
  markdown: string;
  snapshot: Record<string, unknown>; // with its hash
  hash: string;
}

const rules = (P: Params) =>
  Object.fromEntries(RULE_KEYS.map((k) => [k, P[k]]));

// The rollup column each split reads, for the agent's own queries.
const SPLIT_COLUMNS: Record<TrendSplit, string> = {
  test_ratio: "ci.test_cost.test_ratio_runner_milliseconds",
  occupancy: "ci.test_cost.occupancy_runner_milliseconds",
};

const num = (v: number, d = 2) => (Number.isFinite(v) ? v.toFixed(d) : "n/a");
const signed = (v: number, d = 2) =>
  Number.isFinite(v) ? `${v >= 0 ? "+" : "−"}${Math.abs(v).toFixed(d)}` : "n/a";
const pctText = (v: number | null) =>
  v === null
    ? "n/a (zero before)"
    : `${v >= 0 ? "+" : "−"}${Math.abs(v * 100).toFixed(0)}%`;
const parts = (cs: readonly Contribution[]) =>
  cs.map((c) => `\`${c.id}\` ${signed(c.delta)}`).join(", ");

export function agentBrief(input: BriefInput): Brief | null {
  const { R, prep, seriesKey, event } = input;
  const rec = R.series.find((s) => s.key === seriesKey);
  const ev =
    input.evidence === undefined
      ? whatChanged(R, prep, seriesKey, event)
      : input.evidence;
  if (!rec || !ev) return null;
  const P = rec.P;
  const simEvent = rec.events.find(
    (e) => e.i === event.i && e.type === event.type
  );

  // The series' owner x label x day hours over both windows (and the days
  // between, for context), with peer (group) and repo totals.
  const i0 = Math.min(
    R.days.indexOf(ev.before.from),
    R.days.indexOf(ev.after.from)
  );
  const i1 = Math.max(
    R.days.indexOf(ev.before.to),
    R.days.indexOf(ev.after.to)
  );
  const dayIdx = Array.from({ length: i1 - i0 + 1 }, (_, k) => i0 + k);
  const owners = rec.oi >= 0 ? new Set([rec.oi]) : R.untracked;
  const ownerNames: string[] = [];
  const labelNames: string[] = [];
  const cells: [number, number, number, number][] = [];
  const group = new Array<number>(dayIdx.length).fill(0);
  const repo = new Array<number>(dayIdx.length).fill(0);
  const keys = [...R.olX.keys()].sort((a, b) => a - b);
  for (const key of keys) {
    const a = R.olX.get(key)!;
    const oi = olOwner(prep, key);
    const l = olLabel(prep, key);
    const inGroup = rec.g.labelSet.has(l);
    dayIdx.forEach((j, d) => {
      repo[d] += a[j];
      if (inGroup) group[d] += a[j];
    });
    if (!owners.has(oi) || !inGroup) continue;
    const name = prep.owners[oi];
    const label = prep.labels[l].name;
    if (!ownerNames.includes(name)) ownerNames.push(name);
    if (!labelNames.includes(label)) labelNames.push(label);
    dayIdx.forEach((j, d) => {
      if (a[j] > 0)
        cells.push([
          ownerNames.indexOf(name),
          labelNames.indexOf(label),
          d,
          a[j],
        ]);
    });
  }
  const capacity = input.capacity ?? {
    version: CAPACITY_MAP.version,
    ci_infra_sha: CAPACITY_MAP.source.ci_infra_sha,
  };
  const window = (w: WhatChanged["before"]) => ({
    from: w.from,
    to: w.to,
    days: w.days,
    hours: w.hours,
    pushes: w.pushes,
    value: w.value,
  });
  const body = {
    schema: "backpressure-brief/1",
    repo: prep.repo,
    split: prep.split,
    event: {
      series: rec.key,
      owner: rec.name,
      group: rec.g.id,
      grain: R.grain,
      role: rec.role,
      rule: ev.rule,
      type: ev.type,
      day: ev.day,
      synthetic: simEvent?.synthetic ?? false,
      provisional: simEvent?.provisional ?? false,
      value: simEvent?.v ?? simEvent?.vW ?? null,
      line: simEvent?.T ?? null,
    },
    windows: {
      baseline: { from: R.days[R.bw0], to: R.days[R.bw1] },
      evaluation: { from: R.days[R.ev0], to: R.days[R.ev1] },
      before: window(ev.before),
      after: window(ev.after),
    },
    settings: {
      series: rules(P),
      overridden: rec.overridden,
      swd: P.swd,
      cut: P.cut,
      clu: P.clu,
      sreset: R.sreset,
    },
    approvals: input.approvals ?? [],
    whatIfs: input.injections ?? [],
    overrides: input.overrides ?? [],
    membership: {
      cut: P.cut,
      baseline: { from: P.bw0, to: P.bw1 },
      role: rec.role,
      ownerBaseline: rec.oi >= 0 ? R.ownerBaseline[rec.oi] : null,
      members:
        rec.oi >= 0
          ? null
          : [...R.untracked].map((oi) => prep.owners[oi]).sort(),
    },
    capacityMap: capacity,
    evidence: {
      change: ev.change,
      hoursPerDayPct: ev.hoursPerDayPct,
      pushesPerDayPct: ev.pushesPerDayPct,
      labels: ev.labels,
      owners: ev.owners,
      shape: ev.shape.kind,
      calendar: ev.calendar.note,
    },
    data: {
      days: dayIdx.map((j) => R.days[j]),
      pushes: dayIdx.map((j) => R.pushes[j]),
      owners: ownerNames,
      labels: labelNames,
      cells, // [owner, label, day, push:main hours] (indexes into the lists)
      groupTotal: group, // every owner on the group's labels, per day
      repoTotal: repo, // every owner on every label, per day
    },
    sources: SOURCES,
  };
  const hash = fnv1a(canonical(body));
  const snapshot = { ...body, hash };

  const rule =
    ev.rule === "sustained"
      ? `Sustained: ${P.win}-day pooled h/commit > B + max(${num(
          P.pct * 100,
          0
        )}% × B, ${num(rec.floor)} h)` +
        (P.k > 1 || P.n > 1 ? ` on ${P.k} of ${P.n} checks` : "") +
        `; closes below B + ${num(P.close * 100, 0)}% of the rise` +
        (P.ck > 1 ? ` for ${P.ck} days` : "")
      : `Surge: last ${P.sk} ${P.swd ? "UTC weekdays" : "days"} vs the ${
          P.sref
        } days before > max(${num(P.sfrac * 100, 0)}% of the rise, ${num(
          rec.floor
        )} h)` + (P.smin > 0 ? `, with ${P.smin}+ pushes` : "");
  // A window: its range, or its days when they aren't consecutive.
  const w = (x: WhatChanged["before"]) => {
    const span = (Date.parse(x.to) - Date.parse(x.from)) / 864e5 + 1;
    const days = x.n === span ? `${x.from}..${x.to}` : x.days.join(", ");
    return `${days}: ${num(x.hours, 1)} h ÷ ${x.pushes} pushes = ${num(
      x.value
    )} h/commit (${num(x.hoursPerDay, 1)} h/day, ${num(
      x.pushesPerDay,
      1
    )} pushes/day)`;
  };
  const lines = [
    `# Backpressure trigger: ${rec.name} · ${rec.g.name} · ${ev.rule} ${ev.day}`,
    "",
    "Simulation replay: nothing was posted. Find out why this series' push:main runner-hours per commit moved, and answer with one Finding (schema below). Separate cited facts from hypotheses.",
    "",
    "## Trigger",
    `- Series: \`${rec.key}\` (${R.grain} grain, ${rec.role}${
      rec.oi < 0 ? `, ${ev.members} member owners` : ""
    })`,
    `- Hours: push:main runner-hours split by ${
      SPLIT_NAMES[prep.split]
    } (\`split=${prep.split}\`, ${SPLIT_COLUMNS[prep.split]})`,
    `- Event: ${ev.type} on ${ev.day} (UTC)${
      simEvent?.synthetic ? " · what-if day" : ""
    }${simEvent?.provisional ? " · provisional" : ""}`,
    `- Rule: ${rule}`,
    `- Baseline ${R.days[R.bw0]}..${R.days[R.bw1]} · B ${num(rec.B)} · A ${num(
      rec.A
    )}${
      rec.overridden.length
        ? ` · series override: ${rec.overridden
            .map((k) => `${k}=${P[k]}`)
            .join(", ")}`
        : ""
    }`,
    "",
    "## What changed (evidence, not a cause)",
    `- Before ${w(ev.before)}`,
    `- After ${w(ev.after)}`,
    `- Change ${signed(ev.change)} h/commit · hours/day ${pctText(
      ev.hoursPerDayPct
    )} · pushes/day ${pctText(ev.pushesPerDayPct)}`,
    ...(ev.labels.length ? [`- Runner labels: ${parts(ev.labels)}`] : []),
    ...(ev.owners?.length ? [`- Member owners: ${parts(ev.owners)}`] : []),
    `- Shape: ${ev.shape.kind} (pre ${num(ev.shape.pre)}, ${
      ev.shape.post.length
    } settled days after)`,
    ...(ev.calendar.note ? [`- Calendar: ${ev.calendar.note}`] : []),
    "",
    "## Check",
    ...CHECKLIST.map((c) => `- ${c}`),
    "",
    "The daily totals carry no commit ids: resolve the UTC dates to commits from the git history.",
    "",
    "## Sources (read-only)",
    ...SOURCES.map((s) => `- ${s}`),
    "",
    "## Answer",
    "One JSON object (a fenced json block is fine), filled in like this:",
    "```json",
    JSON.stringify(
      {
        trigger: {
          series: rec.key,
          rule: ev.rule,
          opened: ev.day,
          window: { from: ev.after.from, to: ev.after.to },
        },
        verdict: "unknown",
        confidence: "low",
        summary: "…",
        facts: [{ claim: "…", source: "…" }],
        hypotheses: [{ claim: "…", support: "…", confidence: "low" }],
        open_questions: ["…"],
        next_evidence: ["…"],
      },
      null,
      2
    ),
    "```",
    `Schema: \`${JSON.stringify(FINDING_SCHEMA)}\``,
    "",
    `## Snapshot (hash ${hash}: FNV-1a of the canonical JSON without "hash")`,
    "```json",
    canonical(snapshot),
    "```",
    "",
  ];
  return { markdown: lines.join("\n"), snapshot, hash };
}
