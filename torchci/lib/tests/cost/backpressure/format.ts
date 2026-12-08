// How the backpressure page says its numbers and names: h/commit to two
// decimals, shares as percents, owners and groups as the cost page names
// them, and day ranges in the cost page's style ("Nov 9 – 15").
import type { Day } from "lib/api/tests/cost/contracts";
import type { TrendSplit } from "lib/api/tests/cost/windows";
import { CLUSTER } from "lib/tests/cost/backpressure/engine";
import type {
  Bucket,
  Group,
  SeriesResult,
} from "lib/tests/cost/backpressure/types";
import { ownerLabel } from "lib/tests/cost/runnerHours";
import { dayLabel, rangeText } from "lib/tests/cost/select";

export const BUCKET_NAMES: Record<Bucket, string> = {
  elastic_cpu: "elastic CPU",
  elastic_gpu: "elastic GPU",
  fixed: "fixed",
};

// The hours' split as the page names it: "split by test-time share", and
// as a key or a column ("Test-time share"), and what it is to the page.
export const SPLIT_NAMES: Record<TrendSplit, string> = {
  occupancy: "occupancy",
  test_ratio: "test-time share",
};
export const SPLIT_LABELS: Record<TrendSplit, string> = {
  occupancy: "Occupancy",
  test_ratio: "Test-time share",
};
export const SPLIT_ROLES: Record<TrendSplit, string> = {
  occupancy: "today's split",
  test_ratio: "comparison",
};

// h/commit: "1.38"; a dash where there is no value.
export const perCommit = (v: number | undefined): string =>
  v === undefined || !Number.isFinite(v) ? "–" : v.toFixed(2);

const MAX_DECIMALS = 6;

// The decimals that tell a from b: two, or as many more as it takes (up
// to six); two for equal or missing figures.
export function decimalsApart(
  a: number | undefined,
  b: number | undefined
): number {
  if (
    a === undefined ||
    b === undefined ||
    !Number.isFinite(a) ||
    !Number.isFinite(b) ||
    a === b
  )
    return 2;
  for (let d = 2; d < MAX_DECIMALS; d++)
    if (a.toFixed(d) !== b.toFixed(d)) return d;
  return MAX_DECIMALS;
}

// h/commit to d decimals; a dash where there is no value.
export const perCommitTo = (v: number | undefined, d: number): string =>
  v === undefined || !Number.isFinite(v) ? "–" : v.toFixed(d);

// Two h/commit figures compared ("1.38 > 1.37"): two decimals, or as many
// more as it takes to tell them apart, so a breach never reads "1.22 >
// 1.22".
export function compareText(
  a: number | undefined,
  b: number | undefined
): [string, string] {
  const d = decimalsApart(a, b);
  return [perCommitTo(a, d), perCommitTo(b, d)];
}

// A rise compared with its margin: "+1.54 > 1.47".
export function riseText(
  rise: number | undefined,
  margin: number | undefined
): string {
  const [r, m] = compareText(rise, margin);
  return `${rise !== undefined && rise >= 0 ? "+" : ""}${r} > ${m}`;
}

// A share: "25%", "12.5%".
export const pctText = (f: number): string =>
  `${Number((f * 100).toFixed(1))}%`;

export const ownerName = (name: string): string =>
  name === CLUSTER ? "clustered long tail" : ownerLabel(name);

// A group as the cost page names it: the bucket, the machine (a CPU
// machine with its OS, "Linux x86_64 avx512"; an accelerator by its short
// name, "L4") or the runner label.
export function groupName(g: Group): string {
  if (g.grain === "capacity") return BUCKET_NAMES[g.bucket];
  if (g.grain === "machine")
    return / CPU$/.test(g.family)
      ? `${g.family.replace(/ CPU$/, "")} ${g.short}`
      : g.short;
  return g.name;
}

export const seriesName = (rec: Pick<SeriesResult, "name" | "g">): string =>
  `${ownerName(rec.name)} · ${groupName(rec.g)}`;

// "Nov 9 – 15, 2026": a range with its year.
export function rangeWithYear(from: Day, to: Day): string {
  return `${rangeText({ from, to })}, ${to.slice(0, 4)}`;
}

export { dayLabel, rangeText };
