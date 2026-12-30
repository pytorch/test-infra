#!/bin/bash
# Print the workflow runs and jobs that did not succeed on the newest pytorch nightly.
set -uo pipefail
export GH_TOKEN="${GH_TOKEN:-${GITHUB_TOKEN:-}}"
sha=$(gh api repos/pytorch/pytorch/commits/nightly --jq .sha) || exit 1
runs=$(gh api "repos/pytorch/pytorch/actions/runs?head_sha=$sha&per_page=100") || exit 1
echo "pytorch/pytorch nightly head: $sha"
echo "Workflow runs on it that did not succeed (id, workflow, status, conclusion, attempt, created, updated, url):"
jq -r '.workflow_runs[] | select(.conclusion != "success" and .conclusion != "skipped")
  | "\(.id) \(.name) \(.status) \(.conclusion) attempt=\(.run_attempt) \(.created_at) \(.updated_at) \(.html_url)"' <<< "$runs"
for id in $(jq -r '.workflow_runs[] | select(.conclusion == "failure" or .conclusion == "startup_failure" or .conclusion == "cancelled") | .id' <<< "$runs"); do
  echo "Jobs of run $id that did not succeed:"
  gh api "repos/pytorch/pytorch/actions/runs/$id/jobs?filter=all&per_page=100" \
    --jq '.jobs[] | select(.conclusion != "success" and .conclusion != "skipped") | "  \(.name) \(.conclusion) \(.html_url)"' | head -20
done
