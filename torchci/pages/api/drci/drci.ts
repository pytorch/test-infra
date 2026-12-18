import { PutObjectCommand } from "@aws-sdk/client-s3";
import dayjs from "dayjs";
import utc from "dayjs/plugin/utc";
import {
  ADVISOR_PENDING_ALT_ATTR,
  DispatchMark,
} from "lib/advisor/advisorBadge";
import { buildAdvisorVerdictLines } from "lib/advisor/advisorComment";
import {
  autoDispatchAdvisorForNewFailures,
  autoDispatchEnabled,
  readDispatchStates,
  signalKeyForJob,
  toDispatchMark,
} from "lib/advisor/advisorDispatch";
import {
  awaitingVerdictJobIds,
  extractSuppressed,
  suppressibleJobIds,
} from "lib/advisor/advisorSuppression";
import {
  fetchAdvisorVerdictRows,
  shouldReadAdvisorVerdicts,
} from "lib/advisor/advisorVerdictSource";
import { AdvisorVerdictRow } from "lib/advisorVerdictUtils";
import { fetchJSON, isPyTorchPyTorch, isTime0 } from "lib/bot/utils";
import { queryClickhouse, queryClickhouseSaved } from "lib/clickhouse";
import {
  CRCR_JOBS_IN_FLIGHT,
  crcrSectionForSweep,
  crcrSectionHasBlocks,
  isCrcrInFlight,
  latestAttemptsForHead,
} from "lib/crcr/crcrComment";
import { buildCrcrTriageLines } from "lib/crcr/crcrTriage";
import { CrcrAllowlist, fetchCrcrAllowlist } from "lib/crcrAllowlist";
import {
  CANCELLED_STEP_ERROR,
  DRCI_COMMENT_AUTHOR,
  fetchPRLabels,
  FLAKY_RULES_JSON,
  formDrciComment,
  formDrciSevBody,
  getActiveSEVs,
  getDrciComment,
  getPRMergeCommits,
  getPrStatusForCi,
  getSuppressedLabels,
  hasSimilarFailures,
  hasSimilarFailuresInSamePR,
  HUD_URL,
  isExcludedFromAdvisor,
  isExcludedFromBrokenTrunk,
  isExcludedFromFlakiness,
  isExcludedFromSimilarityPostProcessing,
  isInfraFlakyJob,
  isLogClassifierFailed,
  NUM_MINUTES,
  OWNER,
} from "lib/drciUtils";
import { fetchCommitTimestamp } from "lib/fetchCommit";
import fetchIssuesByLabel from "lib/fetchIssuesByLabel";
import fetchPR from "lib/fetchPR";
import {
  fetchCrcrActivityPRs,
  fetchCrcrWorkflows,
  fetchFailedJobsFromCommits,
  fetchJobNamesFromCommits,
  fetchRecentWorkflows,
} from "lib/fetchRecentWorkflows";
import {
  getOctokit,
  getOctokitWithUserToken,
  getPrStatusOctokit,
} from "lib/github";
import { buildGreenlightSections } from "lib/greenlight/greenlightComment";
import {
  GREENLIGHT_PENDING_ALT_ATTR,
  PR_REVIEW_PENDING_ALT_ATTR,
} from "lib/greenlight/greenlightSweep";
import {
  backfillMissingLog,
  getDisabledTestIssues,
  getOpenUnstableIssues,
  isDisabledTest,
  isDisabledTestMentionedInPR,
  isRecentlyCloseDisabledTest,
  isSameFailure,
  isUnstableJob,
  removeCancelledJobAfterRetry,
  removeJobNameSuffix,
} from "lib/jobUtils";
import {
  buildPrReviewSections,
  prReviewSectionForCi,
} from "lib/prReview/prReviewComment";
import {
  fetchPrReviewHeadVerdicts,
  maybePromoteToReadyForReview,
  PromotionOutcome,
  PrReviewHeadVerdictRow,
  withStaleReviewNote,
} from "lib/prReview/readyForReviewPromotion";
import { extractPrStatusSection } from "lib/prStatus";
import { drCIRateLimitExceeded, incrementDrCIRateLimit } from "lib/rateLimit";
import { getS3Client } from "lib/s3";
import { IssueData, PRandJobs, RecentWorkflowsData } from "lib/types";
import _ from "lodash";
import type { NextApiRequest, NextApiResponse } from "next";
import { Octokit } from "octokit";
dayjs.extend(utc);
export interface FlakyRule {
  name: string;
  captures: string[];
}

export interface UpdateCommentBody {
  repo: string;
  org?: string;
}

// Attempt to set the maxDuration of this serveless function on Vercel https://vercel.com/docs/functions/configuring-functions/duration,
// also according to https://vercel.com/docs/functions/runtimes#max-duration, the max duration
// for an enterprise account is 900
export const config = {
  maxDuration: 900,
};

function validateOrg(org: string | undefined): string {
  if (!org) {
    // Default to existing behavior.
    // TODO: Remove this fallback soon after this PR is merged
    return OWNER;
  }

  const normalizedOrg = org.toLowerCase();
  if (normalizedOrg === "pytorch" || normalizedOrg === "meta-pytorch") {
    return normalizedOrg;
  }

  throw new Error(
    `Invalid org: ${org}. Only 'pytorch' and 'meta-pytorch' are allowed.`
  );
}

export default async function handler(
  req: NextApiRequest,
  res: NextApiResponse<{
    [pr: number]: { [cat: string]: RecentWorkflowsData[] };
  }>
) {
  const authorization = req.headers.authorization;
  const botKey = process.env.DRCI_BOT_KEY;

  // `botKey &&` matters: without it an unset DRCI_BOT_KEY makes the comparison
  // undefined == undefined for a caller that sent no header, and every
  // anonymous request is admitted as the bot.
  if (botKey && authorization === botKey) {
    // Dr. CI bot key is used to update the comment, probably called from the
    // update Dr. CI workflow
  } else if (authorization) {
    // Authorization provided, probably a user calling it.
    // Check that they are only updating a single PR
    const { prNumber } = req.query;
    if (prNumber === undefined) {
      res.status(403).end();
      return;
    }
    // Resolving the caller talks to GitHub and to the rate limiter, either of
    // which can throw. Uncaught, that leaves the function with no response and
    // the platform answers 500, which names no cause -- and trymerge reads any
    // failure of this endpoint as "no classifications", so it degrades quietly.
    // Answer a status that says which half failed.
    try {
      // Check if they exceed the rate limit
      const userOctokit = await getOctokitWithUserToken(
        authorization as string
      );
      const user = await userOctokit.rest.users.getAuthenticated();
      if (await drCIRateLimitExceeded(user.data.login)) {
        res.status(429).end();
        return;
      }
      // This insert IS the per-user limit, so a failed one must refuse rather
      // than serve: reads and writes use separate ClickHouse credentials, so a
      // lost INSERT permission can persist while the read above keeps
      // answering, and every authenticated user would drive unbounded work
      // under the service's own bot credentials without consuming quota. The
      // bot-key path never reaches this limiter, so refusing here does not
      // touch the scheduled comment updates.
      await incrementDrCIRateLimit(user.data.login);
    } catch (error) {
      // Only GitHub saying the credential is bad is an auth failure. A
      // ClickHouse or network fault means this endpoint could not reach its
      // dependencies, which is ours, not the caller's. Messages are fixed --
      // dependency exception text can name backends, hosts and queries -- and
      // the detail stays in the server log.
      if ((error as { status?: number }).status === 401) {
        console.error("Dr.CI rejected the caller's credential:", error);
        res.setHeader("WWW-Authenticate", "Bearer");
        res.status(401).json({ error: "Invalid credentials" } as any);
      } else {
        console.error("Dr.CI could not resolve the caller:", error);
        res
          .status(503)
          .json({ error: "Authentication service unavailable" } as any);
      }
      return;
    }
  } else {
    // No authorization provided, return 403
    res.status(403).end();
    return;
  }

  const { prNumber } = req.query;
  const { repo, org }: UpdateCommentBody = req.body;

  try {
    const validatedOrg = validateOrg(org);
    const octokit = await getOctokit(validatedOrg, repo);

    const failures = await updateDrciComments(
      octokit,
      validatedOrg,
      repo,
      prNumber ? [parseInt(prNumber as string)] : []
    );
    return res.status(200).json(failures);
  } catch (error) {
    console.error("Error in Dr.CI handler:", error);
    res.status(400).json({ error: (error as Error).message } as any);
    return;
  }
}

