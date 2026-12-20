#!/usr/bin/env bash
# Run from tools/ by the collect job of .github/workflows/greenlight-policy-replay.yml, whose step env it reads.
# TARGET_REPO is empty for a push replay of a test-infra change. For a dispatched replay of a repo's SKILL.md
# (test-infra's own included), both arms run the same test-infra policy, so one recording serves both, and a repo
# with no replayable GreenLight decisions sets no_corpus=true.
set -euo pipefail
[[ "$BASE_SHA" =~ ^[0-9a-f]{40}$ && "$HEAD_SHA" =~ ^[0-9a-f]{40}$ ]] || { echo "invalid policy commits: '$BASE_SHA', '$HEAD_SHA'" >&2; exit 1; }
collected="$RUNNER_TEMP/greenlight-collected"
mkdir -p "$collected"
repo_args=()
if [ -n "${TARGET_REPO:-}" ]; then
  [[ "$TARGET_REPO" =~ ^pytorch/[A-Za-z0-9._-]+$ ]] || { echo "invalid target repo: '$TARGET_REPO'" >&2; exit 1; }
  repo_args=(--repo "$TARGET_REPO" --allow-empty-corpus)
fi
# Exit 4 (with --allow-empty-corpus) means there is nothing to sample from; any other non-zero exit fails the job,
# including 3: a degraded export would bias the frame the replays are sampled from.
no_corpus() {
  if [[ "$1" -eq 4 && ${#repo_args[@]} -gt 0 ]]; then
    echo "::notice::$TARGET_REPO has no replayable GreenLight decisions to replay."
    echo "no_corpus=true" >>"$GITHUB_OUTPUT"
    exit 0
  fi
  exit "$1"
}
rc=0
PYTHONPATH=. python3 -m torchci.greenlight_decisions "${repo_args[@]}" --output "$collected/decisions.csv" || rc=$?
[ "$rc" -eq 0 ] || no_corpus "$rc"
# Both arms record into one directory, so a call the change arm repeats is answered from
# the base arm's record instead of reaching GitHub again.
PYTHONPATH=. python3 -m torchci.greenlight_replay.collect \
  "${repo_args[@]}" \
  --input "$collected/decisions.csv" \
  --policy-ref "$BASE_SHA" \
  --sample-frac "$GREENLIGHT_REPLAY_SAMPLE_FRACTION" \
  --sample-n "$GREENLIGHT_REPLAY_SAMPLE_CAP" \
  --seed "$GREENLIGHT_REPLAY_SEED" \
  --parallelism "$GREENLIGHT_REPLAY_PARALLELISM" \
  --output "$collected/sample.csv" \
  --answers "$collected/github" || rc=$?
[ "$rc" -eq 0 ] || no_corpus "$rc"
echo "no_corpus=false" >>"$GITHUB_OUTPUT"
[ -z "${TARGET_REPO:-}" ] || exit 0
PYTHONPATH=. python3 -m torchci.greenlight_replay.collect \
  --input "$collected/sample.csv" \
  --presampled \
  --policy-ref "$HEAD_SHA" \
  --parallelism "$GREENLIGHT_REPLAY_PARALLELISM" \
  --answers "$collected/github"
