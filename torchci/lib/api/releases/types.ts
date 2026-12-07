import { PaginationSchema } from "lib/api/schema";
import { z } from "zod/v4";

// Response schemas of the release endpoints. Every field has a description: the
// OpenAPI document is generated from them.

export const STEP_STATUSES = [
  "done",
  "blocked",
  "in_progress",
  "todo",
] as const;
export const ARTIFACT_VERDICTS = [
  "present",
  "missing",
  "size_anomalous",
  "unexpected",
] as const;
export const RELEASE_TYPES = ["minor", "patch"] as const;
export const TIERS = ["A", "S", "K", "M"] as const;

export const VersionSchema = z
  .string()
  .regex(/^\d+\.\d+\.\d+$/, {
    error: "version must look like 2.16.0 (major.minor.patch)",
  })
  .describe("Release version, for example 2.16.0 or 2.15.1.");

const NextMilestoneSchema = z
  .object({
    name: z.string().describe("Branch cut, Final RC or GA."),
    date: z.string().describe("Planned date, YYYY-MM-DD."),
  })
  .nullable()
  .describe(
    "The next planned milestone that is today or later; null when none is dated or all have passed."
  );

const ReleaseStatusSchema = z
  .enum(STEP_STATUSES)
  .describe(
    "done when every step is done, the release tag v<version> exists (the release is completed) or the patch release is cancelled; blocked when a step is blocking; in_progress when some step has started; otherwise todo."
  );

const ReleaseIndexEntrySchema = z
  .object({
    version: VersionSchema,
    type: z
      .enum(RELEASE_TYPES)
      .describe("A release X.Y.0 is minor; X.Y.Z with Z above 0 is patch."),
    branch: z.string().describe("The release branch, release/X.Y."),
    ga_date: z
      .string()
      .nullable()
      .describe("The planned release date, YYYY-MM-DD; null until one is set."),
    ga_planned: z
      .boolean()
      .describe(
        "True while the release is not out; false once it is completed (every step is done or the release tag exists) or cancelled."
      ),
    progress: z
      .object({
        done: z.number().int().describe("Steps that are done."),
        total: z
          .number()
          .int()
          .describe("Steps of the release's resolved config."),
      })
      .describe("Steps done out of the release's steps."),
    phase: z
      .string()
      .describe(
        "The phase of the first step that is not done, Released when every step is done or the release tag exists, or Cancelled when the dev-discuss post that there will be no patch release exists."
      ),
    status: ReleaseStatusSchema,
  })
  .describe("One release in the index.");

const ActiveReleaseSchema = z
  .object({
    version: VersionSchema,
    phase: z.string().describe("The release's current phase."),
    blocking: z.number().int().describe("Steps that are blocking the release."),
    next_milestone: NextMilestoneSchema,
  })
  .describe("A release that is not out yet.");

export const ReleaseIndexSchema = z
  .object({
    active: z
      .array(ActiveReleaseSchema)
      .describe(
        "Releases that are not out yet, newest first. More than one can be in flight, for example a patch release while the next minor release is being prepared."
      ),
    releases: z
      .array(ReleaseIndexEntrySchema)
      .describe("Every release the portal has recorded, newest first."),
    pagination: PaginationSchema.describe(
      "Always null in both directions: the index is not paginated."
    ),
  })
  .describe("The releases the portal tracks.");

const EvidenceSchema = z
  .object({
    text: z.string().describe("One line saying what the check found."),
    url: z
      .string()
      .nullable()
      .describe("A link that shows it; null when there is none."),
  })
  .nullable()
  .describe(
    "What the last check found; null before the step was first checked."
  );

const ManualSchema = z
  .object({
    what_to_check: z.string().describe("What a person has to look at."),
    link: z
      .string()
      .nullable()
      .describe(
        "Where to look; null while it depends on a link that does not exist yet."
      ),
  })
  .nullable()
  .describe(
    "For a step the portal cannot observe: what to check and where. The portal never records a person's answer. Null for a step with an automatic check."
  );