export async function updateDrciComments(
  octokit: Octokit,
  owner: string = "pytorch",
  repo: string = "pytorch",
  prNumbers: number[]
): Promise<{ [pr: number]: { [cat: string]: RecentWorkflowsData[] } }> {
  // Fetch in two separate queries because combining into one query took much
  // longer to run on CH
  const [recentWorkflows, workflowsFromPendingComments] = await Promise.all([
    fetchRecentWorkflows(`${owner}/${repo}`, prNumbers, NUM_MINUTES + ""),
    // Only fetch if we are not updating a specific PR. The backfill set is the
    // PRs whose comment still shows a pending state, plus the PRs the CRCR
    // relay reported on recently: a downstream callback is not upstream
    // workflow activity, so without the second half a PR whose only fresh
    // signal is the relay is swept only when something else happens on it --
    // and a failure landing after upstream CI has gone quiet waits for that
    // something. One fetchRecentWorkflows call carries both, because with
    // prNumbers set the saved query resolves those PRs' head SHAs and returns
    // their jobs with no time window (see relevant_shas); a PR the CRCR query
    // woke whose head has no upstream jobs at all drops out here, as it would
    // for the marker set alone.
    prNumbers.length != 0
      ? []
      : fetchRecentWorkflows(
          `${owner}/${repo}`,
          Array.from(
            new Set([
              ...(await getPRsNeedingCommentRefresh(`${owner}/${repo}`)),
              ...(await fetchCrcrActivityPRs(
                `${owner}/${repo}`,
                NUM_MINUTES + ""
              )),
            ])
          ),
          NUM_MINUTES + ""
        ),
  ]);

  const workflowsByPR = await reorganizeWorkflows(
    owner,
    repo,
    recentWorkflows.concat(workflowsFromPendingComments),
    octokit
  );
  // The Green Light verdict is per-PR, not per-job, so it is read for the whole
  // sweep in one batched query. This must stay outside forAllPRs, which fans out
  // concurrently and would multiply the query by the PR count. It needs nothing
  // but the PR set, their heads and the octokit, all settled here, so it is
  // started now and awaited after the serial chain below instead of adding its
  // latency to it -- that chain is on the critical path of every on-demand poke
  // render. The catch is attached at creation, not at the await, so a rejection
  // landing before then is never an unhandled one; failing to an empty map keeps
  // a greenlight / ClickHouse error from breaking the comment.
  const headShaByPr = new Map<number, string>(
    Array.from(workflowsByPR.entries()).map(([prNumber, pr_info]) => [
      prNumber,
      pr_info.head_sha,
    ])
  );
  const greenlightSectionsPromise = buildGreenlightSections(
    owner,
    repo,
    headShaByPr,
    octokit
  ).catch((e) => {
    console.error("greenlight section build threw for", owner, repo, e);
    return new Map<number, string>();
  });
  // The automated PR review verdict is per-PR too, read the same way.
  const prReviewSectionsPromise = buildPrReviewSections(
    owner,
    repo,
    headShaByPr,
    recentWorkflows.concat(workflowsFromPendingComments)
  ).catch((e) => {
    console.error("pr review section build threw for", owner, repo, e);
    // Unknown is not evidence that a new request has no status, nor that an
    // old passing verdict can promote the PR past that request.
    return null;
  });
  // Read only for pytorch/pytorch. Empty otherwise or on error, which
  // promotes nothing.
  const prReviewHeadVerdictsPromise = (
    isPyTorchPyTorch(owner, repo)
      ? fetchPrReviewHeadVerdicts(owner, repo, headShaByPr)
      : Promise.resolve(new Map<number, PrReviewHeadVerdictRow>())
  ).catch((e) => {
    console.error("pr review head verdict read threw for", owner, repo, e);
    return new Map<number, PrReviewHeadVerdictRow>();
  });
  // Used to gate which CRCR L3 results are PR-visible (see classifyCrcrJobs)
  // by the same ciflow/crcr/<device> label the relay itself requires before
  // creating an upstream check run. Started early alongside the greenlight
  // fetch; a failure here degrades to "show no CRCR L3 results" rather than
  // breaking the whole comment.
  const crcrAllowlistPromise = fetchCrcrAllowlist(octokit).catch((e) => {
    console.error("CRCR allowlist fetch failed for", owner, repo, e);
    return null;
  });
  // Reuse one dedicated reader for the sweep. Missing credentials or a failed
  // app lookup must not move status reads back onto PyTorchBot's rate limit.
  const prStatusReaderPromise = (
    isPyTorchPyTorch(owner, repo) && workflowsByPR.size > 0
      ? getPrStatusOctokit(owner, repo)
      : Promise.resolve(null)
  ).catch((e) => {
    console.error("PR status reader unavailable for", owner, repo, e);
    return null;
  });

  const head = get_head_branch(repo);
  await addMergeBaseCommits(octokit, owner, repo, head, workflowsByPR);
  const sevs = getActiveSEVs(
    await fetchIssuesByLabel("ci: sev", /*cache*/ true)
  );
  const flakyRules: FlakyRule[] = (await fetchJSON(FLAKY_RULES_JSON)) || [];
  const unstableIssues: IssueData[] = await fetchIssuesByLabel(
    "unstable",
    /*cache*/ true
  );
  const disabledTestIssues: IssueData[] = await fetchIssuesByLabel(
    "skipped",
    /*cache*/ true
  );
  const baseCommitJobs = await getBaseCommitJobs(workflowsByPR);
  const baseCommitJobNames = await getBaseCommitJobNames(workflowsByPR);
  const existingDrCiComments = await getExistingDrCiComments(
    `${owner}/${repo}`,
    workflowsByPR
  );
  const prMergeCommits = await getPRMergeCommits(
    owner,
    repo,
    Array.from(workflowsByPR.keys())
  );

  const greenlightSections = await greenlightSectionsPromise;
  const prReviewSections = await prReviewSectionsPromise;
  const prReviewHeadVerdicts = await prReviewHeadVerdictsPromise;
  // Null is "could not read", which is not the same as an allowlist with no
  // on-calls in it -- see the section build below. The on-call pin needs it, so
  // it is read once for the whole sweep, before any PR is rendered: a read that
  // fails once would otherwise be retried for every PR with CRCR failures.
  const crcrAllowlist = await crcrAllowlistPromise;
  const prStatusReader = await prStatusReaderPromise;

  // Return the list of all failed jobs grouped by their classification
  const failures: { [pr: number]: { [cat: string]: RecentWorkflowsData[] } } =
    {};

  await forAllPRs(
    workflowsByPR,
    async (pr_info: PRandJobs) => {
      // Find the merge commits of the PR to check if it has already been merged before
      const mergeCommits = prMergeCommits.get(pr_info.pr_number) || [];

      const labels = await fetchPRLabels(
        pr_info.owner,
        pr_info.repo,
        pr_info.pr_number
      );

      const {
        pending,
        failedJobs,
        flakyJobs,
        brokenTrunkJobs,
        unstableJobs,
        unknownJobs,
        awaitingApprovalJobs,
        relatedJobs,
        relatedIssues,
        relatedInfo,
      } = await getWorkflowJobsStatuses(
        pr_info,
        flakyRules,
        baseCommitJobs.get(pr_info.merge_base) || new Map(),
        labels || [],
        unstableIssues || [],
        disabledTestIssues || [],
        mergeCommits || [],
        baseCommitJobNames.get(pr_info.merge_base)
      );

      failures[pr_info.pr_number] = {
        FAILED: failedJobs,
        FLAKY: flakyJobs,
        BROKEN_TRUNK: brokenTrunkJobs,
        UNSTABLE: unstableJobs,
        UNKNOWN: unknownJobs,
        AWAITING_APPROVAL: awaitingApprovalJobs,
      };

      // The failures either advisor consumer can say anything about. PR-state
      // gates are left out, so no verdict line renders beside one.
      const advisorJobs = [...failedJobs, ...unknownJobs].filter(
        (job) => !isExcludedFromAdvisor(job)
      );

      // One read of this PR's advisor verdicts, shared by auto-dispatch, the
      // inline "AI verdict:" line and the suppression gate below. Reading per
      // consumer would let a verdict landing between the reads make the badge
      // and the merge gate describe the same job differently.
      //
      // A read that is skipped or fails yields an empty array, which every
      // consumer treats as "no verdict": nothing is suppressed and no rerun is
      // re-dispatched, so every job keeps blocking. The comment can still
      // render an "analyzing" line for a job with a dispatch in flight, since
      // that state is read separately below.
      let advisorVerdictRows: AdvisorVerdictRow[] = [];
      // False when the read below failed, as opposed to finding no verdicts.
      let advisorVerdictsRead = true;
      if (shouldReadAdvisorVerdicts(owner, repo, advisorJobs)) {
        try {
          advisorVerdictRows = await fetchAdvisorVerdictRows(
            owner,
            repo,
            pr_info.pr_number
          );
        } catch (e) {
          advisorVerdictsRead = false;
          console.error(
            "advisor verdict fetch threw for PR",
            pr_info.pr_number,
            e
          );
        }
      }

      // Auto-dispatch the AI CI Advisor on NEW + UNCLASSIFIED failures. Both are
      // PR failures the advisor can usefully analyze: unknownJobs (Unclassified)
      // are failures whose job did not run on the merge base, so Dr.CI has no
      // same-job baseline -- but the advisor builds its own recent-trunk baseline
      // by job-name pattern, so it still has signal. They're passed as one list
      // so the maxNewFailures outage guard bounds the combined per-PR fan-out
      // (Unclassified were historically part of the new-failure bucket; splitting
      // them in the Dr.CI comment was only to reduce comment noise). No-op unless
      // the feature flag + production env + per-repo config are all set; dispatch
      // only (no comment/merge changes), with its own ClickHouse dedup + outage
      // guard. It reads the verdict rows above only to decide whether a job
      // rerun at this head can be re-analyzed. Wrapped so an advisor error can
      // never break the comment.
      try {
        await autoDispatchAdvisorForNewFailures({
          owner,
          repo,
          prNumber: pr_info.pr_number,
          headSha: pr_info.head_sha,
          mergeBaseSha: pr_info.merge_base,
          newFailures: [...failedJobs, ...unknownJobs],
          verdictRows: advisorVerdictRows,
        });
      } catch (e) {
        console.error(
          "advisor auto-dispatch threw for PR",
          pr_info.pr_number,
          e
        );
      }

      // The latest dispatch per job, read AFTER auto-dispatch so a dispatch it
      // just made is seen. Shared by the verdict line and the suppression gate,
      // which both count a verdict only if it answers a dispatch made after the
      // job's run finished. A failed read yields null: no verdict then covers
      // its run, so every job keeps blocking, and every line for a job whose
      // completion time is known shows the pending sentinel so the next sweep
      // re-renders the PR (see selectAdvisorLines).
      let advisorDispatches: Map<string, DispatchMark> | null = new Map();
      if (shouldReadAdvisorVerdicts(owner, repo, advisorJobs)) {
        try {
          const states = await readDispatchStates(
            owner,
            repo,
            pr_info.head_sha,
            advisorJobs
              .filter((j) => j.name)
              .map((j) => signalKeyForJob(j.name))
          );
          advisorDispatches = new Map(
            Array.from(states, ([key, st]) => [key, toDispatchMark(st)])
          );
        } catch (e) {
          advisorDispatches = null;
          console.error(
            "advisor dispatch-state read threw for PR",
            pr_info.pr_number,
            e
          );
        }
      }

      // Render the verdicts for this PR's new and unclassified failures as an
      // inline line per job. Wrapped so an advisor error can never break the
      // comment.
      let advisorLines: Map<number, string> = new Map();
      try {
        advisorLines = buildAdvisorVerdictLines(
          HUD_URL,
          owner,
          repo,
          pr_info.pr_number,
          pr_info.head_sha,
          advisorJobs,
          advisorVerdictRows,
          advisorDispatches,
          autoDispatchEnabled(owner, repo)
        );
      } catch (e) {
        console.error(
          "advisor verdict-line build threw for PR",
          pr_info.pr_number,
          e
        );
      }

      // Move failures the advisor cleared as `not_related` into their own
      // bucket, so they leave the NEW/UNCLASSIFIED sections and stop blocking
      // the merge. Runs BEFORE the CRCR block below on purpose: CRCR L4 jobs
      // are pushed into failedJobs there and were never advisor-analyzed, so
      // they must not be eligible. Wrapped so an unexpected error can never
      // break the comment -- and failing to an empty set keeps everything
      // blocking, which is the safe direction.
      const aiNotRelatedJobs: RecentWorkflowsData[] = [];
      try {
        const suppressible = suppressibleJobIds(
          owner,
          repo,
          pr_info.head_sha,
          advisorJobs,
          advisorVerdictRows,
          advisorDispatches ?? new Map()
        );
        aiNotRelatedJobs.push(
          ...extractSuppressed(failedJobs, suppressible),
          ...extractSuppressed(unknownJobs, suppressible)
        );
      } catch (e) {
        console.error(
          "advisor suppression lookup threw for PR",
          pr_info.pr_number,
          e
        );
      }

      if (aiNotRelatedJobs.length > 0) {
        failures[pr_info.pr_number].AI_NOT_RELATED = aiNotRelatedJobs;
      }

      // Failures still blocking whose advisor verdict has not landed. The merge
      // bot waits on these, for a bounded time, rather than failing a merge a
      // verdict may clear minutes later. They stay in FAILED/UNKNOWN: this list
      // only says an answer is coming, so the comment is unchanged. It is live
      // state, so it is left out of the check-run summary (see
      // LIVE_ONLY_CATEGORIES). Fails to an empty list, which is today's
      // behavior: the merge bot does not wait.
      try {
        const awaiting = awaitingVerdictJobIds(
          owner,
          repo,
          pr_info.head_sha,
          advisorJobs,
          advisorVerdictsRead ? advisorVerdictRows : null,
          advisorDispatches
        );
        const aiPendingJobs = [...failedJobs, ...unknownJobs].filter((job) =>
          awaiting.has(job.id)
        );
        if (aiPendingJobs.length > 0) {
          failures[pr_info.pr_number].AI_PENDING = aiPendingJobs;
        }
      } catch (e) {
        console.error(
          "advisor pending lookup threw for PR",
          pr_info.pr_number,
          e
        );
      }

      // Classify CRCR downstream CI jobs (L3 = non-blocking, L4 = blocking).
      // These jobs live in oot_workflow_job, not workflow_job, so they are fetched
      // separately and classified based on their downstream_repo_level.
      //
      // fetchCrcrWorkflows returns every job that reported, still-running ones
      // included, so `totalByRepo` can report how much of a repo's matrix
      // failed. Only the failures reach a bucket or a block.
      //
      // Rows are scoped to the commit the comment reports on, the way the normal
      // workflow rows are (see getWorkflowJobsStatuses). A row from a superseded
      // push is not what the checks UI shows, and left in it would keep a red
      // block alive in a comment that claims to describe the newer commit.
      let crcrL3Jobs: RecentWorkflowsData[] = [];
      const crcrFailedByRepo = new Map<string, RecentWorkflowsData[]>();
      const crcrTotalByRepo = new Map<string, number>();
      // False when the rows could not be read at all, which is not the same as
      // "this PR has no failing downstream jobs" -- see the section build below.
      let crcrRowsRead = true;
      // This commit's rows that have not concluded yet. They write the
      // in-flight marker into the section, which is what keeps the sweep
      // visiting the PR while a matrix outlasts the wake window. The marker is
      // visibility-gated exactly like the failures: an unlabeled L3 shadow leg
      // or an L1/L2 row in flight is invisible, and writing the marker for it
      // would pin the PR into every sweep for a job the comment never shows.
      // With the allowlist unreadable the gate fails closed for L3 -- the
      // marker returns on the next sweep, the way the section itself does.
      let crcrInFlightJobs: RecentWorkflowsData[] = [];
      try {
        const crcrWorkflows = latestAttemptsForHead(
          await fetchCrcrWorkflows(
            `${owner}/${repo}`,
            [pr_info.pr_number],
            pr_info.head_sha
          ),
          pr_info.head_sha
        );
        crcrInFlightJobs = crcrWorkflows.filter(
          (job) =>
            isCrcrInFlight(job) &&
            isCrcrJobPrVisible(job, labels || [], crcrAllowlist)
        );
        for (const job of crcrWorkflows) {
          const downstreamRepo = job.downstreamRepo || "";
          if (downstreamRepo) {
            crcrTotalByRepo.set(
              downstreamRepo,
              (crcrTotalByRepo.get(downstreamRepo) ?? 0) + 1
            );
          }
        }

        // classifyCrcrJobs owns the ciflow/crcr/<device> label gate that keeps
        // unlabeled shadow runs off the PR (see its docstring), and it sees only
        // the failures: the query now returns every job that reported, because
        // the ratio above needs the denominator. L4 failures also stay in
        // `failedJobs`, where they block the merge.
        const crcrFailures = crcrWorkflows.filter(isCrCrFailure);
        const classified = classifyCrcrJobs(
          crcrFailures,
          labels || [],
          crcrAllowlist
        );
        crcrL3Jobs = classified.crcrL3Jobs;
        failedJobs.push(...classified.crcrL4Jobs);

        // What the section may show. With no allowlist the device label cannot be
        // looked up, so the gate cannot be applied and the un-gated failures
        // stand in: the section treats an unreadable allowlist as "carry the
        // pins, render nothing", while an empty map would read as "the failures
        // cleared" and free them, paging every on-call again once the allowlist
        // comes back.
        const crcrSectionJobs =
          crcrAllowlist === null
            ? crcrFailures
            : [...classified.crcrL3Jobs, ...classified.crcrL4Jobs];
        for (const job of crcrSectionJobs) {
          const downstreamRepo = job.downstreamRepo || "";
          if (downstreamRepo) {
            const repoJobs = crcrFailedByRepo.get(downstreamRepo) ?? [];
            repoJobs.push(job);
            crcrFailedByRepo.set(downstreamRepo, repoJobs);
          }
        }

        // The downstream repo's own triage verdict is shown under each CRCR job,
        // L3 and L4 alike. It is advisory: it never moves a job between
        // sections, so an L4 failure blocks whatever the verdict says.
        for (const [id, line] of buildCrcrTriageLines(
          [...classified.crcrL3Jobs, ...classified.crcrL4Jobs],
          HUD_URL,
          owner,
          repo,
          pr_info.pr_number
        )) {
          advisorLines.set(id, line);
        }
      } catch (err) {
        crcrRowsRead = false;
        // If CRCR fetch fails, log and proceed — don't block the Dr.CI update
        console.error("Failed to fetch CRCR workflows:", err);
      }

      if (crcrL3Jobs.length > 0) {
        failures[pr_info.pr_number].CRCR_L3 = crcrL3Jobs;
      }

      // The Dr. CI comment as GitHub has it, read at most once per PR per sweep:
      // the pins below and the id further down both want it. Read-only
      // (listComments) -- it never creates a comment.
      let liveCommentPromise: Promise<{ id: number; body: string }> | undefined;
      const readLiveComment = () =>
        (liveCommentPromise ??= getDrciComment(
          octokit,
          owner,
          repo,
          pr_info.pr_number
        ));
      const replicaComment = existingDrCiComments.get(pr_info.pr_number);

      // One block per downstream repo, with the on-call pin. Repos already
      // pinned in the current comment keep their handles un-mentioned, so a
      // rewrite does not re-notify anyone. `crcrSectionForPr` reads those pins
      // from the live comment rather than the replica, and decides what a sweep
      // that could not read the rows, or the allowlist, leaves behind -- see its
      // docstring. Still-running rows also write the in-flight marker, so the
      // PR keeps being swept until they resolve.
      const allowlist = crcrAllowlist;
      const crcrSection = await crcrSectionForPr({
        failedByRepo: crcrFailedByRepo,
        totalByRepo: crcrTotalByRepo,
        rowsRead: crcrRowsRead,
        hudPrUrl: `${HUD_URL}/pr/${owner}/${repo}/${pr_info.pr_number}`,
        onCallsFor:
          allowlist === null
            ? null
            : (downstreamRepo) => allowlist.getOncallsForRepo(downstreamRepo),
        replicaBody: replicaComment?.body ?? "",
        readLive: async () => (await readLiveComment()).body,
        pendingJobs: crcrInFlightJobs,
        advisorLines,
      });

      const failureInfo = constructResultsComment(
        pending,
        failedJobs,
        flakyJobs,
        brokenTrunkJobs,
        unstableJobs,
        unknownJobs,
        awaitingApprovalJobs,
        crcrL3Jobs,
        aiNotRelatedJobs,
        relatedJobs,
        relatedIssues,
        relatedInfo,
        pr_info.head_sha,
        pr_info.merge_base,
        pr_info.merge_base_date,
        HUD_URL,
        owner,
        repo,
        pr_info.pr_number,
        advisorLines,
        greenlightSections.get(pr_info.pr_number) ?? "",
        crcrSection
      );

      // Runs before the PR status section below so it renders the new stage.
      const review = prReviewHeadVerdicts.get(pr_info.pr_number);
      let promotion: PromotionOutcome = "not_eligible";
      if (
        review !== undefined &&
        prReviewSections !== null &&
        !prReviewSections.get(pr_info.pr_number)?.missingRequest
      ) {
        try {
          promotion = await maybePromoteToReadyForReview(
            octokit,
            owner,
            repo,
            pr_info.pr_number,
            pr_info.head_sha,
            review,
            isCiGoodForReview({
              pending,
              failedJobs,
              unknownJobs,
              awaitingApprovalJobs,
            })
          );
        } catch (e) {
          console.error(
            "ready for review promotion threw for PR",
            pr_info.pr_number,
            e
          );
        }
      }

      const status = await getPrStatusForCi(
        prStatusReader,
        owner,
        repo,
        pr_info.pr_number
      );
      const prReviewSection = await prReviewSectionForCi(
        prReviewSections?.get(pr_info.pr_number),
        labels || [],
        prStatusReader,
        owner,
        repo,
        status?.state
      );
      // The live read is memoized and shared with the section's pin read, so a
      // PR costs at most one GitHub comment read per sweep.
      const { id, body } =
        existingDrCiComments.get(pr_info.pr_number) ??
        (await readLiveComment());

      const comment = formDrciComment(
        pr_info.pr_number,
        owner,
        repo,
        failureInfo,
        formDrciSevBody(sevs),
        // Status read failures must not suppress CI comments or check runs.
        status?.section ?? extractPrStatusSection(body),
        pr_info.headRef,
        withStaleReviewNote(prReviewSection, promotion)
      );

      // The comment is there and remains unchanged, so there is no need to do anything
      if (body === comment) {
        return;
      }

      // If the id is 0, it means that the bot has failed to create the comment, so we
      // are free to create a new one here
      if (id === 0) {
        await octokit.rest.issues.createComment({
          body: comment,
          owner: owner,
          repo: repo,
          issue_number: pr_info.pr_number,
        });
      }
      // Otherwise, update the existing comment
      else {
        await octokit.rest.issues.updateComment({
          body: comment,
          owner: owner,
          repo: repo,
          comment_id: id,
        });
      }

      // Also update the check run status. As this is run under pytorch-bot,
      // the check run will show up under that GitHub app
      await octokit.rest.checks.create({
        owner: owner,
        repo: repo,
        name: "Dr.CI",
        head_sha: pr_info.head_sha,
        status: "completed",
        conclusion: "neutral",
        output: {
          title: "Dr.CI classification results",
          // NB: the summary contains the classification result from Dr.CI,
          // so that it can be queried elsewhere
          summary: JSON.stringify(
            removeFailureContext(
              withoutLiveOnlyCategories(failures[pr_info.pr_number])
            )
          ),
        },
      });
    },
    async (pr_info: PRandJobs, e: Error) => {
      console.log("Failed to update PR", pr_info.pr_number, e);
    }
  );

  return failures;
}

