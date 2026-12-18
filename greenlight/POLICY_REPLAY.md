# Policy replay for a repo's policy changes

A PR that changes a repo's `.github/greenlight/SKILL.md` can get a before-and-after replay of past
GreenLight reviews, commented on the PR: test-infra's `greenlight-policy-replay.yml` replays a sample
of the repo's recorded decisions with the policy file at the PR's merge base and at its head, both
under test-infra `main`'s hooks and review workflow. A repo onboards itself by adding one caller
workflow; nothing in test-infra changes. The caller runs
`.github/workflows/_greenlight-policy-replay-dispatch.yml@main`, which finds a fork's PR by its head
when the caller has no PR number and asks HUD (`/api/greenlight/policy-replay`) with its OIDC token to dispatch the replay.
HUD accepts only that workflow at test-infra `main`, takes the repo from the token, and dispatches
only when the repo is public, not archived, has default branch `main` and a
`.github/greenlight/config.yml` there, the PR is open at the given head, targets `main` and changes
the policy file,
the PR's author has write, maintain or admin on the repo.
Other PRs, fork PRs from non-writers among them, are skipped with a notice. The replay workflow
itself only runs from `main`, re-checks the repo, the PR and the policy change (not the author, so a
test-infra writer can start one by hand, below), and runs the repo's config check on the PR's files
before any replay. A newer dispatch for the PR cancels an older run, and a push that changes neither the
PR's `SKILL.md` nor `main`'s since the GreenLight App's last comparison that compared at least one PR
replays nothing.

`pytorch/test-infra` onboards its own `.github/greenlight/SKILL.md` the same way, with
`greenlight-config-check.yml`, which checks the policy with the PR's own GreenLight code, and the caller
`greenlight-policy-replay-request.yml`. Its replay, like any repo's, runs the PR's policy under test-infra
`main`'s code, so a policy change that needs the same PR's GreenLight change, such as a new time budget
or reason code, fails the replay's config check and gets no before-and-after comparison of its policy:
the drift tests make such a PR carry both changes. A test-infra push also replays changes to its hooks,
review workflow and replay machinery, against pytorch/pytorch's decisions and policy.

A repo needs two GitHub Apps installed:

- PyTorchBot. HUD reads the repo and the PR, and the author's permission, with it, and its
  `pull_request` webhooks are what HUD mirrors into ClickHouse's `default.pull_request`, the table
  the decisions corpus is exported from. Without it HUD skips with `pytorchbot_not_installed`.
- The GreenLight App. The replay checks it is installed on the repo before collecting anything,
  and comments the comparison as it.

The result is commented only while the PR is open against `main` and the current head's `SKILL.md`
pair (its blobs at the merge base with `main` and at the head) is still the pair the run compared,
even when the head has not moved: the merge base can move under it. A comparison that compared at
least one PR records that pair in its comment, and can replace a newer run's comment that recorded
another pair or none.

Recommended caller, after the repo's `greenlight-config-check` workflow passes. A PR can change or add
a workflow of that name, so the condition is a filter, not a check: HUD and the replay check the PR
themselves either way. GitHub runs no `pull_request` workflow for a PR with merge conflicts, so such a
PR gets no replay until they are resolved.

```yaml
name: greenlight-policy-replay
on:
  workflow_run:
    workflows: [greenlight-config-check]
    types: [completed]
jobs:
  replay:
    if: >-
      github.repository_owner == 'pytorch' &&
      github.event.workflow_run.event == 'pull_request' &&
      github.event.workflow_run.conclusion == 'success' &&
      github.event.workflow.path == '.github/workflows/greenlight-config-check.yml'
    permissions:
      id-token: write
      contents: read
      pull-requests: read
    uses: pytorch/test-infra/.github/workflows/_greenlight-policy-replay-dispatch.yml@main
    with:
      head_sha: ${{ github.event.workflow_run.head_sha }}
      head_owner: ${{ github.event.workflow_run.head_repository.owner.login }}
      # The dispatch workflow finds the PR against main by its head: workflow_run lists no PR
      # for a fork's head, and may list several, in no fixed order, for a branch backing more.
      head_branch: ${{ github.event.workflow_run.head_branch }}
```

Alternative, without waiting for the config check. It checks out nothing, so `pull_request_target`
runs no PR code, but GitHub blocks `pull_request_target` on a public repo unless a repo admin allows
the workflow in the repo's Actions policies:

```yaml
name: greenlight-policy-replay
on:
  pull_request_target:
    paths: [.github/greenlight/SKILL.md]
jobs:
  replay:
    permissions:
      id-token: write
      contents: read
      pull-requests: read
    uses: pytorch/test-infra/.github/workflows/_greenlight-policy-replay-dispatch.yml@main
    with:
      head_sha: ${{ github.event.pull_request.head.sha }}
      pr_number: ${{ format('{0}', github.event.pull_request.number) }}
```

A test-infra writer can also start a replay by hand: run `greenlight-policy-replay.yml` on `main`
with `repo` (`pytorch/<name>`), `pr_number` and, optionally, `head_sha`. Run from any other branch it
refuses. The corpus is the repo's recorded GreenLight decisions whose PRs landed; landing is detected
from the commit trailers pytorchmergebot writes or from GitHub's merge button. A repo with no replayable
decisions gets a "no replayable GreenLight decisions" comment, before any replay runs. Reverts and
re-landings are detected only from pytorchmergebot's trailers, so on a repo merged with GitHub's merge
button a reverted PR reads as not reverted and a re-landed PR is judged on its selected verdict.
