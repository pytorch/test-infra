// Refreshes PR Status on label and review webhooks instead of waiting for the
// CI-driven sweep. Only that section changes, preserving existing CI results.

import { upsertPrStatusSection } from "lib/drciUtils";
import { fetchPrReviewRows } from "lib/prReview/prReviewComment";
import {
  isReviewableReadyPr,
  reopenChangedReview,
} from "lib/prReview/reopenChangedReview";
import { requestOutstandingChangesReviewers } from "lib/prReview/reReviewRequests";
import {
  AUTO_PR_TRIAGE_OUTCOME_LABELS,
  fetchLiveLabels,
  hasPrStatusLabel,
  isAwaitingInProgress,
  isPrStatusEligible,
  PR_STATUS_LABEL_IN_PROGRESS,
  PR_STATUS_LABEL_READY_FOR_REVIEW,
  PR_STATUS_LABEL_REVIEW_OPT_OUT,
  PR_STATUS_LABEL_TRIAGED,
  PR_STATUS_LABELS,
} from "lib/prStatus";
import { PR_CHANGES_REQUESTED } from "lib/reviewApproval";
import { Context, Probot } from "probot";
import { markTriagedInProgress } from "./triagedPromotion";
import { hasVerifiedHumanWritePermissions, isPyTorchPyTorch } from "./utils";

async function removeLabelIfPresent(
  context: Context<"pull_request" | "pull_request_review">,
  name: string
) {
  try {
    await context.octokit.issues.removeLabel(context.issue({ name }));
  } catch (error) {
    // A concurrent handler or a replay may have already removed it. Other
    // failures must surface so the delivery can be retried.
    if ((error as { status?: number }).status !== 404) {
      throw error;
    }
  }
}