export const ReleaseStepSchema = z
  .object({
    id: z.string().describe("Step id, phase.number, for example 2.3."),
    name: z.string().describe("What the step is."),
    tier: z
      .enum(TIERS)
      .describe(
        "How the work is done today: A automated, S scripted, K skill-assisted, M manual."
      ),
    owner: z.string().describe("The role that owns the step."),
    rc: z
      .string()
      .nullable()
      .describe(
        "The release candidate the state is for, for example rc9, when the step is scoped to one; null otherwise."
      ),
    status: z
      .enum(STEP_STATUSES)
      .describe("The step's state; todo before it was first checked."),
    informational: z
      .boolean()
      .describe(
        "True for a step that is shown for information only: it is not counted in the stats, never blocks and does not hold back the release; its status is not work to do."
      ),
    blocking: z
      .boolean()
      .describe("Whether the step is blocking the go or no-go call."),
    depends_on: z
      .array(z.string())
      .describe("Ids of the steps this one waits for."),
    due: z
      .string()
      .nullable()
      .describe(
        "The planned due date, YYYY-MM-DD; null when it has none or its anchor date is not set."
      ),
    runbook: z
      .record(z.string(), z.string())
      .nullable()
      .describe(
        "How to do the step: a script, a skill or a URL; null when none is given."
      ),
    evidence: EvidenceSchema,
    manual: ManualSchema,
    last_checked: z
      .string()
      .nullable()
      .describe(
        "When the step was last checked, ISO 8601 UTC; null before the first check."
      ),
  })
  .describe("One step of a release.");

const ReleasePhaseSchema = z
  .object({
    id: z.number().int().describe("Phase number."),
    name: z.string().describe("Phase name."),
    collapsed: z
      .boolean()
      .describe(
        "True when every step of the phase is done, so a page can fold it."
      ),
    steps: z.array(ReleaseStepSchema).describe("The phase's steps, in order."),
  })
  .describe("A phase of a release and its steps.");

export const ReleaseBoardSchema = z
  .object({
    version: VersionSchema,
    type: z.enum(RELEASE_TYPES).describe("minor or patch."),
    branch: z.string().describe("The release branch, release/X.Y."),
    phase: z
      .string()
      .describe(
        "The release's canonical current phase, or Released once the final version tag exists."
      ),
    current_rc: z
      .string()
      .nullable()
      .describe(
        "The newest release candidate the portal has seen, for example rc9; null before the first."
      ),
    links: z
      .record(z.string(), z.string().nullable())
      .describe(
        "Where to find the release's things: tracker_issue, validation_issue and milestone, from the evidence the collector recorded; the resources named in the config (wheels, libtorch, docs, release_notes, build_matrix); hud, the HUD page of the release branch's commits; artifacts, the URL of this release's artifact matrix page on HUD. A link that does not exist yet is null."
      ),
    stats: z
      .object({
        done: z.number().int().describe("Steps that are done."),
        total: z.number().int().describe("Steps of the release."),
        blocking: z.number().int().describe("Steps that are blocking."),
        next_milestone: NextMilestoneSchema,
        last_checked: z
          .string()
          .nullable()
          .describe(
            "The newest check of any step, ISO 8601 UTC; null before the first."
          ),
      })
      .describe("Counts for the board's header."),
    phases: z
      .array(ReleasePhaseSchema)
      .describe("The release's phases in order."),
  })
  .describe("A release's progress: its phases, steps and the state of each.");

const MilestoneItemSchema = z
  .object({
    number: z
      .number()
      .int()
      .positive()
      .describe("GitHub issue or pull request number."),
    kind: z
      .enum(["issue", "pull_request"])
      .describe("Whether the milestone item is an issue or pull request."),
    title: z.string().describe("The GitHub item's title."),
    url: z.string().describe("The GitHub item's canonical URL."),
    state: z.string().describe("The state GitHub reported for the item."),
    reason: z
      .string()
      .describe("Why the collector considers the item outstanding."),
  })
  .describe("One outstanding milestone issue or pull request.");

