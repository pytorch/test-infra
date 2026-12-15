// Metric, freshness, and section definitions for /metrics.

import { MetricUnit } from "lib/ciMetrics/format";
import { MetricsRange } from "lib/ciMetrics/range";
import { nearOf } from "lib/ciMetrics/scale";
import { Stat } from "lib/ciMetrics/stats";

export interface MetricDef {
  title: string;
  unit: MetricUnit;
  // Value >= limit is red; null means no limit.
  limit?: (_range: MetricsRange, _stat: Stat) => number | null;
  // Custom yellow threshold; defaults to three quarters of the limit.
  warn?: number;
  // Bucket values come from bucket events; buckets with < 3 are not drawn.
  perBucket?: boolean;
  // Event noun for readouts (e.g. "merges").
  of?: string;
  followsPercentile?: boolean;
  // Newest buckets wait for jobs to finish and are veiled.
  fills?: boolean;
  tip: string;
}

const HOURS = 3600;

export const METRICS = {
  commits_chart: {
    title: "Commits red on main",
    unit: "count",
    fills: true,
    tip: "Push head commits on pytorch/pytorch main (Lint, pull, trunk, linux-aarch64, docs-build). Stacked bars show each bucket: pending (job in flight), else red (a job failed, timed out, was cancelled, or stalled >36h on all attempts), flaky (on some), or green. The corner figure is the total.",
  },
  commits: {
    title: "# commits",
    unit: "count",
    tip: "Individual commits pushed to pytorch/pytorch main, counting every commit in multi-commit pushes (grouped by each push's head commit time). The corner figure is the range total, and each bar counts one time bucket.",
  },
  reverts: {
    title: "# reverts",
    unit: "count",
    limit: (range) => (10 * range.days) / 7,
    tip: 'Pushes to pytorch/pytorch main whose head commit message starts with "Revert " or "Back out" (case-sensitive). The corner figure is the range total, coloured against a 10-per-week limit scaled to the range; each bar counts one bucket.',
  },
  red: {
    title: "% commits red on main (broken trunk)",
    unit: "pct",
    limit: () => 20,
    perBucket: true,
    of: "finished commits",
    fills: true,
    tip: "Finished pytorch/pytorch main head commits (Lint, pull, trunk, linux-aarch64, docs-build) that had a failure, timeout, or cancellation on a job's latest attempt. The corner figure is the overall share; the line plots buckets (3+ commits) with a rolling trend. The limit is 20%.",
  },
  flaky: {
    title: "% commits red on main (flaky)",
    unit: "pct",
    limit: () => 20,
    perBucket: true,
    of: "finished commits",
    fills: true,
    tip: "Finished pytorch/pytorch main head commits (Lint, pull, trunk, linux-aarch64, docs-build) that had a failure, timeout, or cancellation only on earlier attempts. The corner figure is the overall share; the line plots buckets (3+ commits) with a rolling trend. The limit is 20%.",
  },
  lag: {
    title: "viable/strict lag",
    unit: "h",
    limit: () => 6,
    warn: 4,
    followsPercentile: true,
    tip: "Commit-time gap in pytorch/pytorch between the latest commits pushed to main and viable/strict. The corner figure is the current lag; the line plots each bucket's selected statistic of 10-minute samples with a rolling trend, and the caption shows it over the range. The limit is 6 hours.",
  },
  landing: {
    title: "PR landing time",
    unit: "h",
    limit: () => 24,
    warn: 12,
    of: "merges",
    followsPercentile: true,
    tip: 'Time from each landing\'s first pytorchmergebot "Merge started" comment to landing on pytorch/pytorch main in the range (under 1 week; reverted and re-landed PRs count each time). The corner figure shows the selected statistic; the line plots each bucket by landing time with a rolling trend. The limit is 1 day.',
  },
  fm_fail: {
    title: "% force merges due to failed PR checks",
    unit: "pct",
    limit: () => 10,
    warn: 5,
    perBucket: true,
    of: "merges",
    // Merges are bucketed by request time once landed: forced merges land in
    // minutes while normal ones wait hours, biasing the newest hours upward.
    fills: true,
    tip: "Share of successful pytorch/pytorch merges (PRs with a pytorchbot/pytorchmergebot merge comment in the range) forced via -f with failed checks or -i with ignored checks. The corner figure is the overall share; the line plots buckets with a rolling trend. The limit is 10%.",
  },
  fm_imp: {
    title: "% force merges due to impatience",
    unit: "pct",
    limit: () => 10,
    warn: 5,
    perBucket: true,
    of: "merges",
    fills: true,
    tip: "Share of successful pytorch/pytorch merges (PRs with a pytorchbot/pytorchmergebot merge comment in the range) forced via -f with pending checks and none failed or ignored. The corner figure is the overall share; the line plots buckets with a rolling trend. The limit is 10%.",
  },
  retry: {
    title: "Merge retry rate",
    unit: "pct",
    limit: () => 50,
    warn: 35,
    perBucket: true,
    of: "merges",
    tip: 'Among pytorch/pytorch main landings in the range (excluding pytorchupdatebot PRs) with their own pytorchmergebot "Merge started" comment, the share with >1; reverted and re-landed PRs count each time. The corner figure is the overall share; the line plots buckets (3+ landings) with a rolling trend. The limit is 50%.',
  },
  disabled: {
    title: "# disabled tests",
    unit: "count",
    tip: "Distinct pytorch/pytorch tests disabled by open issues, recorded per UTC day. The corner figure is the latest count; the step line plots the newest daily total at each bucket's end on a zoomed axis (caption tallies added and removed tests).",
  },
  lf: {
    title: "Linux Foundation rollover",
    unit: "pct",
    fills: true,
    tip: "Share of completed jobs (all repositories) on Linux Foundation (lf./lf-) runners, for normalized job names using them in the range (counted per runner label, excluding self-hosted, .canary, c., c-, lf.c.). The corner figure is the overall share; the line plots each bucket.",
  },
  ttrs: {
    title: "Time to Red Signal",
    unit: "min",
    limit: (_range, stat) => (stat === "p90" ? 50 : null),
    of: "first failures",
    followsPercentile: true,
    fills: true,
    tip: "Start-to-failure runtime of the first failing Test step per first-attempt pull run on pytorch/pytorch PRs against main, merged or not (excluding lintrunner and unstable jobs). Each dot is one failure; the corner figure and solid line show the selected statistic. At p90 only, a dashed line marks the 50-minute limit.",
  },
  tts_pull: {
    title: "pull TTS",
    unit: "s",
    limit: () => 2 * HOURS,
    warn: 1.5 * HOURS,
    of: "runs",
    followsPercentile: true,
    fills: true,
    tip: "Time from creation to last update for successful first-attempt pull runs in pytorch/pytorch. The corner figure shows the selected statistic over the range; the line plots each bucket (3+ runs) with a rolling trend. The limit is 2 hours.",
  },
  tts_trunk: {
    title: "trunk TTS",
    unit: "s",
    limit: () => 5 * HOURS,
    warn: 4 * HOURS,
    of: "runs",
    followsPercentile: true,
    fills: true,
    tip: "Time from creation to last update for successful first-attempt trunk runs in pytorch/pytorch. The corner figure shows the selected statistic over the range; the line plots each bucket (3+ runs) with a rolling trend. The limit is 5 hours.",
  },
  load: {
    title: "Workflow load",
    unit: "count",
    tip: "Start-to-completion hours on runners for finished jobs across all pytorch/pytorch workflows, split across the buckets they ran in and clipped to the range. The corner figure is the range total; stacked bars separate up to five workflows (5%+ of range hours) from other workflows, in hours or %.",
  },
  failed: {
    title: "Failed jobs on main",
    unit: "count",
    fills: true,
    tip: "Jobs on pytorch/pytorch main that failed, were cancelled, or timed out (excluding workflow_run and repository_dispatch), grouped by log-classifier capture. Bars count jobs created per bucket, combined in the top chart and scaled per classification row.",
  },
} satisfies Record<string, MetricDef>;