// Categories that only mean something at the moment Dr.CI computes them. The
// check-run summary is a snapshot read when the live endpoint is unavailable,
// and it is not rewritten while the comment body is unchanged, so it can lag
// the live answer by hours: a stale "verdict still coming" there would make the
// merge bot wait for an analysis that finished long ago.
export const LIVE_ONLY_CATEGORIES: ReadonlySet<string> = new Set([
  "AI_PENDING",
]);

export function withoutLiveOnlyCategories(failure: {
  [cat: string]: RecentWorkflowsData[];
}): { [cat: string]: RecentWorkflowsData[] } {
  return Object.fromEntries(
    Object.entries(failure).filter(([cat]) => !LIVE_ONLY_CATEGORIES.has(cat))
  );
}

/**
 * Changes the failure context of each job to an empty array. This is done to
 * reduce the size of the payload, which can some times exceed the maximum size
 * allowed by GitHub
 * @param failure
 * @returns
 */
function removeFailureContext(failure: {
  [cat: string]: RecentWorkflowsData[];
}) {
  const result = { ...failure };
  for (const cat in result) {
    result[cat] = result[cat].map((job) => {
      return { ...job, failure_context: [] };
    });
  }
  return result;
}

/**
 * Returns a list of PR numbers whose Dr. CI comment still renders an in-progress
 * state, so it warrants a re-render even if nothing else woke the sweep. Used for
 * getting a list of PRs to backfill ex if Dr. CI fails to update the comment
 * due to an error
 * @param repo The repository to search for PRs in. E.g. "pytorch/pytorch"
 * @returns A list of PR numbers
 */
