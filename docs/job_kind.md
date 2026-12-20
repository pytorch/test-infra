# Declaring a job's kind

We strongly encourage setting `job-kind` on every call to test-infra's reusable job workflows. It is
one line, changes nothing else in the job, and HUD will use it for:

- **Test tracking across repos.** The [tests cost page](https://hud.pytorch.org/tests/pytorch/pytorch/cost)
  counts the runner time of test jobs. Today it finds them from uploaded test reports and, as a
  fallback, from job names matching `test (...)`. Declaring the kind gives one primary source across
  all PyTorch repos and improves coverage of test jobs that have neither.
- **A catalog of job types.** Every job is recorded as test, benchmark, build, lint, docs or release, so
  CI time can be broken down by what it is for, per repo and workflow.

Undeclared jobs (`unset`) are counted as they are today.

## How to declare it

Pass `job-kind` to `linux_job_v2.yml`, `linux_job_v3.yml`, `macos_job.yml` or `windows_job.yml`:

```yaml
jobs:
  tests:
    uses: pytorch/test-infra/.github/workflows/linux_job_v3.yml@main
    with:
      job-kind: test
      runner: mt-l-x86iavx512-8-64
      script: pytest test/
```

| Value | Use for |
|---|---|
| `test` | Tests that pass or fail on correctness, including perf checks that fail on a threshold |
| `benchmark` | Runs that produce performance numbers for tracking and do not fail on them |
| `build` | Builds (wheels, binaries, docker images) |
| `lint` | Linters, type checks, formatting |
| `docs` | Documentation builds |
| `release` | Release, upload and publishing jobs |
| `other` | Anything else, declared on purpose |
| `unset` | The default: not declared. The job is treated as it is today |

## What it does

The workflow's first step is a no-op named `torchci-job v1 kind=<kind>`. It only records the kind;
nothing else in the job changes. The tests cost page's table (`ci.test_cost`, from
`clickhouse_db_schema/ci/000009-test-cost-job-kind.sql`) counts jobs declared `test`, with or without
test reports; the other kinds are recorded for later use.
A job that fails or is cancelled during GitHub's own "Set up job", before any workflow step, has no
declaration and counts as undeclared. `v1` is the format version: new values may be added, while
renaming or removing one would mean a new version.

## One kind per call

Every job of one call shares its `job-kind`. If a matrix mixes tests and benchmarks, split it into one
call per kind. Avoid adding a `kind` field to the matrix: GitHub appends matrix values to job names, so
it would rename those jobs.

## Forwarding through your own reusable workflow

Inputs are not inherited. If your workflow calls your own reusable workflow, which then calls one of
these, declare `job-kind` in the middle layer and pass it on, or set it there directly:

```yaml
# .github/workflows/_my_job.yml (your middle layer)
on:
  workflow_call:
    inputs:
      job-kind:
        type: string
        default: unset
      script:
        type: string
        required: true
jobs:
  run:
    uses: pytorch/test-infra/.github/workflows/linux_job_v3.yml@main
    with:
      job-kind: ${{ inputs.job-kind }}   # or `test`, if this layer only runs tests
      script: ${{ inputs.script }}
```

Callers pinned to an older test-infra ref must update it before passing `job-kind`.
