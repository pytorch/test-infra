import { Context, Probot } from "probot";
import { hasWritePermissions, isPyTorchbotSupportedOrg } from "./utils";

export default function stripApprovalBot(app: Probot): void {
  app.on(
    ["pull_request.reopened", "pull_request.synchronize"],
    async (
      ctx: Context<"pull_request.reopened" | "pull_request.synchronize">
    ) => {
      const owner = ctx.payload.repository.owner.login;
      if (!isPyTorchbotSupportedOrg(owner)) {
        ctx.log(`${__filename} isn't enabled on ${owner}'s repos`);
        return;
      }

      const synchronize = ctx.payload.action === "synchronize";
      // On a push, check the pusher: mergebot's `merge -r` rebase and a
      // maintainer's push to a fork branch must keep the approvals.
      const actor = synchronize
        ? ctx.payload.sender.login
        : ctx.payload.pull_request.user.login;
      if (await hasWritePermissions(ctx, actor)) {
        // if the user has write permissions, we don't need to strip approvals
        return;
      }

      const repo = ctx.payload.repository.name;
      const issue_number = ctx.payload.pull_request.number;

      const reviews = await ctx.octokit.pulls.listReviews({
        owner,
        repo,
        pull_number: issue_number,
      });

      const approved_reviews = reviews.data.filter((review) => {
        return review.state === "APPROVED";
      });

      for (const review of approved_reviews) {
        await ctx.octokit.pulls
          .dismissReview({
            owner,
            repo,
            pull_number: issue_number,
            review_id: review.id,
            message: synchronize
              ? "New commits were pushed to this PR after it was approved, so your approval was removed. Please review the new commits and approve again."
              : "This PR was reopened (likely due to being reverted), so your approval was removed. Please request another review.",
          })
          .catch((error) => console.error(error));
      }
      return;
    }
  );
}
