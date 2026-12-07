// The two hours splits compared: the same replay on the occupancy and the
// test-time share trends, as each split's counts (the alert history's:
// Issues opened by eligible series, and the eligible series) and one row
// per series that opens an Issue under either, each cell that split's
// Issues in words. Rows that differ come first. A series tracked under one
// split only (the cutoff applies to each split's own hours) reads "not
// tracked" under the other.
//
// With the both-must-agree replay (occupancy's, the test-time share as its
// pair: engine RunOptions.pair), a third column: its Issues, and where
// occupancy opens and it does not, the first check's reason. Pure.
import type { Day } from "lib/api/tests/cost/contracts";
import { TREND_SPLITS, type TrendSplit } from "lib/api/tests/cost/windows";
import {
  compareText,
  dayLabel,
  seriesName,
  SPLIT_NAMES,
} from "lib/tests/cost/backpressure/format";
import {
  isEligible,
  type PairGap,
  type Params,
  type RunResult,
  type SeriesResult,
  type SimEvent,
} from "lib/tests/cost/backpressure/types";
import { openingSplit } from "lib/tests/cost/backpressure/view";

// The split the page does not show.
export const otherSplit = (split: TrendSplit): TrendSplit =>
  TREND_SPLITS.find((s) => s !== split)!;

// Both must agree replays occupancy (its cohort, closes and numbers) with
// the test-time share as its pair.
export const BOTH_PRIMARY: TrendSplit = "occupancy";
export const BOTH_PAIR: TrendSplit = otherSplit(BOTH_PRIMARY);
export const BOTH_LABEL = "Both must agree";
export const BOTH_INFO =
  "Opens only when occupancy and test-time share are both over their own lines on the same check. Shown numbers are occupancy. Growth that only occupancy shows (for example setup time) never opens under this rule.";

export interface SplitCounts {
  sustained: number;
  surge: number;
  series: number; // eligible series
}

export const NOT_TRACKED = "not tracked";

export interface CompareCell {
  tracked: boolean; // an eligible series under this split
  text: string; // its Issues in words; "—" for none
  // Both must agree: why occupancy's Issues did not open under it.
  reason?: string;
}

export interface CompareRow {
  key: string;
  rec: SeriesResult; // as the first split that tracks it has it
  cells: Record<TrendSplit, CompareCell>;
  both: CompareCell | null; // null without the both replay
  differs: boolean; // between the columns
  only: TrendSplit | null; // tracked under this split only
  first: Day; // its first opening under any column
}

export interface SplitComparison {
  counts: Record<TrendSplit, SplitCounts>;
  rows: CompareRow[];
  // Eligible series under this split and not the other, with or without
  // Issues.
  trackedOnly: Record<TrendSplit, number>;
  // Both must agree: its counts, and the approvals it applied to neither
  // split (no test-time share value on the day); null without it.
  both: { counts: SplitCounts; notApplied: string[] } | null;
}

const OBSERVED = () => false;

export function splitCounts(R: RunResult): SplitCounts {
  return {
    sustained: openingSplit(R, "sustained", OBSERVED).all,
    surge: openingSplit(R, "surge", OBSERVED).all,
    series: R.series.filter((s) => isEligible(s.role)).length,
  };
}

const isOpening = (e: { type: string }) =>
  e.type === "open" || e.type === "surge";

// A series' Issues in words, in order, joined by " · ": "Sustained Nov
// 25", "Surge Nov 18 → Sustained Nov 19, closed Nov 24" (a surge Issue
// replaced by a sustained one); "—" for none.
export function openingsText(rec: Pick<SeriesResult, "events">): string {
  const items: string[] = [];
  let surge = -1; // the item whose surge Issue is open
  let sustained = -1; // ... whose sustained Issue is open
  for (const e of rec.events) {
    const day = dayLabel(e.day);
    if (e.type === "surge") surge = items.push(`Surge ${day}`) - 1;
    else if (e.type === "open") {
      if (surge >= 0) {
        items[surge] += ` → Sustained ${day}`;
        sustained = surge;
        surge = -1;
      } else sustained = items.push(`Sustained ${day}`) - 1;
    } else if (e.type === "close" && sustained >= 0) {
      items[sustained] += `, closed ${day}`;
      sustained = -1;
    } else if (e.type === "surge_close" && surge >= 0) {
      items[surge] += `, closed ${day}`;
      surge = -1;
    }
  }
  return items.length > 0 ? items.join(" · ") : "—";
}

