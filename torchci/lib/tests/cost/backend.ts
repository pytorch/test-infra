import type { CommitJob } from "lib/api/tests/commit/jobs/types";

export const EXECUTORCH_REPO = "pytorch/executorch";
export const BACKEND_DRILL_LIMIT = 8;
const RUNNER_DAY_MS = 86_400_000;

const RULES = [
  ["CUDA", /\bcuda\b/],
  ["MLX", /\bmlx\b/],
  ["OpenVINO", /\bopenvino\b/],
  ["Core ML", /\bcore-?ml\b|\btest-static-llama-ane\b/],
  ["Metal", /\bmetal\b/],
  ["QNN", /\bqnn\b/],
  ["XNNPACK", /\bxnnpack\b/],
  ["Vulkan", /\bvulkan\b/],
  ["TOSA", /\btosa\b/],
  ["Ethos-U", /\bethos-?u(?:55|65|85)?\b/],
  ["VKML", /\b(?:vkml|vgf)\b/],
  ["WebGPU", /\bwebgpu\b/],
  ["Cortex-M", /\bcortex-m(?:0plus|[0-9]+)?\b/],
  ["NXP", /\bnxp\b/],
  ["CPU", /\b(?:unit)?test-cpu\b/],
  ["ROCm", /\brocm\b/],
  ["Cadence", /\bcadence\b/],
  ["Core AI", /\bcore-?ai\b/],
  ["RISC-V", /\brisc-?v(?:64)?\b/],
  ["MediaTek", /\bmediatek\b/],
] as const;

export type Backend = (typeof RULES)[number][0] | "Unclassified";
export const BACKEND_NAMES = [
  ...RULES.map(([name]) => name),
  "Unclassified",
] as const;

export function workflowKey(path: string | null | undefined): string {
  return (path ?? "")
    .split("@", 1)[0]
    .replace(/^.*\/|[.]ya?ml$/gi, "")
    .toLowerCase();
}

export function classifyBackend(name: string): Backend {
  const parts = name.toLowerCase().split(" / ");
  if (
    parts.some((part) =>
      /^(?:resolve\b|package-golden-artifacts\b|delete-.*artifacts?\b)/.test(
        part
      )
    )
  ) {
    return "Unclassified";
  }
  const job = parts
    .join(" ")
    .replace(/[ _]+/g, "-")
    .replace(/\bbare-metal\b/g, "");
  // This Arm matrix runs a TOSA test in the otherwise Ethos-U workflow.
  if (
    /\btest-arm-backend-ethos-u\s*\(test-ootb-tests-tosa\)/.test(
      parts.join(" ").replaceAll("_", "-")
    )
  )
    return "TOSA";
  const matches = RULES.filter(([, pattern]) => pattern.test(job));
  return matches.length === 1 ? matches[0][0] : "Unclassified";
}

export interface BackendJob {
  id: string;
  run_id: string;
  name: string;
  runner_ms: number;
}

export interface BackendGroup {
  day: string;
  backend: Backend;
  runner_ms: number;
  count: number;
  jobs: BackendJob[];
}

export interface BackendCost {
  days: string[];
  groups: BackendGroup[];
  limited: boolean;
}

const byTime = (a: BackendJob, b: BackendJob) =>
  b.runner_ms - a.runner_ms || a.id.localeCompare(b.id);

export function groupBackendJobs(
  jobs: (BackendJob & { day: string })[]
): BackendGroup[] {
  const groups = new Map<string, BackendGroup>();
  const seen = new Set<string>();
  for (const { day, ...job } of jobs) {
    if (seen.has(job.id)) continue;
    seen.add(job.id);
    const backend = classifyBackend(job.name);
    const key = `${day}:${backend}`;
    const group = groups.get(key) ?? {
      day,
      backend,
      runner_ms: 0,
      count: 0,
      jobs: [],
    };
    groups.set(key, group);
    group.count++;
    group.runner_ms += job.runner_ms;
    if (
      group.jobs.length < BACKEND_DRILL_LIMIT ||
      byTime(job, group.jobs[BACKEND_DRILL_LIMIT - 1]) < 0
    ) {
      group.jobs.push(job);
      group.jobs.sort(byTime);
      if (group.jobs.length > BACKEND_DRILL_LIMIT) group.jobs.pop();
    }
  }
  return [...groups.values()].sort(
    (a, b) => b.runner_ms - a.runner_ms || a.backend.localeCompare(b.backend)
  );
}

export function commitBackendGroups(jobs: CommitJob[]): BackendGroup[] {
  return groupBackendJobs(
    jobs.flatMap((job) => {
      if (
        job.status !== "completed" ||
        !job.conclusion ||
        job.conclusion === "skipped" ||
        !job.started_at ||
        !job.completed_at
      )
        return [];
      const start = Date.parse(job.started_at);
      const runner_ms = Date.parse(job.completed_at) - start;
      if (
        !(
          start >= Date.parse(job.created_at) &&
          runner_ms > 0 &&
          runner_ms <= RUNNER_DAY_MS
        )
      )
        return [];
      return [
        {
          id: job.id,
          run_id: job.workflow.run_id,
          name: job.name,
          runner_ms,
          day: "",
        },
      ];
    })
  );
}
