const SHARED_CI = "Shared CI";
const UNCLASSIFIED = "Unclassified";

const EXECUTORCH_RULES = [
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
  // This job sets up Samsung's AI Lite Core SDK and installs the ENN backend.
  ["Samsung ENN", /\btest-samsung-models-linux\b/],
  // Explicit portable-kernel rows in the model-test matrices, not generic CPU jobs.
  ["Portable", /\btest-models-[a-z0-9-]+\(-?[^,]+,-*portable\b/],
] as const;

// Repos opt in by supplying attribution rules, not a separate HUD view.
export const BACKEND_RULES = {
  "pytorch/executorch": {
    matches: EXECUTORCH_RULES,
    shared:
      /(?:^| \/ )(?:resolve\b|package-golden-artifacts\b|delete-.*artifacts?\b|ci run decision\b|get changed files\b|unittest-release\b|build-frameworks-ios\b|upload-frameworks-ios\b)/,
    // These named matrix rows run TOSA in an otherwise Ethos-U family.
    override: [
      "TOSA",
      /\btest-arm-backend-ethos-u\s*\(test-(?:ootb-tests|smaller-stories-llama)-tosa\)/,
    ],
  },
} as const;

export type BackendRepo = keyof typeof BACKEND_RULES;
export const BACKEND_REPOS = Object.keys(BACKEND_RULES) as BackendRepo[];
export function hasBackendBreakdown(
  repo: string | undefined
): repo is BackendRepo {
  return repo !== undefined && Object.hasOwn(BACKEND_RULES, repo);
}

export const BACKEND_NAMES = [
  ...EXECUTORCH_RULES.map(([name]) => name),
  SHARED_CI,
  UNCLASSIFIED,
];
export type Backend = (typeof BACKEND_NAMES)[number];
export interface BackendTotals {
  runner_ms: number;
  count: number;
  timeout_count: number;
  timeout_ms: number;
}

export interface BackendVariant extends BackendTotals {
  name: string;
}

export interface BackendFamily extends BackendVariant {
  variants: BackendVariant[];
}

export interface BackendGroup {
  day: string;
  backend: Backend;
  runner_ms: number;
  count: number;
  families: BackendFamily[];
}

export interface BackendCost {
  days: string[];
  groups: BackendGroup[];
}