// Why the paired answer had no value, in words: "test-time share missing
// Nov 12", "not in the test-time share answer".
export function gapText(gap: PairGap | undefined, split: TrendSplit): string {
  const name = SPLIT_NAMES[split];
  if (!gap || gap.kind === "absent") return `not in the ${name} answer`;
  const day = dayLabel(gap.day);
  const where = gap.baseline ? " in its baseline" : "";
  return gap.kind === "missing"
    ? `${name} missing ${day}${where}`
    : `${name} pushes differ on ${day}${where}`;
}

// The paired side of an unconfirmed run's first check, in words, with its
// day: "test-time share 1.21 vs its line 1.39 (Nov 25)", "test-time share
// rise +0.04 vs its line 0.25 (Nov 25)", "test-time share over its line on
// 1 of 3 checks (Nov 25)", "comparison unavailable (test-time share
// missing Nov 12) (Nov 25)".
export function unconfirmedText(
  e: Pick<SimEvent, "day" | "rule" | "pair">,
  P: Pick<Params, "n">,
  split: TrendSplit
): string {
  const name = SPLIT_NAMES[split];
  const p = e.pair;
  const day = ` (${dayLabel(e.day)})`;
  if (!p || p.ok === null)
    return `comparison unavailable (${gapText(p?.gap, split)})${day}`;
  if (e.rule === "surge") {
    const [r, m] = compareText(p.rise, p.T);
    const sign = p.rise !== undefined && p.rise >= 0 ? "+" : "";
    return `${name} rise ${sign}${r} vs its line ${m}${day}`;
  }
  if (p.v !== undefined && p.T !== undefined && p.v > p.T)
    return `${name} over its line on ${p.hits} of ${P.n} checks${day}`;
  const [v, T] = compareText(p.v, p.T);
  return `${name} ${v} vs its line ${T}${day}`;
}

// Why occupancy's Issues did not open under both must agree: for each
// opening it has and the both replay doesn't (same rule, same day), the
// first check of the unconfirmed run holding that day. Null when none.
export function notOpenedText(
  occupancy: Pick<SeriesResult, "events"> | undefined,
  both: Pick<SeriesResult, "events" | "P">,
  split: TrendSplit = BOTH_PAIR
): string | null {
  if (!occupancy) return null;
  const opened = new Set(
    both.events.filter(isOpening).map((e) => `${e.type}|${e.day}`)
  );
  const runs = new Set<SimEvent>();
  for (const e of occupancy.events) {
    if (!isOpening(e) || opened.has(`${e.type}|${e.day}`)) continue;
    const rule = e.type === "open" ? "sustained" : "surge";
    const run = both.events.find(
      (u) =>
        u.type === "unconfirmed" && u.rule === rule && u.checks?.includes(e.i)
    );
    if (run) runs.add(run);
  }
  if (runs.size === 0) return null;
  const parts = [...runs].map((u) => unconfirmedText(u, both.P, split));
  return `Not opened: ${parts.join("; ")}`;
}

