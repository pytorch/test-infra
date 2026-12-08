// The single definition of "is this PR approved" for the whole app.
//
// For example, both the merge command and the PR Status line in the pytorchbot
// comment should agree on the PR's approval status and will use this module as
// the source of truth.
//
// Pure: takes an already-fetched review list that the caller is responsible for.

import { PullRequestReview } from "@octokit/webhooks-types";
import { isBot } from "lib/greenlight/greenlightReviewGate";

export const PR_COMMENTED = "commented";
export const PR_DISMISSED = "dismissed";
export const PR_CHANGES_REQUESTED = "changes_requested";
export const PR_APPROVED = "approved";

// The automated PR review posts as GitHub Actions and, with
// pytorch/pytorch#208212, as the PR Review GitHub App.
const ACTIONS_REVIEWER_LOGIN = "github-actions[bot]";
const PR_REVIEW_APP_LOGIN = "pytorch-pr-review[bot]";

/** Whether the automated PR review posted `review`. The App reviews only
 * pytorch/pytorch, so elsewhere its login is not taken as the review's. */
export function isAutomatedReview(
  review: { user: { login: string } | null },
  isPyTorchPyTorchRepo: boolean
): boolean {
  const login = review.user?.login;
  return (
    login === ACTIONS_REVIEWER_LOGIN ||
    (isPyTorchPyTorchRepo && login === PR_REVIEW_APP_LOGIN)
  );
}

// The latest decision of each authorized reviewer, keyed by login.
function getLatestReviewStates(
  reviews: PullRequestReview[],
  isPyTorchPyTorchRepo: boolean,
  log: (message: string) => void
): { [user: string]: string } {
  // From https://docs.github.com/en/graphql/reference/enums#commentauthorassociation
  const ALLOWED_APPROVER_ASSOCIATIONS = [
    "COLLABORATOR",
    "CONTRIBUTOR",
    "MEMBER",
    "OWNER",
  ];

  // GitHub App bots authenticate via installations rather than as repo
  // collaborators, so their reviews always carry author_association=NONE.
  // Allowlist trusted App identities so their approvals are still honored,
  // but only on pytorch/pytorch since that is the sole repo these bots
  // review -- other supported orgs/repos must not honor the exemption.
  const ALLOWED_APPROVER_BOT_LOGINS = ["pytorchgreenlight[bot]"];

  // The automated PR review's App is exempt on pytorch/pytorch too, so its
  // change requests count as GitHub Actions' (CONTRIBUTOR) do. It never
  // approves, so an approval from it is never honored, whatever its association.
  const isPrReviewApp = (review: PullRequestReview) =>
    review.user?.login === PR_REVIEW_APP_LOGIN;

  // Find the latest review offered by each authorized reviewer
  // But first sort them in case Github ever returns the list unsorted
  return [...reviews]
    .sort((a: PullRequestReview, b: PullRequestReview) => {
      return Date.parse(a.submitted_at + "") < Date.parse(b.submitted_at + "")
        ? -1
        : 1;
    })
    .reduce(
      (
        latest_reviews: { [user: string]: string },
        curr_review: PullRequestReview
      ) => {
        if (
          isPrReviewApp(curr_review) &&
          curr_review.state.toLocaleLowerCase() === PR_APPROVED
        ) {
          return latest_reviews;
        }

        if (
          !ALLOWED_APPROVER_ASSOCIATIONS.includes(
            curr_review.author_association
          ) &&
          !(
            isPyTorchPyTorchRepo &&
            (ALLOWED_APPROVER_BOT_LOGINS.includes(
              curr_review.user?.login ?? ""
            ) ||
              isPrReviewApp(curr_review))
          )
        ) {
          // Not an authorized approver
          return latest_reviews;
        }

        if (!curr_review.user) {
          return latest_reviews;
        }

        // Casing is weird here. The typescript definition says state will be lower case, yet github
        // returns upper case. We can't trust that to remain that way, so always convert the state
        // to lowercase before any comparisons
        switch (curr_review.state.toLocaleLowerCase()) {
          case PR_COMMENTED: // Ignore mere comments
            break;
          case PR_DISMISSED: // Ignore previous reviews by this person
            delete latest_reviews[curr_review.user.login];
            break;
          case PR_CHANGES_REQUESTED:
            latest_reviews[curr_review.user.login] = curr_review.state;
            break;
          case PR_APPROVED:
            latest_reviews[curr_review.user.login] = curr_review.state;
            break;
          default:
            log(
              `Found an invalid review state '${curr_review.state}' on review id ${curr_review.id}. See ${curr_review.html_url}`
            );
        }

        return latest_reviews;
      },
      {}
    );
}

/**
 * The PR's approval verdict from its reviews: "" (nobody has decided),
 * PR_APPROVED, or PR_CHANGES_REQUESTED.
 *
 * `isPyTorchPyTorchRepo` gates the App-bot exemption above and `log` receives
 * the unrecognised-review-state notice
 */
export function getApprovalStatusFromReviews(
  reviews: PullRequestReview[],
  isPyTorchPyTorchRepo: boolean,
  log: (message: string) => void = () => {}
): string {
  const latest_reviews = getLatestReviewStates(
    reviews,
    isPyTorchPyTorchRepo,
    log
  );

  // Aggregate the reviews to figure out the overall status.
  // One approval is all that's needed
  // If there are any changes requested, the status is changes requested
  let approval_status = "";
  for (let [_, review_state] of Object.entries(latest_reviews)) {
    if (review_state.toLocaleLowerCase() == PR_APPROVED) {
      approval_status = review_state;
    } else if (review_state.toLocaleLowerCase() == PR_CHANGES_REQUESTED) {
      // If there are any changes requested, we exit early and just return changes requested
      approval_status = review_state;
      break;
    }
  }

  return approval_status.toLocaleLowerCase();
}

/** The authorized reviewers whose latest review approves the PR. */
export function getApprovingReviewers(
  reviews: PullRequestReview[],
  isPyTorchPyTorchRepo: boolean
): string[] {
  return Object.entries(
    getLatestReviewStates(reviews, isPyTorchPyTorchRepo, () => {})
  )
    .filter(([_, state]) => state.toLocaleLowerCase() === PR_APPROVED)
    .map(([login]) => login);
}

// Shared by pulls.listReviews and the already-fetched maintainer activity.
export interface ReReviewReview {
  id?: number;
  state: string;
  submitted_at?: string | null;
  user: { login: string; type?: string } | null;
}

// A comment-only review does not withdraw a request for changes. Approval or
// dismissal does. Association on an old review does not establish permission
// today; the caller verifies each remaining reviewer's current permissions.
export function getOutstandingChangesReviewers(
  reviews: ReReviewReview[],
  author: string
): string[] {
  const outstanding = new Map<string, string>();
  for (const review of [...reviews].sort(
    (a, b) =>
      Date.parse(a.submitted_at ?? "") - Date.parse(b.submitted_at ?? "") ||
      (a.id ?? 0) - (b.id ?? 0)
  )) {
    const login = review.user?.login;
    if (
      !login ||
      login.toLowerCase() === author.toLowerCase() ||
      isBot(login, review.user?.type)
    ) {
      continue;
    }
    const key = login.toLowerCase();
    switch (review.state.toLowerCase()) {
      case "changes_requested":
        outstanding.set(key, login);
        break;
      case "approved":
      case "dismissed":
        outstanding.delete(key);
        break;
    }
  }
  return [...outstanding.values()].sort();
}
