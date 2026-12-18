/**
 * GitHub Actions OIDC verification for POST /api/greenlight/policy-replay.
 *
 * A token passes in two stages, answered with different statuses:
 *
 *   - 401: the token is not a GitHub Actions token minted for this endpoint
 *     (missing, malformed, bad signature, wrong issuer or audience, expired,
 *     not yet valid, or the signing keys could not be read).
 *   - 403: GitHub really issued it, but not to the one caller allowed to ask
 *     for a replay: test-infra's reusable dispatch workflow at main, called
 *     from a pytorch repository's main branch on a trusted event.
 *
 * The repository the replay targets is the token's `repository` claim and
 * nothing else, so a caller can only ever ask about its own repository.
 */
import type { JWTPayload, JWTVerifyGetKey } from "jose";
import { createRemoteJWKSet, errors, jwtVerify } from "jose";

export const GITHUB_OIDC_ISSUER = "https://token.actions.githubusercontent.com";
export const GITHUB_OIDC_JWKS_URL = `${GITHUB_OIDC_ISSUER}/.well-known/jwks`;
export const POLICY_REPLAY_AUDIENCE =
  "https://hud.pytorch.org/api/greenlight/policy-replay";
export const POLICY_REPLAY_OWNER = "pytorch";
export const POLICY_REPLAY_JOB_WORKFLOW_REF =
  "pytorch/test-infra/.github/workflows/_greenlight-policy-replay-dispatch.yml@refs/heads/main";
export const POLICY_REPLAY_REF = "refs/heads/main";
export const POLICY_REPLAY_EVENTS: ReadonlySet<string> = new Set([
  "workflow_run",
  "pull_request_target",
  "workflow_dispatch",
]);

const CLOCK_TOLERANCE_SECONDS = 60;
const REPO_NAME_RE = /^[A-Za-z0-9._-]{1,100}$/;

export interface PolicyReplayCaller {
  owner: string;
  name: string;
  repository: string;
}

export type PolicyReplayTokenResult =
  | { ok: true; caller: PolicyReplayCaller }
  | { ok: false; status: 401 | 403; error: string };

let githubKeys: JWTVerifyGetKey | undefined;

// One resolver per server instance, so the JWKS is fetched once and then
// served from jose's cache (refetched on an unknown kid) instead of per request.
function githubOidcKeys(): JWTVerifyGetKey {
  githubKeys ??= createRemoteJWKSet(new URL(GITHUB_OIDC_JWKS_URL));
  return githubKeys;
}

export function bearerToken(
  header: string | string[] | undefined
): string | null {
  if (typeof header !== "string") {
    return null;
  }
  const match = /^Bearer[ ]+(\S+)\s*$/i.exec(header);
  return match ? match[1] : null;
}

function refuse(claim: string): PolicyReplayTokenResult {
  return {
    ok: false,
    status: 403,
    error: `Token claim ${claim} is not allowed`,
  };
}

function claimString(payload: JWTPayload, claim: string): string | undefined {
  const value = payload[claim];
  return typeof value === "string" ? value : undefined;
}

export function checkPolicyReplayClaims(
  payload: JWTPayload
): PolicyReplayTokenResult {
  if (claimString(payload, "repository_owner") !== POLICY_REPLAY_OWNER) {
    return refuse("repository_owner");
  }
  if (
    claimString(payload, "job_workflow_ref") !== POLICY_REPLAY_JOB_WORKFLOW_REF
  ) {
    return refuse("job_workflow_ref");
  }
  if (claimString(payload, "ref") !== POLICY_REPLAY_REF) {
    return refuse("ref");
  }
  const event = claimString(payload, "event_name");
  if (event === undefined || !POLICY_REPLAY_EVENTS.has(event)) {
    return refuse("event_name");
  }
  const repository = claimString(payload, "repository") ?? "";
  const [owner, name, ...rest] = repository.split("/");
  if (
    owner !== POLICY_REPLAY_OWNER ||
    name === undefined ||
    rest.length > 0 ||
    !REPO_NAME_RE.test(name)
  ) {
    return refuse("repository");
  }
  return { ok: true, caller: { owner, name, repository } };
}

export async function verifyPolicyReplayToken(
  token: string,
  getKey: JWTVerifyGetKey = githubOidcKeys()
): Promise<PolicyReplayTokenResult> {
  let payload: JWTPayload;
  try {
    ({ payload } = await jwtVerify(token, getKey, {
      issuer: GITHUB_OIDC_ISSUER,
      audience: POLICY_REPLAY_AUDIENCE,
      algorithms: ["RS256"],
      clockTolerance: CLOCK_TOLERANCE_SECONDS,
      requiredClaims: ["exp", "iat"],
    }));
  } catch (error) {
    if (error instanceof errors.JOSEError) {
      console.warn(
        `greenlight policy-replay: token rejected (${error.code}): ${error.message}`
      );
    } else {
      console.error(
        "greenlight policy-replay: token verification failed",
        error
      );
    }
    return { ok: false, status: 401, error: "Invalid token" };
  }
  return checkPolicyReplayClaims(payload);
}
