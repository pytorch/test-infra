/**
 * POST /api/greenlight/policy-replay
 *
 * Starts test-infra's GreenLight policy replay for a pull request that edits
 * `.github/greenlight/SKILL.md` in a pytorch repository, on behalf of that
 * repository's own workflow (see lib/greenlight/oidc.ts for who may call).
 *
 * Every fact the decision rests on is read from GitHub here: the body only
 * names which PR and which head commit, and the repository comes from the
 * token. A request that is well-formed but should not start a replay answers
 * 200 with `skipped` and a reason, so the calling workflow can tell "nothing
 * to do" from a failure.
 */
import { hasWritePermissionsUsingOctokit } from "lib/auth/githubPermissions";
import { getOctokit } from "lib/github";
import {
  bearerToken,
  POLICY_REPLAY_OWNER,
  verifyPolicyReplayToken,
} from "lib/greenlight/oidc";
import type { NextApiRequest, NextApiResponse } from "next";
import type { Octokit } from "octokit";

const GREENLIGHT_CONFIG_PATH = ".github/greenlight/config.yml";
const GREENLIGHT_SKILL_PATH = ".github/greenlight/SKILL.md";
const REPLAY_REPO = "test-infra";
const REPLAY_WORKFLOW = "greenlight-policy-replay.yml";
const REPLAY_REF = "main";

const HEAD_SHA_RE = /^[0-9a-f]{40}$/;

export type PolicyReplaySkipReason =
  | "pytorchbot_not_installed"
  | "repo_private"
  | "repo_archived"
  | "default_branch_not_main"
  | "no_greenlight_config"
  | "pr_not_found"
  | "pr_not_open"
  | "stale_head"
  | "pr_not_targeting_main"
  | "skill_not_changed"
  | "author_lacks_write";

export type PolicyReplayResponse =
  | { dispatched: false; skipped: true; reason: PolicyReplaySkipReason }
  | { dispatched: true; repo: string; pr_number: number; head_sha: string }
  | { error: string };

interface PolicyReplayRequest {
  prNumber: number;
  headSha: string;
}

function parseBody(body: unknown): PolicyReplayRequest | null {
  if (typeof body !== "object" || body === null || Array.isArray(body)) {
    return null;
  }
  const { pr_number: prNumber, head_sha: headSha } = body as Record<
    string,
    unknown
  >;
  if (
    typeof prNumber !== "number" ||
    !Number.isSafeInteger(prNumber) ||
    prNumber <= 0
  ) {
    return null;
  }
  if (typeof headSha !== "string" || !HEAD_SHA_RE.test(headSha)) {
    return null;
  }
  return { prNumber, headSha };
}

function githubStatus(error: unknown): number | undefined {
  const status = (error as { status?: unknown } | null)?.status;
  return typeof status === "number" ? status : undefined;
}

class GithubReadError extends Error {
  readonly detail: unknown;

  constructor(step: string, detail: unknown) {
    super(`greenlight policy-replay: ${step} failed`);
    this.detail = detail;
  }
}

async function read<T>(step: string, request: () => Promise<T>): Promise<T> {
  try {
    return await request();
  } catch (error) {
    throw new GithubReadError(step, error);
  }
}

async function changesSkill(
  octokit: Octokit,
  owner: string,
  repo: string,
  prNumber: number
): Promise<boolean> {
  let found = false;
  await octokit.paginate(
    octokit.rest.pulls.listFiles,
    { owner, repo, pull_number: prNumber, per_page: 100 },
    (response, done) => {
      if (
        response.data.some(
          (file) =>
            file.filename === GREENLIGHT_SKILL_PATH ||
            file.previous_filename === GREENLIGHT_SKILL_PATH
        )
      ) {
        found = true;
        done();
      }
      return [];
    }
  );
  return found;
}

