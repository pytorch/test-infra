import { GET } from "app/api/tests/cost/backends/route";
import { BACKEND_JOB_LIMIT } from "lib/api/tests/cost/backends";
import { costBackendsUrl } from "lib/api/tests/cost/contracts";
import { CostBackendsSchema } from "lib/api/tests/cost/types";
import { CI_WORKLOAD_HEAVY } from "lib/api/tests/database";
import * as clickhouse from "lib/clickhouse";
import {
  BACKEND_DRILL_LIMIT,
  classifyBackend,
  commitBackendGroups,
  EXECUTORCH_REPO,
  groupBackendJobs,
} from "lib/tests/cost/backend";
import { commitJob } from "test/tests/timelineFixtures";

jest.mock("lib/api/auth", () => ({
  requireGithubWriteAccess: (handler: unknown) => handler,
}));

const job = (id: number, name: string, run = "10", runnerMs = 3600000) => ({
  job_id: String(id),
  workflow_run_id: run,
  name,
  day: "2026-12-06",
  runner_ms: String(runnerMs),
});

test.each([
  ["test-llama-runner-qnn-linux (fp32, qnn_8a8w, qnn) / linux-job", "QNN"],
  ["test-arm-backend-no-driver (test_pytest_ops_tosa) / linux-job", "TOSA"],
  ["test-arm-backend (test_pytest_models_ethos_u85) / linux-job", "Ethos-U"],
  ["test-arm-backend-ethos-u (test_ootb_tests_tosa) / linux-job", "TOSA"],
  ["test-arm-backend-vkml (test_ootb_tests_vgf) / linux-job", "VKML"],
  ["test-arm-cortex-m-size-test (bare_metal) / linux-job", "Cortex-M"],
  ["test-mlx-packed-int4-metal4", "MLX"],
  ["test-metal-backend-modules", "Metal"],
  ["test-openvino-linux / linux-job", "OpenVINO"],
  ["test-coreml-bc-macos (macos-m2-stable) / macos-job", "Core ML"],
  ["test-static-llama-ane / macos-job", "Core ML"],
  ["vulkan / test-xnnpack / linux-job", "Unclassified"],
  ["unittest (portable) / linux-job", "Unclassified"],
  ["unittest (xnnpack) / linux-job", "XNNPACK"],
  ["test-cuda / Resolve CI docker image / resolve", "Unclassified"],
  ["delete-cuda-artifact", "Unclassified"],
  ["test-cuda-build", "CUDA"],
])("classifies %s as %s", (name, wanted) =>
  expect(classifyBackend(name)).toBe(wanted)
);

test("totals are exact and distinct even when only the longest jobs fit", () => {
  const jobs = Array.from({ length: 20 }, (_, i) => ({
    id: String(i),
    run_id: "10",
    day: "2026-12-06",
    name: "test-xnnpack",
    runner_ms: i + 1,
  }));
  const [group] = groupBackendJobs([...jobs, jobs[0]]);
  expect(group).toMatchObject({
    count: 20,
    runner_ms: 210,
    backend: "XNNPACK",
  });
  expect(group.jobs).toHaveLength(BACKEND_DRILL_LIMIT);
  expect(group.jobs[0].id).toBe("19");
});

test("Tests uses completed jobs including reruns and failures, without test reports or queue time", () => {
  const original = commitJob("1", "test-qnn");
  const rerun = commitJob("2", "test-qnn", {
    conclusion: "failure",
    workflow: { ...original.workflow, run_attempt: 2 },
  });
  const groups = commitBackendGroups([
    original,
    original,
    rerun,
    commitJob("3", "test-cuda", { status: "in_progress", completed_at: null }),
    commitJob("4", "test-cuda", { conclusion: "skipped" }),
    commitJob("5", "test-cuda", { started_at: null }),
    commitJob("6", "test-cuda", { completed_at: original.created_at }),
  ]);
  expect(groups).toHaveLength(1);
  expect(groups[0]).toMatchObject({
    backend: "QNN",
    count: 2,
    runner_ms: 2 * 58 * 60 * 1000,
  });
});

const request = (workflows: string[] = []) =>
  new Request(`http://localhost${costBackendsUrl(workflows)}`);

beforeEach(() =>
  jest.useFakeTimers().setSystemTime(new Date("2026-12-07T12:00:00Z"))
);
afterEach(() => {
  jest.useRealTimers();
  jest.restoreAllMocks();
});

test("returns seven whole UTC days with real job IDs and skips metadata lookup when unfiltered", async () => {
  const query = jest
    .spyOn(clickhouse, "queryClickhouse")
    .mockResolvedValue([job(1, "test-qnn")]);
  const response = await GET(request());
  expect(response.status).toBe(200);
  expect(response.headers.get("cache-control")).toContain("private");
  const answer = CostBackendsSchema.parse(await response.json());
  expect(answer.days).toHaveLength(7);
  expect(answer.days[0]).toBe("2026-11-30");
  expect(answer.days.at(-1)).toBe("2026-12-06");
  expect(answer.groups[0].jobs[0]).toMatchObject({ id: "1", run_id: "10" });
  expect(query).toHaveBeenCalledTimes(1);
  expect(query.mock.calls[0].slice(1)).toEqual([
    { repo: EXECUTORCH_REPO, from: "2026-11-30", until: "2026-12-07" },
    "tests_cost_backend_jobs",
    false,
    CI_WORKLOAD_HEAVY,
  ]);
});

test("respects selected workflow files and does not guess missing paths", async () => {
  const query = jest
    .spyOn(clickhouse, "queryClickhouse")
    .mockResolvedValueOnce([
      job(1, "test-qnn", "10"),
      job(2, "test-cuda", "20"),
      job(3, "test-vulkan", "30"),
    ])
    .mockResolvedValueOnce([
      {
        workflow_run_id: "10",
        path: ".github/workflows/pull.yml@refs/heads/main",
      },
      { workflow_run_id: "20", path: ".github/workflows/cuda.yml" },
    ]);
  const response = await GET(request(["pull"]));
  const answer = CostBackendsSchema.parse(await response.json());
  expect(answer.groups.map((group) => group.backend)).toEqual(["QNN"]);
  expect(query.mock.calls[1][1]).toEqual({ ids: ["10", "20", "30"] });
});

test("rejects other repos and never shows a partial total at the cap", async () => {
  const query = jest
    .spyOn(clickhouse, "queryClickhouse")
    .mockResolvedValue(Array(BACKEND_JOB_LIMIT + 1).fill(job(1, "build")));
  expect(
    (
      await GET(
        new Request(
          "http://localhost/api/tests/cost/backends?repo=pytorch/pytorch"
        )
      )
    ).status
  ).toBe(400);
  expect(query).not.toHaveBeenCalled();
  const response = await GET(request());
  expect(await response.json()).toMatchObject({ limited: true, groups: [] });
  expect(query).toHaveBeenCalledTimes(1);
});
