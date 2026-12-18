#!/usr/bin/env bash
# Run by the plan job of .github/workflows/greenlight-policy-replay.yml, whose step env it reads.
# A push compares the pushed test-infra branch's open PR (mode test-infra); a dispatch compares the
# .github/greenlight/SKILL.md of an open PR in another pytorch repo (mode external).
set -euo pipefail

# The login the GreenLight App comments as (greenlight-pr-review.yml allows the same one).
GREENLIGHT_BOT="pytorchgreenlight[bot]"
SCRIPTS=$(dirname "${BASH_SOURCE[0]}")
# A run past this step of its plan job compares its pair; the workflow's step of that name must keep it.
CONFIG_CHECK_STEP="Check the PR's GreenLight config and policy at its head"

fail() { echo "$1" >&2; exit 1; }

write_replicates() {
  local replicates
  replicates=$(jq -cen --argjson r "$GREENLIGHT_REPLAY_REPLICATES" '$r | select(type == "array" and length > 0
    and (unique | length) == length and all(.[]; type == "number" and (tostring | test("^[1-9][0-9]*$"))))') ||
    fail "GREENLIGHT_REPLAY_REPLICATES is not a non-empty JSON array of unique positive integers"
  echo "replicates=$replicates" >>"$GITHUB_OUTPUT"
}

plan_test_infra() {
  echo "mode=test-infra" >>"$GITHUB_OUTPUT"
  [[ "$HEAD_SHA" =~ ^[0-9a-f]{40}$ ]] || fail "invalid head SHA: '$HEAD_SHA'"
  pages=$(gh api -X GET --paginate "repos/$GITHUB_REPOSITORY/pulls" \
    -f state=open -f head="$GITHUB_REPOSITORY_OWNER:$GITHUB_REF_NAME" -F per_page=100)
  prs=$(jq -s -c --arg repo "$GITHUB_REPOSITORY" --arg branch "$GITHUB_REF_NAME" \
    '[.[][] | select(.head.ref == $branch and .head.repo.full_name == $repo)]' <<<"$pages")
  count=$(jq length <<<"$prs")
  [ "$count" -ne 0 ] || { echo "::notice::no open pull request from $GITHUB_REF_NAME; open one, then re-run this workflow."; exit 0; }
  [ "$count" -eq 1 ] || { numbers=$(jq -r 'map("#\(.number)") | join(", ")' <<<"$prs")
    echo "::notice::$count open pull requests from $GITHUB_REF_NAME ($numbers); nothing to compare."; exit 0; }
  pr_number=$(jq -r '.[0].number' <<<"$prs")
  [[ "$pr_number" =~ ^[1-9][0-9]*$ ]] || fail "unexpected pull request number: '$pr_number'"
  base_ref=$(jq -er '.[0].base.ref | strings' <<<"$prs")
  [[ "$base_ref" =~ ^[A-Za-z0-9._/-]+$ ]] || fail "unexpected base branch for #$pr_number: '$base_ref'"
  # A push's path filter sees only that push's diff. The path check and the merge base both come from comparing the base branch's tip
  # with the pushed commit, so a PR object that lags the push affects neither. These paths mirror on.push.paths, which cannot read env.
  # The compare API lists at most 300 files, dropping the paths that sort last, so a full list without a trigger path proves nothing.
  comparison=$(gh api "repos/$GITHUB_REPOSITORY/compare/$base_ref...$HEAD_SHA")
  changes=$(jq -r 'if [.files[]? | .filename, (.previous_filename // empty)] | any(startswith(".claude/hooks/greenlight/")
    or . == ".github/workflows/greenlight-pr-review.yml"
    or . == ".github/workflows/greenlight-policy-replay.yml"
    or test("^\\.github/scripts/greenlight_policy_replay_[^/]*\\.sh$") or startswith("tools/torchci/greenlight_replay/")
    or startswith("tools/torchci/greenlight_decisions/"))
    then "yes" elif (.files | length) >= 300 then "unknown" else "no" end' <<<"$comparison")
  [ "$changes" != unknown ] || { echo "::notice::#$pr_number changes too many files to check the trigger paths; nothing to compare."; exit 0; }
  [ "$changes" = yes ] || { echo "::notice::#$pr_number changes none of the trigger paths against $base_ref; nothing to compare."; exit 0; }
  # Written first so report-unstarted can name the PR: the runner reads GITHUB_OUTPUT even if the step fails.
  printf 'pr_number=%s\nhead_sha=%s\n' "$pr_number" "$HEAD_SHA" >>"$GITHUB_OUTPUT"
  write_replicates
  merge_base=$(jq -r '.merge_base_commit.sha' <<<"$comparison")
  [[ "$merge_base" =~ ^[0-9a-f]{40}$ ]] || fail "unexpected merge base for #$pr_number: '$merge_base'"
  echo "Comparing #$pr_number: base policy at $merge_base, change at $HEAD_SHA"
  printf 'base_sha=%s\nbase_policy_sha=%s\nhead_policy_sha=%s\n' "$merge_base" "$merge_base" "$HEAD_SHA" >>"$GITHUB_OUTPUT"
}

