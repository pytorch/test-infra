import { commitDataFromResponse, getPrStatusOctokit } from "lib/github";

// The two shapes a landed pytorch/pytorch commit carries its PR number in. The
// HUD reads prNum from here, and every surface that needs a PR -- the PR cell,
// the CRCR lookup, the Green Light mark -- is suppressed when it is null, so a
// shape this misses goes blank rather than wrong.
const GHSTACK_MESSAGE = [
  "[inductor] fold the guard scope (#196818)",
  "",
  "Some body text.",
  "",
  "Pull Request resolved: https://github.com/pytorch/pytorch/pull/196818",
  "Approved by: https://github.com/someone",
].join("\n");

const SQUASH_MESSAGE = [
  "[aot_compile] Resolve a loaded module's guard scope from model.forward (#196818)",
  "",
  "`AOTCompiledModel.deserialize` supplied no guard scope.",
].join("\n");

function response(message: string) {
  return {
    sha: "a".repeat(40),
    html_url: "https://github.com/pytorch/pytorch/commit/" + "a".repeat(40),
    author: { login: "someone", html_url: "https://github.com/someone" },
    commit: {
      message,
      author: { name: "Someone" },
      committer: { date: "2026-09-20T16:31:20Z" },
    },
  };
}

describe("commitDataFromResponse", () => {
  test("reads the PR number from the ghstack trailer", () => {
    expect(commitDataFromResponse(response(GHSTACK_MESSAGE)).prNum).toBe(
      196818
    );
  });

  test("falls back to the number GitHub appends on a squash merge", () => {
    expect(commitDataFromResponse(response(SQUASH_MESSAGE)).prNum).toBe(196818);
  });

  test("a mergebot revert takes no PR number from the title it quotes", () => {
    // Almost every trunk commit with no trailer is one of these, and the number
    // in the subject belongs to the PR being undone, not to this commit. The
    // anchor is what keeps them out: a quoted title ends in a quote, so the
    // suffix is not at the end of the subject. The body names that PR too, in a
    // line the trailer pattern does not match and the suffix never reads.
    const message = [
      'Revert "[native_aot] declaration-driven AOT kernel DispatchStubs (#190897)"',
      "",
      "This reverts commit 818c1044f01038f9da89e400cf8698506ce05e90.",
      "",
      "Reverted https://github.com/pytorch/pytorch/pull/190897 on behalf of",
      "https://github.com/slayton58 due to breaks internal build",
    ].join("\n");
    expect(commitDataFromResponse(response(message)).prNum).toBeNull();
  });

  test("a commit carrying neither shape has no PR number", () => {
    expect(commitDataFromResponse(response("Plain subject")).prNum).toBeNull();
  });

  test("a reland subject ending in two suffixes takes the last", () => {
    // Observed on pytorch/pytorch 82b29a21: "... (#197275) (#197977)", where the
    // first number is the PR this relands and the second is this one. The anchor
    // is the whole difference -- an unanchored match reads the earlier number and
    // attributes the commit to a PR it is not.
    const subject =
      "[precompile] Add the frame converter that compiles package frames (#197275) (#197977)";
    expect(commitDataFromResponse(response(subject)).prNum).toBe(197977);
  });

  test("the trailer wins over a suffix naming a different PR", () => {
    const message = [
      "A title borrowed from somewhere else (#111)",
      "",
      "Pull Request resolved: https://github.com/pytorch/pytorch/pull/222",
    ].join("\n");
    expect(commitDataFromResponse(response(message)).prNum).toBe(222);
  });

  test("only the subject line carries a suffix, never the body", () => {
    // A body mentioning another PR at the end of a line is not this commit's.
    const message = ["Plain subject", "", "See also (#111)"].join("\n");
    expect(commitDataFromResponse(response(message)).prNum).toBeNull();
  });

  test("a CRLF subject still matches, since the anchor follows the trim", () => {
    expect(
      commitDataFromResponse(response("Some change (#196818)\r\n\r\nBody"))
        .prNum
    ).toBe(196818);
  });

  test("the title is the subject line and the time is the committer date", () => {
    const commit = commitDataFromResponse(response(SQUASH_MESSAGE));
    expect(commit.commitTitle).toBe(SQUASH_MESSAGE.split("\n")[0]);
    expect(commit.time).toBe("2026-09-20T16:31:20Z");
  });
});

const mockAppIds: string[] = [];
const mockInstallationLookup = jest.fn();
jest.mock("octokit", () => ({
  App: jest.fn().mockImplementation(({ appId }: { appId: string }) => {
    mockAppIds.push(appId);
    return { octokit: { request: mockInstallationLookup } };
  }),
  Octokit: jest.fn().mockImplementation((options: unknown) => ({ options })),
}));

