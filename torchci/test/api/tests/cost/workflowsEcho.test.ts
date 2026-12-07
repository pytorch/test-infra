// A workflow scope through each scoped route: the page asks with the
// workflows sorted, a hand-written URL may list them in any order, and every
// answer echoes them sorted, so the echo rebuilds the page's URL (current()).
import { GET as coverageRoute } from "app/api/tests/cost/coverage/route";
import { GET as ownersRoute } from "app/api/tests/cost/owners/route";
import { GET as scopeRoute } from "app/api/tests/cost/scope/route";
import { GET as seriesRoute } from "app/api/tests/cost/series/route";
import { GET as trendRoute } from "app/api/tests/cost/trend/route";
import type { RawQuery } from "lib/api/parameters";
import {
  costCoverageUrl,
  costOwnersUrl,
  costScopeUrl,
  costSeriesUrl,
  costTrendDaysUrl,
  coverageEcho,
  current,
  decodeTrail,
  ownersEcho,
  scopeEcho,
  seriesEcho,
  trendEcho,
} from "lib/api/tests/cost/contracts";
import * as clickhouse from "lib/clickhouse";
import { callRoute } from "test/api/routes";

jest.mock("lib/api/auth", () => ({
  requireGithubWriteAccess: (handler: unknown) => handler,
}));

const REPO = "pytorch/pytorch";
const PR = ["trunk", "pull"];
const SORTED = ["pull", "trunk"];
const A = { from: "2026-11-05", to: "2026-11-11" };
const B = { from: "2026-11-12", to: "2026-11-18" };
const TRAIL = decodeTrail("o:inductor");

describe("scoped routes echo the scope sorted", () => {
  beforeEach(() => {
    jest.spyOn(clickhouse, "queryClickhouse").mockResolvedValue([]);
  });
  afterEach(() => jest.restoreAllMocks());

  const ask = async (
    route: Parameters<typeof callRoute>[0],
    path: string,
    query: RawQuery
  ) => {
    const res = await callRoute(route, path, { ...query, workflow: PR });
    expect(res.status).toBe(200);
    expect(res.body.workflows).toEqual(SORTED);
    return res.body;
  };

  test("trend", async () => {
    const body = await ask(trendRoute, "/api/tests/cost/trend", {
      repo: REPO,
      rollup: "day",
      periods: "49",
    });
    expect(trendEcho(body)).toBe(costTrendDaysUrl(REPO, PR, 49));
  });

  test("trend, with the split it was asked for", async () => {
    const occupancy = await ask(trendRoute, "/api/tests/cost/trend", {
      repo: REPO,
      periods: "49",
    });
    const testRatio = await ask(trendRoute, "/api/tests/cost/trend", {
      repo: REPO,
      periods: "49",
      split: "test_ratio",
    });
    expect([occupancy.split, testRatio.split]).toEqual([
      "occupancy",
      "test_ratio",
    ]);
    const url = costTrendDaysUrl(REPO, PR, 49, "test_ratio");
    expect(trendEcho(testRatio)).toBe(url);
    expect(trendEcho(occupancy)).toBe(costTrendDaysUrl(REPO, PR, 49));
    // The previous split's answer is not current for the new URL.
    expect(current(occupancy, url, trendEcho)).toBeUndefined();
    expect(current(testRatio, url, trendEcho)).toBe(testRatio);
  });

  test("scope, in hours and in $ (day pieces)", async () => {
    for (const piece of [undefined, "day"] as const) {
      const body = await ask(scopeRoute, "/api/tests/cost/scope", {
        repo: REPO,
        a: `${A.from}..${A.to}`,
        b: `${B.from}..${B.to}`,
        trail: "o:inductor",
        by: "m",
        ...(piece === undefined ? {} : { piece }),
      });
      expect(scopeEcho(body)).toBe(
        costScopeUrl(REPO, PR, A, B, TRAIL, "m", piece)
      );
    }
  });

  test("series", async () => {
    const body = await ask(seriesRoute, "/api/tests/cost/series", {
      repo: REPO,
      trail: "o:inductor",
      by: "m",
      from: "2026-10-08",
      to: B.to,
    });
    expect(seriesEcho(body)).toBe(
      costSeriesUrl(REPO, PR, TRAIL, "m", { from: "2026-10-08", to: B.to })
    );
  });

  test("owners, in hours and in $ (day cells)", async () => {
    for (const piece of [undefined, "day"] as const) {
      const body = await ask(ownersRoute, "/api/tests/cost/owners", {
        repo: REPO,
        ...B,
        ...(piece === undefined ? {} : { piece }),
      });
      expect(ownersEcho(body)).toBe(costOwnersUrl(REPO, PR, B, piece));
    }
  });

  test("coverage", async () => {
    const body = await ask(coverageRoute, "/api/tests/cost/coverage", {
      repo: REPO,
      from: B.from,
      to: B.to,
    });
    expect(coverageEcho(body)).toBe(costCoverageUrl(REPO, PR, B));
  });
});

describe("the trend URL's split", () => {
  test("occupancy, the default, leaves the cost page's URL as it was", () => {
    const url = costTrendDaysUrl(REPO, PR, 49);
    expect(url).toBe(
      "/api/tests/cost/trend?repo=pytorch%2Fpytorch&rollup=day&periods=49&workflow=pull&workflow=trunk"
    );
    expect(costTrendDaysUrl(REPO, PR, 49, "occupancy")).toBe(url);
    expect(url).not.toContain("split");
  });

  test("test_ratio is asked for by name", () => {
    expect(costTrendDaysUrl(REPO, [], 49, "test_ratio")).toBe(
      "/api/tests/cost/trend?repo=pytorch%2Fpytorch&rollup=day&periods=49&split=test_ratio"
    );
  });
});