// The collector persists this exact object in release_event.details. It remains
// separate from the public response so the API can add its path identity and
// observation time without making storage details part of the contract.
export const CollectedMilestoneItemsSchema = z.object({
  milestone: z.number().int().positive(),
  branch: z.string(),
  branch_cut: z.boolean(),
  issues: z.number().int().nonnegative(),
  by_reason: z.record(z.string(), z.number().int().nonnegative()),
  outstanding: z.array(MilestoneItemSchema),
});

export const ReleaseMilestoneItemsSchema = z
  .object({
    version: VersionSchema,
    milestone: z
      .number()
      .int()
      .positive()
      .nullable()
      .describe("The release's GitHub milestone; null before the first scan."),
    branch: z
      .string()
      .describe(
        "The release branch the collector compared against, or the configured branch before the first scan."
      ),
    branch_cut: z
      .boolean()
      .nullable()
      .describe(
        "Whether that branch existed at the latest scan; null before it."
      ),
    issues: z
      .number()
      .int()
      .nonnegative()
      .nullable()
      .describe(
        "Items the collector found in the milestone; null before its first scan."
      ),
    by_reason: z
      .record(z.string(), z.number().int().nonnegative())
      .describe("Every milestone item counted by the collector's disposition."),
    outstanding: z
      .array(MilestoneItemSchema)
      .describe("Items still open or not yet on the release branch."),
    last_checked: z
      .string()
      .nullable()
      .describe("When the collector last scanned the milestone, ISO 8601 UTC."),
  })
  .describe(
    "The latest milestone scan for a release. A null milestone and last_checked mean the collector has not scanned it yet, not that it found no outstanding items."
  );

const ReleaseTrackerSchema = z
  .object({
    number: z.number().int().positive().describe("GitHub issue number."),
    title: z.string().describe("GitHub issue title."),
    url: z.string().describe("GitHub issue URL."),
    state: z.string().describe("GitHub issue state."),
  })
  .describe("The release tracker the collector scanned.");

const CherryPickRequestSchema = z
  .object({
    release_pr: z
      .number()
      .int()
      .positive()
      .describe("The pull request targeting the release branch."),
    release_pr_url: z.string().describe("That pull request's GitHub URL."),
    title: z.string().describe("The release-branch pull request title."),
    target_branch: z
      .string()
      .nullable()
      .describe("The pull request base branch, if GitHub reported one."),
    status: z
      .enum(["open", "wrong_branch"])
      .describe(
        "open when the PR targets the configured release branch; wrong_branch when it is still open but targets a different branch."
      ),
    comment_url: z
      .string()
      .nullable()
      .describe("The release tracker comment that declared the request."),
    author: z
      .string()
      .nullable()
      .describe("The tracker-comment author, if GitHub reported one."),
    category: z
      .string()
      .nullable()
      .describe("The tracker comment's Criteria Category, if present."),
    trunk_pr: z
      .number()
      .int()
      .positive()
      .nullable()
      .describe("The linked landed trunk PR, if the comment names one."),
    trunk_pr_url: z
      .string()
      .nullable()
      .describe("That trunk pull request's GitHub URL, if present."),
  })
  .describe("One still-open cherry-pick request declared on the release tracker.");

export const CollectedTrackerCherryPicksSchema = z.object({
  tracker: ReleaseTrackerSchema.nullable(),
  branch: z.string(),
  open: z.array(CherryPickRequestSchema),
});

export const ReleaseTrackerCherryPicksSchema = z
  .object({
    version: VersionSchema,
    branch: z
      .string()
      .describe(
        "The release branch the collector expected the pull requests to target."
      ),
    tracker: ReleaseTrackerSchema.nullable().describe(
      "The release tracker scanned by the collector; null before the tracker can be discovered."
    ),
    open: z
      .array(CherryPickRequestSchema)
      .describe(
        "Open release-branch cherry-pick requests. Entries with a different target branch remain visible as wrong_branch."
      ),
    last_checked: z
      .string()
      .nullable()
      .describe("When the collector last scanned the tracker, ISO 8601 UTC."),
  })
  .describe(
    "The latest scan of open cherry-pick requests declared by a release tracker. A null last_checked means the collector has not scanned the release yet."
  );

