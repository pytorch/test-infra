// POST /api/greenlight/policy-replay. Tokens are real RS256 JWTs signed with an
// ephemeral key that stands in for GitHub's JWKS, so the signature, issuer,
// audience and time checks run for real; GitHub itself is mocked.

import * as jose from "jose";
import * as permissions from "lib/auth/githubPermissions";
import * as github from "lib/github";
import {
  bearerToken,
  GITHUB_OIDC_ISSUER,
  GITHUB_OIDC_JWKS_URL,
  POLICY_REPLAY_AUDIENCE,
  POLICY_REPLAY_JOB_WORKFLOW_REF,
  verifyPolicyReplayToken,
} from "lib/greenlight/oidc";
import { NextApiRequest } from "next";
import handler from "pages/api/greenlight/policy-replay";
import { mockRes } from "./nextApiMocks";

jest.mock("jose", () => ({
  ...jest.requireActual("jose"),
  createRemoteJWKSet: jest.fn(),
}));
jest.mock("lib/github", () => ({
  getOctokit: jest.fn(),
}));
jest.mock("lib/auth/githubPermissions", () => ({
  hasWritePermissionsUsingOctokit: jest.fn(),
}));

const mockCreateRemoteJWKSet = jose.createRemoteJWKSet as jest.Mock;
const mockGetOctokit = github.getOctokit as jest.Mock;
const mockHasWrite = permissions.hasWritePermissionsUsingOctokit as jest.Mock;

const HEAD_SHA = "a".repeat(40);
const PR_NUMBER = 1234;
const SKILL = ".github/greenlight/SKILL.md";

let signingKey: jose.KeyLike;
let verifyingKey: jose.KeyLike;
let otherKey: jose.KeyLike;

function goodClaims(): Record<string, unknown> {
  return {
    repository: "pytorch/pytorch",
    repository_owner: "pytorch",
    job_workflow_ref: POLICY_REPLAY_JOB_WORKFLOW_REF,
    ref: "refs/heads/main",
    event_name: "pull_request_target",
  };
}

interface TokenOptions {
  claims?: Record<string, unknown>;
  key?: jose.KeyLike;
  issuer?: string;
  audience?: string;
  issuedAt?: number;
  notBefore?: number;
  expiresAt?: number;
}

async function token(options: TokenOptions = {}): Promise<string> {
  const now = Math.floor(Date.now() / 1000);
  return new jose.SignJWT({ ...goodClaims(), ...options.claims })
    .setProtectedHeader({ alg: "RS256", kid: "test" })
    .setIssuer(options.issuer ?? GITHUB_OIDC_ISSUER)
    .setAudience(options.audience ?? POLICY_REPLAY_AUDIENCE)
    .setIssuedAt(options.issuedAt ?? now)
    .setNotBefore(options.notBefore ?? now)
    .setExpirationTime(options.expiresAt ?? now + 300)
    .sign(options.key ?? signingKey);
}

const GOOD_BODY = { pr_number: PR_NUMBER, head_sha: HEAD_SHA };

function mockReq(
  authorization: string | undefined,
  {
    body = GOOD_BODY,
    method = "POST",
  }: { body?: unknown; method?: string } = {}
): NextApiRequest {
  return {
    method,
    headers: authorization === undefined ? {} : { authorization },
    query: {},
    body,
  } as unknown as NextApiRequest;
}

async function call(req: NextApiRequest) {
  const res = mockRes();
  await handler(req, res);
  return res;
}

async function post(options: TokenOptions = {}, body: unknown = GOOD_BODY) {
  return call(mockReq(`Bearer ${await token(options)}`, { body }));
}

async function postRaw(body: unknown) {
  return call({
    ...mockReq(`Bearer ${await token()}`),
    body,
  } as NextApiRequest);
}

function notFound(): Error {
  return Object.assign(new Error("Not Found"), { status: 404 });
}

