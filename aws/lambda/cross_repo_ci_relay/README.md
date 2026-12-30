# Cross Repo CI Relay

An AWS Lambda function that relays GitHub webhook events from the upstream repository to downstream repositories, and forwards downstream CI results to HUD.

For more information, please refer to this [RFC](https://github.com/pytorch/pytorch/issues/175022).

## Overall Mechanism

This service receives webhook events from an upstream GitHub repository and acts as a relay for cross-repository CI signaling.

When a supported pull request event is received, the function validates the request, determines whether the event should be processed, and then resolves the downstream repositories that should receive the relay.

Those downstream targets are defined through an allowlist file which is pointed by a url (set with `ALLOWLIST_URL` and should be hosted as a GitHub blob, e.g. `https://github.com/pytorch/pytorch/blob/main/.github/allowlist.yaml`), whose format is described below.


```yaml
PerPR:                # per-PR tiers
  L1:
    - org1/repo1
    - org2/repo2
  L2:
    - org3/repo3
  L3:
    device1:
      org41/device1-repo: [oncall1, oncall2]
    device2:
      org42/device2-repo: [oncall3]
  L4:
    - org5/repo5: oncall1, oncall2
Nightly:              # flat list, no levels
  - org3/repo3
Release:              # flat list, no levels
  - org3/repo3
```

The tiers apply to PR events only. `Nightly` lists the repos whose nightly/periodic reports are accepted; `Release` lists the repos that are sent release candidates and whose release reports are accepted. A repo can be in a tier, a list, or both.

All levels (L1–L4) are dispatched to. Dispatch targets are the union of all repositories across every level.

Each entry is either a plain `owner/repo` string or a `owner/repo: oncall1, oncall2` mapping. Duplicate repositories across levels are not allowed.

The allowlist is cached in Redis under the key `crcr:allowlist_yaml` with a TTL controlled by `ALLOWLIST_TTL_SECONDS`. On a Redis error the function falls back to fetching directly from GitHub.

### Repository levels

Every level is dispatched to. Higher levels add capabilities on top, and each level includes everything the lower ones grant:

| Level | Dispatch | Report results to HUD | Upstream check run on the PR |
|---|---|---|---|
| **L1** | ✅ | — | — |
| **L2** | ✅ | ✅ | — |
| **L3** | ✅ | ✅ | ✅ — only when the PR carries the matching `ciflow/crcr/<device>` label |
| **L4** | ✅ | ✅ | ✅ — always |

- **L3** entries are grouped by *device*. A repo registered under `device1` gets an upstream check run only when the PR has the `ciflow/crcr/device1` label, letting maintainers opt specific PRs into a backend's CI. The `[oncall, ...]` list is the oncalls associated with that repo.
- **L4** repos always get an upstream check run, with no label required.

The dispatch/HUD-reporting path (L1/L2) is covered below; the upstream check run path (L3/L4) is covered in [Upstream Check Runs](#upstream-check-runs-l3-and-l4).

## Reporting Results from Downstream CI

L2+ downstream repositories, and those on `Nightly` or `Release`, can report the status of their CI workflows back to the relay server using the [`cross-repo-ci-relay-callback`](../../../.github/actions/cross-repo-ci-relay-callback/action.yml) composite action.

### Security and the Relay/HUD boundary

The callback endpoint validates incoming callbacks and forwards them to HUD for persistence. The relay is the gatekeeper for OIDC authentication, allowlist checks, rate limiting, and schema validation — HUD just authenticates the relay and writes what it's told.

#### Relay's responsibilities:

- **Identity**: the `Authorization: Bearer <oidc-token>` header is verified against GitHub's JWKS.  The OIDC `repository` claim is a trusted identity for the caller and is used for the allowlist check. Relay forwards this trusted value to HUD as a top-level `verified_repo` field; HUD should prefer it over anything self-reported in `callback_payload`.
  - Non-GitHub issuers (currently Buildkite) have no `repository` claim, so the relay resolves one from the immutable `organization_id`/`pipeline_id` pair using the mappings in [`config/ci_providers.yml`](config/ci_providers.yml). That file is fetched at runtime from `CI_PROVIDERS_URL` (a GitHub blob URL) and cached in Redis for `ALLOWLIST_TTL_SECONDS`, so registering a new pipeline is a config change rather than a redeployment. `CI_PROVIDERS_URL` defaults to the copy on `pytorch/test-infra` `main`; point it elsewhere to test a mapping before landing it. An unresolvable pipeline gets a `403`.
- **Repo level**: Relay determines the downstream repository's allowlist level (L1–L4) and forwards it to HUD as `downstream_repo_level`. This authoritative level information is determined once by the relay, ensuring HUD doesn't need to recompute it and avoiding synchronization/timing issues if tiering information becomes dynamic.
- **Schema validation**: Relay validates that required fields (`delivery_id` and `workflow.status`) are present in the callback body.  Missing fields result in a `400` error to signal contract violations to the caller.  HUD receives validated data and does not need to perform schema checks.
- **State machine**: Relay maintains a **unified state machine** in Redis to validate callback lifecycles, compute timing metrics, and support per-job tracking:
  - **Unified structure**: Single enum `CallbackState` with states `DISPATCHED` (webhook side, keyed by sentinel `run_id=0, run_attempt=0`), `IN_PROGRESS`, and `COMPLETED` (callback side, per-job). State records stored as JSON: `{"state": "...", "timestamp": 1234.56}`.
  - **Dispatch validation**: `DISPATCHED` state proves valid webhook origin. Callbacks without this state are rejected (no prior dispatch).
  - **Job-level tracking**: Each job has independent state and timestamps keyed by `{run_id}:{run_attempt}:{job_name}` (`crcr:state:{delivery_id}:{repo}:{run_id}:{run_attempt}:{job_name}`). Supports multiple jobs (and workflows) per webhook; the `job_name` suffix keeps concurrent jobs of one run from colliding.
  - **Timing metrics**: `execution_time = in_progress_timestamp → completed_timestamp`, per job. `queue_time = dispatch_timestamp → first_job_in_progress_timestamp` is workflow-level, not per-job: a run's jobs commonly wait on one another (e.g. tests waiting on a build job) but share one dispatch timestamp, so only the first job in the run to report `in_progress` computes and reports `queue_time`; later jobs in the same run report `queue_time: null` so each run contributes exactly one sample. Timestamps extracted from state records.
  - **State transitions**: Rejects invalid flows (`COMPLETED` without prior `IN_PROGRESS`, duplicate `IN_PROGRESS` for the same `{run_id}:{run_attempt}:{job_name}`, duplicate `COMPLETED`, callbacks without a prior `DISPATCHED` record).
    Note that the direction graph below is for a single check run, reruns have different `run_attempt` and are treated as separate workflows, so they won't violate the state machine since they won't have a prior `IN_PROGRESS` or `COMPLETED` record.
    ```mermaid
    stateDiagram-v2
        direction LR

        [*] --> DISPATCHED: webhook sends
        DISPATCHED --> IN_PROGRESS: first callback
        IN_PROGRESS --> COMPLETED: completion

        IN_PROGRESS --> IN_PROGRESS: ❌ duplicate
        DISPATCHED --> COMPLETED: ❌ skip IN_PROGRESS
        COMPLETED --> COMPLETED: ❌ duplicate
        COMPLETED --> IN_PROGRESS: ❌ wrong direction
        [*] --> IN_PROGRESS: ❌ no dispatch
        [*] --> COMPLETED: ❌ no dispatch
    ```

The HUD request looks like (two top-level namespaces: `trusted` and `untrusted`):

```json
{
  "trusted": {
    "ci_metrics": { "queue_time": 1.23, "execution_time": null },
    "verified_repo": "org/repo",
    "downstream_repo_level": "L2"
  },
  "untrusted": {
    "callback_payload": {
      "event_type": "pull_request",
      "delivery_id": "<github X-GitHub-Delivery>",
      "payload": { ...original upstream webhook payload, verbatim... },
      "workflow": {
        "schema_version": 1,
        "status": "completed",
        "conclusion": "success",
        "name": "CI",
        "url": "https://github.com/org/repo/actions/runs/123",
        "run_id": "123",        // stable across re-runs of the same run
        "run_attempt": "2",     // increments each re-run; (run_id, run_attempt) distinguishes attempts
        "job_name": "build-cuda",  // from the action's job-name input (defaults to github.job)
        "check_run_id": "456",  // unique per attempt
        "started_at": "2026-05-04T20:48:28Z", // when status == in_progress, else None
        "completed_at": "2026-05-04T21:23:45Z", // when status == completed, else None
        "test_results": { "passed": 42, "failed": 3, "skipped": 5 },
        "artifact_url": "https://github.com/org/repo/actions/runs/123/artifacts",
        "triage_verdict": {     // optional, validated and normalized by the relay
          "schema_version": 1,
          "category": "upstream",  // upstream | backend | infra | flake | unknown
          "confidence": "high",    // high | medium | low
          "summary": "aten::foo lost its out= overload in #194610.",
          "suspected_upstream": { "pr": 194610, "commit": "0e797b5a6acf",
                                  "reason": "signature change to aten::foo" },
          "evidence": [{ "job": "build-npu", "test": "test_foo_out_variant",
                         "log_url": "https://.../job/123#step:5:2007",
                         "excerpt": "error: no matching function ..." }],
          "reproduced_on_retry": false,
          "analyzer": { "name": "ascend-ci-triage", "version": "0.3.1" },
          "analyzed_at": "2026-08-24T14:22:10Z"
        }
      }
    }
  }
}
```

Notes:
- `trusted` contains relay-generated fields the HUD can rely on (`ci_metrics`, `verified_repo`, and `downstream_repo_level`).
- `untrusted.callback_payload` contains the downstream-reported callback body; HUD should treat it as untrusted and prefer `trusted.verified_repo` for identity.

Trust boundaries inside `untrusted.callback_payload`:

- `untrusted.callback_payload.payload` is the upstream webhook payload, transparently forwarded —
  trusted at dispatch time, but not re-verified on the callback.
- `untrusted.callback_payload.workflow` is **self-reported by the downstream CI** and is not
  authenticated.  Only `verified_repo` carries a cryptographic identity.
- `untrusted.callback_payload.workflow.triage_verdict` is the one self-reported field the relay
  rewrites rather than forwarding verbatim: it is enum-, type- and size-validated
  (`utils/triage_verdict.py`) and the *whole* object is dropped on any structural violation, so HUD
  either sees a normalized verdict or none at all.  It is advisory — it never gates a merge, never
  changes a conclusion, and never adjusts the raw pass rate.

### Late reports: adding triage verdicts afterwards

A row is written by the callback that finalizes it (`completed`) and is then write-once, so a verdict that only exists later cannot ride on that callback. An agent summary that runs hours after the build is the typical case. When the verdict does exist at report time, send it in the callback (`workflow.triage_verdict`) and skip this.

A **late report** is a callback with `event_type: "late-report"`, sent to the same endpoint as any other, with the same OIDC authentication, allowlist (L2+, `Nightly` or `Release`) and rate limit. One request carries the verdicts of **several jobs**, since one triage usually explains many failures. HUD fills in a verdict **only** on a row that already exists, is finished, and has none: it never creates a row and never changes the reported result. It works for PR rows and nightly/periodic rows alike. For a PR row the verdict reaches the HUD only: the upstream check run and comment were written when the job completed and are not redone.

In the action the reports go in the `triage-verdict-list` input: a JSON array with one element per job, or `@path` to a file holding one (an environment value is capped at about 128 KB). For example, `verdicts.json`:

```json
[
  {
    "delivery_id": "buildkite-91827-0194a4f1-aaaa",
    "workflow_name": "ci",
    "job_name": "Kernels",
    "triage_verdict": { "schema_version": 1, "category": "upstream", "confidence": "high", "summary": "..." }
  },
  {
    "delivery_id": "d-1",
    "workflow_name": "ci",
    "job_name": "build",
    "check_run_id": "9001",
    "triage_verdict": { "schema_version": 1, "category": "infra", "confidence": "medium", "summary": "..." }
  }
]
```

```yaml
- uses: pytorch/test-infra/.github/actions/cross-repo-ci-relay-callback@main
  with:
    event-type: late-report
    triage-verdict-list: "@verdicts.json"
```

Each report names its row by the values that keyed the original callback: `delivery_id`, `workflow_name`, `job_name` and, for a GitHub row, its job's `check_run_id`, which is part of its key (a Buildkite nightly row has none). Every row belongs to the OIDC-verified repo (or, for a configured delegate, the repo it reports for; see below), so a repo can only add verdicts to its own rows. Only these fields are forwarded to HUD. Each verdict is validated and normalized as in any callback. A verdict is advisory, so a report that is invalid (a missing field or a bad verdict) does not fail the request: it gets `"result": "invalid"` with a `detail` in `results`, and the other reports are applied. Only a request that is not a non-empty list of at most 100 reports is rejected, with a `400`.

**Sending from another repo (delegates).** The triage of a repo's failures may run outside that repo, for example vLLM's runs in pytorch/test-infra. The relay only lets a repo touch its own rows, so such a workflow is listed in `config/ci_providers.yml` under `providers.github.late_report_delegates`:

```yaml
providers:
  github:
    late_report_delegates:
      - repository: pytorch/test-infra
        job_workflow_ref: pytorch/test-infra/.github/workflows/vllm-torch-nightly-triage.yml@refs/heads/main
        on_behalf_of: vllm-project/vllm
```

A **late report** whose OIDC token has this `repository` and this exact `job_workflow_ref` (the workflow file at a ref, so only reviewed code on that branch matches; GitHub sets this claim for a plain workflow as well as for a called reusable one) is handled as if `on_behalf_of` had sent it: the allowlist level and rate limit are that repo's, and its rows are the ones that get verdicts. The repo comes from the verified token and this file, never from the request body. A delegate can send late reports and nothing else; its other events count as its own repo's. An entry that lacks a field or a ref is skipped with a warning. The file is read at runtime (see `CI_PROVIDERS_URL`), so adding an entry needs no deploy; the Lambda code that reads it does.

### Error propagation back to the downstream workflow

| HUD response | Relay behaviour | Effect on downstream CI step |
|---|---|---|
| `2xx` | record delivered | green |
| `4xx` (schema reject) | propagate same status | **red** — author must fix payload |
| `5xx` / network error | log + return | green — HUD outage is not the caller's fault |

The asymmetry is deliberate: `4xx` means the caller sent something wrong and should see it; `5xx`/network means HUD or its infrastructure is broken and should not be surfaced as a red CI step across every L2+ repo. Operators are expected to alert on the `HUD forward failed` CloudWatch log pattern.

#### Known limitations of this model

A compromised or malicious maintainer of an allowlisted repo can:

1. Fabricate `workflow.status` / `workflow.conclusion` values for upstream PRs their repo was never dispatched for — HUD will receive the row, but `verified_repo` always identifies the true caller.
2. Replay an older dispatched payload against the callback endpoint — there is no dispatch-side nonce.
3. Tamper with any field inside `callback_payload` — HUD must trust `verified_repo`, not the others.

All three attacks are **scoped to the attacker's own OIDC-authenticated repo identity** — OIDC guarantees they cannot impersonate another allowlisted repo. Mitigation is operational: every HUD row carries `verified_repo`, so misbehaviour is observable, and the offending repo can be removed from `allowlist.yaml`.

### Prerequisites

- The downstream repository must be in the allowlist: at level **L2 or higher** for PR runs, on `Nightly` for nightly/periodic runs, on `Release` for release runs.
- The **calling job** must declare `permissions: id-token: write` so that the action can mint a GitHub OIDC token for authentication.
- The upstream check run is named after the calling job. By default it uses `github.job` (the job's workflow-file key), which is fine for a normal single job. A **matrix** job shares one `github.job` across all legs, so pass the `job-name` input with the matrix values (e.g. `job-name: build-${{ matrix.config }}`) to give each leg its own check run; otherwise the legs collide on the same name.
- Each downstream **job** that should surface as its own upstream check run must invoke the action itself (one `in_progress`, one `completed`), so multi-job / matrix workflows report per job with no extra configuration.

### Usage

When triggered by a relay `repository_dispatch`, the action automatically reads `github.event.client_payload` for `delivery_id` and the upstream webhook payload, and reads `github.workflow` / the current run URL for the workflow identity.  Workflow authors only required to pass `status` (and `conclusion` when `status=completed`, others are optional).

```yaml
on:
  repository_dispatch:
    types: [pull_request]

jobs:
  my-ci-job:
    runs-on: ubuntu-latest
    permissions:
      id-token: write   # required for OIDC token minting
      contents: read
    steps:
      - name: Report in-progress to relay
        uses: pytorch/test-infra/.github/actions/cross-repo-ci-relay-callback@main
        with:
          status: in_progress

      # ... your CI steps ...

      - name: Report final result to relay
        if: always()
        uses: pytorch/test-infra/.github/actions/cross-repo-ci-relay-callback@main
        with:
          status: completed
          conclusion: ${{ job.status }}
```

### Running a release candidate

A downstream repo can run its CI against the newest PyTorch **release candidate** (RC) and report the result, so it shows on the release views of HUD (`/release/<version>/crcr`). The upstream asks for the run; the downstream reports it like a nightly, in one `completed` callback.

1. **Opt in.** The repo is on the `Release` list in the allowlist (`.github/allowlist.yml` in pytorch/pytorch); no tier is needed. A repo that is not listed is sent no run, and its release callbacks are ignored.
   ```yaml
   Release:
     - org/repo
   ```
2. **The upstream asks for a run.** The [`crcr-release-dispatch`](../../../.github/workflows/crcr-release-dispatch.yml) workflow of this repo takes the newest `vX.Y.Z-rcN` tag of the release in flight, waits until its binary builds have all succeeded (a failed build sends nothing, since the test index may still hold the previous candidate), and sends the tag to the relay. The relay checks the tag on the upstream repo and sends each repo from step 1 a `repository_dispatch` of type `release`. Nothing is stored: no dispatch record, no state machine. A candidate is sent again each day until the next one is tagged, because the test index is updated hourly and may not hold it yet (step 3 checks the installed wheel).
3. **The downstream runs and reports.** It installs the candidate from the index in the dispatch, runs its CI and reports with `event-type: release`, naming both the build and its tag:
   - `delivery-id`: the full SHA of the PyTorch commit that was tested, **read from the build itself** (`torch.version.git_version` for an installed wheel, `git rev-parse HEAD` for a build from source).
   - `release-tag`: the `vX.Y.Z-rcN` tag of that commit (or the release's own tag `vX.Y.Z`), which the dispatch carries.
   ```yaml
   on:
     repository_dispatch:
       types: [release]

   jobs:
     release-ci:
       runs-on: ubuntu-latest
       permissions:
         id-token: write
         contents: read
       steps:
         - name: Install the release candidate
           id: torch
           env:
             TAG: ${{ github.event.client_payload.release_tag }}
             EXPECTED: ${{ github.event.client_payload.delivery_id }}
             INDEX: ${{ github.event.client_payload.index_base_url }}
             VERSION: ${{ github.event.client_payload.release }}
           run: |
             pip install "torch==${VERSION}" --index-url "${INDEX}/cpu"
             sha=$(python -c 'import torch; print(torch.version.git_version)')
             # The index may still hold an earlier candidate: do not run, or report, on it
             [ "$sha" = "$EXPECTED" ] || { echo "::error::installed torch is $sha, not $EXPECTED ($TAG)"; exit 1; }
             echo "sha=$sha" >> "$GITHUB_OUTPUT"

         # ... run your CI against the installed torch ...

         - name: Report the result to relay
           if: always() && steps.torch.outputs.sha != ''
           uses: pytorch/test-infra/.github/actions/cross-repo-ci-relay-callback@main
           with:
             event-type: release
             delivery-id: ${{ steps.torch.outputs.sha }}
             release-tag: ${{ github.event.client_payload.release_tag }}
             status: completed
             conclusion: ${{ job.status }}
   ```
   Pass `delivery-id` and `release-tag` yourself, as above: the dispatch payload names the commit the upstream asked for, not the one that ran, and a release callback only takes `completed`.

The dispatch carries, in its `client_payload`:

| Field | Example | |
|---|---|---|
| `release_tag` | `v2.16.0-rc9` | the tag to test |
| `delivery_id` | the tag's commit | the full SHA the tag points at |
| `release` | `2.16.0` | the version to install |
| `index_base_url` | `https://download.pytorch.org/whl/test` | the index of the candidate's wheels (`https://download.pytorch.org/whl` for a release tag); add the accelerator, e.g. `/cpu` |

#### The dispatch endpoint

`POST /github/release-dispatch` on the callback Lambda, with the body `{"tag": "v2.16.0-rc9"}` and a GitHub OIDC token (audience `pytorch-cross-repo-ci-relay`) as for a callback. Only the workflows listed under `release_dispatchers` in `config/ci_providers.yml` may call it: the repository and the exact `job_workflow_ref` (the workflow file on `main`) must both match.

| Case | Response |
|---|---|
| Not a listed workflow | `403` |
| Not a release tag (`vX.Y.Z-rcN`, `vX.Y.Z`), or the upstream repo has no such tag | `400`, nothing sent |
| GitHub cannot be asked for the tag | `503` with `Retry-After`, nothing sent |
| Sent | `200` with `dispatched` and `failed`: the repos it reached and the repos it did not |
| No repo could be reached | `502` |
| No repo opted in | `200`, nothing sent |

What the relay does with the report:

- It takes the nightly path: no dispatch record, no state machine, no upstream check run, only `completed` is accepted.
- It looks `release-tag` up on the upstream repo and requires it to point at `delivery-id`. It then forwards the `release` (for example `2.16.0`) and the `rc` (for example `rc9`, empty for the release's own tag), read from the tag name, to HUD as **trusted** fields. HUD stores them in the `release` and `rc` columns of `default.crcr_workflow_job` for rows with `event_type = 'release'`, and reads them from nowhere else.
- A name that is not a release tag, a tag that does not exist, or a `delivery-id` that is not the full SHA of the tag's commit is rejected with a `400` and nothing is stored, so the step fails and the workflow author sees it. If GitHub cannot be asked for the tag, the answer is a `503` with `Retry-After`: nothing is stored, so re-running the job is safe (the action does not retry it on its own).
- Why both: a wheel's version does not name the candidate. PyTorch's test-channel wheels carry no `rc` suffix and each candidate replaces the last, so the wheel the index serves may not be the one the dispatch named. Reading the commit from the build keeps a run on `rc9` from being filed under `rc10`.
- A released wheel may be the build of the last candidate rather than of the `vX.Y.Z` tag's commit (it was for 2.14.0 and 2.15.0), so a run on it is reported with that candidate's tag.

A repo can also run on its own schedule and report a candidate it found itself, with the same `delivery-id` and `release-tag`: the relay checks them the same way.

### Inputs

| Input | Required | Default | Description |
|---|---|---|---|
| `status` | **yes** | — | `in_progress` or `completed` |
| `conclusion` | no | `''` | Passed through to the check run as-is (typically `${{ job.status }}`); required when `status=completed` and must be a value GitHub accepts (e.g. `success`, `failure`, `cancelled`) |
| `test-results` | no | `''` | Optional JSON string with test result summary (counts: passed/failed/skipped) |
| `callback-url` | **yes** | — | Callback endpoint URL (production Lambda URL; set once at the workflow level) |
| `artifact-url` | no | `''` | URL to downstream-hosted artifacts (logs, reports, results) |

## Upstream Check Runs (L3 and L4)

For L3 and L4 repositories the relay creates a **check run on the upstream PR** that mirrors the downstream workflow's status, so the upstream sees downstream CI as a normal PR check. This is built on top of the same callback used for HUD reporting (L2+), so an L3/L4 repo still reports results to HUD exactly as described above.

### How it works

Check runs are **per job**, named `crcr/<downstream_repo>/<workflow_name>/<job_name>`, and created from the **callback**, not at dispatch time. `job_name` comes from the action's `job-name` input, which defaults to `github.job`. Because every leg of a matrix shares one `github.job`, a matrix workflow must pass a distinct `job-name` per leg (e.g. `build-${{ matrix.config }}`) so the legs get separate check runs instead of colliding. Each downstream job reports its own callbacks (one `in_progress`, one `completed`), so a multi-job or matrix workflow surfaces one check run per job on the upstream PR instead of a single collapsed one:

- On an `in_progress` callback the relay creates an in-progress check run linking to the downstream run.
- On a `completed` callback it creates a completed check run carrying the downstream `conclusion`.

The relay always **creates** a new check run rather than editing an existing one. GitHub only surfaces the latest check run of a given name on a commit, so each new one naturally supersedes the previous. Scoping the name by `job_name` keeps distinct jobs from overwriting each other while an in_progress → completed pair for the *same* job still self-supersedes. This keeps the logic stateless and makes reruns and reopens self-correcting.

### L3 label timing

For L3 the upstream check run is gated on the `ciflow/crcr/<device>` label, which a maintainer can add at any point relative to the workflow. The relay covers all three orderings:

1. **Label present before dispatch** — the callback sees the label and creates the check run directly.
2. **Label added while the workflow is running** — the `pull_request.labeled` handler reads the cached downstream job state (`crcr:dispatch_job:<head_sha>:<repo>`, a Redis hash whose fields are `<workflow_name>:<job_name>`) and backfills an in-progress check run for **every** job that has already reported.
3. **Label added after the workflow finished** — the `labeled` handler creates a completed check run for each cached job directly from that state.

Because the downstream echoes back the *dispatch-time* payload — whose labels can be stale, e.g. on **reopen** where no fresh `labeled` event fires — the relay records a per-commit "check run wanted" flag (`crcr:check_run_wanted:<head_sha>:<repo>`) at dispatch time (when the label is already present) and in the `labeled` handler. The callback consults this flag so it still creates the check run when the echoed labels don't reflect the PR's current state.

### Temporary demotion

When an L3 repo falls below the demotion criteria, the sync level workflow ([`tools/torchci/crcr_sync_level.py`](../../../tools/torchci/crcr_sync_level.py)) opens a PR from a `crcr-demotion/<owner>/<repo>` branch of the upstream repo that moves it from L3 to L2 in `allowlist.yml`. Until that PR is merged (or closed) the relay treats the repo as **temporarily demoted**: it creates **no new upstream check runs** for it, as if it were already L2. This does not wait for the allowlist to change, but it starts at the relay's next sweep: jobs that start before then count as started before the demotion and finish normally.

### Re-running checks

A developer can re-run downstream CI directly from the upstream PR's checks UI. Re-runs happen at the **workflow-run** level via `rerun-failed-jobs`: the downstream `run_id` is stored as each check run's `external_id`, and GitHub rejects re-running individual jobs of a run that is already running, so one run-level call re-runs all failed jobs together without conflict. The GitHub App subscribes to the `check_run` and `check_suite` events, and the relay handles their `rerequested` action:

- **Re-run a single check** (`check_run` `rerequested`) — the downstream repo is parsed from the check run name (`crcr/<owner>/<repo>/<workflow_name>/<job_name>`) and the `run_id` from its `external_id`. The relay verifies the repo is L3+ and re-runs the failed jobs of that run (`POST /repos/<repo>/actions/runs/<run_id>/rerun-failed-jobs`). A 403 "run already running" is treated as a benign no-op.
- **Re-run all checks** (`check_suite` `rerequested`) — the CRCR app owns a single check suite per commit, so the relay lists every check run in that suite, dedupes them by `(repo, run_id)`, and re-runs the failed jobs of each distinct L3+ run. Check runs with no `external_id` are skipped.

Because the re-run carries the **original `delivery_id`** but a **new `check_run_id`** (GitHub mints fresh check runs per attempt), the two CI timing metrics behave differently:

- **`execution_time`** (in_progress → completed) is correct as-is — the new `check_run_id` gets its own fresh state records.
- **`queue_time`** (dispatch → in_progress) would otherwise be measured against the *original* dispatch timestamp (possibly days old). Thus, using `run_attempt` keyword in payload to identify whether it is a trustworthy value.

## Build, Deploy, and Test

### Deployment layout

The build packages each Lambda as a zip that preserves the package hierarchy:

```
deployment/
├── webhook/
│   ├── lambda_function.py
│   └── event_handler.py
├── callback/
│   ├── lambda_function.py
│   └── callback_handler.py
└── utils/
    └── ...
```

This matches the layout used during local development and tests, so imports behave identically in both environments.  Configure the AWS Lambda handlers as:

- Webhook Lambda: `webhook.lambda_function.lambda_handler`
- Callback Lambda: `callback.lambda_function.lambda_handler`

### Make Targets

Build the Webhook Lambda zip (output: `webhook/deployment.zip`):

```bash
cd webhook
make deployment.zip
```

Build the Callback Lambda zip (output: `callback/deployment.zip`):

```bash
cd callback
make deployment.zip
```

Deploy both zips to AWS Lambda (requires AWS CLI v2 with permissions):

```bash
make deploy AWS_REGION=us-east-1 \
    WEBHOOK_FUNCTION_NAME=cross_repo_ci_webhook \
    CALLBACK_FUNCTION_NAME=cross_repo_ci_callback
```

Either side can be deployed independently:

```bash
make deploy-webhook
make deploy-callback
```

Run all unit tests under `tests/`:

```bash
make test
```

Clean build artifacts:

```bash
make clean
```

## Local Development

`local_server.py` wraps both Lambda handlers in a FastAPI app so you can test the full cross-repo-ci-relay flow without deploying to AWS.

### Prerequisites

#### Local

- Python 3.13
- A running Redis instance:
  ```bash
  # Using the built-in "default" user with a password:
  docker run -d --name crcr-redis \
    -p 6379:6379 \
    redis:7-alpine \
    redis-server --requirepass <your-password>
  ```
- [smee.io](https://smee.io) CLI to forward GitHub webhook events to localhost (paste this link to GitHub App webhook URL):
  ```bash
  npm install -g smee-client
  smee --url https://smee.io/<your-channel> --path /github/webhook --port 8000
  ```

  CLI to forward GitHub callback callbacks to localhost (set this URL as `callback-url` in the downstream workflow):
  ```bash
  npm install -g smee-client
  smee --url https://smee.io/<your-channel> --path /github/callback --port 8000
  ```

#### Remote

- GitHub App settings (refer to this [RFC](https://github.com/pytorch/pytorch/issues/175022))
- An allowlist YAML GitHub URL with the specific format (refer to the same RFC above)
- An Upstream repo and Downstream repos with GitHub App installed and allowlist configured

### Setup

1. Install dependencies:
   ```bash
   pip install -r requirements.txt fastapi uvicorn python-dotenv
   ```

2. Create a `.env` file in this directory:
   ```dotenv
   # GitHub App
   GITHUB_APP_ID=<app-id>
   GITHUB_APP_SECRET=<webhook-secret>
   GITHUB_APP_PRIVATE_KEY="-----BEGIN RSA PRIVATE KEY-----
   <key content>
   -----END RSA PRIVATE KEY-----"

   # Relay
   UPSTREAM_REPO=<owner/repo>
   ALLOWLIST_URL=https://github.com/<owner>/<repo>/blob/main/allowlist.yaml
   MAX_DISPATCH_WORKERS=32

   # Buildkite pipeline-to-repo mappings; defaults to the copy on
   # pytorch/test-infra main, override to test an unlanded mapping
   CI_PROVIDERS_URL=https://github.com/<owner>/test-infra/blob/<branch>/aws/lambda/cross_repo_ci_relay/config/ci_providers.yml

   # Redis (local, no TLS)
   REDIS_ENDPOINT=localhost:6379
   REDIS_LOGIN=default:<password>
   ALLOWLIST_TTL_SECONDS=1200

   # HUD (local testing)
    HUD_ENDPOINT=<your-local-testing-hud-endpoint>
   ```
   **Note**: `ALLOWLIST_URL` is required for local development and should point to a GitHub URL (it can differ from the production one).

3. Start the server:
   ```bash
   python3 local_server.py
   ```

4. Point your GitHub App's webhook URL to the smee.io channel, then open or update a pull request in the upstream repo to trigger a full relay cycle.

5. Check whether the workflow run status is reported back through `callback-url`.
