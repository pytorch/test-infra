import { GET } from "app/api/tests/cost/backends/route";
import { costBackendsUrl } from "lib/api/tests/cost/contracts";
import { CostBackendsSchema } from "lib/api/tests/cost/types";
import { CI_WORKLOAD_HEAVY } from "lib/api/tests/database";
import * as clickhouse from "lib/clickhouse";

jest.mock("lib/api/auth", () => ({
  requireGithubWriteAccess: (handler: unknown) => handler,
}));

const repo = "pytorch/executorch";
const request = (workflows: string[] = []) =>
  new Request(`http://localhost${costBackendsUrl(repo, workflows)}`);
const HOUR = 3_600_000;
const row = (
  name: string,
  hours: number,
  jobs: number,
  timeouts = 0,
  timeoutHours = 0
) => ({
  day: "2026-12-06",
  backend: "VKML",
  name,
  total_ms: String(hours * HOUR),
  job_count: String(jobs),
  timeout_count: String(timeouts),
  timeout_ms: String(timeoutHours * HOUR),
});

beforeEach(() =>
  jest.useFakeTimers().setSystemTime(new Date("2026-12-07T12:00:00Z"))
);
afterEach(() => {
  jest.useRealTimers();
  jest.restoreAllMocks();
});

test("rolls the seven-day response up from complete family and variant totals, including timeouts", async () => {
  const query = jest
    .spyOn(clickhouse, "queryClickhouse")
    .mockResolvedValue([
      row(
        "test-arm-vgf / test-backend-linux (arm_vgf_fp, models) / linux-job",
        24,
        20
      ),
      row("test-arm-backend-vkml (test_runtime_vgf) / linux-job", 16, 15, 1, 2),
      row(
        "Arm suite / test-arm-backend-vkml (test_ootb_tests_vgf) / linux-job",
        18,
        10,
        2,
        4
      ),
      row(
        "test-arm-backend-vkml (test_ootb_tests_vgf) / linux-job",
        30,
        20,
        2,
        4
      ),
      row(
        "Arm suite / test-arm-backend-vkml (test_pytest_ops_vkml) / linux-job",
        32,
        35,
        1,
        2
      ),
      { ...row("lint / linux-job", 50001, 50001), backend: "Unclassified" },
    ]);
  const res = await GET(request());
  expect(res.status).toBe(200);
  const result = CostBackendsSchema.parse(await res.json());
  expect(result.days).toHaveLength(7);
  expect(result.days[0]).toBe("2026-11-30");
  expect(result.days.at(-1)).toBe("2026-12-06");
  const vkml = result.groups.find((g) => g.backend === "VKML")!;
  expect(vkml).toMatchObject({ runner_ms: 120 * HOUR, count: 100 });
  expect(vkml.families).toEqual([
    {
      name: "test-arm-backend-vkml",
      runner_ms: 96 * HOUR,
      count: 80,
      timeout_count: 6,
      timeout_ms: 12 * HOUR,
      variants: [
        {
          name: "test_ootb_tests_vgf",
          runner_ms: 48 * HOUR,
          count: 30,
          timeout_count: 4,
          timeout_ms: 8 * HOUR,
        },
        {
          name: "test_pytest_ops_vkml",
          runner_ms: 32 * HOUR,
          count: 35,
          timeout_count: 1,
          timeout_ms: 2 * HOUR,
        },
        {
          name: "test_runtime_vgf",
          runner_ms: 16 * HOUR,
          count: 15,
          timeout_count: 1,
          timeout_ms: 2 * HOUR,
        },
      ],
    },
    {
      name: "test-arm-vgf",
      runner_ms: 24 * HOUR,
      count: 20,
      timeout_count: 0,
      timeout_ms: 0,
      variants: [
        {
          name: "arm_vgf_fp, models",
          runner_ms: 24 * HOUR,
          count: 20,
          timeout_count: 0,
          timeout_ms: 0,
        },
      ],
    },
  ]);
  expect(result.groups.find((g) => g.backend === "Unclassified")).toMatchObject(
    {
      count: 50001,
      families: [{ name: "lint", variants: [{ name: "", count: 50001 }] }],
    }
  );
  expect(query).toHaveBeenCalledTimes(1);
  const [sql, params, , cached, settings] = query.mock.calls[0];
  expect(cached).toBe(true);
  expect(sql).not.toContain("default.workflow_run");
  expect(sql).toContain("sum(runner_ms)");
  expect(sql).toContain("countIf(conclusion = 'timed_out')");
  expect(sql).toContain("sumIf(runner_ms, conclusion = 'timed_out')");
  expect(sql).not.toContain("groupArraySorted");
  expect(params).toMatchObject({
    repo,
    from: "2026-11-30",
    until: "2026-12-07",
    workflows: [],
  });
  expect(settings).toEqual({ ...CI_WORKLOAD_HEAVY, query_cache_ttl: 300 });
});

test("scoped read filters workflow paths in the same request", async () => {
  const query = jest.spyOn(clickhouse, "queryClickhouse").mockResolvedValue([]);
  const res = await GET(request(["pull"]));
  expect(res.status).toBe(200);
  expect(await res.json()).toMatchObject({ groups: [] });
  expect(query).toHaveBeenCalledTimes(1);
  expect(query.mock.calls[0][0]).toContain("run_id IN (");
  expect(query.mock.calls[0][0]).toContain("FROM default.workflow_run FINAL");
  expect(query.mock.calls[0][1]).toMatchObject({ workflows: ["pull"] });
});

test("rejects unconfigured repos before reading the database", async () => {
  const query = jest.spyOn(clickhouse, "queryClickhouse").mockResolvedValue([]);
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
});