# Prints the JSON listing of .github/greenlight in IN_REPO at commit $1, or nothing when the directory is absent.
greenlight_listing() {
  local err listing
  err=$(mktemp)
  if listing=$(gh api "repos/$IN_REPO/contents/.github/greenlight?ref=$1" 2>"$err"); then
    jq -e 'type == "array"' <<<"$listing" >/dev/null || fail ".github/greenlight is not a directory in $IN_REPO at $1"
    printf '%s\n' "$listing"
  elif grep -q 'HTTP 404' "$err"; then
    :
  else
    cat "$err" >&2
    fail "could not list .github/greenlight in $IN_REPO at $1"
  fi
}

# Prints the blob SHA of the regular file $2 in listing $1; nothing when the entry is absent. Any other entry type fails.
listing_blob() {
  local entry
  entry=$(jq -c --arg n "$2" '[.[]? | select(.name == $n)][0] // empty' <<<"$1")
  [ -n "$entry" ] || return 0
  jq -er 'select(.type == "file") | .sha | strings | select(test("^[0-9a-f]{40}$"))' <<<"$entry" ||
    fail ".github/greenlight/$2 in $IN_REPO is not a regular file"
}

# Writes blob $1 of IN_REPO to file $2, refusing anything over 1 MiB or whose bytes do not hash to $1.
fetch_blob() {
  gh api "repos/$IN_REPO/git/blobs/$1" |
    jq -er 'select(.encoding == "base64" and .size <= 1048576) | .content | strings' | base64 -d >"$2" ||
    fail "could not read blob $1 of $IN_REPO"
  [ "$(git hash-object --no-filters "$2")" = "$1" ] || fail "blob $1 of $IN_REPO does not match its SHA"
}

# Sets merge_base, head_listing, base_skill and head_skill (empty when absent) for IN_REPO's commit $1 against main.
read_pair() {
  merge_base=$(gh api "repos/$IN_REPO/compare/main...$1" --jq '.merge_base_commit.sha')
  [[ "$merge_base" =~ ^[0-9a-f]{40}$ ]] || fail "unexpected merge base for $IN_REPO at $1: '$merge_base'"
  local base_listing
  base_listing=$(greenlight_listing "$merge_base")
  head_listing=$(greenlight_listing "$1")
  base_skill=$(listing_blob "${base_listing:-[]}" SKILL.md)
  head_skill=$(listing_blob "${head_listing:-[]}" SKILL.md)
}

# Prints the pair <merge base blob>..<head blob> of SKILL.md for IN_REPO's commit $1, or nothing when either is absent.
policy_pair() {
  read_pair "$1"
  if [[ -n "$base_skill" && -n "$head_skill" ]]; then echo "$base_skill..$head_skill"; fi
}

# Succeeds when run $1 of this workflow got past its plan with a PR to compare.
passed_plan() {
  gh api --paginate "repos/$GITHUB_REPOSITORY/actions/runs/$1/jobs?per_page=100" |
    jq -se --arg step "$CONFIG_CHECK_STEP" 'any(.[].jobs[]; .name == "plan" and .conclusion == "success"
      and any(.steps[]?; .name == $step and .conclusion == "success"))' >/dev/null
}

