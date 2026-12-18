#!/usr/bin/env bash
# Usage: greenlight_policy_replay_comment.sh <body-file> | --meta
# Posts the body on PR_NUMBER in TARGET_REPO (default GITHUB_REPOSITORY) as BOT_LOGIN (default
# github-actions[bot]), or edits the workflow's earlier comment there. POLICY_BLOBS (<base blob>..<head blob> of
# SKILL.md), given only with a usable comparison, is recorded in the comment for the next run's plan.
# With REQUIRE_CURRENT_HEAD=true it posts nothing unless the PR is open against main and, when its head moved from
# HEAD_SHA or a pair is expected, its head's SKILL.md pair (greenlight_policy_replay_plan.sh pair) is POLICY_BLOBS,
# else EXPECTED_PAIR. A pair so checked may replace a newer run's comment that records another pair or none.
# --meta prints "<comment id> <run id> <policy pair or empty>" of BOT_LOGIN's last marked comment, or nothing.
set -euo pipefail
repo=${TARGET_REPO:-$GITHUB_REPOSITORY}
bot=${BOT_LOGIN:-github-actions[bot]}
marker="<!-- greenlight-policy-replay -->"
pair_re='^[0-9a-f]{40}\.\.[0-9a-f]{40}$'
[[ "$PR_NUMBER" =~ ^[1-9][0-9]*$ ]] || { echo "invalid pull request number: '$PR_NUMBER'" >&2; exit 1; }

# Other workflows comment as the same bot, and anyone can copy the marker, so both must match.
last_meta() {
  local meta id run policy
  meta=$(gh api --paginate "repos/$repo/issues/$PR_NUMBER/comments" |
    jq -rs --arg bot "$bot" --arg marker "$marker" '[.[][] | select(.user.login == $bot and (.body | startswith($marker)))]
      | last // empty | [.body | capture("\n<!-- greenlight-policy-replay-meta head=[0-9a-f]{40} run=(?<run>[0-9]{1,19})( policy=(?<policy>[0-9a-f]{40}[.][.][0-9a-f]{40}))? -->")][0] as $m
      | "\(.id) \($m.run // 0) \($m.policy // "")"')
  read -r id run policy <<<"$meta" || true
  [[ -z "${id:-}" || "$id" =~ ^[1-9][0-9]*$ ]] || { echo "unexpected comment id: '$id'" >&2; exit 1; }
  [ -z "${id:-}" ] || echo "$id $run ${policy:-}"
}

if [ "${1:-}" = --meta ]; then
  last_meta
  exit 0
fi

[[ "$HEAD_SHA" =~ ^[0-9a-f]{40}$ ]] || { echo "invalid head SHA: '$HEAD_SHA'" >&2; exit 1; }
[[ "$GITHUB_RUN_ID" =~ ^[1-9][0-9]{0,18}$ ]] || { echo "invalid run id: '$GITHUB_RUN_ID'" >&2; exit 1; }
policy=
if [[ -n "${POLICY_BLOBS:-}" ]]; then
  [[ "$POLICY_BLOBS" =~ $pair_re ]] || { echo "invalid policy blobs: '$POLICY_BLOBS'" >&2; exit 1; }
  policy=" policy=$POLICY_BLOBS"
fi
existing=$(last_meta)
read -r id run recorded <<<"$existing" || true
# The PR is read after the comments listing, which may span many pages, so its check holds right before the write.
if [ "${REQUIRE_CURRENT_HEAD:-}" = true ]; then
  pr=$(gh api "repos/$repo/pulls/$PR_NUMBER" --jq '"\(.state) \(.head.sha) \(.base.ref)"')
  read -r state current base <<<"$pr"
  [ "$state $base" = "open main" ] ||
    { echo "$repo#$PR_NUMBER is no longer open against main ($state $current $base); not commenting."; exit 0; }
  # The merge base can move under an unchanged head, so an expected pair is always checked again.
  expected=${POLICY_BLOBS:-${EXPECTED_PAIR:-}}
  if [[ "$current" != "$HEAD_SHA" || -n "$expected" ]]; then
    [[ "$expected" =~ $pair_re && "$current" =~ ^[0-9a-f]{40}$ ]] ||
      { echo "$repo#$PR_NUMBER is no longer at $HEAD_SHA ($current); not commenting."; exit 0; }
    now=$(IN_REPO=$repo bash "$(dirname "${BASH_SOURCE[0]}")/greenlight_policy_replay_plan.sh" pair "$current")
    [ "$now" = "$expected" ] ||
      { echo "$repo#$PR_NUMBER at $current has SKILL.md pair '$now', not '$expected'; not commenting."; exit 0; }
  fi
fi
body=$(mktemp)
{ echo "$marker"; echo "<!-- greenlight-policy-replay-meta head=$HEAD_SHA run=$GITHUB_RUN_ID$policy -->"; cat "$1"; } >"$body"
# A run that outlives its cancellation, or a re-run of an older attempt, must not replace a newer run's comment,
# unless this one records a pair just checked against the current head and that comment records another or none.
if [[ -n "${run:-}" ]] && (( run > GITHUB_RUN_ID )) &&
  ! [[ -n "$policy" && "${REQUIRE_CURRENT_HEAD:-}" = true && "${recorded:-}" != "$POLICY_BLOBS" ]]; then
  echo "run $run already commented on $repo#$PR_NUMBER; leaving its comment."
elif [[ -n "${id:-}" ]]; then
  gh api -X PATCH "repos/$repo/issues/comments/$id" -F "body=@$body" >/dev/null
else
  gh api "repos/$repo/issues/$PR_NUMBER/comments" -F "body=@$body" >/dev/null
fi