// PRs whose Dr.CI comment is in a transient state that warrants a re-render
// even with no recent (< NUM_MINUTES) workflow activity. Five cases:
//   - `\d Pending`: the comment still shows pending jobs that may resolve.
//   - the advisor pending sentinel: a NEW/unclassified failure was dispatched
//     to the AI advisor but its verdict had not landed at the last render, so
//     the comment carries the in-progress `alt="AI verdict: pending"` line. The
//     verdict can land seconds after a render and the PR's CI then go quiet,
//     so without this clause the concluded <details> expand would never get
//     written. Once the verdict renders, the alt becomes `AI verdict: <label>`
//     (no "pending"), so the PR self-clears from this set. We match the full
//     alt attribute (not the bare phrase) so an escaped model summary can't
//     false-match.
//   - the greenlight pending sentinel: the same problem for the PR-level Green
//     Light verdict, which also lands out of band from any workflow event. Only
//     an in-flight render emits it and every terminal one omits it, so the PR
//     self-clears the same way (see GREENLIGHT_PENDING_ALT_ATTR).
//   - the PR review pending sentinel: the same for the automated PR review
//     section (see PR_REVIEW_PENDING_ALT_ATTR).
//   - the CRCR in-flight sentinel: a downstream job that has started but not
//     concluded (see CRCR_JOBS_IN_FLIGHT). CRCR rows are not upstream workflow
//     activity, so a matrix outlasting upstream CI would otherwise land its
//     failure on a comment nobody re-renders; the marker self-clears when the
//     last job concludes.
// All four stay gated by the open-PR + 1-month freshness guards below, and by
// the comment author: the marker and the sentinels are plain text any user can
// put in a comment body, and a comment Dr.CI does not own is one it cannot
// refresh -- so without the author filter an arbitrary user could pin a PR into
// every sweep indefinitely. Qualified as issue_comment.user.login because
// pull_request carries a `user` column too.
// These predicates read the RAW body, so the author filter is not the whole
// story: the Green Light message is model output that Dr.CI embeds in its own
// comment, fenced or HTML-escaped depending on the format the row carries but in
// neither case with the matched characters removed. Every literal matched here
// therefore has to be defused on the way in -- see defuseSweepSentinels in
// lib/greenlight/greenlightSweep.ts, the one pass every one of those renderers runs
// and which any new predicate added below must also cover.
async function getPRsNeedingCommentRefresh(repo: String): Promise<number[]> {
  const query = `
select
    issue_comment.issue_url
from
    default.issue_comment final
    join default.pull_request on issue_comment.issue_url = pull_request.issue_url
where
    body like '<!-- drci-comment-start -->%'
    and issue_comment.user.login = {drciCommentAuthor: String}
    and (
        match(body, '\\d Pending')
        or position(body, {pendingAltAttr: String}) > 0
        or position(body, {greenlightPendingAltAttr: String}) > 0
        or position(body, {prReviewPendingAltAttr: String}) > 0
        or position(body, {crcrInFlightMark: String}) > 0
    )
    and issue_comment.updated_at > now() - interval 1 month
    and issue_url like {repo: String }
    and pull_request.state = 'open'
`;
  const results = await queryClickhouse(query, {
    repo: `%${repo}%`,
    drciCommentAuthor: DRCI_COMMENT_AUTHOR,
    pendingAltAttr: ADVISOR_PENDING_ALT_ATTR,
    greenlightPendingAltAttr: GREENLIGHT_PENDING_ALT_ATTR,
    prReviewPendingAltAttr: PR_REVIEW_PENDING_ALT_ATTR,
    crcrInFlightMark: CRCR_JOBS_IN_FLIGHT,
  });
  return results.map((v) => parseInt(v.issue_url.split("/").pop()));
}

async function forAllPRs(
  workflowsByPR: Map<number, PRandJobs>,
  func: CallableFunction,
  errorFunc: CallableFunction
) {
  await Promise.all(
    Array.from(workflowsByPR.values()).map(async (pr_info) => {
      try {
        await func(pr_info);
      } catch (e) {
        await errorFunc(pr_info, e);
      }
    })
  );
}

function get_head_branch(_repo: string) {
  return "main";
}

async function addMergeBaseCommits(
  octokit: Octokit,
  owner: string,
  repo: string,
  head: string,
  workflowsByPR: Map<number, PRandJobs>
) {
  const s3client = getS3Client();

  const chMergeBases = new Map(
    (
      await queryClickhouseSaved("merge_bases", {
        shas: Array.from(workflowsByPR.values()).map((v) => v.head_sha),
        repo: `${owner}/${repo}`,
      })
    )?.map((v) => [v.head_sha, v])
  );

  await forAllPRs(
    workflowsByPR,
    async (pr_info: PRandJobs) => {
      const chMergeBase = chMergeBases.get(pr_info.head_sha);
      if (chMergeBase === undefined) {
        // Not found on CH, ask github instead, then put into dynamo, which will
        // get synced with CH
        const diff = await octokit.rest.repos.compareCommits({
          owner: owner,
          repo: repo,
          base: pr_info.head_sha,
          head: head,
        });
        pr_info.merge_base = diff.data.merge_base_commit.sha;
        pr_info.merge_base_date =
          diff.data.merge_base_commit.commit.committer?.date ?? "";

        const diffWithMergeBase = await octokit.rest.repos.compareCommits({
          owner: owner,
          repo: repo,
          base: pr_info.merge_base,
          head: pr_info.head_sha,
        });

        try {
          const data = {
            sha: pr_info.head_sha,
            merge_base: pr_info.merge_base,
            changed_files: diffWithMergeBase.data.files?.map((e) => e.filename),
            merge_base_commit_date: pr_info.merge_base_date,
            repo: `${owner}/${repo}`,
            _id: `${owner}-${repo}-${pr_info.head_sha}`,
          };
          s3client.send(
            new PutObjectCommand({
              Bucket: "ossci-raw-job-status",
              Key: `merge_bases/${owner}/${repo}/${pr_info.head_sha}.gzip`,
              Body: JSON.stringify(data),
              ContentType: "application/json",
            })
          );
        } catch (e) {
          console.error("Failed to upload to S3", e);
        }
      } else {
        pr_info.merge_base = chMergeBase.merge_base;
        pr_info.merge_base_date = chMergeBase.merge_base_commit_date;
      }
    },
    // NB (huydhn): This function couldn't find merge base for ghstack PR and
    // always throw an error in that case, so I decide to not print anything
    // here to void confusion when seeing this error in the log
    async (pr_info: PRandJobs, _e: Error) => {
      // Insert dummy values if merge base can't be found
      pr_info.merge_base =
        "failed to retrieve merge base, please contact dev infra";
      // NB: Leave the merge base date empty or undefined here, any mock value
      // like 0 is treated as a timestamp to use when quering similar failures
      pr_info.merge_base_date = "";
    }
  );
}

