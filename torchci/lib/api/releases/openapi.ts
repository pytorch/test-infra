import {
  artifactParameters,
  releaseIndexQueryParameters,
  releasePathParameters,
} from "lib/api/releases/parameters";
import {
  ArtifactPageSchema,
  ArtifactRowSchema,
  ReleaseBoardSchema,
  ReleaseConfigSchema,
  ReleaseCrcrSchema,
  ReleaseIndexSchema,
  ReleaseMilestoneItemsSchema,
  ReleaseRevertsSchema,
  ReleaseStepSchema,
  ReleaseTrackerCherryPicksSchema,
} from "lib/api/releases/types";
import type { SchemaRef } from "lib/api/schema";
import { ApiResource, errorResponse, jsonResponse } from "lib/api/schema";

export const RELEASES_TAG = "releases";

// The release endpoints need no token: security is [], overriding the document's
// requirement, and the errors are those a public read has.
function publicErrors(
  ref: SchemaRef,
  invalidRequest: string,
  notFound?: string
) {
  return {
    "400": errorResponse(ref, invalidRequest),
    ...(notFound === undefined ? {} : { "404": errorResponse(ref, notFound) }),
    "500": errorResponse(
      ref,
      "The query or the config failed (internal_error)."
    ),
  };
}

// Public, but a program is refused by the Vercel bot challenge on the public path
// (app/api/README.md); the /api/authed/ shim lets it through with a GitHub token.
const CACHE_NOTE =
  "Public: a browser needs no token. A program gets the bot challenge here (429 with an HTML page) and calls the same path under `/api/authed/` instead, for example `/api/authed/releases`, with a GitHub token as for the tests API. The answer may be cached for a few minutes. The collector that fills the data runs twice a day.";

