// attribution= through every route whose figures the split of a job's time
// among its test files moves: absent is occupancy, as before; test_ratio
// reads the other column wherever files share a job, and the answer echoes
// it; whole-job sums (the trend's daily totals, the banner's segments, the
// label machines) read occupancy either way; anything else is a 400.
import { GET as casesRoute } from "app/api/tests/cost/cases/route";
import { GET as jobsRoute } from "app/api/tests/cost/coverage/jobs/route";
import { GET as coverageRoute } from "app/api/tests/cost/coverage/route";
import { GET as ownersRoute } from "app/api/tests/cost/owners/route";
import { GET as rootRoute } from "app/api/tests/cost/route";
import { GET as scopeRoute } from "app/api/tests/cost/scope/route";
import { GET as seriesRoute } from "app/api/tests/cost/series/route";
import { GET as trendRoute } from "app/api/tests/cost/trend/route";
import type { RawQuery } from "lib/api/parameters";
import { casesGateQuery } from "lib/api/tests/cost/cases";
import {
  addDays,
  type Attribution,
  costCoverageUrl,
  costOwnersUrl,
  costScopeUrl,
  costSeriesUrl,
  costTrendDaysUrl,
  coverageEcho,
  decodeTrail,
  ownersEcho,
  scopeEcho,
  seriesEcho,
  todayUtc,
  trendEcho,
} from "lib/api/tests/cost/contracts";
import {
  coverageOwnedQuery,
  coverageTestsQuery,
} from "lib/api/tests/cost/coverage";
import { ownersQuery } from "lib/api/tests/cost/owners";
import {
  ATTRIBUTION_MS,
  runnerHoursQuery,
  trendDailyQuery,
  trendQuery,
  weekLabelMachines,
} from "lib/api/tests/cost/query";
import { METHOD } from "lib/api/tests/cost/runnerHours";
import { scopeQuery, WEEKS } from "lib/api/tests/cost/scope";
import { TREND_ROLLUPS } from "lib/api/tests/cost/windows";
import * as clickhouse from "lib/clickhouse";
import { callRoute } from "test/api/routes";

jest.mock("lib/api/auth", () => ({
  requireGithubWriteAccess: (handler: unknown) => handler,
}));

const OCC = "occupancy_runner_milliseconds";
const RATIO = "test_ratio_runner_milliseconds";
const REPO = "pytorch/pytorch";
const PR = ["pull", "trunk"];
const TRAIL = decodeTrail("o:inductor");
// /scope's sides, and the cases' (the runs table keeps 14 days).
const TODAY = todayUtc();
const A = { from: addDays(TODAY, -8), to: addDays(TODAY, -5) };
const B = { from: addDays(TODAY, -4), to: addDays(TODAY, -1) };
const sides = { a: `${A.from}..${A.to}`, b: `${B.from}..${B.to}` };

// Each route, its query, the SQL that splits time among files (by query
// id) and the URL its answer's echo rebuilds.
const ROUTES = [
  {
    name: "trend",
    route: trendRoute,
    path: "/api/tests/cost/trend",
    query: { repo: REPO, rollup: "day", periods: "7", workflow: PR },
    split: "tests_cost_trend",
    url: (a?: Attribution) => costTrendDaysUrl(REPO, PR, 7, a),
    echo: trendEcho,
  },
  {
    name: "scope",
    route: scopeRoute,
    path: "/api/tests/cost/scope",
    query: { repo: REPO, ...sides, trail: "o:inductor", by: "m", workflow: PR },
    split: "tests_cost_scope",
    url: (a?: Attribution) =>
      costScopeUrl(REPO, PR, A, B, TRAIL, "m", "week", a),
    echo: scopeEcho,
  },
  {
    name: "series",
    route: seriesRoute,
    path: "/api/tests/cost/series",
    query: { repo: REPO, trail: "o:inductor", by: "m", ...B, workflow: PR },
    split: "tests_cost_series",
    url: (a?: Attribution) => costSeriesUrl(REPO, PR, TRAIL, "m", B, a),
    echo: seriesEcho,
  },
  {
    name: "owners",
    route: ownersRoute,
    path: "/api/tests/cost/owners",
    query: { repo: REPO, ...B, workflow: PR },
    split: "tests_cost_owners",
    url: (a?: Attribution) => costOwnersUrl(REPO, PR, B, undefined, a),
    echo: ownersEcho,
  },
  {
    name: "coverage",
    route: coverageRoute,
    path: "/api/tests/cost/coverage",
    query: { repo: REPO, ...B, workflow: PR },
    split: "tests_cost_coverage_owned",
    url: (a?: Attribution) => costCoverageUrl(REPO, PR, B, a),
    echo: coverageEcho,
  },
  {
    name: "runner-hours",
    route: rootRoute,
    path: "/api/tests/cost",
    query: { repo: REPO, window: "3d" },
    split: "tests_cost_runner_hours",
    url: null,
    echo: null,
  },
] as const;

