import { GET } from "app/api/tests/cost/backends/route";
import {
  BACKEND_JOB_LIMIT,
  groupBackendJobs,
} from "lib/api/tests/cost/backends";
import { costBackendsUrl } from "lib/api/tests/cost/contracts";
import { CostBackendsSchema } from "lib/api/tests/cost/types";
import { CI_WORKLOAD_HEAVY } from "lib/api/tests/database";
import * as clickhouse from "lib/clickhouse";
import {
  BACKEND_DRILL_LIMIT,
  backendTrend,
  classifyBackend,
  EXECUTORCH_REPO,
} from "lib/tests/cost/backend";

jest.mock("lib/api/auth", () => ({
  requireGithubWriteAccess: (handler: unknown) => handler,
}));

const job = (id: number, name: string, run = "10", runnerMs = 3600000) => ({
  job_id: String(id),
  workflow_run_id: run,
  name,
  day: "2026-12-06",
  label: "linux",
  runner_ms: String(runnerMs),
});

const paths = new Map([
  ["10", ".github/workflows/pull.yml"],
  ["20", ".github/workflows/cuda-windows.yml@refs/heads/main"],
]);

test.each([
  [
    "test-llama-runner-qnn-linux (fp32, qnn_8a8w, qnn) / linux-job",
    "pull",
    "QNN",
  ],
  [
    "test-arm-backend-no-driver (test_pytest_ops_tosa) / linux-job",
    "pull",
    "TOSA",
  ],
  [
    "test-arm-backend (test_pytest_models_ethos_u85) / linux-job",
    "trunk",
    "Ethos-U",
  ],
  ["test-arm-backend-vkml (test_ootb_tests_vgf) / linux-job", "pull", "VKML"],
  ["test-arm-cortex-m-size-test (bare_metal) / linux-job", "pull", "Cortex-M"],
  ["test-mlx-packed-int4-metal4", "mlx", "MLX"],
  ["test-metal-backend-modules", "metal", "Metal"],
  ["test-openvino-linux / linux-job", "pull", "OpenVINO"],
  ["test-coreml-bc-macos (macos-m2-stable) / macos-job", "pull", "Core ML"],
  ["test-vulkan-xnnpack", "pull", "Unclassified"],
  ["lint / linux-job", "pull", "Unclassified"],
  ["build / linux-job", "cuda-windows", "CUDA"],
])("classifies %s in %s as %s", (name, workflow, wanted) => {
  expect(classifyBackend(name, workflow)).toBe(wanted);
});

test("scopes by workflow file, preserves ambiguous jobs, and does not cap totals with the drill list", () => {
  const rows = [
    ...Array.from({ length: 20 }, (_, i) =>
      job(i + 1, "test-xnnpack", "10", (i + 1) * 3600000)
    ),
    job(21, "test-qnn"),
    job(22, "build", "20"),
    job(23, "lint", "30"),
  ];
  const groups = groupBackendJobs(rows, paths, []);
  const trend = backendTrend(groups);
  expect(trend.ranked).toEqual([
    ["XNNPACK", 210],
    ["CUDA", 1],
    ["QNN", 1],
    ["Unclassified", 1],
  ]);
  const xnnpack = groups.find((g) => g.backend === "XNNPACK")!;
  expect(xnnpack.count).toBe(20);
  expect(xnnpack.jobs).toHaveLength(BACKEND_DRILL_LIMIT);
  expect(xnnpack.jobs.map((j) => j.id)).toEqual(
    Array.from({ length: BACKEND_DRILL_LIMIT }, (_, i) => String(20 - i))
  );
  expect(trend.byDay.has("2026-12-05")).toBe(false);
  expect(
    groupBackendJobs(rows, paths, ["cuda-windows"]).map((g) => g.backend)
  ).toEqual(["CUDA"]);
});

test("prices only jobs with rates and does not display unpriced backend money as zero", () => {
  const groups = groupBackendJobs(
    [job(1, "test-qnn"), { ...job(2, "test-mlx"), label: "mac" }],
    paths,
    []
  );
  const rate = jest.fn((label) => (label === "linux" ? 2.5 : null));
  const trend = backendTrend(groups, rate);
  expect(rate).toHaveBeenCalledWith("linux", "2026-12-06");
  expect(trend.ranked).toEqual([["QNN", 2.5]]);
  expect(trend.unpricedHours).toBe(1);
  expect(trend.byDay.get("2026-12-06")?.has("MLX")).toBe(false);
});

const request = (repo = EXECUTORCH_REPO) =>
  new Request(`http://localhost${costBackendsUrl(repo, [], "3d")}`);

beforeEach(() =>
  jest.useFakeTimers().setSystemTime(new Date("2026-12-07T12:00:00Z"))
);
afterEach(() => {
  jest.useRealTimers();
  jest.restoreAllMocks();
});

test("returns the job's actual ID and a complete UTC day range through yesterday", async () => {
  const query = jest
    .spyOn(clickhouse, "queryClickhouse")
    .mockResolvedValueOnce([job(1, "test-qnn")])
    .mockResolvedValueOnce([
      { workflow_run_id: "10", path: ".github/workflows/pull.yml" },
    ]);
  const response = await GET(request());
  expect(response.status).toBe(200);
  expect(response.headers.get("cache-control")).toContain("private");
  const answer = CostBackendsSchema.parse(await response.json());
  expect(answer.days).toEqual(["2026-12-04", "2026-12-05", "2026-12-06"]);
  expect(answer.groups[0].jobs[0]).toMatchObject({
    id: "1",
    run_id: "10",
    workflow: "pull",
  });
  expect(query.mock.calls[0].slice(1)).toEqual([
    { repo: EXECUTORCH_REPO, from: "2026-12-04", until: "2026-12-07" },
    "tests_cost_backend_jobs",
    false,
    CI_WORKLOAD_HEAVY,
  ]);
  expect(query.mock.calls[1][1]).toEqual({ ids: ["10"] });
});

test("rejects unsupported repos before querying and refuses to chart a truncated result", async () => {
  const query = jest
    .spyOn(clickhouse, "queryClickhouse")
    .mockResolvedValue(Array(BACKEND_JOB_LIMIT + 1).fill(job(1, "build")));
  expect((await GET(request("pytorch/pytorch"))).status).toBe(400);
  expect(query).not.toHaveBeenCalled();
  const response = await GET(request());
  expect(await response.json()).toMatchObject({ limited: true, groups: [] });
  expect(query).toHaveBeenCalledTimes(1);
});
