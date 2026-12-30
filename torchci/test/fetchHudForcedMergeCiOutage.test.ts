import fetchHud from "../lib/fetchHud";
import { HudParams } from "../lib/types";

// lib/github is replaced as a whole, because loading the real module pulls in
// the GitHub app auth libraries. fetchHud only needs the sha of a commit here.
jest.mock("../lib/github", () => ({
  getOctokit: jest.fn(),
  commitDataFromResponse: (data: any) => ({ sha: data.sha }),
}));
jest.mock("../lib/clickhouse", () => ({ queryClickhouseSaved: jest.fn() }));

const { getOctokit } = jest.requireMock("../lib/github");
const { queryClickhouseSaved } = jest.requireMock("../lib/clickhouse");

const CI_OUTAGE_FORCE_MERGE = "a".repeat(40);
const FAILURES_FORCE_MERGE = "b".repeat(40);
const IMPATIENT_FORCE_MERGE = "c".repeat(40);
const REGULAR_MERGE = "d".repeat(40);

const PARAMS: HudParams = {
  repoOwner: "pytorch",
  repoName: "pytorch",
  branch: "main",
  page: 1,
  per_page: 50,
  filter_reruns: false,
  filter_unstable: false,
};

describe("fetchHud isForcedMergeCiOutage", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    getOctokit.mockResolvedValue({
      rest: {
        repos: {
          listCommits: jest.fn().mockResolvedValue({
            data: [
              { sha: REGULAR_MERGE },
              { sha: IMPATIENT_FORCE_MERGE },
              { sha: FAILURES_FORCE_MERGE },
              { sha: CI_OUTAGE_FORCE_MERGE },
            ],
          }),
        },
      },
    });
  });

  test("flags only the forced merge that the query marks as a CI outage", async () => {
    queryClickhouseSaved.mockImplementation(async (queryName: string) => {
      if (queryName !== "filter_forced_merge_pr") {
        return [];
      }
      return [
        {
          merge_commit_sha: CI_OUTAGE_FORCE_MERGE,
          force_merge: 1,
          force_merge_with_failures: 1,
          force_merge_ci_outage: 1,
        },
        {
          merge_commit_sha: FAILURES_FORCE_MERGE,
          force_merge: 1,
          force_merge_with_failures: 1,
          force_merge_ci_outage: 0,
        },
        {
          merge_commit_sha: IMPATIENT_FORCE_MERGE,
          force_merge: 1,
          force_merge_with_failures: 0,
          force_merge_ci_outage: 0,
        },
      ];
    });

    const { shaGrid } = await fetchHud(PARAMS);
    const rows = Object.fromEntries(shaGrid.map((row) => [row.sha, row]));

    expect(rows[CI_OUTAGE_FORCE_MERGE].isForcedMergeCiOutage).toBe(true);
    // A CI outage force merge is still a force merge with failures
    expect(rows[CI_OUTAGE_FORCE_MERGE].isForcedMergeWithFailures).toBe(true);
    expect(rows[FAILURES_FORCE_MERGE].isForcedMergeWithFailures).toBe(true);
    expect(rows[FAILURES_FORCE_MERGE].isForcedMergeCiOutage).toBe(false);
    expect(rows[IMPATIENT_FORCE_MERGE].isForcedMerge).toBe(true);
    expect(rows[IMPATIENT_FORCE_MERGE].isForcedMergeCiOutage).toBe(false);
    expect(rows[REGULAR_MERGE].isForcedMergeCiOutage).toBe(false);
  });

  test("flags nothing when the query does not return the column", async () => {
    // The deployed query can be older than this code for a short time
    queryClickhouseSaved.mockImplementation(async (queryName: string) => {
      return queryName === "filter_forced_merge_pr"
        ? [
            {
              merge_commit_sha: FAILURES_FORCE_MERGE,
              force_merge: 1,
              force_merge_with_failures: 1,
            },
          ]
        : [];
    });

    const { shaGrid } = await fetchHud(PARAMS);

    expect(shaGrid.map((row) => row.isForcedMergeCiOutage)).toEqual([
      false,
      false,
      false,
      false,
    ]);
  });
});