async function skipReason(
  octokit: Octokit,
  owner: string,
  repo: string,
  { prNumber, headSha }: PolicyReplayRequest
): Promise<PolicyReplaySkipReason | null> {
  const { data: repository } = await read("repos.get", () =>
    octokit.rest.repos.get({ owner, repo })
  );
  if (repository.private) {
    return "repo_private";
  }
  if (repository.archived) {
    return "repo_archived";
  }
  if (repository.default_branch !== "main") {
    return "default_branch_not_main";
  }

  let config;
  try {
    config = await octokit.rest.repos.getContent({
      owner,
      repo,
      path: GREENLIGHT_CONFIG_PATH,
      ref: "main",
    });
  } catch (error) {
    if (githubStatus(error) === 404) {
      return "no_greenlight_config";
    }
    throw new GithubReadError("repos.getContent", error);
  }
  if (Array.isArray(config.data) || config.data.type !== "file") {
    return "no_greenlight_config";
  }

  let pr;
  try {
    ({ data: pr } = await octokit.rest.pulls.get({
      owner,
      repo,
      pull_number: prNumber,
    }));
  } catch (error) {
    if (githubStatus(error) === 404) {
      return "pr_not_found";
    }
    throw new GithubReadError("pulls.get", error);
  }
  if (pr.state !== "open") {
    return "pr_not_open";
  }
  if (pr.head.sha !== headSha) {
    return "stale_head";
  }
  if (pr.base.ref !== "main") {
    return "pr_not_targeting_main";
  }

  const author = pr.user?.login;
  if (!author) {
    return "author_lacks_write";
  }
  try {
    if (
      !(await hasWritePermissionsUsingOctokit(octokit, author, owner, repo))
    ) {
      return "author_lacks_write";
    }
  } catch (error) {
    if (githubStatus(error) === 404) {
      return "author_lacks_write";
    }
    throw new GithubReadError("repos.getCollaboratorPermissionLevel", error);
  }

  const skillChanged = await read("pulls.listFiles", () =>
    changesSkill(octokit, owner, repo, prNumber)
  );
  if (!skillChanged) {
    return "skill_not_changed";
  }
  return null;
}

export default async function handler(
  req: NextApiRequest,
  res: NextApiResponse<PolicyReplayResponse>
) {
  if (req.method !== "POST") {
    res.setHeader("Allow", "POST");
    return res.status(405).json({ error: "Method not allowed" });
  }

  const token = bearerToken(req.headers.authorization);
  if (token === null) {
    return res.status(401).json({ error: "Bearer token required" });
  }
  const auth = await verifyPolicyReplayToken(token);
  if (!auth.ok) {
    return res.status(auth.status).json({ error: auth.error });
  }
  const { owner, name, repository } = auth.caller;

  const request = parseBody(req.body);
  if (request === null) {
    return res.status(400).json({
      error:
        "Body must be JSON {pr_number: positive integer, head_sha: 40 lowercase hex}",
    });
  }

  let replayOctokit: Octokit;
  try {
    replayOctokit = await getOctokit(POLICY_REPLAY_OWNER, REPLAY_REPO);
  } catch (error) {
    console.error(
      `greenlight policy-replay: no PyTorchBot client for ${POLICY_REPLAY_OWNER}/${REPLAY_REPO}`,
      error
    );
    return res.status(502).json({ error: "Failed to reach GitHub" });
  }

  let octokit: Octokit;
  try {
    octokit = await getOctokit(owner, name);
  } catch (error) {
    if (githubStatus((error as { cause?: unknown } | null)?.cause) !== 404) {
      console.error(
        `greenlight policy-replay: no PyTorchBot client for ${repository}`,
        error
      );
      return res.status(502).json({ error: "Failed to reach GitHub" });
    }
    console.error(
      `greenlight policy-replay: no PyTorchBot installation on ${repository}`,
      error
    );
    return res.status(200).json({
      dispatched: false,
      skipped: true,
      reason: "pytorchbot_not_installed",
    });
  }

  let reason: PolicyReplaySkipReason | null;
  try {
    reason = await skipReason(octokit, owner, name, request);
  } catch (error) {
    console.error(
      error instanceof GithubReadError
        ? `${error.message} for ${repository}#${request.prNumber}`
        : `greenlight policy-replay: checks failed for ${repository}#${request.prNumber}`,
      error instanceof GithubReadError ? error.detail : error
    );
    return res.status(502).json({ error: "Failed to read from GitHub" });
  }
  if (reason !== null) {
    return res.status(200).json({ dispatched: false, skipped: true, reason });
  }

  try {
    await replayOctokit.rest.actions.createWorkflowDispatch({
      owner: POLICY_REPLAY_OWNER,
      repo: REPLAY_REPO,
      workflow_id: REPLAY_WORKFLOW,
      ref: REPLAY_REF,
      inputs: {
        repo: repository,
        pr_number: String(request.prNumber),
        head_sha: request.headSha,
      },
      // A retried POST that already reached GitHub would start a second replay.
      request: { retries: 0 },
    });
  } catch (error) {
    console.error(
      `greenlight policy-replay: dispatch failed for ${repository}#${request.prNumber}`,
      error
    );
    return res.status(502).json({ error: "Failed to dispatch the replay" });
  }

  return res.status(202).json({
    dispatched: true,
    repo: repository,
    pr_number: request.prNumber,
    head_sha: request.headSha,
  });
}