describe("attribution through the routes", () => {
  let query: jest.SpyInstance;
  beforeEach(() => {
    query = jest.spyOn(clickhouse, "queryClickhouse").mockResolvedValue([]);
  });
  afterEach(() => jest.restoreAllMocks());

  const ask = async (
    r: (typeof ROUTES)[number],
    attribution?: string
  ): Promise<{ status: number; body: any; sql: Map<string, string> }> => {
    query.mockClear();
    const res = await callRoute(r.route, r.path, {
      ...(r.query as RawQuery),
      ...(attribution === undefined ? {} : { attribution }),
    });
    const sql = new Map<string, string>(
      query.mock.calls.map((c) => [c[2] as string, c[0] as string])
    );
    return { ...res, sql };
  };

  test.each(ROUTES.map((r) => [r.name, r] as const))(
    "%s: absent reads occupancy and asks the same as attribution=occupancy",
    async (_name, r) => {
      const absent = await ask(r);
      const occupancy = await ask(r, "occupancy");
      expect(absent.status).toBe(200);
      expect(absent.body.attribution).toBe("occupancy");
      expect(occupancy.body).toEqual({
        ...absent.body,
        query_duration_ms: occupancy.body.query_duration_ms,
      });
      expect(Array.from(occupancy.sql)).toEqual(Array.from(absent.sql));
      const split = absent.sql.get(r.split) as string;
      expect(split).toContain(OCC);
      expect(split).not.toContain(RATIO);
      if (r.url !== null) {
        expect(r.echo(absent.body)).toBe(r.url());
        expect(r.url()).not.toContain("attribution");
      }
    }
  );

  test.each(ROUTES.map((r) => [r.name, r] as const))(
    "%s: test_ratio splits by the test-time column and is echoed",
    async (_name, r) => {
      const { status, body, sql } = await ask(r, "test_ratio");
      expect(status).toBe(200);
      expect(body.attribution).toBe("test_ratio");
      const split = sql.get(r.split) as string;
      expect(split).toContain(RATIO);
      if (r.url !== null) {
        expect(r.echo(body)).toBe(r.url("test_ratio"));
        expect(r.url("test_ratio")).toContain("attribution=test_ratio");
      } else {
        expect(body.method).toBe(METHOD.test_ratio);
      }
      // No query reads the test-ratio column but those that split by it.
      for (const [id, text] of Array.from(sql)) {
        if (id !== r.split) {
          expect([id, text.includes(RATIO)]).toEqual([id, false]);
        }
      }
    }
  );

  test.each(ROUTES.map((r) => [r.name, r] as const))(
    "%s: any other attribution is a 400 before querying",
    async (_name, r) => {
      for (const bad of ["", "Occupancy", "test-ratio", "held"]) {
        const res = await ask(r, bad);
        expect([bad, res.status]).toEqual([bad, 400]);
        expect(res.body.code).toBe("invalid_parameters");
        expect(res.body.issues).toEqual([
          {
            path: ["attribution"],
            message: "attribution must be one of: occupancy, test_ratio",
          },
        ]);
        expect(query).not.toHaveBeenCalled();
      }
      const twice = await callRoute(r.route, r.path, {
        ...(r.query as RawQuery),
        attribution: ["occupancy", "test_ratio"],
      });
      expect(twice.status).toBe(400);
    }
  );

  // The organization's job hours have no split; the cases' figures come
  // from the runs table. Neither takes an attribution.
  test.each([
    ["coverage/jobs", jobsRoute, { repo: REPO, ...B }],
    [
      "cases",
      casesRoute,
      { repo: REPO, file: "test/test_ops.py", machine: "NVIDIA L4", ...sides },
    ],
  ] as const)("%s takes no attribution", async (path, route, q) => {
    for (const attribution of ["occupancy", "test_ratio"]) {
      const res = await callRoute(route, `/api/tests/cost/${path}`, {
        ...q,
        attribution,
      });
      expect([attribution, res.status]).toEqual([attribution, 400]);
    }
    expect(query).not.toHaveBeenCalled();
  });
});

