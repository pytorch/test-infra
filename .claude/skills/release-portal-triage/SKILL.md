---
name: release-portal-triage
description: Triage PyTorch releases on the Release Portal (hud.pytorch.org/release). Prints a report of what needs attention (blocking, overdue, due soon, ready, needs a person, stale, never collected) and diagnoses why a step is not done or why the portal did not pick something up, by finding the step's check, its collector in the GitHub Analytics Daily workflow, the collector's log line and a local dry run. Triggered by "what needs attention for 2.17", "release report", "daily release check", "why is step 4.9 not done", "why didn't the portal pick up ...", "step is stale" or "the board is wrong".
---

# Release Portal triage

The Release Portal is read-only: the daily collectors run each step's check and append
what they find to ClickHouse (`misc.release_event`), and HUD draws the board from it and
from the config in `release/portal/config/`. A step changes state only when its collector
observes something new, so "why is this not done" is always one of: the work is not done,
the collector has not run or skipped the step, the check expects something else, or the
collector has a bug. This skill finds which.

For the API itself (endpoints, fields, authentication) see the `release-status` skill when
it is present. `release/portal/README.md` is the reference for the config, every check
type and the rules below; read the section for the step's check type before concluding.

## 1. Report

```sh
python3 .claude/skills/release-portal-triage/scripts/release_report.py            # active releases
python3 .claude/skills/release-portal-triage/scripts/release_report.py 2.17.0     # one release
python3 .claude/skills/release-portal-triage/scripts/release_report.py 2.17.0 --json
```

It needs a GitHub token (`GITHUB_TOKEN`, `GH_TOKEN` or `gh auth login`) for
`/api/authed/releases`; the public path answers programs with HTTP 429. Standard library
only. It lists the open steps that are not informational, grouped as:

| Group | Meaning |
|---|---|
| Blocking | `blocking: true` on the board |
| Overdue / Due soon | not done and `due` is past, or within `--due-days` (7) |
| Ready | every `depends_on` step is done |
| Needs a person | `manual` is set: the portal cannot observe it; pass on `what_to_check` and `link` |
| Stale | not done and `last_checked` older than `--stale-hours` (36). The collectors run daily at 14:00 UTC, so the collector skipped the step or failed |
| Not collected yet | in the current or an earlier phase, and never recorded |
| Later phases | never recorded, in a phase the release has not reached: normal |

A release that is Released or Cancelled is not scanned any more, so its report is one line
(`--show-finished` lists what was left open).

Done steps are never rechecked, so their age means nothing. Give the user the board link
(`https://hud.pytorch.org/release/<version>`) and the evidence links with the report.
Diagnose (below) the stale and never-collected steps, and any step the user expected to
be done.

## 2. Why a step is not done

### Find the step's check

```sh
cd tools
python3 -m torchci.release_portal_config --release 2.17.0 --print | \
  jq '.steps[] | select(.id == "4.9")'
```

(Needs PyYAML.) This is the resolved config: `steps.yml` with the release file's `remove`,
`override` and `add` applied. Note `check`, `depends_on`, `window`, `rc_scoped` and
`types`. The board's `evidence.text` usually says what the check saw.

### Find its collector

| Check type | Collector (`tools/analytics/`) | Job in GitHub Analytics Daily |
|---|---|---|
| `github_issue_state`, `github_ref_exists`, `github_release_exists`, `issue_checklist`, `milestone_outstanding_items`, `milestone_prs_on_branch`, `release_only_changes`, `release_test_pr`, `release_tracker_cherry_picks`, `reverts_missing_from_branch`, `tag_workflow_run`, `version_bumped` | `github_analyze.py` | `github-analyze` |
| `dev_discuss_post` | `dev_discuss_scan.py` | `dev-discuss-scan` |
| `index_listing` | `index_listing_scan.py` | `index-listing-targets`, then `index-listing-scan` (one per target) |
| `url_exists` | `url_exists_scan.py` | `url-exists-scan` |
| `nightly_binaries`, `rc_binaries`, `github_workflow_run`, `docs_build`, `viable_strict_lag` | `nightly_scan.py` | `nightly-scan` |
| `pypi_release`, `triton_release_branch` | `triton_scan.py` | `triton-scan` |
| `release_pipeline` | `release_pipeline_report.py` | none: the release workflow itself reports (e.g. `release-stage-pypi.yml`) |
| `manual_link`, `crcr_summary` | none | never collected |

If a check type is not in this table, find its collector with
`grep -l '"<type>"' tools/analytics/*.py`.

### Read what the collector saw