export type MetricId = keyof typeof METRICS;

export function metricBounds(
  id: MetricId,
  range: MetricsRange,
  stat: Stat
): { limit: number | null; warn: number | null } {
  const def: MetricDef = METRICS[id];
  const limit = def.limit ? def.limit(range, stat) : null;
  return { limit, warn: limit === null ? null : def.warn ?? nearOf(limit) };
}

export interface FreshnessDef {
  title: string;
  // What happened, after "Last ": "nightly push".
  what: string;
  limitSeconds: number | null;
  limitWords: string;
  tip: string;
}

export const FRESHNESS = {
  main: {
    title: "Last main push",
    what: "main push",
    limitSeconds: null,
    limitWords: "",
    tip: "Age of the latest push's head commit timestamp on pytorch/pytorch main. The corner figure shows that age; the area chart plots each bucket's longest gap between those timestamps (including earlier-started or ongoing waits), with no limit.",
  },
  nightly: {
    title: "Last nightly push",
    what: "nightly push",
    limitSeconds: 3 * 86400,
    limitWords: "3d",
    tip: "Age of the latest push's head commit timestamp on the pytorch/pytorch nightly branch. The corner figure shows that age, and the bar reaches its 3-day limit tick at 90% of the track.",
  },
  docker: {
    title: "Last docker build",
    what: "docker build",
    limitSeconds: 10 * 86400,
    limitWords: "10d",
    tip: "Age of the latest successful docker-builds run on a pytorch/pytorch main commit (from run creation, within 15 days). The corner figure shows that age (or >15d ago), and the bar reaches its 10-day limit tick at 90% of the track.",
  },
  docs: {
    title: "Last docs push",
    what: "docs push",
    limitSeconds: 3 * 86400,
    limitWords: "3d",
    tip: "Age from creation of the newest successful Python or C++ docs push job on a pytorch/pytorch main commit where both succeeded (started within 60 days). The corner figure shows that age (or >60d ago), and the bar reaches its 3-day limit tick at 90% of the track.",
  },
} satisfies Record<string, FreshnessDef>;