function installationError(cause: unknown): Error {
  return new Error(
    "Failed to get installation for repo pytorch/pytorch. Is app 1 installed on this repo?",
    { cause }
  );
}

async function failTargetInstallation(error: Error) {
  const replayOctokit = await mockGetOctokit("pytorch", "test-infra");
  mockGetOctokit.mockClear();
  mockGetOctokit.mockImplementation(async (owner: string, name: string) => {
    if (owner === "pytorch" && name === "test-infra") {
      return replayOctokit;
    }
    throw error;
  });
}

let repo: Record<string, unknown>;
let pr: Record<string, any>;
let files: Record<string, unknown>[];
let reposGet: jest.Mock;
let getContent: jest.Mock;
let pullsGet: jest.Mock;
let dispatch: jest.Mock;
let targetOctokit: any;

beforeAll(async () => {
  const pair = await jose.generateKeyPair("RS256");
  signingKey = pair.privateKey;
  verifyingKey = pair.publicKey;
  otherKey = (await jose.generateKeyPair("RS256")).privateKey;
  mockCreateRemoteJWKSet.mockImplementation(() => async () => verifyingKey);
});

beforeEach(() => {
  jest.clearAllMocks();
  jest.spyOn(console, "error").mockImplementation(() => {});
  jest.spyOn(console, "warn").mockImplementation(() => {});

  repo = { private: false, archived: false, default_branch: "main" };
  pr = {
    state: "open",
    head: { sha: HEAD_SHA },
    base: { ref: "main" },
    user: { login: "author" },
  };
  files = [{ filename: "README.md" }, { filename: SKILL }];
  reposGet = jest.fn(async () => ({ data: repo }));
  getContent = jest.fn(async () => ({ data: { type: "file" } }));
  pullsGet = jest.fn(async () => ({ data: pr }));
  dispatch = jest.fn(async () => ({ status: 204 }));

  const listFiles = jest.fn();
  targetOctokit = {
    rest: {
      repos: { get: reposGet, getContent },
      pulls: { get: pullsGet, listFiles },
    },
    paginate: jest.fn(async (route, _params, mapFn) => {
      expect(route).toBe(listFiles);
      let stopped = false;
      const done = () => {
        stopped = true;
      };
      for (let i = 0; i < files.length && !stopped; i++) {
        mapFn({ data: [files[i]] }, done);
      }
      return [];
    }),
  };
  const replayOctokit = {
    rest: { actions: { createWorkflowDispatch: dispatch } },
  };
  mockGetOctokit.mockImplementation(async (owner: string, name: string) =>
    owner === "pytorch" && name === "test-infra" ? replayOctokit : targetOctokit
  );
  mockHasWrite.mockResolvedValue(true);
});