// Each builder with test_ratio is its occupancy text with the column
// swapped, but for the parts that sum whole jobs or pick a label's machine.
describe("the query builders' column", () => {
  const swap = (sql: string) => sql.replaceAll(OCC, RATIO);
  // The label machines, which pick a machine and stay on occupancy.
  const LABEL_PICKS = [
    weekLabelMachines(WEEKS.days),
    weekLabelMachines(WEEKS.sides.replace(/\n/g, "\n  ")),
  ];
  const withoutPicks = (sql: string) =>
    LABEL_PICKS.reduce((s, pick) => s.replace(pick, "<picks>"), sql).replace(
      /label_machines AS \([\s\S]*?GROUP BY label\n {2}\)/,
      "<picks>"
    );

  test("ATTRIBUTION_MS names the rollup's two columns", () => {
    expect(ATTRIBUTION_MS).toEqual({ occupancy: OCC, test_ratio: RATIO });
  });

  test("absent is occupancy", () => {
    for (const rollup of TREND_ROLLUPS) {
      expect(trendQuery(rollup)).toBe(trendQuery(rollup, "occupancy"));
    }
    expect(runnerHoursQuery()).toBe(runnerHoursQuery("occupancy"));
    expect(ownersQuery(true)).toBe(ownersQuery(true, "occupancy"));
    expect(scopeQuery("sides", TRAIL, "m")).toBe(
      scopeQuery("sides", TRAIL, "m", "week", "occupancy")
    );
    expect(coverageOwnedQuery()).toBe(coverageOwnedQuery("occupancy"));
  });

  test("test_ratio swaps every split for the test-time column", () => {
    for (const rollup of TREND_ROLLUPS) {
      expect(trendQuery(rollup, "test_ratio")).toBe(swap(trendQuery(rollup)));
    }
    expect(coverageOwnedQuery("test_ratio")).toBe(swap(coverageOwnedQuery()));
    for (const [grain, trail, by] of [
      ["sides", [], "o"],
      ["sides", decodeTrail("o:inductor;m:NVIDIA%20L4"), "f"],
      ["days", decodeTrail("o:inductor"), "m"],
      ["days", decodeTrail("o:inductor;m:NVIDIA%20L4;f:test%2Fa.py"), "lane"],
    ] as const) {
      const ratio = scopeQuery(grain, trail, by, "week", "test_ratio");
      const occ = scopeQuery(grain, trail, by, "week", "occupancy");
      expect(withoutPicks(ratio)).toBe(swap(withoutPicks(occ)));
      expect(ratio).toContain(`sum(${RATIO}) AS ms`);
      expect(ratio).toContain(`sumIf(${RATIO}, trigger = 'push:main')`);
      expect(ratio).toContain(`sumIf(${RATIO}, trigger IN ('pull_request',`);
    }
    for (const byDay of [false, true]) {
      const ratio = ownersQuery(byDay, "test_ratio");
      expect(withoutPicks(ratio)).toBe(swap(withoutPicks(ownersQuery(byDay))));
      expect(ratio).toContain(`sum(${RATIO}) AS ms`);
    }
    const hours = runnerHoursQuery("test_ratio");
    expect(withoutPicks(hours)).toBe(swap(withoutPicks(runnerHoursQuery())));
    expect(hours).toContain(`t.${RATIO} / 1000 AS seconds`);
  });

  test("the label machines, the trend's daily totals and the banner's segments read occupancy whatever is asked", () => {
    for (const pick of LABEL_PICKS) {
      expect(pick).toContain(`sum(t.${OCC}) AS ms`);
    }
    expect(ownersQuery(false, "test_ratio")).toContain(LABEL_PICKS[0]);
    expect(
      scopeQuery(
        "sides",
        decodeTrail("m:NVIDIA%20L4"),
        "o",
        "week",
        "test_ratio"
      )
    ).toContain(LABEL_PICKS[1]);
    expect(runnerHoursQuery("test_ratio")).toContain(`sum(t.${OCC}) AS ms`);
    // Builders without an attribution: whole-job sums.
    expect(trendDailyQuery()).toContain(`sumIf(${OCC}, `);
    expect(trendDailyQuery()).not.toContain(RATIO);
    expect(coverageTestsQuery()).not.toContain(RATIO);
    // The cases gate's ms only orders its lanes.
    expect(casesGateQuery()).toContain(`sum(${OCC}) AS ms`);
  });
});
