// The series card's words (lib/tests/cost/backpressure/card.ts) on the
// golden fixture (./fixture.ts, defaults: clustered CPU surge 11-17
// replaced by its sustained Issue 11-19, inductor GPU surge 11-18,
// functorch GPU sustained 11-25, nn GPU sustained 11-28; meta tensors, under
// the cutoff, would surge 11-18): the sentence of a series' numbers, the
// surge lifecycle, the events list and the chart's marks, the pickers'
// sections, the status tags, the breakdowns a grain allows and the "Try
// it" what-ifs.
import {
  breakdownChoices,
  clusterMembers,
  effectiveBreakdown,
  eventRows,
  groupSections,
  markText,
  ownerSections,
  rampWeeks,
  sentence,
  statusTags,
  surgeStatus,
  syntheticNote,
  tryDay,
  tryDays,
  tryWhatIf,
  whatIfText,
} from "lib/tests/cost/backpressure/card";
import { prepare } from "lib/tests/cost/backpressure/data";
import { DEFAULT_PARAMS, run } from "lib/tests/cost/backpressure/engine";
import type {
  Capacity,
  Injection,
  Params,
  RunResult,
  SeriesResult,
} from "lib/tests/cost/backpressure/types";
import { whatIfOf } from "lib/tests/cost/backpressure/view";
import { FETCHED_AT, goldenTrend } from "./fixture";

const CAPACITY: Record<string, Capacity> = {
  "elastic-cpu-runners": { bucket: "elastic_cpu", source: "osdc", reason: "" },
  "elastic-gpu-runners": { bucket: "elastic_gpu", source: "osdc", reason: "" },
};
const prep = prepare(goldenTrend(), {
  capacity: (l) => CAPACITY[l],
  now: FETCHED_AT,
});
const replay = (params: Partial<Params> = {}, injections: Injection[] = []) =>
  run(prep, { ...DEFAULT_PARAMS, ...params }, { injections });
const R = replay();
const series = (R: RunResult, key: string): SeriesResult => {
  const s = R.series.find((x) => x.key === key);
  if (!s) throw new Error(`no series ${key}`);
  return s;
};
const text = (tokens: { text: string }[]) => tokens.map((t) => t.text).join("");
const bold = (tokens: { text: string; value?: boolean }[]) =>
  tokens.filter((t) => t.value).map((t) => t.text);
const never = () => false;

describe("the sentence", () => {
  test("sustained: B, A by its share, the open and close lines", () => {
    const f = series(R, "functorch|elastic_gpu");
    const s = sentence(R, f, "sustained");
    expect(text(s)).toBe(
      "B = 1.10 h (Nov 9 – 15) · A = 25% × B = 0.27 h (floor 0.25) · opens when the 5-day pooled value > 1.37 · closes below 1.32"
    );
    expect(bold(s)).toEqual(["1.10 h", "0.27 h", "1.37", "1.32"]);
  });

  test("sustained: the floor sets A when the share is smaller", () => {
    const rec = R.series.find((s) => s.role === "tracked" && s.floorBinds)!;
    expect(text(sentence(R, rec, "sustained"))).toMatch(
      /A = floor 0\.(25|50) h \(25% × B = \d\.\d\d\)/
    );
  });

  test("sustained: k of n checks and the close persistence", () => {
    const S = replay({ k: 2, n: 3, ck: 2 });
    const f = series(S, "functorch|elastic_gpu");
    const s = text(sentence(S, f, "sustained"));
    expect(s).toContain("> 1.37 on 2 of 3 checks");
    expect(s).toContain("closes below 1.32 for 2 days");
  });

  test("surge: the firing margin", () => {
    const ind = series(R, "inductor|elastic_gpu");
    const s = sentence(R, ind, "surge");
    expect(text(s)).toBe(
      "fires when the last 2 weekdays (UTC), pooled, exceed the 7-day reference by more than 1.47 h · margin = max(50% × A, floor) = max(1.47, 0.25) · A = 2.94 h"
    );
    expect(bold(s)).toEqual(["1.47 h"]);
  });
});

