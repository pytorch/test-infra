// The agent brief and the Finding parser (lib/tests/cost/backpressure/brief.ts)
// on the golden fixture (./fixture.ts).
import {
  agentBrief,
  canonical,
  FINDING_SCHEMA,
  fnv1a,
  parseFinding,
} from "lib/tests/cost/backpressure/brief";
import { prepare } from "lib/tests/cost/backpressure/data";
import { run } from "lib/tests/cost/backpressure/engine";
import type {
  Capacity,
  RunResult,
  SimEvent,
} from "lib/tests/cost/backpressure/types";
import { FETCHED_AT, goldenTrend } from "./fixture";

const CAPACITY: Record<string, Capacity> = {
  "elastic-cpu-runners": { bucket: "elastic_cpu", source: "osdc", reason: "" },
  "elastic-gpu-runners": { bucket: "elastic_gpu", source: "osdc", reason: "" },
};
const prep = prepare(goldenTrend(), {
  capacity: (l) => CAPACITY[l],
  now: FETCHED_AT,
});
const R = run(prep);
const opening = (R: RunResult, key: string): SimEvent =>
  R.series
    .find((s) => s.key === key)!
    .events.find((e) => e.type === "open" || e.type === "surge")!;
const brief = (key: string, R0 = R) =>
  agentBrief({ R: R0, prep, seriesKey: key, event: opening(R0, key) })!;
// The snapshot fenced at the end of the Markdown.
const fenced = (markdown: string) => {
  const blocks = [...markdown.matchAll(/```json\n([\s\S]*?)```/g)];
  return JSON.parse(blocks[blocks.length - 1][1]);
};

describe("snapshot hash", () => {
  it("is FNV-1a over canonical JSON", () => {
    expect([fnv1a(""), fnv1a("a"), fnv1a("foobar")]).toEqual([
      "811c9dc5",
      "e40c292c",
      "bf9cf968",
    ]);
    expect(
      canonical({ b: 1, a: [NaN, "x", { d: true, c: null }], e: undefined })
    ).toBe('{"a":[null,"x",{"c":null,"d":true}],"b":1}');
  });

  it("is stable for the same trigger and reproducible from the snapshot", () => {
    const b = brief("functorch|elastic_gpu");
    expect(b.hash).toBe("c686f947");
    expect(brief("functorch|elastic_gpu", run(prep)).hash).toBe(b.hash);
    const snap = fenced(b.markdown);
    expect(snap.hash).toBe(b.hash);
    const { hash: _h, ...body } = snap;
    expect(fnv1a(canonical(body))).toBe(b.hash);
    // Another trigger, another hash; a series override changes it too.
    expect(brief("clustered|elastic_cpu").hash).toBe("6a80a30e");
    const ck2 = run(
      prep,
      {},
      {
        overrides: [
          {
            grain: "capacity",
            group: "elastic_gpu",
            owner: "functorch",
            params: { ck: 2 },
          },
        ],
      }
    );
    expect(brief("functorch|elastic_gpu", ck2).hash).not.toBe(b.hash);
  });
});

describe("the hours' split", () => {
  it("is in the Markdown and the snapshot, and changes the hash", () => {
    const b = brief("functorch|elastic_gpu");
    expect(b.markdown).toContain(
      "- Hours: push:main runner-hours split by occupancy (`split=occupancy`, ci.test_cost.occupancy_runner_milliseconds)"
    );
    expect(b.snapshot.split).toBe("occupancy");
    expect(fenced(b.markdown).split).toBe("occupancy");
    // The same hours labelled as the test-time share's.
    const ratio = { ...prep, split: "test_ratio" as const };
    const R1 = run(ratio);
    const t = agentBrief({
      R: R1,
      prep: ratio,
      seriesKey: "functorch|elastic_gpu",
      event: opening(R1, "functorch|elastic_gpu"),
    })!;
    expect(t.markdown).toContain(
      "- Hours: push:main runner-hours split by test-time share (`split=test_ratio`, ci.test_cost.test_ratio_runner_milliseconds)"
    );
    expect(t.markdown).not.toContain("split by test time ");
    expect(t.snapshot.split).toBe("test_ratio");
    expect(t.hash).not.toBe(b.hash);
  });
});

