// Job names precede workflow files: pull and trunk contain many backends.
// Never infer a backend from hardware, runner labels, or shared test paths.
export const BACKENDS = [
  ["QNN", /\bqnn\b/],
  ["XNNPACK", /\bxnnpack\b/],
  ["Vulkan", /\bvulkan\b/],
  ["TOSA", /\btosa\b/],
  ["Ethos-U", /\bethos-?u(?:55|65|85)?\b/],
  ["VKML", /\b(?:vkml|vgf)\b/],
  ["CUDA", /\bcuda\b/],
  ["MLX", /\bmlx\b/],
  ["OpenVINO", /\bopenvino\b/],
  ["Core ML", /\bcore-?ml\b/],
  ["Metal", /\bmetal\b/],
  ["WebGPU", /\bwebgpu\b/],
  ["Cortex-M", /\bcortex-m(?:0plus|[0-9]+)?\b/],
  ["NXP", /\bnxp\b/],
  ["CPU", /^(?:unit)?test-cpu\b|\bcpu-fp32\b/],
  ["ROCm", /\brocm\b/],
  ["Cadence", /\bcadence\b/],
  ["Core AI", /\bcore-?ai\b/],
  ["RISC-V", /\brisc-?v(?:64)?\b/],
  ["MediaTek", /\bmediatek\b/],
  ["Arm", /\btest-arm\b/],
] as const;

export type Backend = (typeof BACKENDS)[number][0] | "Unclassified";
export const BACKEND_NAMES = BACKENDS.map(([name]) => name);
export const EXECUTORCH_REPO = "pytorch/executorch";
export const BACKEND_DRILL_LIMIT = 15;

export function classifyBackend(name: string, workflow: string): Backend {
  for (const part of [...name.split(" / ").reverse(), workflow]) {
    const text = part
      .toLowerCase()
      .replace(/[ _]+/g, "-")
      .replace(/\bbare-metal\b/g, "");
    const matches = BACKENDS.filter(
      ([label, pattern]) => label !== "Arm" && pattern.test(text)
    );
    if (matches.length > 0)
      return matches.length === 1 ? matches[0][0] : "Unclassified";
  }
  // Generic Arm suites only if there isn't a more specific backend elsewhere.
  return /\btest[-_]arm\b/i.test(name) ? "Arm" : "Unclassified";
}

export interface BackendJob {
  id: string;
  run_id: string;
  name: string;
  workflow: string;
  runner_ms: number;
}

export interface BackendGroup {
  day: string;
  backend: Backend;
  // [runner label, milliseconds]; all jobs, not just the drill sample.
  labels: [string, number][];
  count: number;
  jobs: BackendJob[];
}

export interface BackendCost {
  days: string[];
  groups: BackendGroup[];
  limited: boolean;
}

export const byRunnerTime = (a: BackendJob, b: BackendJob) =>
  b.runner_ms - a.runner_ms || a.id.localeCompare(b.id);

export function backendTrend(
  groups: BackendGroup[],
  price?: (_label: string, _day: string) => number | null
) {
  const totals = new Map<Backend, number>();
  const byDay = new Map<string, Map<Backend, number>>();
  let unpricedHours = 0;
  for (const { day, backend, labels } of groups) {
    const cells = byDay.get(day) ?? new Map<Backend, number>();
    byDay.set(day, cells);
    for (const [label, ms] of labels) {
      const hours = ms / 3_600_000;
      const rate = price ? price(label, day) : 1;
      if (rate === null) {
        unpricedHours += hours;
        continue;
      }
      const amount = hours * rate;
      cells.set(backend, (cells.get(backend) ?? 0) + amount);
      totals.set(backend, (totals.get(backend) ?? 0) + amount);
    }
  }
  return {
    ranked: [...totals].sort(([a, x], [b, y]) => y - x || a.localeCompare(b)),
    byDay,
    unpricedHours,
  };
}