export async function getBaseCommitJobs(
  workflowsByPR: Map<number, PRandJobs>
): Promise<Map<string, Map<string, RecentWorkflowsData[]>>> {
  // get merge base shas
  const baseShas = _.uniq(
    Array.from(workflowsByPR.values()).map((v) => v.merge_base)
  );

  // fetch failing jobs on those shas
  const commitFailedJobsQueryResult = await fetchFailedJobsFromCommits(
    baseShas
  );

  // reorganize into a map of sha -> name -> data
  const jobsBySha = new Map();
  for (const job of commitFailedJobsQueryResult) {
    if (!jobsBySha.has(job.head_sha)) {
      jobsBySha.set(job.head_sha, new Map());
    }
    const existing_job = jobsBySha.get(job.head_sha).get(job.name);
    if (!existing_job || existing_job.id < job.id) {
      // if rerun, choose the job with the larger id as that is more recent
      jobsBySha.get(job.head_sha).set(job.name, job);
    }
  }

  const jobsByShaByName = new Map();
  // regroup the list of failed jobs one more time to remove the shard ID and
  // the unstable suffix. The former is not needed because the tests could be
  // run by another shard and failed the same way. The unstable suffix is also
  // not needed because it's there only to decorate the job name.
  for (const sha of jobsBySha.keys()) {
    if (!jobsByShaByName.has(sha)) {
      jobsByShaByName.set(sha, new Map());
    }

    for (const jobName of jobsBySha.get(sha).keys()) {
      const jobNameNoSuffix = removeJobNameSuffix(jobName);
      const job = jobsBySha.get(sha).get(jobName);

      if (!jobsByShaByName.get(sha).has(jobNameNoSuffix)) {
        jobsByShaByName.get(sha).set(jobNameNoSuffix, []);
      }

      jobsByShaByName.get(sha).get(jobNameNoSuffix).push(job);
    }
  }

  return jobsByShaByName;
}

// Returns the set of job names (with shard/unstable suffix stripped) that ran
// at each merge-base SHA, regardless of conclusion. DrCI uses this to tell
// "this job did not run on base at all" (no signal -> Unknown) apart from
// "this job ran on base and passed" (PR-introduced regression -> new failure).
export async function getBaseCommitJobNames(
  workflowsByPR: Map<number, PRandJobs>
): Promise<Map<string, Set<string>>> {
  const baseShas = _.uniq(
    Array.from(workflowsByPR.values()).map((v) => v.merge_base)
  );

  const rows = await fetchJobNamesFromCommits(baseShas);

  const namesBySha = new Map<string, Set<string>>();
  for (const row of rows) {
    if (!namesBySha.has(row.head_sha)) {
      namesBySha.set(row.head_sha, new Set());
    }
    namesBySha.get(row.head_sha)!.add(removeJobNameSuffix(row.name));
  }
  return namesBySha;
}

/**
 * The comment body the CRCR pins are read from.
 *
 * `getExistingDrCiComments` is a batched ClickHouse query, and the replica can
 * lag the live comment -- the webhook rewrite (drciBot) writes it directly to
 * GitHub. A pin that only GitHub knows about is invisible to the sweep, which
 * then mentions every on-call again for a failure they have already been told
 * about. So a sweep that has to carry pins reads the live comment, and only falls
 * back to the replica's body: when the read fails, because dropping pins is the
 * worse error, and when GitHub has no comment at all, because then there is
 * nothing to read.
 *
 * "Has to carry pins" is not the same as "has failures". A sweep whose CRCR query
 * failed has no failures to report, but it still carries the previous pins
 * forward -- the ledger is the only thing it can put back -- and that ledger is
 * only as good as the body it was read from. Reading the replica there would
 * rebuild it without a marker that the sweep it was written by had spent, and the
 * next healthy sweep would mention that on-call all over again.
 */
export async function pinBodyForSweep(
  failedByRepo: Map<string, RecentWorkflowsData[]>,
  rowsRead: boolean,
  replicaBody: string,
  readLive: () => Promise<string>
): Promise<string> {
  // A sweep that found no failures and read the rows is done with the pins: the
  // section is cleared, so it does not pay for the extra GitHub call.
  if (failedByRepo.size === 0 && rowsRead) {
    return replicaBody;
  }
  try {
    return (await readLive()) || replicaBody;
  } catch (err) {
    console.error("Failed to read the Dr. CI comment for pins:", err);
    return replicaBody;
  }
}

/**
 * The CRCR section for one PR: the pins come from the best body available, the
 * blocks from this sweep's rows.
 *
 * The two steps are one function because they have to agree on what this sweep is
 * doing. Which body the pins are read from depends on the same two facts that
 * decide what the section can say -- whether there are failures and whether the
 * rows were readable -- and a sweep that carries the pins forward while reading
 * them from a body that has none spends them again on the next sweep.
 */
export async function crcrSectionForPr(opts: {
  failedByRepo: Map<string, RecentWorkflowsData[]>;
  totalByRepo: Map<string, number>;
  // False when the CRCR rows could not be read at all.
  rowsRead: boolean;
  hudPrUrl: string;
  // Null when the allowlist could not be read this sweep.
  onCallsFor: ((_repo: string) => string[]) | null;
  // The body from the batched ClickHouse query, which can lag GitHub.
  replicaBody: string;
  // Reads the comment as GitHub has it.
  readLive: () => Promise<string>;
  // This commit's CRCR rows with no conclusion yet; non-empty writes the
  // in-flight marker, which is what keeps a matrix that outlasts upstream CI
  // in the sweep set -- see CRCR_JOBS_IN_FLIGHT.
  pendingJobs?: RecentWorkflowsData[];
  // job.id -> the downstream triage verdict line for that job, drawn under its
  // bullet. Without it the grouped section would drop the verdict the generic
  // list shows.
  advisorLines?: Map<number, string>;
}): Promise<string> {
  const pinBody = await pinBodyForSweep(
    opts.failedByRepo,
    opts.rowsRead,
    opts.replicaBody,
    opts.readLive
  );
  return crcrSectionForSweep(
    pinBody,
    opts.failedByRepo,
    opts.totalByRepo,
    opts.hudPrUrl,
    opts.onCallsFor,
    opts.rowsRead,
    opts.pendingJobs ?? [],
    opts.advisorLines
  );
}

async function getExistingDrCiComments(
  repoFullName: string,
  workflowsByPR: Map<number, PRandJobs>
) {
  const existingCommentsQuery = `
select
  id,
  body,
  issue_url
from
  default.issue_comment final
where
  body like '%<!-- drci-comment-start -->%'
  and user.login = {drciCommentAuthor: String}
  and issue_url in {prUrls: Array(String)}
-- Order so the oldest comment lands last; the Map below keeps the last entry
-- per PR, so we deterministically pick the original Dr. CI comment if there
-- ever are multiple bot-authored marker comments (matches getDrciComment,
-- which returns the first match from chronologically-ordered listComments).
order by id desc
    `;
  return new Map(
    (
      await queryClickhouse(existingCommentsQuery, {
        drciCommentAuthor: DRCI_COMMENT_AUTHOR,
        prUrls: Array.from(workflowsByPR.keys()).map(
          (prNumber) =>
            `https://api.github.com/repos/${repoFullName}/issues/${prNumber}`
        ),
      })
    )?.map((v) => [
      parseInt(v.issue_url.split("/").pop()),
      { id: parseInt(v.id), body: v.body },
    ])
  );
}

function constructResultsJobsSections(
  hudBaseUrl: string,
  owner: string,
  repo: string,
  prNumber: number,
  header: string,
  description: string,
  jobs: RecentWorkflowsData[],
  suggestion?: string,
  collapsed: boolean = false,
  relatedJobs: Map<number, RecentWorkflowsData> = new Map(),
  relatedIssues: Map<number, IssueData[]> = new Map(),
  relatedInfo: Map<number, string> = new Map(),
  // job.id -> pre-rendered "AI verdict:" line, appended under each bullet.
  advisorLines: Map<number, string> = new Map()
): string {
  if (jobs.length === 0) {
    return "";
  }
  let output = `\n<details ${
    collapsed ? "" : "open"
  }><summary><b>${header}</b> - ${description}:</summary>`;

  if (suggestion) {
    output += `<p>👉 <b>${suggestion}</b></p>`;
  }

  output += "<p>\n\n"; // Two newlines are needed for bullts below to be formattec correctly

  const hudPrUrl = `${hudBaseUrl}/pr/${owner}/${repo}/${prNumber}`;
  const jobsSorted = jobs.sort((a, b) => a.name.localeCompare(b.name));
  for (const job of jobsSorted) {
    const isPendingIcon = isPending(job) ? ":hourglass_flowing_sand: " : "";
    output += `* ${isPendingIcon}[${job.name}](${hudPrUrl}#${job.id}) ([gh](${job.html_url}))`;

    const relatedJob = relatedJobs.get(job.id);
    // Show the related trunk failure for broken trunk or the similar failure for flaky
    if (relatedJob !== undefined) {
      const hudCommitUrl = `${hudBaseUrl}/${owner}/${repo}/commit/${relatedJob.head_sha}`;
      const relatedJobUrl = `${hudCommitUrl}#${relatedJob.id}`;
      if (header === "BROKEN TRUNK") {
        output += ` ([trunk failure](${relatedJobUrl}))`;
      } else if (header === "FLAKY") {
        output += ` ([similar failure](${relatedJobUrl}))`;
      } else {
        output += ` ([related job](${relatedJobUrl}))`;
      }
    }

    const relatedIssue = relatedIssues.get(job.id);
    // Show all the related issues
    if (relatedIssue !== undefined) {
      const issueInfo = relatedIssue
        .map(
          (issue) =>
            `[#${issue.number}](${issue.html_url.replace(
              "https://github.com",
              HUD_URL
            )})`
        )
        .join(", ");
      if (issueInfo) {
        output += ` (${issueInfo})`;
      }
    }

    const info = relatedInfo.get(job.id);
    // Show all the related information
    if (info !== undefined) {
      output += ` (${info})`;
    }

    output += "\n";
    if (job.failure_captures && job.failure_captures.length > 0) {
      output += `    \`${job.failure_captures[0]}\`\n`;
    }

    // AI advisor verdict line (badge + optional reasoning expand), if any.
    const advisorLine = advisorLines.get(job.id);
    if (advisorLine) {
      output += advisorLine;
    }
  }
  output += "</p></details>";
  return output;
}

function pluralize(word: string, count: number, pluralForm?: string): string {
  if (count === 1) {
    return word;
  }

  if (pluralForm) {
    return pluralForm;
  }

  return `${word}s`;
}

// Whether the Dr.CI headline shows the success icon: nothing failed, was
// cancelled, is unclassified, awaits approval or is pending. Unrelated failures
// (flaky, broken trunk, ...) do not count.
export function isDrciGreen({
  pending,
  failedJobs,
  unknownJobs,
  awaitingApprovalJobs,
}: {
  pending: number;
  failedJobs: RecentWorkflowsData[];
  unknownJobs: RecentWorkflowsData[];
  awaitingApprovalJobs: RecentWorkflowsData[];
}): boolean {
  return (
    pending === 0 &&
    failedJobs.length === 0 &&
    unknownJobs.length === 0 &&
    awaitingApprovalJobs.length === 0
  );
}