# Runs of IN_REPO#IN_PR_NUMBER at an older head are superseded: cancels each, unless one already compares this pair
# (and has passed its plan), when this run leaves the comparison to it. Only older runs count, so two runs never
# cancel or defer to each other; a newer one does this to this run instead.
settle_active_runs() {
  local prefix="GreenLight policy replay for $IN_REPO#$IN_PR_NUMBER at " runs id at other covered=
  [[ "$GITHUB_RUN_ID" =~ ^[1-9][0-9]{0,18}$ ]] || fail "invalid run id: '$GITHUB_RUN_ID'"
  # Settling only saves work, so a failure to list the runs leaves them be rather than stopping this comparison.
  if ! runs=$(for status in queued in_progress waiting; do
    gh api --paginate \
      "repos/$GITHUB_REPOSITORY/actions/workflows/greenlight-policy-replay.yml/runs?event=workflow_dispatch&status=$status&per_page=100" ||
      exit 1
  done | jq -rs --arg prefix "$prefix" --arg head "$head" --argjson own "$GITHUB_RUN_ID" '[.[].workflow_runs[]]
    | unique_by(.id)[] | select(.id < $own and (.display_title | startswith($prefix)))
    | (.display_title | ltrimstr($prefix)) as $at | select(($at | test("^[0-9a-f]{40}$")) and $at != $head) | "\(.id) \($at)"');
  then
    echo "::warning::could not list this workflow's active runs; leaving them be."
    return 0
  fi
  while read -r id at <&3; do
    [ -n "$id" ] || continue
    other=$(policy_pair "$at") || other=
    if [ "$other" = "$policy" ] && passed_plan "$id"; then
      covered=$id
    else
      echo "Cancelling run $id of $IN_REPO#$IN_PR_NUMBER at $at, superseded by $head."
      gh api -X POST "repos/$GITHUB_REPOSITORY/actions/runs/$id/cancel" >/dev/null ||
        echo "::warning::could not cancel run $id of $IN_REPO#$IN_PR_NUMBER"
    fi
  done 3<<<"$runs"
  [ -z "$covered" ] ||
    { echo "::notice::run $covered already compares this SKILL.md change of $IN_REPO#$IN_PR_NUMBER; nothing to compare."; exit 0; }
}

plan_external() {
  echo "mode=external" >>"$GITHUB_OUTPUT"
  # The HUD endpoint and the bedrock environment both trust only main's copy of this workflow.
  [ "$GITHUB_REF" = refs/heads/main ] || fail "a replay of another repo's policy runs only from main, not '$GITHUB_REF'"
  [[ "$GITHUB_SHA" =~ ^[0-9a-f]{40}$ ]] || fail "invalid workflow SHA: '$GITHUB_SHA'"
  [[ "$IN_REPO" =~ ^pytorch/[A-Za-z0-9._-]+$ && "$IN_REPO" != pytorch/. && "$IN_REPO" != pytorch/.. ]] ||
    fail "invalid repo: '$IN_REPO' (expected pytorch/<name>)"
  [ "${IN_REPO,,}" != pytorch/test-infra ] || fail "pytorch/test-infra policy changes are compared on push, not by dispatch"
  [[ "$IN_PR_NUMBER" =~ ^[1-9][0-9]{0,9}$ ]] || fail "invalid pull request number: '$IN_PR_NUMBER'"
  [[ -z "$IN_HEAD_SHA" || "$IN_HEAD_SHA" =~ ^[0-9a-f]{40}$ ]] || fail "invalid head SHA: '$IN_HEAD_SHA'"

  repo=$(gh api "repos/$IN_REPO")
  jq -e --arg r "$IN_REPO" '.full_name == $r and .private == false and .archived == false and .default_branch == "main"' \
    <<<"$repo" >/dev/null ||
    fail "$IN_REPO must be named exactly so, public, not archived, with default branch main; GitHub reports: $(jq -c \
      '{full_name, private, archived, default_branch}' <<<"$repo")"
  # Read once: the config check below and the replay's trusted skills checkout both pin this commit.
  trusted=$(gh api "repos/$IN_REPO/git/ref/heads/main" --jq '.object.sha')
  [[ "$trusted" =~ ^[0-9a-f]{40}$ ]] || fail "unexpected main tip of $IN_REPO: '$trusted'"
  main_listing=$(greenlight_listing "$trusted")
  [ -n "$(listing_blob "${main_listing:-[]}" config.yml)" ] ||
    fail "$IN_REPO has no .github/greenlight/config.yml on main, so GreenLight does not serve it"

  pr=$(gh api "repos/$IN_REPO/pulls/$IN_PR_NUMBER")
  [ "$(jq -r '.state' <<<"$pr")" = open ] || { echo "::notice::$IN_REPO#$IN_PR_NUMBER is not open; nothing to compare."; exit 0; }
  head=$(jq -r '.head.sha' <<<"$pr")
  [[ "$head" =~ ^[0-9a-f]{40}$ ]] || fail "unexpected head of $IN_REPO#$IN_PR_NUMBER: '$head'"
  [[ -z "$IN_HEAD_SHA" || "$IN_HEAD_SHA" == "$head" ]] ||
    { echo "::notice::$IN_REPO#$IN_PR_NUMBER moved from $IN_HEAD_SHA to $head; nothing to compare."; exit 0; }
  base_ref=$(jq -er '.base.ref | strings' <<<"$pr")
  [ "$base_ref" = main ] || { echo "::notice::$IN_REPO#$IN_PR_NUMBER targets $base_ref, not main; nothing to compare."; exit 0; }
  # The merge base, not pr.base.sha (the base tip when the PR was last updated), so later policy on the base branch is
  # not credited to the PR.
  read_pair "$head"
  [[ -n "$base_skill" && -n "$head_skill" ]] ||
    { echo "::notice::.github/greenlight/SKILL.md is missing at the merge base or the head of $IN_REPO#$IN_PR_NUMBER; nothing to compare."; exit 0; }
  [ "$base_skill" != "$head_skill" ] ||
    { echo "::notice::$IN_REPO#$IN_PR_NUMBER leaves .github/greenlight/SKILL.md unchanged; nothing to compare."; exit 0; }
  # A push that changes neither SKILL.md (the PR's, or main's under it) gets no second replay: the GreenLight App's
  # comment names the pair its comparison ran. Only that login's comment counts, since anyone can copy the marker.
  policy="$base_skill..$head_skill"
  compared=$(TARGET_REPO=$IN_REPO PR_NUMBER=$IN_PR_NUMBER BOT_LOGIN=$GREENLIGHT_BOT \
    bash "$SCRIPTS/greenlight_policy_replay_comment.sh" --meta)
  read -r _ _ compared <<<"$compared" || true
  [ "${compared:-}" != "$policy" ] ||
    { echo "::notice::$IN_REPO#$IN_PR_NUMBER already has the comparison of this SKILL.md change; nothing to compare."; exit 0; }
  settle_active_runs
  head_config=$(listing_blob "${head_listing:-[]}" config.yml)
  [ -n "$head_config" ] || fail "$IN_REPO#$IN_PR_NUMBER has no .github/greenlight/config.yml at its head to check"

  # The config check reads these from the workspace, where test-infra itself keeps no .github/greenlight.
  [ ! -e "$POLICY_DIR" ] || fail "$POLICY_DIR already exists in the checkout"
  mkdir -p "$POLICY_DIR"
  fetch_blob "$head_config" "$POLICY_DIR/config.yml"
  fetch_blob "$head_skill" "$POLICY_DIR/SKILL.md"

  echo "Comparing $IN_REPO#$IN_PR_NUMBER: SKILL.md at $merge_base against $head, under test-infra $GITHUB_SHA"
  {
    printf 'target_repo=%s\ntarget_name=%s\npr_number=%s\n' "$IN_REPO" "${IN_REPO#pytorch/}" "$IN_PR_NUMBER"
    printf 'base_sha=%s\nhead_sha=%s\n' "$merge_base" "$head"
    printf 'skill_base_sha=%s\nskill_head_sha=%s\ntrusted_skills_sha=%s\n' "$merge_base" "$head" "$trusted"
    printf 'skill_blobs=%s\n' "$policy"
    printf 'base_policy_sha=%s\nhead_policy_sha=%s\n' "$GITHUB_SHA" "$GITHUB_SHA"
  } >>"$GITHUB_OUTPUT"
  write_replicates
}

if [ "${1:-}" = pair ]; then
  [[ "$IN_REPO" =~ ^pytorch/[A-Za-z0-9._-]+$ && "$IN_REPO" != pytorch/. && "$IN_REPO" != pytorch/.. ]] ||
    fail "invalid repo: '$IN_REPO' (expected pytorch/<name>)"
  [[ "${2:-}" =~ ^[0-9a-f]{40}$ ]] || fail "invalid head SHA: '${2:-}'"
  policy_pair "$2"
  exit 0
fi

case "$GITHUB_EVENT_NAME" in
  push) plan_test_infra ;;
  workflow_dispatch) plan_external ;;
  *) fail "unsupported event: '$GITHUB_EVENT_NAME'" ;;
esac
