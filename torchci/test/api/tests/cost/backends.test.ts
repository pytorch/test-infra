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

beforeEach(() =>
  jest.useFakeTimers().setSystemTime(new Date("2026-12-07T12:00:00Z"))
);
afterEach(() => {
  jest.useRealTimers();
  jest.restoreAllMocks();
});

test("seven whole UTC days, including totals above the old cap and bounded job links", async () => {
  const query = jest.spyOn(clickhouse, "queryClickhouse").mockResolvedValue([
    {
      day: "2026-12-06",
      backend: "QNN",
      total_ms: "180003600000",
      job_count: "50001",
      jobs: Array.from({ length: 8 }, (_, i) => [
        -3600000,
        `${101 + i}`,
        "11",
        "test-qnn",
      ]),
    },
  ]);
  const res = await GET(request());
  expect(res.status).toBe(200);
  const result = CostBackendsSchema.parse(await res.json());
  expect(result.days).toHaveLength(7);
  expect(result.days[0]).toBe("2026-11-30");
  expect(result.days.at(-1)).toBe("2026-12-06");
  expect(result.groups[0]).toMatchObject({
    backend: "QNN",
    runner_ms: 180003600000,
    count: 50001,
  });
  expect(result.groups[0].jobs).toHaveLength(8);
  expect(result.groups[0].jobs[0]).toEqual({
    id: "101",
    run_id: "11",
    name: "test-qnn",
    runner_ms: 3600000,
  });
  expect(query).toHaveBeenCalledTimes(1);
  const [sql, params, , cached, settings] = query.mock.calls[0];
  expect(cached).toBe(true);
  expect(sql).not.toContain("default.workflow_run");
  expect(sql).toContain("sum(runner_ms)");
  expect(sql).toContain("groupArraySorted(8)");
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