// The ready for review promotion's CI rule: the headline's, except that
// workflows waiting for a maintainer to approve their run do not block.
export function isCiGoodForReview(
  args: Parameters<typeof isDrciGreen>[0]
): boolean {
  return isDrciGreen({
    ...args,
    awaitingApprovalJobs: args.awaitingApprovalJobs.filter(
      (job) => job.conclusion !== "action_required"
    ),
  });
}

export function constructResultsComment(
  pending: number,
  failedJobs: RecentWorkflowsData[],
  flakyJobs: RecentWorkflowsData[],
  brokenTrunkJobs: RecentWorkflowsData[],
  unstableJobs: RecentWorkflowsData[],
  unknownJobs: RecentWorkflowsData[],
  awaitingApprovalJobs: RecentWorkflowsData[],
  crcrL3Jobs: RecentWorkflowsData[],
  aiNotRelatedJobs: RecentWorkflowsData[],
  relatedJobs: Map<number, RecentWorkflowsData>,
  relatedIssues: Map<number, IssueData[]>,
  relatedInfo: Map<number, string>,
  sha: string,
  merge_base: string,
  merge_base_date: string,
  hudBaseUrl: string,
  owner: string,
  repo: string,
  prNumber: number,
  // job.id -> pre-rendered "AI verdict:" line (empty unless advisor-enabled).
  advisorLines: Map<number, string> = new Map(),
  // Pre-rendered Green Light section or eligibility line for this PR, already
  // carrying its own leading newline (empty when the PR has neither).
  greenlightSection: string = "",
  // Pre-rendered CRCR section for this PR, already carrying its own delimiters
  // (empty unless the PR has failing downstream CRCR jobs). It groups the
  // failures by downstream repo and carries the on-call pins, so it replaces the
  // generic job list the crcrL3Jobs bucket would otherwise produce.
  crcrSection: string = ""
): string {
  let output = `\n`;
  // Filter out unstable pending jobs
  const unrelatedFailureCount = _(flakyJobs)
    .concat(brokenTrunkJobs)
    .concat(unstableJobs)
    .concat(crcrL3Jobs)
    .concat(aiNotRelatedJobs)
    .filter((job) => !isPending(job))
    .value().length;
  const newFailedJobs: RecentWorkflowsData[] = failedJobs.filter(
    (job) =>
      job.conclusion !== "cancelled" &&
      !job.failure_captures.includes(CANCELLED_STEP_ERROR)
  );
  const cancelledJobs: RecentWorkflowsData[] = failedJobs.filter(
    (job) =>
      job.conclusion === "cancelled" ||
      job.failure_captures.includes(CANCELLED_STEP_ERROR)
  );
  const failing = failedJobs.length + unrelatedFailureCount;
  const headerPrefix = `## `;
  const pendingIcon = `:hourglass_flowing_sand:`;
  const successIcon = `:white_check_mark:`;
  const failuresIcon = `:x:`;
  const warningIcon = `:warning:`;
  const noneFailing = `No Failures`;
  const significantFailures = `${newFailedJobs.length} New ${pluralize(
    "Failure",
    newFailedJobs.length
  )}`;
  const cancelledFailures = `${cancelledJobs.length} Cancelled ${pluralize(
    "Job",
    cancelledJobs.length
  )}`;
  const unrelatedFailures = `${unrelatedFailureCount} Unrelated ${pluralize(
    "Failure",
    unrelatedFailureCount
  )}`;
  const unknownFailures = `${unknownJobs.length} Unclassified ${pluralize(
    "Failure",
    unknownJobs.length
  )}`;
  const pendingJobs = `${pending} Pending`;
  const awaitingApprovalMsg = `${awaitingApprovalJobs.length} Awaiting Approval`;

  const hasAnyFailing = failing > 0;
  const hasSignificantFailures = newFailedJobs.length > 0;
  const hasCancelledFailures = cancelledJobs.length > 0;
  const hasPending = pending > 0;
  const hasUnrelatedFailures = unrelatedFailureCount > 0;
  const hasUnknownFailures = unknownJobs.length > 0;
  const hasAwaitingApproval = awaitingApprovalJobs.length > 0;

  let icon = "";
  if (isDrciGreen({ pending, failedJobs, unknownJobs, awaitingApprovalJobs })) {
    icon = successIcon;
  } else if (
    hasSignificantFailures ||
    hasCancelledFailures ||
    hasUnknownFailures
  ) {
    icon = failuresIcon;
  } else if (hasAwaitingApproval) {
    icon = warningIcon;
  } else {
    icon = pendingIcon;
  }

  let title_messages = [];
  if (hasAwaitingApproval) {
    title_messages.push(awaitingApprovalMsg);
  }
  if (hasSignificantFailures) {
    title_messages.push(significantFailures);
  }
  if (hasCancelledFailures) {
    title_messages.push(cancelledFailures);
  }
  if (!hasAnyFailing && !hasAwaitingApproval && !hasUnknownFailures) {
    title_messages.push(noneFailing);
  }
  if (hasPending) {
    title_messages.push(pendingJobs);
  }
  if (hasUnrelatedFailures) {
    let unrelatedFailuresMsg = unrelatedFailures;
    if (title_messages.length == 0) {
      // If there are no other messages, reassure the user that things are looking good
      unrelatedFailuresMsg =
        "You can merge normally! (" + unrelatedFailures + ")";
    }

    title_messages.push(unrelatedFailuresMsg);
  }
  if (hasUnknownFailures) {
    title_messages.push(unknownFailures);
  }

  let title = headerPrefix + icon + " " + title_messages.join(", ");
  output += title;

  output += `\nAs of commit ${sha} with merge base ${merge_base}`;
  const timestamp = dayjs.utc(merge_base_date).unix();
  if (!isNaN(timestamp)) {
    output += ` (<sub><sub><img alt="image" width=70 src="https://img.shields.io/date/${timestamp}?label=&color=FFFFFF&style=flat-square"></sub></sub>)`;
  }
  output += ":";

  if (!hasAnyFailing && !hasAwaitingApproval && !hasUnknownFailures) {
    output += `\n:green_heart: Looks good so far! There are no failures yet. :green_heart:`;
  }

  // A verdict on the PR as a whole rather than a job bucket, so it reads before
  // the per-bucket failure lists.
  output += greenlightSection;

  if (awaitingApprovalJobs.length) {
    output += constructResultsJobsSections(
      hudBaseUrl,
      owner,
      repo,
      prNumber,
      `AWAITING APPROVAL`,
      `The following ${
        awaitingApprovalJobs.length > 1 ? "workflows need" : "workflow needs"
      } approval before CI can run`,
      awaitingApprovalJobs,
      "",
      false,
      relatedJobs,
      relatedIssues,
      relatedInfo
    );
  }

  // advisorLines is threaded only into the NEW FAILURES, UNCLASSIFIED and
  // advisor-cleared sections -- those are the only failures the advisor
  // dispatches on -- and into CRCR (non-blocking), where it carries the
  // downstream repo's own triage verdict (CRCR L4 jobs are in NEW FAILURES).
  // Broken-trunk / flaky / unstable / awaiting-approval jobs are already
  // explained by their own section, so they intentionally get no verdict line.
  if (newFailedJobs.length) {
    output += constructResultsJobsSections(
      hudBaseUrl,
      owner,
      repo,
      prNumber,
      `NEW ${pluralize("FAILURE", newFailedJobs.length).toLocaleUpperCase()}`,
      `The following ${
        newFailedJobs.length > 1 ? "jobs have" : "job has"
      } failed`,
      newFailedJobs,
      "",
      false,
      relatedJobs,
      relatedIssues,
      relatedInfo,
      advisorLines
    );
  }

  // Directly after NEW FAILURES: these are the jobs lifted out of it, so they
  // read as that section's footnote rather than as an unrelated bucket.
  output += constructResultsJobsSections(
    hudBaseUrl,
    owner,
    repo,
    prNumber,
    "NEW FAILURES SUPPRESSED BY AI (non-blocking)",
    // "not evidence against this change" is the only claim true of all three
    // cleared verdicts -- see SUPPRESSIBLE_VERDICTS. `infra_issue` says the
    // environment broke, which a PR can itself cause, and `garbage` judges the
    // signal rather than the change, so "unrelated to the change" would be
    // false for both. Keep the umbrella wording if this gets shortened again.
    `The following ${pluralize(
      "job",
      aiNotRelatedJobs.length
    )} failed, but the AI CI Advisor judged the ${pluralize(
      "failure",
      aiNotRelatedJobs.length
    )} not to be evidence against this change`,
    aiNotRelatedJobs,
    "",
    true,
    relatedJobs,
    relatedIssues,
    relatedInfo,
    advisorLines
  );

  if (unknownJobs.length) {
    output += constructResultsJobsSections(
      hudBaseUrl,
      owner,
      repo,
      prNumber,
      `UNCLASSIFIED ${pluralize(
        "FAILURE",
        unknownJobs.length
      ).toLocaleUpperCase()}`,
      `DrCI could not classify the following ${pluralize(
        "job",
        unknownJobs.length
      )} because the workflow did not run on the merge base. The ${pluralize(
        "failure",
        unknownJobs.length
      )} may be pre-existing on trunk or introduced by this PR`,
      unknownJobs,
      "",
      false,
      relatedJobs,
      relatedIssues,
      relatedInfo,
      advisorLines
    );
  }

  if (cancelledJobs.length) {
    output += constructResultsJobsSections(
      hudBaseUrl,
      owner,
      repo,
      prNumber,
      `CANCELLED ${pluralize("JOB", cancelledJobs.length).toLocaleUpperCase()}`,
      `The following ${
        cancelledJobs.length > 1 ? "jobs were" : "job was"
      } cancelled. Please retry`,
      cancelledJobs,
      "",
      false,
      relatedJobs,
      relatedIssues,
      relatedInfo
    );
  }

  output += constructResultsJobsSections(
    hudBaseUrl,
    owner,
    repo,
    prNumber,
    "FLAKY",
    `The following ${pluralize("job", flakyJobs.length)} failed but ${pluralize(
      "was",
      flakyJobs.length,
      "were"
    )} likely due to flakiness present on trunk`,
    flakyJobs,
    "",
    true,
    relatedJobs,
    relatedIssues,
    relatedInfo
  );
  output += constructResultsJobsSections(
    hudBaseUrl,
    owner,
    repo,
    prNumber,
    "BROKEN TRUNK",
    `The following ${pluralize(
      "job",
      brokenTrunkJobs.length
    )} failed but ${pluralize(
      "was",
      flakyJobs.length,
      "were"
    )} present on the merge base`,
    brokenTrunkJobs,
    "Rebase onto the `viable/strict` branch to avoid these failures",
    true,
    relatedJobs,
    relatedIssues,
    relatedInfo
  );
  output += constructResultsJobsSections(
    hudBaseUrl,
    owner,
    repo,
    prNumber,
    "UNSTABLE",
    `The following ${pluralize("job", unstableJobs.length)} ${pluralize(
      "is",
      unstableJobs.length,
      "are"
    )} marked as unstable, possibly due to flakiness on trunk`,
    unstableJobs,
    "",
    true,
    relatedJobs,
    relatedIssues,
    relatedInfo
  );
  // The CRCR section is rendered by lib/crcr/crcrComment so the failures can be
  // grouped by downstream repo and pinned to that repo's on-calls. It is empty
  // unless the PR has failing downstream jobs, in which case crcrL3Jobs is
  // non-empty too -- keeping the fallback means a CRCR section is still shown if
  // the pre-rendered one was dropped by the caller.
  //
  // Only a section with blocks replaces the generic list, not merely a non-empty
  // one: a sweep that could not rebuild the section passes on the pin ledger,
  // which renders nothing at all. Treating that as the section would count the
  // failures in the title and list none of them, so it keeps the list -- and is
  // spliced anyway, because its markers are the only record of who has been
  // paged.
  const crcrBlocks = crcrSectionHasBlocks(crcrSection);
  output += crcrBlocks
    ? `\n${crcrSection}`
    : constructResultsJobsSections(
        hudBaseUrl,
        owner,
        repo,
        prNumber,
        "CRCR (non-blocking)",
        `The following CRCR downstream CI ${pluralize(
          "job",
          crcrL3Jobs.length
        )} failed but ${pluralize(
          "is",
          crcrL3Jobs.length,
          "are"
        )} non-blocking`,
        crcrL3Jobs,
        "",
        true,
        relatedJobs,
        relatedIssues,
        relatedInfo,
        advisorLines
      );
  if (crcrSection && !crcrBlocks) {
    output += `\n${crcrSection}`;
  }
  return output;
}