// One revert as the collector persists it in the details of a
// reverts_missing_from_branch step. Rows written before the collector recorded
// reverted_pr do not have it; the reader takes the number from the title then.
const CollectedRevertSchema = z.object({
  commit: z.string(),
  title: z.string(),
  url: z.string(),
  status: z.string(),
  reverted_commit: z.string().nullable(),
  reverted_pr: z.number().int().positive().nullable().optional(),
  rc_tags: z.array(z.string()),
});

export const CollectedRevertsSchema = z.object({
  branch: z.string(),
  reverts_on_main_not_on_branch: z.number().int().nonnegative(),
  by_status: z.record(z.string(), z.number().int().nonnegative()),
  reverts: z.array(CollectedRevertSchema),
});

const PendingRevertSchema = z
  .object({
    reverted_pr: z
      .number()
      .int()
      .positive()
      .nullable()
      .describe(
        "The pull request whose commit was reverted, or null when the revert does not name it."
      ),
    reverted_pr_url: z
      .string()
      .nullable()
      .describe("That pull request's URL, or null."),
    title: z
      .string()
      .describe(
        'The title of the reverted change: the revert\'s title without Revert "..." and the PR number, or the whole revert title when it has another form.'
      ),
    revert_commit: z.string().describe("The revert's commit on main."),
    revert_commit_url: z.string().describe("That commit on GitHub."),
    reverted_commit: z
      .string()
      .nullable()
      .describe("The commit the revert undoes, when the revert names it."),
    rc_tags: z
      .array(z.string())
      .describe("The release candidate tags that contain the reverted commit."),
    status: z
      .string()
      .describe(
        "Why the revert is pending: in_release_candidate, the reverted commit shipped in a release candidate and the revert is not on the release branch."
      ),
  })
  .describe(
    "A revert on main of a commit in a release candidate, missing from the release branch."
  );

export const ReleaseRevertsSchema = z
  .object({
    version: VersionSchema,
    branch: z
      .string()
      .describe(
        "The release branch the collector compared against main, or the configured branch before the first scan."
      ),
    reverts_on_main_not_on_branch: z
      .number()
      .int()
      .nonnegative()
      .nullable()
      .describe(
        "Every revert on main that is not on the branch, pending or not; null before the first scan."
      ),
    by_status: z
      .record(z.string(), z.number().int().nonnegative())
      .describe(
        "Those reverts counted by status: in_release_candidate (pending), cherry_picked, or not_needed (the branch never had the reverted commit)."
      ),
    pending: z
      .array(PendingRevertSchema)
      .describe("The reverts that may need to be cherry-picked to the branch."),
    last_checked: z
      .string()
      .nullable()
      .describe("When the collector last compared the branch, ISO 8601 UTC."),
  })
  .describe(
    "The latest scan of the reverts on main missing from a release branch. A null last_checked means the collector has not scanned the release yet, not that nothing is pending."
  );