describe("getPrStatusOctokit", () => {
  const ENV_NAMES = [
    "PR_STATUS_APP_ID",
    "PR_STATUS_PRIVATE_KEY",
    "PRE_REVIEW_APP_ID",
    "PRE_REVIEW_PRIVATE_KEY",
    "APP_ID",
    "PRIVATE_KEY",
  ];
  const savedEnv: Record<string, string | undefined> = {};
  const key = (pem: string) => Buffer.from(pem).toString("base64");
  let warn: jest.SpyInstance;
  let error: jest.SpyInstance;

  beforeEach(() => {
    for (const name of ENV_NAMES) {
      savedEnv[name] = process.env[name];
      delete process.env[name];
    }
    mockAppIds.length = 0;
    mockInstallationLookup.mockReset();
    mockInstallationLookup.mockResolvedValue({ data: { id: 42 } });
    warn = jest.spyOn(console, "warn").mockImplementation(() => {});
    error = jest.spyOn(console, "error").mockImplementation(() => {});
  });

  afterEach(() => {
    for (const name of ENV_NAMES) {
      if (savedEnv[name] === undefined) {
        delete process.env[name];
      } else {
        process.env[name] = savedEnv[name];
      }
    }
    warn.mockRestore();
    error.mockRestore();
  });

  function authOf(octokit: unknown) {
    return (octokit as { options: { auth: Record<string, unknown> } }).options
      .auth;
  }

  function logged(spy: jest.SpyInstance): string {
    return spy.mock.calls.map((args) => args.map(String).join(" ")).join("\n");
  }

  test("prefers a complete PR_STATUS_* pair over PRE_REVIEW_*", async () => {
    process.env.PR_STATUS_APP_ID = " 111 ";
    process.env.PR_STATUS_PRIVATE_KEY = ` ${key("status-pem")}\n`;
    process.env.PRE_REVIEW_APP_ID = "222";
    process.env.PRE_REVIEW_PRIVATE_KEY = key("legacy-pem");

    const octokit = await getPrStatusOctokit("pytorch", "pytorch");

    expect(mockAppIds).toEqual(["111"]);
    expect(authOf(octokit)).toEqual({
      appId: "111",
      privateKey: "status-pem",
      installationId: 42,
    });
    expect(warn).not.toHaveBeenCalled();
  });

  test("falls back to a complete PRE_REVIEW_* pair when PR_STATUS_* is unset", async () => {
    process.env.PR_STATUS_APP_ID = "  ";
    process.env.PRE_REVIEW_APP_ID = "222";
    process.env.PRE_REVIEW_PRIVATE_KEY = key("legacy-pem");

    const octokit = await getPrStatusOctokit("pytorch", "pytorch");

    expect(mockAppIds).toEqual(["222"]);
    expect(authOf(octokit)).toEqual({
      appId: "222",
      privateKey: "legacy-pem",
      installationId: 42,
    });
    expect(warn).not.toHaveBeenCalled();
  });

  test.each([
    ["only the app id", "PR_STATUS_APP_ID", "111"],
    ["only the key", "PR_STATUS_PRIVATE_KEY", key("status-pem")],
  ])(
    "a PR_STATUS_* pair with %s warns and uses PRE_REVIEW_* unmixed",
    async (_label, name, value) => {
      process.env[name] = value;
      process.env.PRE_REVIEW_APP_ID = "222";
      process.env.PRE_REVIEW_PRIVATE_KEY = key("legacy-pem");

      const octokit = await getPrStatusOctokit("pytorch", "pytorch");

      expect(mockAppIds).toEqual(["222"]);
      expect(authOf(octokit)).toEqual({
        appId: "222",
        privateKey: "legacy-pem",
        installationId: 42,
      });
      expect(warn).toHaveBeenCalledTimes(1);
      expect(logged(warn)).not.toContain(value);
    }
  );

  test.each([
    ["a partial PR_STATUS_* pair", { PR_STATUS_APP_ID: "111" }],
    ["a partial PRE_REVIEW_* pair", { PRE_REVIEW_PRIVATE_KEY: "a2V5" }],
    [
      "one variable from each pair",
      { PR_STATUS_APP_ID: "111", PRE_REVIEW_PRIVATE_KEY: "a2V5" },
    ],
    [
      "the other variable from each pair",
      { PRE_REVIEW_APP_ID: "222", PR_STATUS_PRIVATE_KEY: "a2V5" },
    ],
  ])("returns null for %s", async (_label, env: Record<string, string>) => {
    Object.assign(process.env, env);

    expect(await getPrStatusOctokit("pytorch", "pytorch")).toBeNull();
    expect(mockAppIds).toEqual([]);
  });

  test("never falls back to PyTorchBot's APP_ID / PRIVATE_KEY", async () => {
    process.env.PR_STATUS_APP_ID = " ";
    process.env.PRE_REVIEW_PRIVATE_KEY = "\n";
    process.env.APP_ID = "333";
    process.env.PRIVATE_KEY = key("bot-pem");

    expect(await getPrStatusOctokit("pytorch", "pytorch")).toBeNull();
    expect(mockAppIds).toEqual([]);
  });

  test("propagates a PR_STATUS_* failure instead of using PRE_REVIEW_*", async () => {
    process.env.PR_STATUS_APP_ID = "111";
    process.env.PR_STATUS_PRIVATE_KEY = key("status-pem");
    process.env.PRE_REVIEW_APP_ID = "222";
    process.env.PRE_REVIEW_PRIVATE_KEY = key("legacy-pem");
    mockInstallationLookup.mockRejectedValue(new Error("Not Found"));

    await expect(getPrStatusOctokit("pytorch", "pytorch")).rejects.toThrow(
      "Failed to get installation for repo pytorch/pytorch"
    );
    expect(mockAppIds).toEqual(["111"]);
  });

  test("logs a PRE_REVIEW_* failure and returns null", async () => {
    process.env.PRE_REVIEW_APP_ID = "222";
    process.env.PRE_REVIEW_PRIVATE_KEY = key("legacy-pem");
    mockInstallationLookup.mockRejectedValue(new Error("Bad credentials"));

    expect(await getPrStatusOctokit("pytorch", "pytorch")).toBeNull();
    expect(mockAppIds).toEqual(["222"]);
    expect(logged(error)).toContain("legacy PRE_REVIEW_* credentials");
    expect(logged(error)).not.toContain(key("legacy-pem"));
    expect(logged(error)).not.toContain("legacy-pem");
  });
});
