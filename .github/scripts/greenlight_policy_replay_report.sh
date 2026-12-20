#!/usr/bin/env bash
# Run from tools/ by the report job of .github/workflows/greenlight-policy-replay.yml, whose step env it reads.
# TARGET_REPO is empty for a push replay of a test-infra change, whose comparison is commented here. For a
# dispatched replay of a repo's SKILL.md (test-infra's own included), the comment is left in REPORT_DIR for a job
# holding a token for that repo to post.
set -euo pipefail
[[ "$PR_NUMBER" =~ ^[1-9][0-9]*$ ]] || { echo "invalid pull request number: '$PR_NUMBER'" >&2; exit 1; }
runs="$RUNNER_TEMP/runs"
# The run directories are listed from the replicates rather than globbed, one per
# replay job, so a job that uploaded nothing is reported as a failed run.
numbers=$(jq -ern --argjson r "$REPLICATES" '$r[]')
base=() change=()
while IFS= read -r n; do
  base+=("$runs/greenlight-replay-base-$n")
  change+=("$runs/greenlight-replay-change-$n")
done <<<"$numbers"
repo_args=()
summary="$RUNNER_TEMP/greenlight-policy-replay-summary.json"
if [ -n "${TARGET_REPO:-}" ]; then
  [[ "$TARGET_REPO" =~ ^pytorch/[A-Za-z0-9._-]+$ ]] || { echo "invalid target repo: '$TARGET_REPO'" >&2; exit 1; }
  [[ "$HARNESS_SHA" =~ ^[0-9a-f]{40}$ ]] || { echo "invalid harness commit: '$HARNESS_SHA'" >&2; exit 1; }
  repo_args=(--policy-repo "$TARGET_REPO" --harness-sha "$HARNESS_SHA" --summary "$summary")
fi
comment="$RUNNER_TEMP/greenlight-policy-replay.md"
PYTHONPATH=. python3 -m torchci.greenlight_replay.compare \
  --base "${base[@]}" \
  --change "${change[@]}" \
  --base-sha "$BASE_SHA" \
  --head-sha "$HEAD_SHA" \
  "${repo_args[@]}" \
  --run-url "$RUN_URL" \
  --output "$comment"
cat "$comment" >>"$GITHUB_STEP_SUMMARY"
if [ -n "${TARGET_REPO:-}" ]; then
  # post-external-comment records the policy pair as compared only when some PR has results in both arms.
  comparable=$(jq -er '.comparable | select(type == "number" and . >= 0 and . == floor)' "$summary")
  echo "comparable=$comparable" >>"$GITHUB_OUTPUT"
  mkdir -p "$REPORT_DIR"
  cp "$comment" "$REPORT_DIR/comment.md"
else
  bash "$(dirname "$0")/greenlight_policy_replay_comment.sh" "$comment"
fi