describe("agent brief", () => {
  it("holds the trigger, its evidence and the series' hours", () => {
    const b = brief("functorch|elastic_gpu");
    const md = b.markdown;
    expect(md.split("\n")[0]).toBe(
      "# Backpressure trigger: functorch · elastic_gpu · sustained 2026-11-25"
    );
    expect(md).toContain(
      "- Before 2026-11-09..2026-11-15: 368.3 h ÷ 336 pushes = 1.10 h/commit"
    );
    expect(md).toContain(
      "- After 2026-11-21..2026-11-25: 263.7 h ÷ 191 pushes"
    );
    expect(md).toContain(
      "Rule: Sustained: 5-day pooled h/commit > B + max(25% × B, 0.25 h)"
    );
    expect(md).toContain("Runner migrations (mt-/lf- twin labels).");
    const snap = b.snapshot as {
      event: Record<string, unknown>;
      windows: { before: { hours: number }; after: { hours: number } };
      settings: { series: Record<string, number>; overridden: string[] };
      membership: { members: string[] | null; ownerBaseline: number };
      capacityMap: { version: number };
      data: {
        days: string[];
        cells: [number, number, number, number][];
        groupTotal: number[];
        repoTotal: number[];
        pushes: number[];
      };
    };
    expect(snap.event).toMatchObject({
      series: "functorch|elastic_gpu",
      rule: "sustained",
      type: "open",
      day: "2026-11-25",
      grain: "capacity",
    });
    expect(snap.settings.series).toMatchObject({ win: 5, pct: 0.25, fg: 0.25 });
    expect(snap.membership.members).toBeNull();
    expect(snap.capacityMap.version).toBe(1);
    // The cells hold the windows' hours exactly.
    const { days, cells } = snap.data;
    const inWindow = (from: string, to: string) =>
      cells
        .filter(([, , d]) => days[d] >= from && days[d] <= to)
        .reduce((t, c) => t + c[3], 0);
    expect(inWindow("2026-11-09", "2026-11-15")).toBeCloseTo(
      snap.windows.before.hours,
      9
    );
    expect(inWindow("2026-11-21", "2026-11-25")).toBeCloseTo(
      snap.windows.after.hours,
      9
    );
    expect(days[0]).toBe("2026-11-09");
    expect(days[days.length - 1]).toBe("2026-11-25");
    snap.data.groupTotal.forEach((g, d) =>
      expect(snap.data.repoTotal[d]).toBeGreaterThanOrEqual(g)
    );
    // No absolute paths or @-mentions in the brief.
    expect(md).not.toMatch(/\/Users\/|@[a-z]/i);
  });

  it("lists a cluster's frozen membership and top member owners", () => {
    const b = brief("clustered|elastic_cpu");
    const snap = b.snapshot as {
      membership: { members: string[]; cut: number };
      evidence: { owners: { id: string }[] };
    };
    expect(snap.membership.cut).toBe(0.5);
    expect(snap.membership.members).toHaveLength(43);
    expect([...snap.membership.members].sort()).toEqual(
      snap.membership.members
    );
    expect(snap.evidence.owners[0].id).toBe("meta tensors");
    expect(b.markdown).toContain("43 member owners");
    expect(b.markdown).toContain("Member owners: `meta tensors` +0.44");
  });
});

describe("parseFinding", () => {
  const good = {
    trigger: {
      series: "functorch|elastic_gpu",
      rule: "sustained",
      opened: "2026-11-25",
      window: { from: "2026-11-21", to: "2026-11-25" },
    },
    verdict: "expected_growth",
    confidence: "medium",
    summary: "New test files moved onto GPU runners.",
    facts: [{ claim: "Files added on 11-20.", source: "git log" }],
    hypotheses: [
      { claim: "Extra shard.", support: "job count", confidence: "low" },
    ],
    open_questions: [],
    next_evidence: ["Per-job durations for 11-18..11-25."],
  };

  it("reads a bare or fenced Finding", () => {
    const bare = parseFinding(JSON.stringify(good));
    expect(bare).toEqual({ ok: true, finding: good });
    const fencedText = `Here is what I found.\n\n\`\`\`json\n${JSON.stringify(
      good,
      null,
      2
    )}\n\`\`\`\nThanks.`;
    const f = parseFinding(fencedText, { series: "functorch|elastic_gpu" });
    expect(f.ok && f.finding.verdict).toBe("expected_growth");
  });

  it("names what's wrong with a bad one", () => {
    expect(parseFinding("not json")).toEqual({
      ok: false,
      errors: ["no JSON object"],
    });
    const { summary: _s, ...noSummary } = good;
    const bad = {
      ...noSummary,
      verdict: "noise",
      trigger: { ...good.trigger, opened: "11-25" },
      facts: [{ claim: "x" }],
      extra: 1,
    };
    const r = parseFinding(JSON.stringify(bad));
    expect(r.ok).toBe(false);
    expect(!r.ok && r.errors).toEqual([
      "summary: missing",
      "trigger.opened: YYYY-MM-DD",
      "verdict: one of nuisance, expected_growth, regression, unknown",
      "facts[0].source: missing",
      "extra: not in the schema",
    ]);
    const other = parseFinding(JSON.stringify(good), {
      series: "nn|elastic_gpu",
    });
    expect(!other.ok && other.errors).toEqual([
      "trigger.series: functorch|elastic_gpu, not nn|elastic_gpu",
    ]);
  });

  it("shares one schema with the brief", () => {
    expect(FINDING_SCHEMA.required).toEqual(Object.keys(good));
    expect(brief("functorch|elastic_gpu").markdown).toContain(
      JSON.stringify(FINDING_SCHEMA)
    );
  });
});