const ConfigStepSchema = z
  .object({
    id: z.string().describe("Step id."),
    phase: z.number().int().describe("Phase number."),
    name: z.string().describe("Step name."),
    tier: z.enum(TIERS).describe("How the work is done today."),
    owner: z.string().describe("Owning role."),
    rc_scoped: z
      .boolean()
      .optional()
      .describe(
        "Whether the step has a separate state for each release candidate."
      ),
    informational: z
      .boolean()
      .optional()
      .describe(
        "Whether the step is for information only: not counted in the steps done, never blocking."
      ),
    cancels_release: z
      .boolean()
      .optional()
      .describe(
        "Whether the step, once done, ends the release without a tag: it is shown as Cancelled. Only for steps of patch releases."
      ),
    ends_phase: z
      .boolean()
      .optional()
      .describe(
        "Whether the step, once done, ends its phase: the release moves on to the next phase although other steps of the phase are still open."
      ),
    blocks_until_branch_cut: z
      .boolean()
      .optional()
      .describe(
        "Whether the step's blocking flag (shown in red) only counts until the release branch exists. Only for steps of minor releases."
      ),
    blocks_in_phase: z
      .boolean()
      .optional()
      .describe(
        "Whether the step is blocking once the release is in the step's phase (or a later one) and its collector has recorded it as not done, whatever blocking flag the collector wrote."
      ),
    depends_on: z
      .array(z.string())
      .optional()
      .describe("Step ids this step waits for."),
    due: z
      .object({
        anchor: z.string().describe("branch_cut, final_rc or ga."),
        offset_days: z
          .number()
          .int()
          .describe("Days from the anchor's date; negative is before."),
      })
      .optional()
      .describe("When the step is due, relative to a milestone date."),
    runbook: z
      .record(z.string(), z.string())
      .optional()
      .describe("A script, skill or URL."),
    types: z
      .array(z.enum(RELEASE_TYPES))
      .optional()
      .describe("Release types the step applies to; absent means both."),
    window: z
      .object({
        opens: z
          .string()
          .optional()
          .describe(
            "branch_cut: the step is live once the release branch exists."
          ),
        closes: z
          .string()
          .optional()
          .describe("ga: the step is over once the release tag exists."),
      })
      .optional()
      .describe("When the step is live."),
    check: z
      .record(z.string(), z.unknown())
      .describe("How the portal observes the step: a type and its parameters."),
  })
  .describe("A step of the resolved config.");

export const ReleaseConfigSchema = z
  .object({
    version: z.number().int().describe("Config schema version."),
    release: VersionSchema,
    type: z.enum(RELEASE_TYPES).describe("minor or patch."),
    branch: z.string().describe("The release branch."),
    dates: z
      .record(z.string(), z.string().nullable())
      .describe(
        "Planned dates by milestone (branch_cut, final_rc, ga), YYYY-MM-DD or null."
      ),
    links: z
      .record(z.string(), z.union([z.string(), z.number()]).nullable())
      .describe(
        "Links set by hand in the release file; null means the link of the collector's evidence is used."
      ),
    versions: z
      .object({
        triton: z.string().nullable(),
        torchvision: z.string().nullable(),
        torchaudio: z.string().nullable(),
      })
      .describe(
        "The versions that ship with the release. triton is null until the release file sets it; torchvision and torchaudio are null when the library is not part of the release."
      ),
    discovery: z
      .record(z.string(), z.unknown())
      .describe(
        "The rules that find the release's milestone, tracker issue and validation issue."
      ),
    resources: z
      .record(z.string(), z.unknown())
      .describe("The link templates shown on the board."),
    phases: z
      .array(
        z.object({
          id: z.number().int().describe("Phase number."),
          name: z.string().describe("Phase name."),
          starts: z
            .enum(["branch_cut", "final_rc", "ga"])
            .optional()
            .describe(
              "The milestone date the phase starts on at the latest: from that date the release is in this phase (or a later one), whatever is still open in the phases before it."
            ),
        })
      )
      .describe("The phases."),
    steps: z
      .array(ConfigStepSchema)
      .describe("The steps that apply to this release."),
  })
  .describe(
    "The release's config after merging release/portal/config/steps.yml with the release's own file, as the portal uses it. Steps that do not apply to the release's type are left out."
  );