describe("POST /api/greenlight/policy-replay: dispatch", () => {
  it("dispatches the replay for a valid token and PR", async () => {
    const res = await post();

    expect(res._status).toBe(202);
    expect(res._json).toEqual({
      dispatched: true,
      repo: "pytorch/pytorch",
      pr_number: PR_NUMBER,
      head_sha: HEAD_SHA,
    });
    expect(dispatch).toHaveBeenCalledTimes(1);
    expect(dispatch).toHaveBeenCalledWith({
      owner: "pytorch",
      repo: "test-infra",
      workflow_id: "greenlight-policy-replay.yml",
      ref: "main",
      inputs: {
        repo: "pytorch/pytorch",
        pr_number: "1234",
        head_sha: HEAD_SHA,
      },
      request: { retries: 0 },
    });
    expect(mockCreateRemoteJWKSet).toHaveBeenCalledWith(
      new URL(GITHUB_OIDC_JWKS_URL)
    );
    expect(mockGetOctokit).toHaveBeenCalledWith("pytorch", "pytorch");
    expect(getContent).toHaveBeenCalledWith({
      owner: "pytorch",
      repo: "pytorch",
      path: ".github/greenlight/config.yml",
      ref: "main",
    });
    expect(mockHasWrite).toHaveBeenCalledWith(
      targetOctokit,
      "author",
      "pytorch",
      "pytorch"
    );
  });

  it("targets the token's repository, whatever else the body carries", async () => {
    const res = await post(
      { claims: { repository: "pytorch/vision" } },
      { pr_number: PR_NUMBER, head_sha: HEAD_SHA, repo: "pytorch/pytorch" }
    );

    expect(res._status).toBe(202);
    expect(mockGetOctokit).toHaveBeenCalledWith("pytorch", "vision");
    expect(dispatch.mock.calls[0][0].inputs.repo).toBe("pytorch/vision");
  });

  it.each(["workflow_run", "workflow_dispatch"])(
    "accepts event %s",
    async (event) => {
      const res = await post({ claims: { event_name: event } });
      expect(res._status).toBe(202);
    }
  );

  it("counts a rename away from SKILL.md as a change", async () => {
    files = [{ filename: "docs/old-skill.md", previous_filename: SKILL }];
    const res = await post();
    expect(res._status).toBe(202);
  });

  it("creates the test-infra client first and reuses it to dispatch", async () => {
    const res = await post();

    expect(res._status).toBe(202);
    expect(mockGetOctokit.mock.calls).toEqual([
      ["pytorch", "test-infra"],
      ["pytorch", "pytorch"],
    ]);
    const replayOctokit = await mockGetOctokit.mock.results[0].value;
    expect(replayOctokit.rest.actions.createWorkflowDispatch).toBe(dispatch);
    expect(dispatch).toHaveBeenCalledTimes(1);
  });

  it("answers 502 when no test-infra client can be created", async () => {
    mockGetOctokit.mockRejectedValue(new Error("bad app credentials"));
    const res = await post();

    expect(res._status).toBe(502);
    expect(res._json).toEqual({ error: "Failed to reach GitHub" });
    expect(mockGetOctokit.mock.calls).toEqual([["pytorch", "test-infra"]]);
    expect(reposGet).not.toHaveBeenCalled();
    expect(dispatch).not.toHaveBeenCalled();
  });

  it("answers 502 when the dispatch throws", async () => {
    dispatch.mockRejectedValue(new Error("boom"));
    const res = await post();
    expect(res._status).toBe(502);
    expect(res._json).toEqual({ error: "Failed to dispatch the replay" });
  });

  it("answers 502 when a GitHub read fails unexpectedly", async () => {
    pullsGet.mockRejectedValue(
      Object.assign(new Error("Server Error"), { status: 500 })
    );
    const res = await post();
    expect(res._status).toBe(502);
    expect(res._json).toEqual({ error: "Failed to read from GitHub" });
    expect(dispatch).not.toHaveBeenCalled();
  });
});

describe("POST /api/greenlight/policy-replay: request shape", () => {
  it("answers 405 to GET", async () => {
    const res = await call(
      mockReq(`Bearer ${await token()}`, { method: "GET" })
    );
    expect(res._status).toBe(405);
    expect(res._headers["Allow"]).toBe("POST");
  });

  it.each([
    ["no body", undefined],
    ["an array", [PR_NUMBER, HEAD_SHA]],
    [
      "a JSON string",
      JSON.stringify({ pr_number: PR_NUMBER, head_sha: HEAD_SHA }),
    ],
    ["pr_number as a string", { pr_number: "1234", head_sha: HEAD_SHA }],
    ["pr_number zero", { pr_number: 0, head_sha: HEAD_SHA }],
    ["a negative pr_number", { pr_number: -1, head_sha: HEAD_SHA }],
    ["a fractional pr_number", { pr_number: 1.5, head_sha: HEAD_SHA }],
    ["an unsafe pr_number", { pr_number: 2 ** 53, head_sha: HEAD_SHA }],
    ["a short head_sha", { pr_number: PR_NUMBER, head_sha: "a".repeat(39) }],
    [
      "an uppercase head_sha",
      { pr_number: PR_NUMBER, head_sha: "A".repeat(40) },
    ],
    ["a missing head_sha", { pr_number: PR_NUMBER }],
  ])("answers 400 to %s", async (_label, body) => {
    const res = await postRaw(body);
    expect(res._status).toBe(400);
    expect(dispatch).not.toHaveBeenCalled();
  });
});

