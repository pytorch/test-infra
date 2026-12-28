import fetchHud from "../lib/fetchHud";
import { HudParams } from "../lib/types";

// lib/github is replaced as a whole, because loading the real module pulls in
// the GitHub app auth libraries. fetchHud only needs sha and time from a commit.
jest.mock("../lib/github", () => ({
  getOctokit: jest.fn(),
  commitDataFromResponse: (data: any) => ({
    sha: data.sha,
    time: data.commit.committer.date,
  }),
}));
jest.mock("../lib/clickhouse", () => ({ queryClickhouseSaved: jest.fn() }));

const { getOctokit } = jest.requireMock("../lib/github");
const { queryClickhouseSaved } = jest.requireMock("../lib/clickhouse");

const REVERTED_FORCE_MERGE = "a".repeat(40);
const KEPT_FORCE_MERGE = "b".repeat(40);
const REGULAR_MERGE = "c".repeat(40);

const PARAMS: HudParams = {
  repoOwner: "pytorch",
  repoName: "pytorch",
  branch: "main",
  page: 1,
  per_page: 50,
  filter_reruns: false,
  filter_unstable: false,
};

function githubCommit(sha: string, date: string) {
  return { sha, commit: { committer: { date } } };
}

// Answers each saved query by name
function mockQueries(results: { [queryName: string]: any[] }) {
  queryClickhouseSaved.mockImplementation(async (queryName: string) => {
    return results[queryName] ?? [];
  });
}

function callsTo(queryName: string) {
  return queryClickhouseSaved.mock.calls.filter(
    (call: any[]) => call[0] === queryName
  );
}

describe("fetchHud isForcedMergeReverted", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    getOctokit.mockResolvedValue({
      rest: {
        repos: {
          listCommits: jest.fn().mockResolvedValue({
            data: [
              githubCommit(REGULAR_MERGE, "2026-01-03T00:00:00Z"),
              githubCommit(KEPT_FORCE_MERGE, "2026-01-02T12:00:00Z"),
              githubCommit(REVERTED_FORCE_MERGE, "2026-01-02T06:00:00Z"),
            ],
          }),
        },
      },
    });
  });

  test("flags only the forced merge that was later reverted", async () => {
    mockQueries({
      filter_forced_merge_pr: [
        {
          merge_commit_sha: REVERTED_FORCE_MERGE,
          force_merge: 1,
          force_merge_with_failures: 1,
        },
        {
          merge_commit_sha: KEPT_FORCE_MERGE,
          force_merge: 1,
          force_merge_with_failures: 0,
        },
      ],
      reverted_commits: [
        { reverted_sha: REVERTED_FORCE_MERGE, revert_sha: "d".repeat(40) },
      ],
    });

    const { shaGrid } = await fetchHud(PARAMS);
    const rows = Object.fromEntries(shaGrid.map((row) => [row.sha, row]));

    expect(rows[REVERTED_FORCE_MERGE].isForcedMergeReverted).toBe(true);
    // The original category is kept alongside the new flag
    expect(rows[REVERTED_FORCE_MERGE].isForcedMergeWithFailures).toBe(true);
    expect(rows[KEPT_FORCE_MERGE].isForcedMerge).toBe(true);
    expect(rows[KEPT_FORCE_MERGE].isForcedMergeReverted).toBe(false);
    expect(rows[REGULAR_MERGE].isForcedMergeReverted).toBe(false);
  });

  test("looks up only the forced merges, from a day before the oldest one", async () => {
    mockQueries({
      filter_forced_merge_pr: [
        { merge_commit_sha: REVERTED_FORCE_MERGE, force_merge: 1, pr_num: 11 },
        { merge_commit_sha: KEPT_FORCE_MERGE, force_merge: 1, pr_num: 22 },
      ],
    });

    await fetchHud(PARAMS);

    const calls = callsTo("reverted_commits");
    expect(calls).toHaveLength(1);
    const lookup = calls[0][1];
    expect(lookup.repo).toBe("pytorch/pytorch");
    expect([...lookup.shas].sort()).toEqual([
      REVERTED_FORCE_MERGE,
      KEPT_FORCE_MERGE,
    ]);
    // The query needs the PRs to read their revert commands, so that it can
    // leave out the ghfirst reverts
    expect(lookup.issueUrls).toEqual([
      "https://api.github.com/repos/pytorch/pytorch/issues/11",
      "https://api.github.com/repos/pytorch/pytorch/issues/22",
    ]);
    // The oldest forced merge is at 2026-01-02T06:00:00Z. No trailing Z,
    // because ClickHouse rejects it for a DateTime64 param
    expect(lookup.startTime).toBe("2026-01-01T06:00:00.000");
  });

  test("skips the lookup when the page has no forced merge", async () => {
    mockQueries({});

    const { shaGrid } = await fetchHud(PARAMS);

    expect(callsTo("reverted_commits")).toHaveLength(0);
    expect(shaGrid.map((row) => row.isForcedMergeReverted)).toEqual([
      false,
      false,
      false,
    ]);
  });
});