export const ArtifactRowSchema = z
  .object({
    source: z
      .string()
      .describe(
        "Publication destination: download.pytorch.org, pypi or dockerhub."
      ),
    variant: z
      .string()
      .describe(
        "Artifact edition, such as shared-with-deps or cudnn9-runtime; empty for ordinary wheels."
      ),
    package: z.string().describe("wheel, libtorch or docker."),
    project: z
      .string()
      .describe("The project, for example torch or torchvision."),
    channel: z
      .string()
      .describe(
        "test for release candidates, release for the final artifacts."
      ),
    rc: z
      .string()
      .nullable()
      .describe(
        "The release candidate the artifact was observed for, for example rc3; null for the release channel."
      ),
    accelerator: z.string().describe("cpu, cu130, rocm7.1, xpu, ..."),
    python: z
      .string()
      .describe(
        "The Python tag, for example 3.14 or 3.14t; empty for libtorch and docker."
      ),
    os: z.string().describe("linux, windows or macos."),
    arch: z.string().describe("x86_64, aarch64 or arm64."),
    verdict: z
      .enum(ARTIFACT_VERDICTS)
      .describe(
        "present: found as expected. missing: expected and not found. size_anomalous: found, but its size differs from the same artifact of the previous release by more than 35%, or a wheel selected for PyPI exceeds 850 MB. unexpected: found and not expected."
      ),
    size_bytes: z
      .number()
      .int()
      .nullable()
      .describe("The observed size; null when missing."),
    vs_previous_pct: z
      .number()
      .nullable()
      .describe(
        "Size change against the same artifact in the previous release, in percent; null when there is none."
      ),
    evidence: z
      .object({
        url: z
          .string()
          .nullable()
          .describe(
            "The URL checked: where it was expected, or where it was found."
          ),
        http_status: z
          .number()
          .int()
          .nullable()
          .describe(
            "The status of the check, for example 404 for a missing wheel."
          ),
      })
      .describe("What the collector saw."),
  })
  .describe(
    "One expected or unexpected release artifact and what the collector found."
  );

export const ArtifactPageSchema = z
  .object({
    rc: z
      .string()
      .nullable()
      .describe(
        "The release candidate the test-channel rows and the counts are for: the rc parameter, else the newest release candidate with observations. null when the release has none."
      ),
    summary: z
      .object({
        expected: z
          .number()
          .int()
          .describe(
            "Expected artifacts in the selection, excluding unexpected publications."
          ),
        present: z.number().int().describe("Of them, present."),
        missing: z.number().int().describe("Of them, missing."),
        size_anomalous: z.number().int().describe("Of them, size_anomalous."),
        unexpected: z.number().int().describe("Of them, unexpected."),
      })
      .describe(
        "Counts over every artifact that matches channel, os and package, whatever verdict and page; verdict narrows only the rows."
      ),
    rows: z
      .array(ArtifactRowSchema)
      .describe(
        "The page's artifacts, problems first: missing, size_anomalous, unexpected, then present."
      ),
    pagination: PaginationSchema,
  })
  .describe("A release's artifacts: the counts and one page of rows.");

export const CRCR_RESULTS = ["passed", "failed", "no_result"] as const;
export const CRCR_LEVELS = ["L2", "L3", "L4"] as const;

const CrcrFailingJobSchema = z
  .object({
    name: z.string().describe("The downstream job's name."),
    url: z
      .string()
      .nullable()
      .describe(
        "A link to the job's log; null when the downstream repo reported none."
      ),
  })
  .describe("A downstream job that failed.");

// One downstream repo's result for a release candidate, as the collector records it
// for the crcr_summary step. hud_url is not recorded: the API derives it from repo.
const CollectedCrcrRepoSchema = z.object({
  repo: z
    .string()
    .regex(/^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/, {
      error: "repo must look like org/name",
    })
    .describe("The downstream repo, org/name, for example vllm-project/vllm."),
  level: z
    .enum(CRCR_LEVELS)
    .describe(
      "The repo's CRCR level. Only L2 and above are on the allowlist, so only these appear."
    ),
  rc: z
    .string()
    .regex(/^rc\d+$/, { error: "rc must look like rc1" })
    .describe(
      "The release candidate the run was triggered for, for example rc9."
    ),
  result: z
    .enum(CRCR_RESULTS)
    .describe(
      "passed or failed once the repo's run has finished; no_result when the repo is opted in and has reported nothing for the release candidate, so a silent repo shows. There is no running state."
    ),
  summary: z
    .string()
    .describe(
      "One line: how many of the run's jobs failed, or passed; for no_result, that nothing was reported."
    ),
  failing_jobs: z
    .array(CrcrFailingJobSchema)
    .describe("The jobs that failed; empty for a passed result."),
  owner: z
    .string()
    .nullable()
    .describe(
      "Who owns the repo's failures (RFC-0050), for example its CI on-call; null when unknown."
    ),
  run_url: z
    .string()
    .nullable()
    .describe(
      "A link to the downstream workflow run; null when there is none."
    ),
  finished_at: z
    .string()
    .nullable()
    .describe(
      "When the run finished, ISO 8601 UTC: the repo's last run; null for no_result."
    ),
});