describe("POST /api/greenlight/policy-replay: token", () => {
  const now = () => Math.floor(Date.now() / 1000);

  it("answers 401 without an Authorization header", async () => {
    const res = await call(mockReq(undefined));
    expect(res._status).toBe(401);
  });

  it("answers 401 to a non-Bearer Authorization header", async () => {
    const res = await call(mockReq(`token ${await token()}`));
    expect(res._status).toBe(401);
  });

  it.each<[string, () => TokenOptions]>([
    ["signed by another key", () => ({ key: otherKey })],
    ["expired", () => ({ issuedAt: now() - 900, expiresAt: now() - 120 })],
    ["not valid yet", () => ({ notBefore: now() + 300 })],
    ["from another issuer", () => ({ issuer: "https://example.com" })],
    ["for another audience", () => ({ audience: "sts.amazonaws.com" })],
  ])("answers 401 to a token %s", async (_label, options) => {
    const res = await post(options());
    expect(res._status).toBe(401);
    expect(res._json).toEqual({ error: "Invalid token" });
    expect(mockGetOctokit).not.toHaveBeenCalled();
  });

  it("answers 401 to a garbage token", async () => {
    const res = await call(mockReq("Bearer not.a.jwt"));
    expect(res._status).toBe(401);
  });

  it("answers 401 to an HS256 token", async () => {
    const secret = new TextEncoder().encode("s".repeat(32));
    const forged = await new jose.SignJWT(goodClaims())
      .setProtectedHeader({ alg: "HS256" })
      .setIssuer(GITHUB_OIDC_ISSUER)
      .setAudience(POLICY_REPLAY_AUDIENCE)
      .setIssuedAt()
      .setExpirationTime("5m")
      .sign(secret);
    const res = await call(mockReq(`Bearer ${forged}`));
    expect(res._status).toBe(401);
  });

  it("answers 401 when the signing keys cannot be read", async () => {
    const res = await verifyPolicyReplayToken(await token(), async () => {
      throw new Error("ECONNRESET");
    });
    expect(res).toEqual({ ok: false, status: 401, error: "Invalid token" });
  });

  it.each([
    [
      "job_workflow_ref",
      {
        job_workflow_ref:
          "pytorch/test-infra/.github/workflows/other.yml@refs/heads/main",
      },
    ],
    [
      "job_workflow_ref",
      {
        job_workflow_ref: `${
          POLICY_REPLAY_JOB_WORKFLOW_REF.split("@")[0]
        }@refs/heads/feature`,
      },
    ],
    ["event_name", { event_name: "pull_request" }],
    ["ref", { ref: "refs/pull/1/merge" }],
    [
      "repository_owner",
      { repository_owner: "evil", repository: "evil/pytorch" },
    ],
    ["repository", { repository: "evil/pytorch" }],
    ["repository", { repository: "pytorch/a/b" }],
  ])("answers 403 to a bad %s claim", async (claim, claims) => {
    const res = await post({ claims });
    expect(res._status).toBe(403);
    expect(res._json).toEqual({ error: `Token claim ${claim} is not allowed` });
    expect(mockGetOctokit).not.toHaveBeenCalled();
  });
});