export const releasesApiOpenApi: ApiResource = {
  schemas: {
    ReleaseIndex: ReleaseIndexSchema,
    ReleaseBoard: ReleaseBoardSchema,
    ReleaseStep: ReleaseStepSchema,
    ReleaseConfig: ReleaseConfigSchema,
    ReleaseArtifact: ArtifactRowSchema,
    ReleaseArtifactPage: ArtifactPageSchema,
    ReleaseMilestoneItems: ReleaseMilestoneItemsSchema,
    ReleaseTrackerCherryPicks: ReleaseTrackerCherryPicksSchema,
    ReleaseReverts: ReleaseRevertsSchema,
    ReleaseCrcr: ReleaseCrcrSchema,
  },
  paths: (ref) => ({
    "/api/releases": {
      get: {
        operationId: "listReleases",
        tags: [RELEASES_TAG],
        security: [],
        summary: "The PyTorch releases the Release Portal tracks",
        description: `Every release the portal has recorded, newest first, with its progress (steps done out of its steps), current phase and status, and \`active\`, the releases that are not out yet, of which there can be more than one, for example a patch release while the next minor release is being prepared. Takes no parameters. ${CACHE_NOTE}`,
        parameters: releaseIndexQueryParameters(),
        responses: {
          "200": jsonResponse("The releases.", ref(ReleaseIndexSchema)),
          ...publicErrors(
            ref,
            "An unsupported parameter (invalid_parameters)."
          ),
        },
      },
    },
    "/api/releases/{version}": {
      get: {
        operationId: "getRelease",
        tags: [RELEASES_TAG],
        security: [],
        summary: "One release's board: its phases, steps and the state of each",
        description: `The release's steps from its config, grouped by phase, each with the state the collector last recorded (done, blocked, in_progress or todo), whether it is blocking, the evidence behind it, when it was checked and, for a step the portal cannot observe, what to check and where. Steps scoped to a release candidate show the state for the newest candidate seen (\`current_rc\`). A step with \`informational: true\` is shown for information only: it is not counted in \`stats\`, never blocks and does not hold back its phase or the release. \`links\` has the release's milestone, tracker issue and validation issue, from the collector's evidence (null until it has recorded them), and the resources named in the config. The portal is read-only: nothing here records a person's answer. ${CACHE_NOTE}`,
        parameters: releasePathParameters(),
        responses: {
          "200": jsonResponse("The release board.", ref(ReleaseBoardSchema)),
          ...publicErrors(
            ref,
            "A malformed version (invalid_parameters).",
            "No release has this version (not_found)."
          ),
        },
      },
    },
    "/api/releases/{version}/config": {
      get: {
        operationId: "getReleaseConfig",
        tags: [RELEASES_TAG],
        security: [],
        summary: "A release's resolved config",
        description: `The config the portal uses for the release: the shared steps (release/portal/config/steps.yml in pytorch/test-infra) merged with the release's own file, with the steps that do not apply to its type left out. ${CACHE_NOTE}`,
        parameters: releasePathParameters(),
        responses: {
          "200": jsonResponse("The resolved config.", ref(ReleaseConfigSchema)),
          ...publicErrors(
            ref,
            "A malformed version (invalid_parameters).",
            "No release has this version (not_found)."
          ),
        },
      },
    },
    "/api/releases/{version}/artifacts": {
      get: {
        operationId: "listReleaseArtifacts",
        tags: [RELEASES_TAG],
        security: [],
        summary: "A release's expected artifacts and whether each is there",
        description: `One row per expected artifact (accelerator, Python, OS, architecture and package type, per channel), as the collector last saw it on download.pytorch.org, PyPI, GitHub Container Registry and Docker Hub: present, missing, size_anomalous or unexpected. The test-channel rows are those of one release candidate: \`rc\`, else the newest that has observations (\`rc\` in the response says which). Rows come problems first. \`summary\` counts every artifact that matches channel, os and package, so the counts stay put when verdict narrows the rows. Cursor paginated. A release with no recorded artifacts answers zero counts and no rows. ${CACHE_NOTE}`,
        parameters: artifactParameters(),
        responses: {
          "200": jsonResponse(
            "One page of artifacts.",
            ref(ArtifactPageSchema)
          ),
          ...publicErrors(
            ref,
            "A missing, malformed or unsupported parameter (invalid_parameters); a malformed or unsupported cursor (invalid_cursor); or a cursor issued for a different query (cursor_query_mismatch).",
            "No release has this version (not_found)."
          ),
        },
      },
    },
    "/api/releases/{version}/crcr": {
      get: {
        operationId: "getReleaseCrcr",
        tags: [RELEASES_TAG],
        security: [],
        summary:
          "The downstream repos' CI results against the current release candidate",
        description: `One entry per downstream repo in the CRCR allowlist (L2 and above) that is opted in to release validation, as the collector recorded it for the release candidate: its level, the release candidate, passed, failed or no_result (opted in, nothing reported), a one-line summary with the failing jobs and a link to each job's log, the run to look at and when it finished, and \`hud_url\`, the repo's release view on HUD, null until HUD has one. Failed repos come first, then repos with no result. \`rc\` is the current release candidate: the newest one the collector has recorded a CRCR observation for, even when no repo has a result for it yet, so a new release candidate replaces the previous one's results at once. \`summary\` counts the repos listed. A release the collector has recorded nothing for answers a null \`rc\`, zero counts and no repos. The results are informational: a downstream failure does not block the release, each downstream repo owns its failures (RFC-0050), and the release manager makes the go or no-go call. ${CACHE_NOTE}`,
        parameters: releasePathParameters(),
        responses: {
          "200": jsonResponse(
            "The downstream results.",
            ref(ReleaseCrcrSchema)
          ),
          ...publicErrors(
            ref,
            "A malformed version (invalid_parameters).",
            "No release has this version (not_found)."
          ),
        },
      },
    },
    "/api/releases/{version}/milestone": {
      get: {
        operationId: "getReleaseMilestoneItems",
        tags: [RELEASES_TAG],
        security: [],
        summary: "A release's outstanding milestone issues and pull requests",
        description: `The latest collector scan of the release's GitHub milestone. Each outstanding item is either still open or was closed on main after branch cut but is not yet on the release branch. A null \`milestone\` and \`last_checked\` mean the collector has not scanned this release yet; they do not mean the milestone is empty. ${CACHE_NOTE}`,
        parameters: releasePathParameters(),
        responses: {
          "200": jsonResponse(
            "The latest milestone scan.",
            ref(ReleaseMilestoneItemsSchema)
          ),
          ...publicErrors(
            ref,
            "A malformed version (invalid_parameters).",
            "No release has this version (not_found)."
          ),
        },
      },
    },
    "/api/releases/{version}/cherry-picks": {
      get: {
        operationId: "getReleaseTrackerCherryPicks",
        tags: [RELEASES_TAG],
        security: [],
        summary: "A release tracker's outstanding cherry-pick requests",
        description: `The latest collector scan for each release step that reads tracker comments using the standard \`Link to release branch PR:\` field. An entry remains outstanding while its release-branch pull request is open. A request targeting a different branch remains visible with \`wrong_branch\`; a link that does not identify a pull request remains visible with \`unresolved\`. Neither case can silently pass the check. A missing step means the collector has not scanned it yet. ${CACHE_NOTE}`,
        parameters: releasePathParameters(),
        responses: {
          "200": jsonResponse(
            "The latest tracker cherry-pick scan.",
            ref(ReleaseTrackerCherryPicksSchema)
          ),
          ...publicErrors(
            ref,
            "A malformed version (invalid_parameters).",
            "No release has this version (not_found)."
          ),
        },
      },
    },
    "/api/releases/{version}/reverts": {
      get: {
        operationId: "getReleaseReverts",
        tags: [RELEASES_TAG],
        security: [],
        summary:
          "A release's pending reverts: reverts on main missing from its branch",
        description: `The latest collector comparison of main with the release branch. \`pending\` lists the reverts on main of a commit that shipped in a release candidate and is not reverted on the branch: each may need to be cherry-picked. The other reverts on main are only counted in \`by_status\`. A null \`last_checked\` means the collector has not scanned this release yet; it does not mean nothing is pending. ${CACHE_NOTE}`,
        parameters: releasePathParameters(),
        responses: {
          "200": jsonResponse(
            "The latest scan of pending reverts.",
            ref(ReleaseRevertsSchema)
          ),
          ...publicErrors(
            ref,
            "A malformed version (invalid_parameters).",
            "No release has this version (not_found)."
          ),
        },
      },
    },
  }),
};