describe("the surge lifecycle", () => {
  test("open with no automatic close, replaced, or none", () => {
    expect(surgeStatus(series(R, "inductor|elastic_gpu"), false)).toBe(
      "Surge Issue open since Nov 18 · no automatic close"
    );
    expect(surgeStatus(series(R, "clustered|elastic_cpu"), false)).toBe(
      "Opened Nov 17 · replaced by the sustained Issue Nov 19"
    );
    expect(surgeStatus(series(R, "functorch|elastic_gpu"), false)).toBe(
      "No surge Issue"
    );
  });

  test("an owner under the cutoff would open one, never does", () => {
    const meta = series(R, "meta tensors|elastic_cpu");
    expect(meta.role).toBe("under_cutoff");
    expect(surgeStatus(meta, true)).toMatch(
      /^Would open Nov 18 if tracked individually/
    );
  });
});

describe("events", () => {
  test("sustained: the open with its 5-day value and line", () => {
    const rows = eventRows(
      R,
      series(R, "functorch|elastic_gpu"),
      "sustained",
      never
    );
    expect(rows).toEqual([
      {
        i: R.days.indexOf("2026-11-25"),
        day: "2026-11-25",
        type: "open",
        chip: "▲ Sustained Issue opened",
        tone: "sustained",
        reason: "5-day 1.38 > 1.37",
        tags: [],
      },
    ]);
  });

  test("sustained: k of n says how many checks breached", () => {
    const S = replay({ k: 2, n: 3 });
    const rows = eventRows(
      S,
      series(S, "functorch|elastic_gpu"),
      "sustained",
      never
    );
    expect(rows[0].day).toBe("2026-11-26");
    expect(rows[0].reason).toMatch(/^5-day \d\.\d\d > 1\.37 · 2 of 3 checks$/);
  });

  test("sustained: a close with its 5-day value under the recovery line", () => {
    const rows = eventRows(
      R,
      series(R, "clustered|elastic_cpu"),
      "sustained",
      never
    );
    expect(rows.map((r) => [r.day, r.chip])).toEqual([
      ["2026-11-19", "▲ Sustained Issue opened"],
      ["2026-11-24", "▼ Sustained Issue closed"],
    ]);
    expect(rows[1].reason).toMatch(/^5-day \d\.\d\d < \d\.\d\d$/);
  });

  test("surge: the opening, breaches that add none, the replacement", () => {
    const rows = eventRows(
      R,
      series(R, "clustered|elastic_cpu"),
      "surge",
      never
    );
    expect(rows[0]).toMatchObject({
      day: "2026-11-17",
      chip: "◆ Surge Issue opened",
      tone: "surge",
    });
    expect(rows[0].reason).toMatch(
      /^last 2 weekdays \d\.\d\d vs \d\.\d\d \(\+\d\.\d\d > \d\.\d\d\)$/
    );
    const chips = rows.map((r) => r.chip);
    expect(chips).toContain("Replaced by the sustained Issue");
    expect(
      rows
        .filter((r) => r.tone === "breach")
        .every((r) => r.reason.endsWith("no new Issue"))
    ).toBe(true);
  });

  test("an owner under the cutoff would open: hollow and neutral", () => {
    const rows = eventRows(
      R,
      series(R, "meta tensors|elastic_cpu"),
      "surge",
      never
    );
    expect(rows[0].chip).toBe("◇ Would open if tracked");
    expect(rows[0].tone).toBe("would");
  });

  test("a what-if's events are tagged; provisional days too", () => {
    const j: Injection = {
      grain: "capacity",
      group: "elastic_cpu",
      owner: "core_tests",
      kind: "step",
      pct: 0.6,
      start: "2026-12-01",
    };
    const W = replay({}, [j]);
    const rows = eventRows(
      W,
      series(W, "core_tests|elastic_cpu"),
      "surge",
      whatIfOf(R)
    );
    expect(rows.length).toBeGreaterThan(0);
    expect(rows[0].day >= "2026-12-01").toBe(true);
    expect(rows[0].tags).toEqual(expect.arrayContaining(["what-if"]));
    if (rows[0].day >= prep.provisionalFrom)
      expect(rows[0].tags).toContain("provisional");
  });

  test("the chart's marks", () => {
    const P = R.P;
    const ind = series(R, "inductor|elastic_gpu");
    const surge = ind.events.find((e) => e.type === "surge")!;
    expect(markText(surge, P, false, false)).toMatch(
      /^Nov 18: last 2 weekdays \d+\.\d\d vs \d+\.\d\d \(\+1\.54 > 1\.47\)$/
    );
    const f = series(R, "functorch|elastic_gpu");
    const open = f.events.find((e) => e.type === "open")!;
    expect(markText(open, P, false, false)).toBe("opened Nov 25");
    expect(markText(open, P, true, true)).toBe("would open Nov 25 · what-if");
    const clu = series(R, "clustered|elastic_cpu");
    const replaced = clu.events.find((e) => e.type === "surge_close")!;
    expect(markText(replaced, P, false, false)).toBe(
      "Nov 19: replaced by the sustained Issue"
    );
  });
});