async function handle(
  context: Context<"pull_request" | "pull_request_review">
) {
  const owner = context.payload.repository.owner.login;
  const repo = context.payload.repository.name;
  // These labels are pytorch/pytorch policy; other Dr.CI repos may reuse them.
  if (!isPyTorchPyTorch(owner, repo)) {
    context.log(`${__filename} isn't enabled on ${owner}/${repo}`);
    return;
  }

  const pullRequest = context.payload.pull_request;
  if (pullRequest.state !== "open") {
    return;
  }

  let labels = pullRequest.labels.map((label) => label.name);

  const payload = context.payload as any;

  if (payload.action === "synchronize") {
    // In-progress PRs already trigger review on push. Label webhooks refresh
    // the status section if we move a ready PR back to in progress.
    if (isPrStatusEligible(pullRequest) && isReviewableReadyPr(labels)) {
      await reopenChangedReview(
        context.octokit as any,
        context.octokit as any,
        owner,
        repo,
        pullRequest.number,
        { head_sha: pullRequest.head.sha, base_sha: pullRequest.base.sha },
        (
          await fetchPrReviewRows(owner, repo, [pullRequest.number])
        )[0]
      );
    }
    return;
  }

  // A draft leaves the PR workflow. Clearing its stage and triage outcome lets
  // Auto PR Triage run again on ready_for_review; the opt-out labels stay.
  const draftResetLabels = [
    PR_STATUS_LABEL_IN_PROGRESS,
    PR_STATUS_LABEL_READY_FOR_REVIEW,
    ...AUTO_PR_TRIAGE_OUTCOME_LABELS,
  ];
  if (
    payload.action === "converted_to_draft" &&
    draftResetLabels.some((label) => labels.includes(label))
  ) {
    // A delayed webhook can arrive after the PR is marked ready again.
    const live = (
      await context.octokit.pulls.get({
        owner,
        repo,
        pull_number: pullRequest.number,
      })
    ).data;
    if (live.state !== "open" || !live.draft) return;
    labels = live.labels.map((label) => label.name);
    const toRemove = draftResetLabels.filter((label) => labels.includes(label));
    if (toRemove.length === 0) return;
    context.log(
      `Clearing ${toRemove.join(", ")} from ${owner}/${repo}#${
        pullRequest.number
      }, moved back to draft`
    );
    for (const name of toRemove) {
      await removeLabelIfPresent(context, name);
    }
    // The workflow filter below would skip a PR left without status labels,
    // whose stale section must still be removed.
    await upsertPrStatusSection(
      context.octokit as any,
      owner,
      repo,
      pullRequest.number,
      await fetchLiveLabels(
        context.octokit as any,
        owner,
        repo,
        pullRequest.number
      ),
      pullRequest.user?.login
    );
    return;
  }

  const isOptOutLabelEvent =
    payload.action === "labeled" &&
    (payload.label?.name === PR_STATUS_LABEL_REVIEW_OPT_OUT ||
      payload.label?.name === PR_STATUS_LABEL_IN_PROGRESS) &&
    labels.includes(PR_STATUS_LABEL_REVIEW_OPT_OUT) &&
    labels.includes(PR_STATUS_LABEL_IN_PROGRESS);

  // Ignore events that cannot change status before spending GitHub API calls.
  if (
    (payload.action === "labeled" || payload.action === "unlabeled") &&
    payload.label
  ) {
    if (!PR_STATUS_LABELS.includes(payload.label.name) && !isOptOutLabelEvent) {
      return;
    }
  } else if (
    payload.action === "review_requested" ||
    payload.action === "review_request_removed"
  ) {
    // Assignments also change the live list of maintainers asked for re-review.
    if (
      !labels.includes(PR_STATUS_LABEL_TRIAGED) &&
      !labels.includes(PR_STATUS_LABEL_READY_FOR_REVIEW)
    ) {
      return;
    }
  } else if (payload.action === "edited" && !payload.changes?.base) {
    // Only a new base changes the files the merge rules are checked against.
    return;
  } else if (!hasPrStatusLabel(labels)) {
    // Reviews outside the workflow cannot change status. An unlabeled event
    // without label metadata cannot be identified as workflow-related.
    return;
  }

  const isChangesRequested =
    payload.action === "submitted" &&
    payload.review?.state?.toLowerCase() === PR_CHANGES_REQUESTED;

  // Label webhooks carry mid-transition snapshots and can run concurrently.
  // Review snapshots can also predate an opt-out. Use live labels for these
  // decisions and their status refresh. A handler can still read mid-move and
  // finish last; a later status update may be needed to correct its rendering.
  if (
    payload.action === "labeled" ||
    payload.action === "unlabeled" ||
    (isChangesRequested && labels.includes(PR_STATUS_LABEL_READY_FOR_REVIEW))
  ) {
    labels = await fetchLiveLabels(
      context.octokit as any,
      owner,
      repo,
      pullRequest.number
    );
  }

  // Opting out skips the readiness checks, whichever of the two labels
  // arrived second. Draft/closed PRs resume on ready/reopen. Opted-out ready
  // PRs stay ready after a change request.
  if (
    (isOptOutLabelEvent ||
      payload.action === "ready_for_review" ||
      payload.action === "reopened") &&
    labels.includes(PR_STATUS_LABEL_REVIEW_OPT_OUT) &&
    labels.includes(PR_STATUS_LABEL_IN_PROGRESS)
  ) {
    // GitHub rejects review requests on drafts. A delayed webhook can predate
    // a draft conversion or label change, so verify eligibility before writes.
    const live = (
      await context.octokit.pulls.get({
        owner,
        repo,
        pull_number: pullRequest.number,
      })
    ).data;
    if (live.state !== "open") return;
    labels = live.labels.map((label) => label.name);
    if (
      !live.draft &&
      live.user?.login &&
      labels.includes(PR_STATUS_LABEL_REVIEW_OPT_OUT) &&
      labels.includes(PR_STATUS_LABEL_IN_PROGRESS)
    ) {
      if (!labels.includes(PR_STATUS_LABEL_READY_FOR_REVIEW)) {
        await requestOutstandingChangesReviewers(
          context.octokit as any,
          owner,
          repo,
          pullRequest.number,
          live.user.login
        );
      }
      await context.octokit.issues.addLabels(
        context.issue({ labels: [PR_STATUS_LABEL_READY_FOR_REVIEW] })
      );
      await removeLabelIfPresent(context, PR_STATUS_LABEL_IN_PROGRESS);
      labels = await fetchLiveLabels(
        context.octokit as any,
        owner,
        repo,
        pullRequest.number
      );
    }
  }

  // A maintainer requesting changes sends a ready PR back to in progress,
  // unless automated review is disabled. Labels move before comment refresh,
  // so a failed refresh cannot block the move. Promotion now requires a fresh
  // automated review that has considered the maintainer's feedback (see
  // lib/prReview/readyForReviewPromotion.ts).
  if (
    isChangesRequested &&
    labels.includes(PR_STATUS_LABEL_READY_FOR_REVIEW) &&
    !labels.includes(PR_STATUS_LABEL_REVIEW_OPT_OUT) &&
    (await hasVerifiedHumanWritePermissions(context, payload.review.user.login))
  ) {
    context.log(
      `Moving ${owner}/${repo}#${pullRequest.number} back to "${PR_STATUS_LABEL_IN_PROGRESS}", changes requested by ${payload.review.user.login}`
    );
    // Add before removing so the PR always carries a status label.
    await context.octokit.issues.addLabels(
      context.issue({ labels: [PR_STATUS_LABEL_IN_PROGRESS] })
    );
    await removeLabelIfPresent(context, PR_STATUS_LABEL_READY_FOR_REVIEW);
    labels = await fetchLiveLabels(
      context.octokit as any,
      owner,
      repo,
      pullRequest.number
    );
  }

  if (isAwaitingInProgress(labels) && isPrStatusEligible(pullRequest)) {
    await markTriagedInProgress(
      context.octokit as any,
      context.octokit as any,
      owner,
      repo,
      pullRequest.number
    );
    return;
  }

  await upsertPrStatusSection(
    context.octokit as any,
    owner,
    repo,
    pullRequest.number,
    labels,
    pullRequest.user?.login
  );
}

export default function prStatusBot(app: Probot): void {
  app.on(
    [
      "pull_request.synchronize",
      "pull_request.labeled",
      "pull_request.unlabeled",
      // Reviewer requests affect re-review status.
      "pull_request.review_requested",
      // Retargeting changes the files an approval must cover.
      "pull_request.edited",
      "pull_request.review_request_removed",
      "pull_request.converted_to_draft",
      "pull_request.ready_for_review",
      "pull_request.reopened",
      // Submitted or dismissed reviews can change approval.
      "pull_request_review.submitted",
      "pull_request_review.dismissed",
    ],
    handle
  );
}