describe("POST /api/greenlight/policy-replay: skips", () => {
  async function expectSkip(reason: string) {
    const res = await post();
    expect(res._status).toBe(200);
    expect(res._json).toEqual({ dispatched: false, skipped: true, reason });
    expect(dispatch).not.toHaveBeenCalled();
  }

  it("skips when PyTorchBot is not installed on R", async () => {
    await failTargetInstallation(installationError(notFound()));
    await expectSkip("pytorchbot_not_installed");
    expect(mockGetOctokit).toHaveBeenCalledWith("pytorch", "pytorch");
  });

  it.each([
    [
      "a 503 from the installation lookup",
      installationError(
        Object.assign(new Error("Service Unavailable"), { status: 503 })
      ),
    ],
    [
      "an installation lookup failure without a status",
      installationError(new Error("socket hang up")),
    ],
    ["an error without a cause", new Error("bad app credentials")],
  ])("answers 502, not a skip, on %s", async (_label, error) => {
    await failTargetInstallation(error);
    const res = await post();
    expect(res._status).toBe(502);
    expect(res._json).toEqual({ error: "Failed to reach GitHub" });
    expect(mockGetOctokit).toHaveBeenCalledWith("pytorch", "pytorch");
    expect(reposGet).not.toHaveBeenCalled();
    expect(dispatch).not.toHaveBeenCalled();
  });

  it("skips a private repository", async () => {
    repo.private = true;
    await expectSkip("repo_private");
  });

  it("skips an archived repository", async () => {
    repo.archived = true;
    await expectSkip("repo_archived");
  });

  it("skips a repository whose default branch is not main", async () => {
    repo.default_branch = "master";
    await expectSkip("default_branch_not_main");
  });

  it("skips a repository without .github/greenlight/config.yml", async () => {
    getContent.mockRejectedValue(notFound());
    await expectSkip("no_greenlight_config");
  });

  it("skips when config.yml is not a file", async () => {
    getContent.mockResolvedValue({ data: [] });
    await expectSkip("no_greenlight_config");
  });

  it("skips an unknown PR", async () => {
    pullsGet.mockRejectedValue(notFound());
    await expectSkip("pr_not_found");
  });

  it("skips a closed PR", async () => {
    pr.state = "closed";
    await expectSkip("pr_not_open");
  });

  it("skips when the PR head moved", async () => {
    pr.head.sha = "b".repeat(40);
    await expectSkip("stale_head");
  });

  it("skips a PR whose base is not main", async () => {
    pr.base.ref = "release/2.9";
    await expectSkip("pr_not_targeting_main");
    expect(mockHasWrite).not.toHaveBeenCalled();
    expect(targetOctokit.paginate).not.toHaveBeenCalled();
  });

  it("skips a PR that does not touch SKILL.md", async () => {
    files = [
      { filename: "README.md" },
      { filename: ".github/greenlight/config.yml" },
    ];
    await expectSkip("skill_not_changed");
  });

  it("skips an author without write access before listing files", async () => {
    mockHasWrite.mockResolvedValue(false);
    await expectSkip("author_lacks_write");
    expect(targetOctokit.paginate).not.toHaveBeenCalled();
  });

  it("skips a PR without an author login before listing files", async () => {
    pr.user = null;
    await expectSkip("author_lacks_write");
    expect(mockHasWrite).not.toHaveBeenCalled();
    expect(targetOctokit.paginate).not.toHaveBeenCalled();
  });

  it("skips an author GitHub does not know as a collaborator", async () => {
    mockHasWrite.mockRejectedValue(notFound());
    await expectSkip("author_lacks_write");
  });
});

describe("bearerToken", () => {
  it.each<[string | string[] | undefined, string | null]>([
    ["Bearer abc.def.ghi", "abc.def.ghi"],
    ["bearer abc", "abc"],
    ["Bearer", null],
    ["Bearer a b", null],
    ["Basic abc", null],
    [["Bearer abc"], null],
    [undefined, null],
  ])("parses %p", (header, expected) => {
    expect(bearerToken(header)).toBe(expected);
  });
});