```sh
run=$(gh run list -R pytorch/test-infra --workflow github-analytics-daily.yml \
  --event schedule -L 1 --json databaseId --jq '.[0].databaseId')
gh run view "$run" -R pytorch/test-infra --json jobs \
  --jq '.jobs[] | "\(.databaseId) \(.name) \(.conclusion)"'
gh run view -R pytorch/test-infra --job <job id> --log | grep -E 'step 4\.9|2\.17\.0'
```

Collectors print `step <id>: <status>: <evidence>` for each step they record. No line for
the step means the collector did not check it; look for:

- `<version> is Released|done|Cancelled on the release portal: not scanned`: a release that
  is over is not scanned (README, "A release that is over is no longer scanned").
- `Releases in flight: ...` without the version: the collector's in-flight rule left it out
  (open milestone, tag, release file; see `releases_in_flight` in `github_analyze.py` or `dev_discuss_scan.py`).
- `index-listing-scan` skipped: `index_listing_scan.py --list-targets` found no release with
  an RC or GA tag and an open milestone.
- `::error::` or `::warning::` lines for the version: the check failed to run.

### Common reasons a step is not checked or stays open

- **Window**: before `window.opens` (`branch_cut`: the release branch exists) the step is to
  do and not checked; after `window.closes` (`ga`: the tag exists) it is done and not checked.
- **Phase or type**: `types: [minor]` steps do not exist in a patch release. Later-phase
  steps are not collected until their inputs exist (release branch, RC tag, GA tag).
- **RC scope**: `rc_scoped` steps are tracked per RC; the board shows the newest RC.
- **Done is final**: a done step is not rechecked, so a regression after it was recorded
  does not show.
- **Discovery**: steps on `{tracker_issue}`, `{validation_issue}`, `{milestone}` or
  `{release_notes_issue}` need the object found by its title rules (README, "What is found
  on GitHub"). A wrong title means an empty link and a step left to do; set the link in the
  release file.
- **Per-step gates in the collector**: some checks wait for an event before they run, e.g.
  4.9 (get-started page) checks only the newest GA, from its publication day, and artifact
  checks only cover the release the build matrix treats as stable or candidate. Read the
  collector function for the step before assuming the check ran.
- **Config on main**: HUD and the collectors read the config from `main`. A config change in
  an open PR does nothing yet.

### Reproduce locally

From the repository root, with PyYAML and `GITHUB_TOKEN` set. Without
`--write-to-clickhouse` nothing is written, and do not pass it locally: the daily job owns
the rows. Without ClickHouse credentials the collectors cannot read the board's state, so
they also scan releases that are over.

```sh
python3 tools/analytics/url_exists_scan.py --release 2.17.0
python3 tools/analytics/dev_discuss_scan.py --release 2.17.0
python3 tools/analytics/triton_scan.py --release 2.17.0
python3 tools/analytics/nightly_scan.py --release 2.17.0
python3 tools/analytics/index_listing_scan.py --release 2.16.0 --pytorch-path ../pytorch   # pytorch at the RC/GA tag
python3 tools/analytics/github_analyze.py --repo-path ../pytorch --remote origin --in-flight
python3 tools/analytics/github_analyze.py --repo-path ../pytorch --remote origin --release 2.17.0 --github-issue-state
```

`github_analyze.py` needs a full pytorch clone with tags; `--release-only-changes` and
`--release-test-pr` with `--release` check those steps alone.

## 3. Fix

| Cause | Fix |
|---|---|
| The work is not done | Do it, or say who owns it (the step's `owner`) and its runbook. Then wait for the next daily run, or dispatch GitHub Analytics Daily (`gh workflow run github-analytics-daily.yml -R pytorch/test-infra`, needs write access) |
| The check expects the wrong thing for one release | `override` or `remove` in `release/portal/config/releases/<version>.yml` (README, "releases/<version>.yml") |
| The check is wrong for every release | `release/portal/config/steps.yml` |
| The collector is wrong | Fix it in `tools/analytics/` with a test in `tools/torchci/tests/` (e.g. `test_url_exists_scan.py`, `test_release_in_flight.py`); `github_analyze.py`'s `release_outcome` and `torchci/lib/api/releases/board.ts` must agree |

Validate config changes with `cd tools && python3 -m torchci.release_portal_config` and
`python3 -m pytest torchci/tests/test_release_portal_config.py`. Config changes show on HUD
once merged to `main`, without a deploy; evidence changes at the next collector run.

Never write to ClickHouse by hand to change a step: the portal only reports what its
collectors observe.
