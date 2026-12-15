import type { ClickHouseSettings } from "@clickhouse/client";
import { NextApiRequest } from "next";
import * as clickhouseModule from "../lib/clickhouse";
import {
  mergeCrcrOverviewData,
  type CrcrOverviewData,
  type CrcrOverviewResponse,
} from "../lib/crcr/overview";
import handler from "../pages/api/crcr/overview";
import { mockRes } from "./nextApiMocks";

jest.mock("../lib/clickhouse", () => ({
  queryClickhouseSaved: jest.fn(),
}));

const mockQuery = clickhouseModule.queryClickhouseSaved as jest.Mock;
const crcrQueryCacheSettings: ClickHouseSettings = {
  query_cache_nondeterministic_function_handling: "save",
};

function get(query: Record<string, string> = { days: "7" }) {
  const res = mockRes();
  return handler({ method: "GET", query } as NextApiRequest, res).then(
    () => res
  );
}

describe("/api/crcr/overview", () => {
  beforeEach(() => {
    jest.clearAllMocks();
  });

  it("runs the initial overview query plan serially", async () => {
    let activeQueries = 0;
    let maxActiveQueries = 0;
    mockQuery.mockImplementation(async () => {
      activeQueries += 1;
      maxActiveQueries = Math.max(maxActiveQueries, activeQueries);
      await Promise.resolve();
      activeQueries -= 1;
      return [];
    });

    const res = await get();

    expect(res._status).toBe(200);
    expect(maxActiveQueries).toBe(1);
    expect(mockQuery.mock.calls.map(([queryName]) => queryName)).toEqual([
      "crcr_summary",
      "crcr_health_last_prs",
      "crcr_nightly_dashboard",
      "crcr_l3_summary",
      "crcr_l3_summary",
      "crcr_repo_tenure_summary",
    ]);
    expect(mockQuery).toHaveBeenNthCalledWith(
      1,
      "crcr_summary",
      { days: 7 },
      true,
      crcrQueryCacheSettings
    );
    expect(mockQuery).toHaveBeenNthCalledWith(
      6,
      "crcr_repo_tenure_summary",
      {},
      true,
      crcrQueryCacheSettings
    );
    expect(res._json.errors).toEqual({});
    expect(res._headers["Cache-Control"]).toBe(
      "s-maxage=30, stale-while-revalidate=60"
    );
  });

  it("loads the nightly table only for the nightly view", async () => {
    mockQuery.mockResolvedValue([{ repo: "example/nightly" }]);

    const res = await get({ days: "7", view: "nightly" });

    expect(res._status).toBe(200);
    expect(mockQuery).toHaveBeenCalledTimes(1);
    expect(mockQuery).toHaveBeenCalledWith(
      "crcr_nightly_summary",
      { days: 7 },
      true,
      crcrQueryCacheSettings
    );
    expect(res._json.data.nightlySummary).toEqual([
      { repo: "example/nightly" },
    ]);
    expect(res._json.data.nightlyHealth).toBeNull();
    expect(res._json.data.prSummary).toBeNull();
  });

  it("loads release candidates without a time range", async () => {
    mockQuery.mockResolvedValue([{ release: "2.16.0", rc: "rc1" }]);

    const res = await get({ view: "release" });

    expect(res._status).toBe(200);
    expect(mockQuery).toHaveBeenCalledTimes(1);
    expect(mockQuery).toHaveBeenCalledWith(
      "crcr_release_summary",
      {},
      true,
      crcrQueryCacheSettings
    );
    expect(res._json.data.releaseSummary).toEqual([
      { release: "2.16.0", rc: "rc1" },
    ]);
    expect(res._json.data.nightlySummary).toBeNull();
    expect(res._json.data.prSummary).toBeNull();
  });

  it("returns partial data when one section is unavailable", async () => {
    mockQuery.mockImplementation(async (queryName: string) => {
      if (queryName === "crcr_nightly_dashboard") {
        throw new Error("nightly health unavailable");
      }
      return [{ queryName }];
    });

    const res = await get();

    expect(res._status).toBe(200);
    expect(res._json.errors).toEqual({
      nightlyHealth: "nightly health unavailable",
    });
    expect(res._json.data.prSummary).toEqual([{ queryName: "crcr_summary" }]);
    expect(res._json.data.nightlyHealth).toBeNull();
    expect(res._json.data.demotionReadiness).toEqual([
      { queryName: "crcr_l3_summary" },
    ]);
    expect(res._json.data.tenure).toEqual([
      { queryName: "crcr_repo_tenure_summary" },
    ]);
    expect(mockQuery).toHaveBeenCalledTimes(6);
    expect(res._headers["Cache-Control"]).toBe("no-store");
  });

  it("retains a section's last good data when a later response reports an error", () => {
    const previousPrSummary = [
      {
        repo: "example/pr",
        downstream_repo_level: "L2",
        successes: 1,
        failures: 0,
        timed_out: 0,
        total: 1,
        pass_rate: 1,
        avg_duration_s: 1,
        last_run: "2026-11-02T00:00:00Z",
      },
    ];
    const failedData: CrcrOverviewData = {
      prSummary: null,
      nightlySummary: null,
      releaseSummary: null,
      prHealth: null,
      nightlyHealth: null,
      promotionReadiness: null,
      demotionReadiness: null,
      tenure: null,
    };
    const failedResponse: CrcrOverviewResponse = {
      data: failedData,
      errors: { prSummary: "ClickHouse unavailable" },
    };

    const retained = mergeCrcrOverviewData(
      { prSummary: previousPrSummary },
      failedResponse
    );

    expect(retained.prSummary).toBe(previousPrSummary);
    expect(retained.nightlyHealth).toBeUndefined();
  });

  it("replaces a section with an empty result when its query succeeded", () => {
    const succeededResponse: CrcrOverviewResponse = {
      data: {
        prSummary: [],
        nightlySummary: null,
        releaseSummary: null,
        prHealth: null,
        nightlyHealth: null,
        promotionReadiness: null,
        demotionReadiness: null,
        tenure: null,
      },
      errors: {},
    };

    const retained = mergeCrcrOverviewData(
      {
        prSummary: [
          {
            repo: "stale/repo",
            downstream_repo_level: "L2",
            successes: 1,
            failures: 0,
            timed_out: 0,
            total: 1,
            pass_rate: 1,
            avg_duration_s: 1,
            last_run: "2026-11-02T00:00:00Z",
          },
        ],
      },
      succeededResponse
    );

    expect(retained.prSummary).toEqual([]);
  });

  it("rejects an unsupported time range before querying ClickHouse", async () => {
    const res = await get({ days: "2" });

    expect(res._status).toBe(400);
    expect(res._json).toEqual({ error: "Invalid CRCR time range" });
    expect(mockQuery).not.toHaveBeenCalled();
  });

  it("rejects an unsupported view before querying ClickHouse", async () => {
    const res = await get({ days: "7", view: "unknown" });

    expect(res._status).toBe(400);
    expect(res._json).toEqual({ error: "Invalid CRCR overview view" });
    expect(mockQuery).not.toHaveBeenCalled();
  });

  it("only accepts GET", async () => {
    const res = mockRes();

    await handler({ method: "POST", query: {} } as NextApiRequest, res);

    expect(res._status).toBe(405);
  });
});