function isFlaky(
  job: RecentWorkflowsData,
  flakyRules: FlakyRule[]
): FlakyRule | undefined {
  return flakyRules.find((flakyRule) => {
    const jobNameRegex = new RegExp(flakyRule.name);

    return (
      job.name.match(jobNameRegex) &&
      flakyRule.captures.every((capture: string) => {
        const captureRegex = new RegExp(capture);
        const matchFailureCaptures: boolean = job.failure_captures.some(
          (failureCapture) => failureCapture.match(captureRegex)
        );
        const matchFailureLine: boolean =
          job.failure_lines.length > 0 &&
          job.failure_lines[0].match(captureRegex) != null;

        // Accept both failure captures array and failure line string to make sure
        // that nothing is missing
        return matchFailureCaptures || matchFailureLine;
      })
    );
  });
}

function getTrunkFailure(
  job: RecentWorkflowsData,
  baseJobs: Map<string, RecentWorkflowsData[]>
): RecentWorkflowsData | undefined {
  const jobNameNoSuffix = removeJobNameSuffix(job.name);

  // This job doesn't exist in the base commit, thus not a broken trunk failure
  if (!baseJobs.has(jobNameNoSuffix)) {
    return;
  }

  return baseJobs
    .get(jobNameNoSuffix)!
    .find((baseJob) => isSameFailure(baseJob, job));
}

function isPending(job: RecentWorkflowsData): boolean {
  return job.conclusion === "" && isTime0(job.completed_at);
}

// fetchCrcrWorkflows returns every job that reported, of every conclusion --
// still-running ones have none, so they are never one of these -- and the CRCR
// section reports how much of a repo's matrix failed from them; only these reach
// a failure bucket. `cancelled` and `timed_out` count, matching the query's old
// SQL filter and the check runs crcrOncallBot used to page on.
function isCrCrFailure(job: RecentWorkflowsData): boolean {
  return ["failure", "cancelled", "timed_out"].includes(job.conclusion ?? "");
}

/**
 * Split CRCR downstream job results (from fetchCrcrWorkflows) into the
 * PR-visible L3 bucket and the always-blocking L4 bucket.
 *
 * L3 is opt-in: the relay (allowlist.py's needs_check_run) only creates an
 * upstream check run for an L3 repo when the PR carries that repo's
 * ciflow/crcr/<device> label. But every L1+ repo participating in
 * pull_request events is dispatched -- and forwarded to HUD -- on every PR
 * regardless of labels (shadow observation for L1/L2, plus e.g. crcr-test's
 * own post-merge self-tests, which deliberately run on landed PRs that never
 * carried its label). Without re-applying the same label gate here, every one
 * of those unlabeled shadow runs would resurface on the PR comment even
 * though the PR never opted in and no check run was ever created for it.
 * L4 has no such gate: it always blocks, regardless of labels.
 */
/**
 * Whether a CRCR job can become PR-visible at all: an L4 failure always blocks,
 * and an L3 repo only surfaces when the PR carries that repo's
 * `ciflow/crcr/<device>` label -- the same gate classifyCrcrJobs applies to
 * failures. Rows of any other level never render, so neither their failures nor
 * their in-flight state may spend a wake or write the in-flight marker.
 */
export function isCrcrJobPrVisible(
  job: RecentWorkflowsData,
  labels: string[],
  crcrAllowlist: CrcrAllowlist | null
): boolean {
  const level = job.downstreamLevel || "";
  if (level === "L4") {
    return true;
  }
  if (level !== "L3") {
    return false;
  }
  const device = crcrAllowlist?.getDeviceForRepo(job.downstreamRepo || "");
  return Boolean(device && labels.includes(`ciflow/crcr/${device}`));
}

export function classifyCrcrJobs(
  crcrWorkflows: RecentWorkflowsData[],
  labels: string[],
  crcrAllowlist: CrcrAllowlist | null
): { crcrL3Jobs: RecentWorkflowsData[]; crcrL4Jobs: RecentWorkflowsData[] } {
  const crcrL3Jobs: RecentWorkflowsData[] = [];
  const crcrL4Jobs: RecentWorkflowsData[] = [];
  for (const job of crcrWorkflows) {
    if (!isCrcrJobPrVisible(job, labels, crcrAllowlist)) {
      continue;
    }
    (job.downstreamLevel === "L4" ? crcrL4Jobs : crcrL3Jobs).push(job);
  }
  return { crcrL3Jobs, crcrL4Jobs };
}

