// Runner label -> the hardware machine it shows under on the cost dashboard
// (GET /api/tests/cost machines and rows). The dashboard's machine is the
// test environment, so a GPU runner's CPU-only tests show under a CPU
// machine: for capacity the accelerator machine wins, else the machine with
// the most hours. A label without reports in the window gets a machine
// estimated from its name.
import type { CostMachine, RunnerHoursRow } from "lib/api/tests/cost/types";
import type { LabelMachine } from "lib/tests/cost/backpressure/types";

export interface MachinesInput {
  machines: readonly CostMachine[];
  rows: readonly Pick<RunnerHoursRow, "machine" | "label" | "runner_hours">[];
}

// First match wins.
const ESTIMATES: readonly (readonly [RegExp, string])[] = [
  [/-t4/, "Tesla T4"],
  [/-a10g/, "NVIDIA A10G"],
  [/-a100/, "NVIDIA A100"],
  [/-l4/, "NVIDIA L4"],
  [/-h100/, "NVIDIA H100 80GB HBM3"],
  [/mi350|gfx950/, "AMD Instinct MI350X VF"],
  [/rocm.*mi210/, "AMD Instinct MI210"],
  [/rocm.*mi300/, "AMD Instinct MI300X"],
  [/rx7900/, "AMD Radeon RX 7900"],
  [/s390x/, "s390x"],
  [/tpu/, "Google TPU v7x"],
  [/windows/, "Windows x86_64 avx512"],
  [/arm64\.m7g|arm64g3/, "Linux aarch64 sve256"],
  [/arm64\.m8g|arm64g4/, "Linux aarch64 sve128"],
  [/x86iamx|c7i/, "Linux x86_64 amx"],
  [/x86iavx2/, "Linux x86_64 avx2"],
  [/x86[ia]avx512|linux\.(2|4|12)xlarge/, "Linux x86_64 avx512"],
];

// [family, short] of the estimated machines, for when the dashboard's
// machines list lacks them (or isn't loaded).
const KNOWN: Readonly<Record<string, readonly [string, string]>> = {
  "Tesla T4": ["CUDA", "Tesla T4"],
  "NVIDIA A10G": ["CUDA", "A10G"],
  "NVIDIA A100": ["CUDA", "A100"],
  "NVIDIA L4": ["CUDA", "L4"],
  "NVIDIA H100 80GB HBM3": ["CUDA", "H100 80GB HBM3"],
  "AMD Instinct MI350X VF": ["ROCm", "MI350X VF"],
  "AMD Instinct MI210": ["ROCm", "MI210"],
  "AMD Instinct MI300X": ["ROCm", "MI300X"],
  "AMD Radeon RX 7900": ["ROCm", "RX 7900"],
  s390x: ["Linux CPU", "s390x"],
  "Google TPU v7x": ["TPU", "TPU v7x"],
  "Windows x86_64 avx512": ["Windows CPU", "x86_64 avx512"],
  "Linux aarch64 sve256": ["Linux CPU", "aarch64 sve256"],
  "Linux aarch64 sve128": ["Linux CPU", "aarch64 sve128"],
  "Linux x86_64 amx": ["Linux CPU", "x86_64 amx"],
  "Linux x86_64 avx2": ["Linux CPU", "x86_64 avx2"],
  "Linux x86_64 avx512": ["Linux CPU", "x86_64 avx512"],
};

export const isCpuFamily = (family: string): boolean => /CPU$/.test(family);

// The machine a label's name suggests; the label itself when nothing matches.
export function estimateMachine(label: string): string {
  return ESTIMATES.find(([re]) => re.test(label))?.[1] ?? label;
}

export function labelMachines(
  labels: readonly string[],
  input: MachinesInput | null
): Map<string, LabelMachine> {
  const listed = new Map(
    (input?.machines ?? []).map((m) => [m.machine, m] as const)
  );
  const familyOf = (m: string) =>
    listed.get(m)?.family ?? KNOWN[m]?.[0] ?? "Other";
  const shortOf = (m: string) => listed.get(m)?.short ?? KNOWN[m]?.[1] ?? m;
  // label -> machine -> hours, machines in first-seen order
  const hours = new Map<string, Map<string, number>>();
  for (const r of input?.rows ?? []) {
    if (!r.machine) continue;
    let byMachine = hours.get(r.label);
    if (!byMachine) hours.set(r.label, (byMachine = new Map()));
    byMachine.set(r.machine, (byMachine.get(r.machine) ?? 0) + r.runner_hours);
  }
  const out = new Map<string, LabelMachine>();
  for (const label of labels) {
    const byMachine = hours.get(label);
    if (byMachine) {
      const all = [...byMachine.keys()];
      const accelerators = all.filter((m) => !isCpuFamily(familyOf(m)));
      const pool = accelerators.length ? accelerators : all;
      // The most hours; a tie keeps the first seen.
      const pick = pool.reduce((a, b) =>
        byMachine.get(b)! > byMachine.get(a)! ? b : a
      );
      out.set(label, {
        machine: pick,
        family: familyOf(pick),
        short: shortOf(pick),
        machineSource: "environment",
      });
    } else {
      const m = estimateMachine(label);
      out.set(label, {
        machine: m,
        family: familyOf(m),
        short: shortOf(m),
        machineSource: "estimated",
      });
    }
  }
  return out;
}