export function compareSplits(
  runs: Record<TrendSplit, RunResult>,
  both: RunResult | null = null
): SplitComparison {
  const eligible = {} as Record<TrendSplit, Map<string, SeriesResult>>;
  for (const s of TREND_SPLITS)
    eligible[s] = new Map(
      runs[s].series.filter((r) => isEligible(r.role)).map((r) => [r.key, r])
    );
  const bothEligible = new Map(
    (both?.series ?? [])
      .filter((r) => isEligible(r.role))
      .map((r) => [r.key, r])
  );
  const keys = new Set<string>();
  for (const m of [...TREND_SPLITS.map((s) => eligible[s]), bothEligible])
    for (const r of m.values()) if (r.events.some(isOpening)) keys.add(r.key);
  const rows = [...keys].map((key): CompareRow => {
    const cells = {} as Record<TrendSplit, CompareCell>;
    for (const s of TREND_SPLITS) {
      const r = eligible[s].get(key);
      cells[s] = r
        ? { tracked: true, text: openingsText(r) }
        : { tracked: false, text: NOT_TRACKED };
    }
    const b = bothEligible.get(key);
    const reason = b && notOpenedText(eligible[BOTH_PRIMARY].get(key), b);
    const bothCell: CompareCell | null = !both
      ? null
      : b
      ? { tracked: true, text: openingsText(b), ...(reason ? { reason } : {}) }
      : { tracked: false, text: NOT_TRACKED };
    const tracking = TREND_SPLITS.filter((s) => eligible[s].has(key));
    const recs = [
      ...tracking.map((s) => eligible[s].get(key)!),
      ...(b ? [b] : []),
    ];
    const firsts = recs.flatMap((r) => r.events.find(isOpening)?.day ?? []);
    const texts = new Set([
      ...TREND_SPLITS.map((s) => cells[s].text),
      ...(bothCell ? [bothCell.text] : []),
    ]);
    return {
      key,
      rec: recs[0],
      cells,
      both: bothCell,
      differs: texts.size > 1,
      only: tracking.length === 1 ? tracking[0] : null,
      first: firsts.sort()[0],
    };
  });
  rows.sort(
    (x, y) =>
      Number(y.differs) - Number(x.differs) ||
      x.first.localeCompare(y.first) ||
      x.rec.name.localeCompare(y.rec.name) ||
      x.rec.g.id.localeCompare(y.rec.g.id)
  );
  const counts = {} as Record<TrendSplit, SplitCounts>;
  const trackedOnly = {} as Record<TrendSplit, number>;
  for (const s of TREND_SPLITS) {
    counts[s] = splitCounts(runs[s]);
    const other = eligible[otherSplit(s)];
    trackedOnly[s] = [...eligible[s].keys()].filter(
      (k) => !other.has(k)
    ).length;
  }
  const notApplied = [...bothEligible.values()].flatMap((r) =>
    (r.pair?.notApplied ?? []).map(
      (x) =>
        `${seriesName(r)} ${dayLabel(x.day)} (${gapText(x.gap, BOTH_PAIR)})`
    )
  );
  return {
    counts,
    rows,
    trackedOnly,
    both: both ? { counts: splitCounts(both), notApplied } : null,
  };
}

// One split's counts as the alert history says them: "3 sustained · 2
// surge Issues · 50 series".
export const countsText = (c: SplitCounts): string =>
  `${c.sustained} sustained · ${c.surge} surge Issues · ${c.series} series`;

// Both must agree's counts line, after its label.
export const bothCountsText = (c: SplitCounts): string =>
  `${countsText(c)} (occupancy's tracked owners)`;

// The note under the counts when both must agree reads differently from
// the test-time share alone and the two splits track different series (it
// sums the test-time share over occupancy's cohort); null otherwise.
export function bothNote(c: SplitComparison): string | null {
  if (!c.both || TREND_SPLITS.every((s) => c.trackedOnly[s] === 0)) return null;
  return c.rows.some(
    (r) => r.both !== null && r.both.text !== r.cells[BOTH_PAIR].text
  )
    ? "Both must agree uses occupancy's tracked owners and long tail, so it can differ from test-time share alone when the long tail differs."
    : null;
}

// The approvals both must agree applied to neither split; null for none.
export const notAppliedNote = (c: SplitComparison): string | null =>
  c.both && c.both.notApplied.length > 0
    ? `Approvals not applied under both must agree (no test-time share value that day): ${c.both.notApplied.join(
        ", "
      )}.`
    : null;

// The note under the table when the tracked series differ (the cutoff
// applies to each split's own hours): how many under each split only, and
// whether any of them is a row; null when they are the same.
export function trackedNote(c: SplitComparison): string | null {
  const parts = TREND_SPLITS.filter((s) => c.trackedOnly[s] > 0).map(
    (s) => `${c.trackedOnly[s]} under ${SPLIT_NAMES[s]} only`
  );
  if (parts.length === 0) return null;
  const why = "(the cutoff applies to each split's own hours)";
  return c.rows.some((r) => r.only !== null)
    ? `Series tracked under only one split are marked “${NOT_TRACKED}” under the other ${why}: ${parts.join(
        ", "
      )}.`
    : `Series tracked under only one split ${why}: ${parts.join(
        ", "
      )}, none with an Issue.`;
}