export const CrcrRepoSchema = CollectedCrcrRepoSchema.extend({
  hud_url: z
    .string()
    .nullable()
    .describe(
      "The repo's release view on HUD for this release, with its CRCR results in more detail. Null until HUD has that view: the repo page does not read a release yet."
    ),
}).describe("One downstream repo's result for the release candidate.");

// The collector persists this object in release_event.details of the crcr_summary
// step, one row per release candidate. The counts are not stored: the API computes
// them from the repos, so they cannot disagree. A repo is listed once, as the contract
// says: a duplicate record would show it twice and count it twice. GitHub names are
// case-insensitive, so Ascend/pytorch and ascend/pytorch are the same repo.
export const CollectedCrcrResultsSchema = z
  .object({
    repos: z.array(CollectedCrcrRepoSchema),
  })
  .refine(
    ({ repos }) =>
      new Set(repos.map(({ repo }) => repo.toLowerCase())).size ===
      repos.length,
    { error: "repos must list each repo once" }
  );

export const ReleaseCrcrSchema = z
  .object({
    rc: z
      .string()
      .regex(/^rc\d+$/, { error: "rc must look like rc1" })
      .nullable()
      .describe(
        "The current release candidate: the newest one the collector has recorded a CRCR observation for, even when no repo has a result for it yet. null when it has recorded none."
      ),
    summary: z
      .object({
        repos: z.number().int().describe("Downstream repos in the list."),
        passing: z.number().int().describe("Of them, passed."),
        failing: z.number().int().describe("Of them, failed."),
        no_result: z
          .number()
          .int()
          .describe("Of them, with no result for the release candidate."),
      })
      .describe("Counts over repos."),
    repos: z
      .array(CrcrRepoSchema)
      .describe(
        "One entry per downstream repo the collector recorded for the release candidate: the opted-in repos that have a result and those that have none. Failed first, then no_result, then passed, each by repo name. A repo with several runs for the same release candidate shows its newest workflow run, with each job's final attempt."
      ),
  })
  .describe(
    "The CI results of the downstream repos in the CRCR allowlist (L2 and above) against the current release candidate. Informational: a downstream failure does not block the release, and the release manager makes the go or no-go call."
  );

export type ReleaseIndex = z.infer<typeof ReleaseIndexSchema>;
export type ReleaseBoard = z.infer<typeof ReleaseBoardSchema>;
export type ReleaseStep = z.infer<typeof ReleaseStepSchema>;
export type ReleaseConfig = z.infer<typeof ReleaseConfigSchema>;
export type ArtifactRow = z.infer<typeof ArtifactRowSchema>;
export type ArtifactPage = z.infer<typeof ArtifactPageSchema>;
export type ReleaseMilestoneItems = z.infer<typeof ReleaseMilestoneItemsSchema>;
export type ReleaseTrackerCherryPicks = z.infer<
  typeof ReleaseTrackerCherryPicksSchema
>;
export type ReleaseReverts = z.infer<typeof ReleaseRevertsSchema>;
export type PendingRevert = z.infer<typeof PendingRevertSchema>;
export type CollectedRevert = z.infer<typeof CollectedRevertSchema>;
export type CrcrRepo = z.infer<typeof CrcrRepoSchema>;
export type ReleaseCrcr = z.infer<typeof ReleaseCrcrSchema>;