export async function getWorkflowJobsStatuses(
  prInfo: PRandJobs,
  flakyRules: FlakyRule[],
  baseJobs: Map<string, RecentWorkflowsData[]>,
  labels: string[] = [],
  unstableIssues: IssueData[] = [],
  disabledTestIssues: IssueData[] = [],
  mergeCommits: string[] = [],
  baseJobNames?: Set<string>
): Promise<{
  pending: number;
  failedJobs: RecentWorkflowsData[];
  flakyJobs: RecentWorkflowsData[];
  brokenTrunkJobs: RecentWorkflowsData[];
  unstableJobs: RecentWorkflowsData[];
  unknownJobs: RecentWorkflowsData[];
  awaitingApprovalJobs: RecentWorkflowsData[];
  relatedJobs: Map<number, RecentWorkflowsData>;
  relatedIssues: Map<number, IssueData[]>;
  relatedInfo: Map<number, string>;
}> {
  let pending = 0;
  const preprocessFailedJobs: RecentWorkflowsData[] = [];
  const flakyJobs: RecentWorkflowsData[] = [];
  const brokenTrunkJobs: RecentWorkflowsData[] = [];
  const unstableJobs: RecentWorkflowsData[] = [];
  const failedJobs: RecentWorkflowsData[] = [];
  const unknownJobs: RecentWorkflowsData[] = [];
  const awaitingApprovalJobs: RecentWorkflowsData[] = [];

  // This map holds the list of the base failures for broken trunk jobs or the similar
  // failures for flaky jobs
  const relatedJobs: Map<number, RecentWorkflowsData> = new Map();
  // Maps job id -> associated unstable issue that disables a job
  const relatedIssues: Map<number, IssueData[]> = new Map();
  // Any additional information about the job classification can be kept here
  const relatedInfo: Map<number, string> = new Map();

  for (const job of prInfo.jobs) {
    // Check for workflows awaiting approval (first-time contributors need maintainer approval)
    if (
      job.conclusion === "action_required" ||
      job.conclusion === "startup_failure"
    ) {
      awaitingApprovalJobs.push(job);
      continue;
    }

    if (isPending(job)) {
      pending++;
      if (isUnstableJob(job as any, unstableIssues)) {
        unstableJobs.push(job);
        relatedIssues.set(
          job.id,
          getOpenUnstableIssues(job.name, unstableIssues)
        );
      }
    } else if (job.conclusion === "failure" || job.conclusion === "cancelled") {
      const suppressedLabels = await getSuppressedLabels(job, labels);
      if (prInfo.repo === "pytorch" && suppressedLabels.length !== 0) {
        flakyJobs.push(job);
        relatedInfo.set(job.id, `suppressed by ${suppressedLabels.join(", ")}`);
        continue;
      }

      // TODO: remove the `as any` cast when CH migration is complete
      if (isUnstableJob(job as any, unstableIssues)) {
        unstableJobs.push(job);
        relatedIssues.set(
          job.id,
          getOpenUnstableIssues(job.name, unstableIssues)
        );
        continue;
      }

      if (isExcludedFromBrokenTrunk(job)) {
        failedJobs.push(job);
        continue;
      }

      const trunkFailure = getTrunkFailure(job, baseJobs);
      if (trunkFailure !== undefined) {
        brokenTrunkJobs.push(job);
        relatedJobs.set(job.id, trunkFailure);
        continue;
      }

      if (isExcludedFromFlakiness(job)) {
        // No flakiness signal will be checked for this job. If it also did not
        // run on the merge base, DrCI has nothing to compare against -> Unknown.
        if (
          baseJobNames !== undefined &&
          !baseJobNames.has(removeJobNameSuffix(job.name))
        ) {
          unknownJobs.push(job);
          relatedInfo.set(
            job.id,
            "this job did not run on the merge base, so DrCI cannot tell whether the failure is pre-existing"
          );
          continue;
        }
        failedJobs.push(job);
        continue;
      }

      const flakyRule = isFlaky(job, flakyRules);
      if (flakyRule !== undefined) {
        flakyJobs.push(job);
        relatedInfo.set(
          job.id,
          `matched **${flakyRule.name}** rule in [flaky-rules.json](https://github.com/pytorch/test-infra/blob/generated-stats/stats/flaky-rules.json)`
        );
        continue;
      }

      if (isInfraFlakyJob(job)) {
        flakyJobs.push(job);
        relatedInfo.set(job.id, `detected as infra flaky with no runner`);
        continue;
      }

      if (await isLogClassifierFailed(job)) {
        flakyJobs.push(job);
        relatedInfo.set(
          job.id,
          `detected as infra flaky with no log or failing log classifier`
        );
        await backfillMissingLog(prInfo.owner, prInfo.repo, job);
        continue;
      }

      const matchDisabledTestIssues = getDisabledTestIssues(
        job,
        disabledTestIssues
      );
      if (
        matchDisabledTestIssues.length !== 0 &&
        isRecentlyCloseDisabledTest(
          matchDisabledTestIssues,
          prInfo.merge_base_date
        )
      ) {
        const disabledTestIssuesMsg = matchDisabledTestIssues
          .map(
            (issue) =>
              `[#${issue.number}](${issue.html_url.replace(
                "https://github.com",
                HUD_URL
              )})`
          )
          .join(", ");
        relatedInfo.set(
          job.id,
          `disabled by ${disabledTestIssuesMsg} but the issue was closed recently and a rebase is needed to make it pass`
        );

        if (!isDisabledTestMentionedInPR(matchDisabledTestIssues, prInfo)) {
          flakyJobs.push(job);
          continue;
        }
      }

      if (
        matchDisabledTestIssues.length !== 0 &&
        isDisabledTest(matchDisabledTestIssues)
      ) {
        if (isDisabledTestMentionedInPR(matchDisabledTestIssues, prInfo)) {
          // If the test is disabled and it's mentioned in the PR, its failure
          // would be legit, for example, the PR is trying to fix the flaky test
          relatedIssues.set(job.id, matchDisabledTestIssues);
        } else {
          // If the test is disabled and it's NOT mentioned anywhere in the PR,
          // its failure is consider flaky
          flakyJobs.push(job);
          const disabledTestIssuesMsg = matchDisabledTestIssues
            .map(
              (issue) =>
                `[#${issue.number}](${issue.html_url.replace(
                  "https://github.com",
                  HUD_URL
                )})`
            )
            .join(", ");
          relatedInfo.set(job.id, `disabled by ${disabledTestIssuesMsg}`);
          continue;
        }
      }

      if (prInfo.repo === "pytorch") {
        // NB: Searching for similar failures depends on the accuracy of the log
        // classifier, so we only enable this in PyTorch core atm where the log
        // classifier works decently well
        const similarFailure = await hasSimilarFailures(
          job,
          prInfo.merge_base_date,
          mergeCommits
        );
        if (similarFailure !== undefined) {
          flakyJobs.push(job);
          relatedJobs.set(job.id, similarFailure);
          continue;
        }
      }

      preprocessFailedJobs.push(job);
    }
  }

  // Verify that the failed job is unique and there is no similar flaky, broken trunk,
  // or unstable jobs in the same pull request. If there are some, these failures are
  // also considered unrelated
  for (const job of preprocessFailedJobs) {
    // If the failure is a generic error, don't do anything because we run the
    // risk of getting false positives
    if (isExcludedFromSimilarityPostProcessing(job)) {
      failedJobs.push(job);
      continue;
    }

    // Some jobs are marked as unstable while similar ones are not, i.e. different CUDA/python versions
    const similarUnstableFailure = hasSimilarFailuresInSamePR(
      job,
      unstableJobs
    );
    if (similarUnstableFailure !== undefined) {
      unstableJobs.push(job);
      relatedJobs.set(job.id, similarUnstableFailure);
      continue;
    }

    // Searching for similar flaky failures miss this case
    const similarFlakyFailure = hasSimilarFailuresInSamePR(job, flakyJobs);
    if (similarFlakyFailure !== undefined) {
      flakyJobs.push(job);
      relatedJobs.set(job.id, similarFlakyFailure);
      continue;
    }

    // Broken trunk between trunk and periodic jobs
    const similarBrokenTrunkFailure = hasSimilarFailuresInSamePR(
      job,
      brokenTrunkJobs
    );
    if (similarBrokenTrunkFailure !== undefined) {
      flakyJobs.push(job);
      relatedJobs.set(job.id, similarBrokenTrunkFailure);
      continue;
    }

    // If this job did not run on the merge base at all, DrCI has no signal to
    // tell whether the failure is pre-existing or PR-introduced. Surface it as
    // Unknown rather than blaming the PR. Only applies when the caller passes
    // baseJobNames; tests that omit it preserve legacy behavior.
    if (
      baseJobNames !== undefined &&
      !baseJobNames.has(removeJobNameSuffix(job.name))
    ) {
      unknownJobs.push(job);
      relatedInfo.set(
        job.id,
        "this job did not run on the merge base, so DrCI cannot tell whether the failure is pre-existing"
      );
      continue;
    }

    failedJobs.push(job);
  }

  return {
    pending,
    failedJobs,
    flakyJobs,
    brokenTrunkJobs,
    unstableJobs,
    unknownJobs,
    awaitingApprovalJobs,
    relatedJobs,
    relatedIssues,
    relatedInfo,
  };
}

// Runs of one workflow on the PR head test the same commit: a run that
// succeeded is a complete verdict on it, and a cancelled one tested nothing.
function workflowRunRank(workflow: RecentWorkflowsData): number {
  if (workflow.conclusion === "success") {
    return 2;
  }
  return workflow.conclusion === "cancelled" ? 0 : 1;
}

export async function reorganizeWorkflows(
  owner: string,
  repo: string,
  recentWorkflows: RecentWorkflowsData[],
  octokit?: Octokit
): Promise<Map<number, PRandJobs>> {
  // Dedup because the input can contain the same job multiple times due to the
  // two queries for recent workflows and for comments with pending jobs
  const dedupedRecentWorkflows = _.uniqBy(recentWorkflows, (workflow) =>
    JSON.stringify([
      workflow.id,
      workflow.workflowId,
      workflow.head_sha,
      workflow.pr_number,
      workflow.name,
    ])
  );
  const workflowsByPR: PRandJobs[] = await Promise.all(
    _(dedupedRecentWorkflows)
      .groupBy("pr_number")
      .map(async (workflows, prNumber) => {
        // NB: The head SHA timestamp is currently used as the end date when
        // searching for similar failures.  However, it's not available on CH for
        // commits from forked PRs before a ciflow ref is pushed.  In such case,
        // the head SHA timestamp will be undefined and we will make an additional
        // query to GitHub to get the value
        let headShaTimestamp = workflows.find(
          (workflow) => !isTime0(workflow.head_sha_timestamp)
        )?.head_sha_timestamp;
        if (octokit && headShaTimestamp === undefined) {
          headShaTimestamp = await fetchCommitTimestamp(
            octokit,
            owner,
            repo,
            workflows[0].head_sha
          );
        }
        workflows.forEach((workflow) => {
          if (isTime0(workflow.head_sha_timestamp) && headShaTimestamp) {
            workflow.head_sha_timestamp = headShaTimestamp;
          }
        });

        let prTitle = "";
        let prBody = "";
        let prShas: { sha: string; title: string }[] = [];
        let prHeadRef = "";
        // Gate this to PyTorch as disabled tests feature is only available there
        if (octokit && repo === "pytorch") {
          const prData = await fetchPR(
            owner,
            repo,
            `${prNumber}`,
            octokit,
            workflows[0].head_sha
          );
          prTitle = prData.title;
          prBody = prData.body;
          prShas = prData.shas;
          prHeadRef = prData.headRef ?? "";
        }

        return {
          pr_number: parseInt(prNumber),
          head_sha: workflows[0].head_sha,
          head_sha_timestamp: headShaTimestamp ?? "",
          jobs: workflows,
          merge_base: "",
          merge_base_date: "",
          owner: owner,
          repo: repo,
          title: prTitle,
          body: prBody,
          shas: prShas,
          headRef: prHeadRef,
        };
      })
      .value()
  );

  // clean up the workflows - remove retries, remove workflows that have jobs,
  // remove cancelled jobs with weird names
  for (const prInfo of workflowsByPR) {
    const [workflows, jobs] = _.partition(
      prInfo.jobs,
      (job) => job.workflowId === 0
    );

    // Pick one run per workflowUniqueId (workflow_id in webhooks): a successful
    // run, else one that wasn't cancelled, else the most recent
    const recentWorkflows: Map<number, RecentWorkflowsData> = new Map();
    for (const workflow of workflows) {
      // Check that this is a workflow, not a job
      const workflowUniqueId = workflow.workflowUniqueId;
      const existing = recentWorkflows.get(workflowUniqueId);
      const rankDiff = existing
        ? workflowRunRank(workflow) - workflowRunRank(existing)
        : 1;
      if (rankDiff > 0 || (rankDiff === 0 && existing!.id < workflow.id)) {
        recentWorkflows.set(workflowUniqueId, workflow);
      }
    }

    // Remove retries
    const removeRetries = new Map();
    for (const job of jobs) {
      if (
        job.workflowUniqueId &&
        recentWorkflows.get(job.workflowUniqueId) &&
        job.workflowId !== recentWorkflows.get(job.workflowUniqueId)!.id
      ) {
        // This belongs to an older run of the workflow
        continue;
      }
      const key = job.name;
      const existing_job = removeRetries.get(key);
      if (!existing_job || existing_job.id < job.id!) {
        removeRetries.set(key, job);
      }
    }

    const workflowIdsWithJobs = new Set(
      Array.from(removeRetries.values()).map((job) => job.workflowId)
    );

    // Keep only workflows with no jobs
    const goodWorkflows = Array.from(recentWorkflows.values()).filter(
      (workflow: RecentWorkflowsData) => !workflowIdsWithJobs.has(workflow.id)
    );

    const allJobs = Array.from(removeRetries.values()).concat(goodWorkflows);
    // Remove cancelled jobs with weird names
    prInfo.jobs = removeCancelledJobAfterRetry<RecentWorkflowsData>(allJobs);
  }
  return workflowsByPR.reduce((acc, prInfo) => {
    acc.set(prInfo.pr_number, prInfo);
    return acc;
  }, new Map<number, PRandJobs>());
}