describe("pickers", () => {
  test("owners: Issues first (eligible only), then tracked, then under the cutoff, then unattributed", () => {
    const sections = ownerSections(R);
    expect(sections.map((s) => s.heading)).toEqual([
      "Has Issues (4)",
      expect.stringMatching(/^Tracked \(\d+\)$/),
      expect.stringMatching(/^Would breach if tracked individually \(\d+\)$/),
      expect.stringMatching(/^Under the 0\.50 h cutoff \(\d+\)$/),
      "Unattributed, never alerted (2)",
    ]);
    expect(sections[4].items.map((i) => i.id).sort()).toEqual([
      "unattributed:no_owner",
      "unattributed:no_test_reports",
    ]);
    const issues = sections[0].items;
    expect(issues.map((i) => i.label)).toEqual([
      "clustered long tail",
      "inductor",
      "functorch",
      "nn",
    ]);
    expect(issues[0]).toMatchObject({ sustained: 1, surge: 1 });
    expect(issues[2]).toMatchObject({ sustained: 1, surge: 0 });
    // Owners under the cutoff are never counted as Issues.
    const would = sections[2].items;
    expect(would.map((i) => i.id)).toContain("meta tensors");
    expect(would.every((i) => i.sustained === undefined)).toBe(true);
    // Every owner with a series is listed once.
    const listed = sections.flatMap((s) => s.items.map((i) => i.id));
    const owners = new Set(R.series.map((s) => s.name));
    expect(new Set(listed)).toEqual(owners);
    expect(listed.length).toBe(owners.size);
  });

  test("groups: the owner's groups by baseline, with their Issues", () => {
    const sections = groupSections(R, "functorch");
    expect(sections).toHaveLength(1);
    expect(sections[0].heading).toBeNull();
    const items = sections[0].items;
    expect(items.map((i) => i.id)).toContain("functorch|elastic_gpu");
    const gpu = items.find((i) => i.id === "functorch|elastic_gpu")!;
    expect(gpu).toMatchObject({ label: "elastic GPU", detail: "B 1.10" });
    expect(gpu.sustained).toBe(1);
    for (let k = 1; k < items.length; k++)
      expect(Number(items[k - 1].detail!.slice(2))).toBeGreaterThanOrEqual(
        Number(items[k].detail!.slice(2))
      );
  });
});

describe("status tags", () => {
  test("the clustered series sums its owners and routes to Dev Infra", () => {
    const clu = series(R, "clustered|elastic_cpu");
    const n = clusterMembers(prep, R, clu.g);
    expect(n).toBeGreaterThan(0);
    expect(n).toBeLessThanOrEqual(R.untracked.size);
    expect(statusTags(clu, n)).toEqual([
      `sum of ${n} owners · routes to Dev Infra`,
    ]);
  });

  test("an owner under the cutoff is for inspection", () => {
    expect(statusTags(series(R, "meta tensors|elastic_cpu"), 0)).toEqual([
      "under the cutoff · would breach if tracked individually",
    ]);
    expect(statusTags(series(R, "functorch|elastic_gpu"), 0)).toEqual([]);
  });

  test("an unattributed owner is shown, never alerted", () => {
    const u = series(R, "unattributed:no_test_reports|elastic_cpu");
    expect(statusTags(u, 0)).toEqual(["unattributed · never alerted"]);
    expect(surgeStatus(u, true)).toBe("Unattributed: never alerted");
  });

  test("an eligible series from a zero baseline says the floor is its rise", () => {
    const zero = "baseline 0 · the floor is its allowed rise";
    const f = series(R, "functorch|elastic_gpu");
    expect(statusTags({ ...f, B: 0 }, 0)).toEqual([zero]);
    const clu = series(R, "clustered|elastic_cpu");
    expect(statusTags({ ...clu, B: 0 }, 3)).toContain(zero);
    const meta = series(R, "meta tensors|elastic_cpu");
    expect(statusTags({ ...meta, B: 0 }, 0)).not.toContain(zero);
  });

  test("a fixed group is not alerted by default", () => {
    const f = series(R, "functorch|elastic_gpu");
    expect(statusTags({ ...f, g: { ...f.g, bucket: "fixed" } }, 0)).toEqual([
      "fixed: not alerted by default",
    ]);
  });
});

