import { isPyTorchPyTorch } from "lib/bot/utils";
import type { PrReviewRow } from "lib/prReview/prReviewRender";
import { sameReviewDiff } from "lib/prReview/sameReviewDiff";
import {
  isAwaitingInProgress,
  isPrStatusEligible,
  PR_STATUS_LABEL_IN_PROGRESS,
  PR_STATUS_LABEL_READY_FOR_REVIEW,
  PR_STATUS_LABEL_REVIEW_OPT_OUT,
} from "lib/prStatus";
import { Octokit } from "octokit";

export function isReviewableReadyPr(labels: string[]): boolean {
  return (
    labels.includes(PR_STATUS_LABEL_READY_FOR_REVIEW) &&
    !labels.includes(PR_STATUS_LABEL_IN_PROGRESS) &&
    !labels.includes(PR_STATUS_LABEL_REVIEW_OPT_OUT)
  );
}

// Only a push webhook proves there was a push without a previous review.
// The sweep needs evidence of an older head before calling this function.
export async function reopenChangedReview(
  reader: Octokit,
  writer: Octokit,
  owner: string,
  repo: string,
  prNumber: number,
  current: { head_sha: string; base_sha: string },
  review: PrReviewRow | undefined
): Promise<"unchanged" | "stale_snapshot" | "reopened"> {
  if (!isPyTorchPyTorch(owner, repo) || review?.head_sha === current.head_sha) {
    return "unchanged";
  }
  if (
    review?.base_sha &&
    review.head_sha &&
    (await sameReviewDiff(
      reader,
      owner,
      repo,
      { base_sha: review.base_sha, head_sha: review.head_sha },
      current
    ))
  ) {
    return "unchanged";
  }

  // Both the event and a sweep's earlier read can predate a later push,
  // retarget, opt-out, or transition. Recheck after the comparisons.
  const pull = { owner, repo, pull_number: prNumber };
  const { data: live } = await reader.rest.pulls.get(pull);
  if (
    !isPrStatusEligible(live) ||
    live.head.sha !== current.head_sha ||
    live.base.sha !== current.base_sha ||
    !isReviewableReadyPr(live.labels.map((label) => label.name))
  ) {
    return "stale_snapshot";
  }

  // Unlike a maintainer requesting changes, we want a review on this head.
  // The workflow ignores the `in progress` event while `ready` is present.
  console.log(
    `Moving ${owner}/${repo}#${prNumber} back to in progress: no matching review for ${current.head_sha}`
  );
  const issue = { owner, repo, issue_number: prNumber };
  try {
    await writer.rest.issues.removeLabel({
      ...issue,
      name: PR_STATUS_LABEL_READY_FOR_REVIEW,
    });
  } catch (error) {
    // Only the delivery that removed the label should start the review.
    if ((error as { status?: number }).status === 404) return "stale_snapshot";
    throw error;
  }
  try {
    await writer.rest.issues.addLabels({
      ...issue,
      labels: [PR_STATUS_LABEL_IN_PROGRESS],
    });
  } catch (error) {
    const { data: after } = await reader.rest.pulls.get(pull);
    const labels = after.labels.map((label) => label.name);
    if (labels.includes(PR_STATUS_LABEL_IN_PROGRESS)) return "reopened";
    if (
      isPrStatusEligible(after) &&
      after.head.sha === live.head.sha &&
      after.base.sha === live.base.sha &&
      !labels.includes(PR_STATUS_LABEL_READY_FOR_REVIEW) &&
      !labels.includes(PR_STATUS_LABEL_REVIEW_OPT_OUT) &&
      live.labels.every(
        ({ name }) =>
          name === PR_STATUS_LABEL_READY_FOR_REVIEW || labels.includes(name)
      )
    ) {
      // Match the concurrent unlabeled webhook on triaged PRs. Only restore
      // the retry signal where that handler cannot advance the PR itself.
      const retry = isAwaitingInProgress(labels);
      await writer.rest.issues.addLabels({
        ...issue,
        labels: [
          retry
            ? PR_STATUS_LABEL_IN_PROGRESS
            : PR_STATUS_LABEL_READY_FOR_REVIEW,
        ],
      });
      if (retry) return "reopened";
    }
    throw error;
  }
  return "reopened";
}