export const SCOPES = {
  repo: { words: "pytorch/pytorch", tip: "pytorch/pytorch alone." },
  orgs: {
    words: "pytorch + meta-pytorch orgs",
    tip: "Every repository of the pytorch and meta-pytorch orgs; the queue leaves out pytorch-canary.",
  },
} as const;

export const SECTIONS = {
  trunk: {
    title: "Trunk health",
    scope: "repo",
    tip: "How main is doing: what became of each commit, how often it had to be reverted, how far viable/strict trails it, what it takes to land a pull request, and how long since the nightly, docker and docs pushes.",
  },
  queue: {
    title: "Queue",
    scope: "orgs",
    tip: "Jobs waiting for machines. The queue and its two tables cover every repository of the pytorch and meta-pytorch orgs but pytorch-canary.",
  },
  signal: {
    title: "Time to signal",
    scope: "repo",
    tip: "How long CI takes to answer, by workflow and by job, and how many runs it was asked for. Time to Red Signal, the two TTS charts and the two job charts follow the page's Percentile.",
  },
  fail: {
    title: "Failures",
    scope: "repo",
    tip: "Why jobs on main failed, as the log classifier reads their logs.",
  },
} as const;

export type SectionId = keyof typeof SECTIONS;

// A job has queued once it has waited this long: the queue tables leave out
// a job's first five minutes (queued_jobs_by_label).
export const QUEUE_MIN_SECONDS = 300;
export const QUEUE_WARN_SECONDS = 3600;
export const QUEUE_BAD_SECONDS = 4 * 3600;