describe("breakdowns", () => {
  test("only finer grains than the one tracked", () => {
    expect(breakdownChoices("capacity")).toEqual(["none", "machine", "runner"]);
    expect(breakdownChoices("machine")).toEqual(["none", "runner"]);
    expect(breakdownChoices("runner")).toEqual(["none"]);
    expect(effectiveBreakdown("machine", "machine")).toBe("none");
    expect(effectiveBreakdown("capacity", "machine")).toBe("machine");
  });
});

describe("what-ifs", () => {
  const f = series(R, "functorch|elastic_gpu");
  const base = {
    grain: "capacity" as const,
    group: "elastic_gpu",
    owner: "functorch",
    start: "2026-12-01",
  };

  test("say their shape, size and day", () => {
    expect(whatIfText({ ...base, kind: "step", pct: 0.4 }, prep, f)).toBe(
      "+40% from Dec 1"
    );
    expect(
      whatIfText(
        { ...base, kind: "ramp", pct: 0.3, start: "2026-11-24", rampDays: 28 },
        prep,
        f
      )
    ).toBe("+30% ramp over 28 days from Nov 24");
    expect(whatIfText({ ...base, kind: "spike", pct: 1 }, prep, f)).toBe(
      "+100% spike on Dec 1"
    );
  });

  test("name their series when it isn't the one shown", () => {
    const ind = series(R, "inductor|elastic_gpu");
    expect(whatIfText({ ...base, kind: "step", pct: 0.4 }, prep, ind)).toBe(
      "+40% from Dec 1 · functorch · elastic GPU"
    );
    const clu = series(R, "clustered|elastic_cpu");
    expect(
      whatIfText(
        {
          ...base,
          group: "elastic_cpu",
          owner: "*untracked",
          kind: "step",
          pct: 0.4,
        },
        prep,
        clu
      )
    ).toBe("+40% from Dec 1");
  });

  test("Try it: a jump for surge, a ramp with synthetic weeks for sustained", () => {
    const jump = tryWhatIf(R, f, "surge", {
      pct: 0.4,
      day: "2026-12-01",
      rampDays: 28,
    });
    expect(jump).toEqual({
      injections: [{ ...base, kind: "step", pct: 0.4 }],
      hz: 0,
    });
    const ramp = tryWhatIf(R, f, "sustained", {
      pct: 0.3,
      day: "2026-11-24",
      rampDays: 28,
    });
    expect(ramp.injections).toEqual([
      { ...base, kind: "ramp", pct: 0.3, start: "2026-11-24", rampDays: 28 },
    ]);
    // Through 12-26 (11-24 + 27 days + a 5-day window) from 12-04: 4 weeks.
    expect(ramp.hz).toBe(4);
    expect(rampWeeks(R, "2026-11-24", 28)).toBe(4);
    expect(rampWeeks(R, "2026-11-16", 2)).toBe(1);
    // The clustered series' what-if is on every owner under the cutoff.
    const clu = series(R, "clustered|elastic_cpu");
    expect(
      tryWhatIf(R, clu, "surge", { pct: 0.4, day: "2026-12-01", rampDays: 28 })
        .injections[0].owner
    ).toBe("*untracked");
  });

  test("Try it starts on an evaluated observed day", () => {
    const days = tryDays(R);
    expect([days[0], days[days.length - 1]]).toEqual([
      "2026-11-16",
      "2026-12-04",
    ]);
    expect(tryDay(days, "2026-12-01", 4)).toBe("2026-12-01");
    expect(tryDay(days, "2027-01-04", 4)).toBe("2026-12-01");
  });

  test("synthetic days say how they are made", () => {
    expect(syntheticNote(R)).toBeNull();
    expect(syntheticNote(replay({ hz: 2 }))).toBe(
      "Days after Dec 4 are synthetic: each repeats the latest observed day on the same weekday."
    );
  });
});
