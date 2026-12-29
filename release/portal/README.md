# PyTorch Release Portal: config

The portal shows the state of a PyTorch release step by step. This directory defines the
steps. A scheduled collector workflow reads the resolved config, runs each step's check,
and appends what it finds to ClickHouse (`misc.release_event`,
`misc.release_artifact_observation`). HUD renders it. The portal is read-only: it never
changes the state of a step.

```
release/portal/config/
  steps.yml            the phases and steps every release shares
  releases/<ver>.yml   what changes for one release (dates, links, step changes)
```

The ClickHouse tables are in `clickhouse_db_schema/misc.release_event` and
`misc.release_artifact_observation`. The loader and validator are
`tools/torchci/release_portal_config.py`.

The config is read twice, and both read the files from this directory: the collector
resolves it with that module, and HUD fetches the files from GitHub (`main`) and merges
them in TypeScript with the same rules. A change merged here shows on HUD without a
deploy. A release's board is always drawn from the config as it is on `main`, so a step
removed from `steps.yml` later also disappears from the boards of past releases, unless
that release's own file adds it back.

## Check it

From `tools/`:

```sh
python3 -m torchci.release_portal_config                              # validate every file
python3 -m torchci.release_portal_config --release 2.16.0 --print     # the resolved config as JSON
python3 -m torchci.release_portal_config --release 2.16.0 --discover  # find its milestone and issues on GitHub
python3 -m pytest torchci/tests/test_release_portal_config.py
```

## steps.yml

```yaml
version: 1
phases:
  - {id: 2, name: RC build and validation}
  - {id: 3, name: Final release candidate, starts: final_rc}   # starts: optional. branch_cut, final_rc or ga
steps:
  - id: "2.3"                    # "<phase>.<n>", unique, a string
    phase: 2
    name: Build RC binaries
    tier: A                      # how the work is done today: A, S, K or M (below)
    owner: release-manager       # a role
    rc_scoped: true              # optional. A separate state for each RC. Default false
    informational: true          # optional. Shown as information, not as work to do. Default false
    cancels_release: true        # optional, patch releases only (types: [patch]). Once done, the release is cancelled. Default false
    ends_phase: true             # optional. Once done, the release is in the next phase, whatever else of this phase is open. Default false
    blocks_in_phase: true        # optional. Blocking while not done, once the release is in this phase. Default false
    depends_on: ["2.1"]          # optional. Step ids
    due: {anchor: ga, offset_days: -3}   # optional. branch_cut, final_rc or ga
    runbook: {script: release/promote.sh}   # optional. One of script, skill, url
    check: {type: github_workflow_run, repo: pytorch/pytorch, workflow: pull.yml, ref: "{branch}"}
```

**Tier** is how the work is done today, and **check** is how the portal observes the
step. They are independent: a manual step can have an automatic check (a person tags the
release, the portal sees the tag), and a step the portal cannot observe uses
`manual_link`.

| Tier | The work is |
| --- | --- |
| A | automated |
| S | scripted: a person runs a script |
| K | skill-assisted: an agent skill does most of it |
| M | manual |

An **informational** step is on the board for the reader, not for the portal's counts: it is
shown as "info" instead of a state, it is not counted in the steps done or the total, it never
blocks, and it does not keep a phase or the release in progress. Use it for what release
engineering validates by itself, outside the portal.

A step with **cancels_release** ends a patch release that will not ship (step 1.15, the
dev-discuss post "No PyTorch X.Y.Z release"): once it is done, the index shows the release as
cancelled and not in flight, and its other steps no longer count. It needs `types: [patch]`; a
minor release is never cancelled this way. The post is found by the daily dev-discuss scan,
which only scans releases whose milestone is open, so close the milestone after that scan has
run (or run the "GitHub Analytics Daily" workflow by hand once the post is up).

A step with **ends_phase** closes its phase once it is done: the board and the index show the
release in the next phase although other steps of the phase are still open, and those steps
stay on the board as they are (the phase is not collapsed). The branch cut announcement (step
1.14) ends phase 1, so a release moves on to RC build and validation with issues and PRs still
open in the milestone (step 1.2). Otherwise a phase is over when all its steps that are not
informational are done.

A phase with **starts** begins on that date of the release file at the latest: from that day
(UTC) the phases before it are over, and their open steps stay on the board as they are. Phase
3 starts on `final_rc`, so in the final RC week a release is in the final RC phase although
steps of RC build and validation (manual tests, tutorials) are still open. A release whose file
has no such date moves on by its steps alone.

A step with **blocks_in_phase** is blocking once the release is in the step's phase or a later
one, while its collector records it as not done, whatever blocking flag the collector wrote. The
open items of the milestone (step 3.1) and the open cherry-picks of the tracker (step 3.3) hold
the final RC this way. A step its collector has not recorded, like a `manual_link` step, is not
flagged, so it does not stay red for good.

**A release is Released once its release day and post-release are over**: the step that
checks the `v{version}` tag is done, and so is every step of the tag step's phase and the
phases after it (release day and post-release), except informational steps and steps whose
window closes at GA, which nothing checks after GA. The tag alone does not release it: until
then the board shows it in the release-day or post-release phase, and the collectors keep
checking those steps (the docs, the announcement, the get-started page, Docker Hub, the
tracker issue). Steps of the earlier phases left open do not hold it back. 2.15.0 shipped
before steps 4.10 to 4.16 existed and removes them.

**A release that is over is no longer scanned.** Once the board shows a release as Cancelled
(its `cancels_release` step is done), Released (above) or done (every step that is not
informational is done, an `rc_scoped` one at the newest RC), the daily collectors
(`github_analyze.py --in-flight`, `dev_discuss_scan.py`, `nightly_scan.py`, `crcr_scan.py`
and `triton_scan.py`) skip the in-flight checks, whether or not its milestone is still open.
An informational GitHub issue check with `after_release_tag: true` is the exception: it does
not change the board outcome, but the GitHub collector keeps scanning the release until the
issue has been observed.
`dev_discuss_scan.py` keeps a release that has a config file in flight after its tag, for the
GA announcement (4.7). The nightly collector continues checking an unfinished release-channel
validation (steps 4.17 and 4.18) after the GA tag.
They read the state from `misc.release_event` as the board does (`finished_releases` in
`tools/analytics/github_analyze.py`); a local run without ClickHouse credentials, or a run that
cannot read the state, scans the release as before.

### Check types

| Type | Parameters | The step is done when |
| --- | --- | --- |
| `manual_link` | `what_to_check`, `link` | never observed; the board shows what to check and where |
| `url_exists` | `url`, optional `contains` | the URL answers 200 and, when set, its body contains the rendered text |
| `github_issue_state` | `repo`, `issue`, `expect` (`open`, `closed` or `exists`), optional `after_release_tag` | the issue is in that state; for `exists`, the issue was created, open or closed; with `after_release_tag`, it is not checked until PyTorch's release tag exists |
| `milestone_outstanding_items` | `repo`, `milestone`, `max_outstanding` | the milestone has at most `max_outstanding` outstanding items (below) |
| `release_tracker_cherry_picks` | `repo`, `issue`, `branch`, `max_outstanding` | the release tracker has at most `max_outstanding` outstanding cherry-pick requests targeting `branch` (below) |
| `issue_checklist` | `repo`, `issue`, `max_unchecked` | the issue has at most `max_unchecked` unchecked task-list checkboxes (below) |
| `milestone_prs_on_branch` | `repo`, `milestone` | every closed PR of the milestone that landed on main after the branch cut is on the release branch (below) |
| `reverts_missing_from_branch` | `repo`, `branch` | no revert on main is missing from the release branch (below) |
| `release_only_changes` | `repo`, `title_regex` | a pull request into the release branch whose title matches `title_regex` is merged (below) |
| `release_test_pr` | `repo`, `title_regex`, optional `label` and `done_when` (`merged` or `green`) | a pull request of `repo` (labelled `label`, when set) whose title matches `title_regex` is merged, or with `done_when: green`, is open with every check passed (below) |
| `github_ref_exists` | `repos`, `ref`, `kind` (`branch` or `tag`) | the ref exists in every repo |
| `github_release_exists` | `repo`, `tag`, `assets` (optional) | a non-draft GitHub Release exists for the exact tag; with `assets`, it lists each named file as an uploaded asset, and the Source code (zip) and (tar.gz) archives |
| `tag_workflow_run` | `repo`, `workflow`, `tag`, `events` (optional) | the newest run of `workflow` on the tag for each of `events` (default: every event that ran it) succeeded (below) |
| `github_workflow_run` | `repo`, `workflow`, `ref`, optional `channel` (`test`, `release`) and `use_only_dl_pytorch_org` (with `channel: release`) | the latest run on the ref succeeded; with `channel`, the latest Validate binaries run for that channel (below) |
| `index_listing` | `index` (`download.pytorch.org`, `pypi`, `dockerhub`, `ghcr`), `channel` (`test`, `release`), `package_types`, optional `require_sha256` (below) | every expected artifact is present; the detail is in the artifact matrix |
| `crcr_summary` | none | every downstream repo that opted in to release runs has reported for the RC sent downstream; informational, so a failing repo does not block (below) |
| `nightly_binaries` | `repo`, `branch` | the wheel, libtorch and docker builds of the latest finished nightly of `repo` are green (below) |
| `viable_strict_lag` | `repo`, `branch`, `base`, `max_hours` | `branch` is less than `max_hours` hours behind `base` by the commit time of their heads (below) |
| `rc_binaries` | `repo` | the wheel, libtorch and docker builds of the newest release candidate tag of the release are green (below) |
| `rc_validation` | `repo`, optional `manual_repo`, `manual_workflow` and `manual_ref` (all or none) | the validation jobs of the newest release candidate tag's own workflows are green; a manual run of `manual_workflow` is optional (below) |
| `docs_build` | `repo`, `workflow`, `docs_repo`, `docs_branch`, `docs_path` | `workflow` is green on the commit of the newest release candidate tag, and `docs_path` exists on `docs_branch` of `docs_repo` (below) |
| `triton_release_branch` | none | `triton-lang/triton` has the release branch `release/X.Y.x` of `versions.triton`, and the triton pin of pytorch is on it (below) |
| `pypi_release` | `package`, `version` | `version` of the package is on PyPI |
| `dev_discuss_post` | `title_starts_with` (a prefix or a list of them, or one of those per release type), `carries_dates` (optional) | a post whose title starts with one of the prefixes exists in the Release Announcements category of dev-discuss (below) |
| `version_bumped` | `repo`, `branch`, `path` | the version in `path` on `branch` (e.g. `version.txt` on `main`) is past the release's minor, e.g. 2.17.0a0 for 2.16.0 |
| `release_pipeline` | `workflow`, `outcome` | the release workflow `workflow` reported `outcome` as successful (below) |

A new check type needs a collector implementation, an entry in `CHECK_TYPES` in the
validator, and a row here.

`github_ref_exists`, `github_release_exists`, `github_issue_state`, `version_bumped`,
`issue_checklist` and `tag_workflow_run` are collected by `record_github_steps` in
`tools/analytics/github_analyze.py`, part of the daily in-flight scan. The tag, release,
issue and `tag_workflow_run` steps of the latest shipped release of each release line are
scanned too, since they finish on or after release day. A
`github_issue_state` step whose `issue` is `{tracker_issue}`, `{validation_issue}`,
`{release_notes_issue}` or `{google_colab_issue}` finds the issue by the `discovery`
rules below, in the step's `repo`; its evidence links to the issue, which is also where
HUD takes the release's tracker and validation links from. With
`after_release_tag: true`, the collector does not look up the issue until
`pytorch/pytorch` has the `v<version>` tag. `github_release_exists` uses the GitHub
Releases API, so a bare tag does not satisfy the check.

On release day, step 4.13 checks `create_release.yml` on the `v<version>` tag: the run of
the tag push, which builds the source distributions, and the run that publishing the GitHub
release starts, which uploads them to it. Each must succeed; a cancelled or skipped run is
ignored, and a re-run replaces a failed one. Step 4.14 checks the result: the GitHub
release lists `pytorch-v<version>.tar.gz` and `torch-<version>.tar.gz` as uploaded assets,
next to the Source code archives GitHub generates for the tag. The two can differ: for
2.15.0 both `create_release.yml` runs failed and the source distributions were uploaded by
hand, so 4.14 is done and 4.13 is blocked.

The release notes are tracked by the review issue in meta-pytorch/torch-release-notes
(`{release_notes_issue}`, e.g. `[2.16.0] Release notes review`, labelled
`release-notes-review`). Step 2.18 is done once the issue exists. Step 3.8 is in progress
while it is open and done once it is closed. The validation issue (`{validation_issue}`,
e.g. `Release 2.16 validations checklist and cherry-picks`) works the same way: step 2.7
is done once it exists, steps 2.8 and 3.5 count its unchecked items (`issue_checklist`,
below), and step 4.10 is in progress while it is open and done once it is closed on
release day.

Step 4.8 is informational. After the release tag exists, it finds the Google Colab
upgrade issue whose title names the release. It confirms that PyTorch opened the
notification; it does not imply that Colab has completed the upgrade. A pending issue does
not block the board from showing Released, but it keeps the GitHub collector scanning until
the notification is observed.
A `{rc}` in a `github_ref_exists` ref is the release's newest release candidate tag.

`milestone_outstanding_items` is checked all the time. Before the branch is cut, an
outstanding item is an open issue or PR in the milestone. After the cut, it is also a closed
issue whose fix landed on main after the cut but is not on the release branch (an
unpicked cherry-pick), as `--missing-in-branch` in `tools/analytics/github_analyze.py`
computes it. Issues labelled `release-feature-request`, and the issues that stay open until the release
is out (an `[RFC]`, the release tracker and the validation issue, found by their titles), are
not counted. It works for a patch release too: 2.15.1 and 2.16.0 each
have their own milestone, so both are checked at the same time.

`release_tracker_cherry_picks` reads the release tracker's comments that use the
standard `Link to release branch PR:` field. It follows each linked pull request and
counts requests whose PR is still open. An open PR targeting another branch is kept in
the evidence as `wrong_branch`; a link that does not identify a pull request is kept as
`unresolved`. Neither is silently treated as complete. The collector records the tracker
comment, its category and trunk-PR link when present, so the board can show the
outstanding requests separately from milestone items.

`issue_checklist` counts the `- [ ]` and `- [x]` task-list items in the issue body. Steps 2.8
(during the RCs) and 3.5 (against the final RC) use it on the validation issue: each is in
progress while an item is unchecked and done once every item is checked. The evidence shows
whether the issue is open and the count, for example "#208911 is open: 31 of 39 items
unchecked", and the details list the unchecked items.

A pick often names its issue only in the PR body, which the squashed commit on the release
branch does not keep. So after the cut the scan also asks GitHub which PRs merged into the
release branch reference each issue of the milestone (one GraphQL query, through
`GITHUB_TOKEN`). A closed issue such a PR references is on the release branch. An open
one is still outstanding but gets the reason `open_fixed_on_release_branch`, with the PRs in
`fixed_by`: it is probably fixed and needs closing. Without a token, or if the query fails,
the scan reads the commit messages alone.

Once the release is out (its `v<version>` tag exists) these steps are done whatever is left in
the milestone, and the evidence still lists the leftover items. The milestone of a shipped
release is often left open, so the daily job scans a shipped release of the latest release
lines until its milestone is closed, and the step does not stay at what the last scan before
the release found.

`milestone_prs_on_branch` reads the same scan of the milestone as `milestone_outstanding_items`,
and only looks at its pull requests: the step is done when none of the closed PRs landed on
main after the branch cut without being on the release branch (`not_on_release_branch`, which
lists them). The open issues of the milestone, such as an `[RFC]`, the release tracker and the
validation issue, are not looked at (they are listed in `details`); open PRs are left to
`milestone_outstanding_items`. Before the cut there is nothing to pick, so the step is to do,
and once the release is out it is done whatever is left, like the milestone step.

`dev_discuss_post` is checked by `tools/analytics/dev_discuss_scan.py`, the `dev-discuss-scan`
job of GitHub Analytics Daily, for every release in flight (an open milestone of the latest
release lines with no `v<version>` tag yet). The announcement steps are 1.13 key dates, 1.14
branch cut, 2.15 RC1, 3.10 final RC and 4.7 GA; each is to do until its post exists. A post is found by the start
of its title, ignoring case and runs of whitespace, so a title can go on after the prefix:
"PyTorch 2.16 Branch Cut is Complete and RC1 is Produced for PyTorch" is both the branch
cut post and the RC1 post. A prefix that ends in a version must end the version there, so
"PyTorch Release 2.15.1" does not match "PyTorch Release 2.15.10". The key
dates post (`carries_dates: true`) also holds the planned dates, read from its milestone table
(M3, M4 and M6 of a minor release; M3 and M4 of a patch release). The step is done only when
`dates` in the release file are the post's; otherwise it is in progress and the job fails,
printing the `dates` block to put in the file. A release in flight without a release file
fails the job too.

`release_only_changes` is checked by `tools/analytics/github_analyze.py --in-flight`, the `github-analyze` job
of GitHub Analytics Daily, once the release branch is cut (a release that has shipped is scanned
too, until its milestone is closed). The release-only changes PR is the one that changes the
workflows from `main` to the release branch, like pytorch/pytorch#199819 for 2.15; it is found by
its base (the release's branch) and its title (`title_regex`), and the step is done once it is
merged, and in progress until then (the evidence says whether the PR is open, closed unmerged, or
not there yet). `--release X.Y.Z --release-only-changes` runs the scan for one release, with
`--write-to-clickhouse` to record it.

`release_test_pr` (steps 2.13, 4.15 and 4.16, minor releases) is checked by the same scan, once
the release branch is cut. Step 2.13 looks for the pull request that points another repo's CI at
the release candidate: for tutorials, the PR that pins `torch==X.Y.0` from the test channel in the
nightly tutorials build, like pytorch/tutorials#4008 for 2.16. It is found by its label
(`release-test`) and its title (`title_regex`, where `{minor}` and `{version}` match literally;
the step's pattern matches `2.16` and `2.16.0` but not `2.160` or `2.16.1`). The step has
`done_when: green`: it is done once the PR is open, not a draft, and every check run and commit
status on its head commit passed (success, neutral or skipped), so the RC is tested and the PR is
ready to land; it is blocked while a check fails, and in progress while one runs (a merged PR is
done too). Step 4.15 checks the same PR without `done_when`, so it is done once the PR is merged.
Step 4.16 checks that tutorials moved to the released binaries, like pytorch/tutorials#3959 for
2.14; those PRs carry no label, so a check without `label` finds them with a GitHub title search
for the release's minor version, filtered by `title_regex`. A move pushed to tutorials without a
PR (as for 2.15) is not found. The evidence links the PR and says whether it is open, closed
unmerged, or not there yet. `--release X.Y.Z --release-test-pr` runs the three for one release.

`reverts_missing_from_branch` is only meaningful between the branch cut and the release, so
its step has a `window` (below). It finds the reverts on main that are not on the release
branch, as `--analyze-missing-reverts-from-branch` does, and the step is done unless one of
them is of a commit that was in a release candidate. Only those reverts, the ones to
cherry-pick, are listed in the recorded `details`; the others (already cherry-picked, or of a
commit the branch never had) are only counted by status.

`nightly_binaries` is checked by `tools/analytics/nightly_scan.py`, the `nightly-scan` job of GitHub
Analytics Daily, for every release in flight that is before its branch cut (`release/X.Y` does not
exist yet; after it the step is not written any more and its last result stands). It reads the
newest commit of the `nightly` branch, like the
[nightly HUD page](https://hud.pytorch.org/hud/pytorch/pytorch/nightly/1?per_page=50) shows it:
when its workflow runs have all finished, as they are; while some are still running (or being
re-run), a job of it that has already failed makes the step not green at once, and if nothing
has failed yet the result of the latest finished commit stands. A job that is re-run counts by
its latest attempt. A job
counts for its category: the jobs of the Build Official Docker Images workflow are docker, the jobs
named `libtorch-*` are libtorch, and the other jobs are wheel builds. The step is done when every
category has jobs and none of them failed, and blocked otherwise (the evidence says which
category failed, and `details` lists the failed jobs); it stays in progress only while the newest
runs are going and nothing has failed yet. The newest row of the step is what the board
shows, so each day's result replaces the earlier ones. Only pytorch is read.

`viable_strict_lag` is checked by the same script. It reads the head commits of `branch`
(viable/strict) and `base` (main) of `repo` and takes the difference of their commit times: the
step is done when viable/strict is less than `max_hours` behind main, and blocked at `max_hours` or
more (`details` has `hours_behind`). viable/strict only advances when trunk CI is green, so a
branch that is far behind means a red trunk, and a release branch cut from it would not be
green. The check runs once a day with the rest of the scan, so it is the lag at that moment.

`rc_binaries` is checked by the same script, for every release in flight that has a release
candidate tag `v<version>-rc<N>` (it uses the newest), until the release tag exists. A tag push
starts the same binary workflows as the nightly, on the commit of the release branch the tag
points at, which is why
[the HUD page of the release branch](https://hud.pytorch.org/hud/pytorch/pytorch/release%2F2.15/1?per_page=50)
shows them. The runs read are those of the tag, from the workflows `generated-*binary*.yml` and
`docker-release.yml` (the other workflows a tag starts, like the manywheel docker image builds,
are not binary builds), and are judged as the nightly is: the step is done when the wheel,
libtorch and docker builds all ran and none failed, and blocked otherwise, so a red candidate
shows in red on the board. It is RC-scoped: the row is the newest candidate's, and a new candidate
starts the step again. The validation jobs of those runs (below) are left to `rc_validation`.

`rc_validation` (steps 2.5 and 3.4) is checked by the same script, for the same newest release
candidate. Since pytorch/pytorch#210639 the wheel workflows of an RC tag end with a `validate`
job: once every upload succeeded and `whl/test` is refreshed, it runs Validate binaries
(`channel=test`, torch only) for the tag's version, so the RC is built and validated in the same
runs. The step reads their jobs named `validate / ...`: done when they ran and none failed,
blocked when one failed, in progress while they run or while a binary workflow of the tag is
still running (its `validate` jobs only appear once its builds are uploaded). A manual Validate
binaries run (`manual_workflow` on `manual_ref`, with `channel=test` in its title or no channel,
started after the tag's runs) is optional. It is listed in the evidence, a failed one blocks the step, and a
green one validates the RC when its workflows ran no validation jobs, as on a release branch
without #210639 (release/2.16). Without either, the step is to do and asks for the manual run.

`docs_build` (step 2.12) is checked by the same script, for the same newest release candidate.
The tag does not start the docs workflow; the push of its commit to the release branch does, so
the runs read are the push runs of `workflow` (`docs-build.yml`) whose head is the tag's commit.
The step is in progress while that run is going, blocked when it failed, in progress when it is
green but `docs_path` (`{minor}`, e.g. `2.16`) is not yet on `docs_branch` (`site`) of
`docs_repo` (`pytorch/docs`), and done when both hold.

Step 4.1 is done when the promoted wheels and libtorch archives are listed on
download.pytorch.org (an `index_listing` check, like step 2.4 for the test channel).
Steps 4.17 and 4.18 validate them. After the release-day stable version update, dispatch
[Validate binaries](https://github.com/pytorch/test-infra/actions/workflows/validate-binaries.yml) on the test-infra release branch with `channel=release` and `os=all`.
Leave `version` empty and `torchonly`, `include-torchaudio`, `use-wheel-variants` and
`use-extra-index-url` set to `false`.

- Step 4.17 needs a run with `use-only-dl-pytorch-org=true`, which installs everything
  from download.pytorch.org. Dispatch it after promotion (step 4.1).
- Step 4.18 needs a run with `use-only-dl-pytorch-org=false`, which installs the stable
  CUDA Linux, the CPU Windows and macOS, and the aarch64 wheels from PyPI. Dispatch it
  after the PyPI upload (step 4.2).

The check's `use_only_dl_pytorch_org` (release channel only) selects the run; a check
without it accepts either.
The collector uses the newest completed run whose title records those inputs and whose
dispatch commit declares the expected `CURRENT_STABLE_VERSION`. On `release/2.16`, the
matrix generator checks out the release branch when its job runs. A queued run or rerun
can therefore use version settings changed after dispatch.

PyTorch 2.15.0 keeps its original listing check and has no steps 4.17 and 4.18. The 2.15.1
release was cancelled.
[Release announcement](https://dev-discuss.pytorch.org/t/no-pytorch-2-15-1-release/3536)

A **blocked** step is the red flag: the collector writes it with the blocking flag, the board
counts it in the blocking steps, shows the row in red and shows the release as blocked. A step
with `blocks_until_branch_cut: true` (needs `types: [minor]`; steps 1.4 and 1.5) stops being
flagged once the pytorch release branch exists (the step that checks the `{branch}` branch of
pytorch is done); its collector stops writing at the same moment, so after the cut the last
status stands, without the red.

`release_pipeline` steps have no collector: the workflow reports them itself, with
`tools/analytics/release_pipeline_report.py` and source `release_pipeline`, and a
later run's report replaces an earlier one. The torch run of `release-stage-pypi.yml`
that is not a dry run reports `staged` (step 3.6: the staging step succeeded) and
`validated` (step 3.7: `release/pypi/check_staged_metadata.py` passed: every staged
wheel declares the same metadata and none is over 850 MB, against PyPI's 1 GB limit for
torch). A failure is reported as blocked, with the check's summary as the evidence.

Steps 3.6 and 3.7 are scoped to the RC (`rc_scoped`): the run reports them for the newest
`v{version}-rcN` tag of pytorch/pytorch, the RC whose binaries are in the test channel
(`--rc` overrides it). Once a newer RC tag is out (the daily collector records the RC tags),
the board shows both steps in progress again, with the earlier RC's state as the evidence
(`rc3 (done): ...; not yet for rc4`), until a staging run reports the new RC; with
`blocks_in_phase` they are blocking in the final RC phase until then. A row written before the step was scoped, without an RC,
counts for the RC that was out when it was written. Other `rc_scoped` steps are checked
by collectors for every RC, so a new RC starts them at to do.

`triton_release_branch` and `pypi_release` are checked by `tools/analytics/triton_scan.py`, the
`triton-scan` job of GitHub Analytics Daily, for every release in flight, from `versions.triton`
of its release file (a release without it leaves both steps to do and the job warns). The
branch is `release/<major>.<minor>.x` of the triton version (`release/3.9.x` for `3.9.0`). The pin
is `.ci/docker/ci_commit_pins/triton.txt` of pytorch's release branch, or of `main` before the
branch is cut; the step is done when the pin is on the triton release branch, and in progress
while the branch exists without it.

`url_exists` is checked by `tools/analytics/url_exists_scan.py` in the daily workflow for
every configured release, including releases after GA. It follows redirects and checks for
HTTP 200; `contains` also requires the rendered text in the response body. The get-started
step (4.9) starts on the day the GitHub release is published, and stops being checked when a
newer configured release ships. Step 4.3 is done once test-infra main declares the release as
`CURRENT_STABLE_VERSION` in `tools/scripts/generate_binary_build_matrix.py`, which the
go-live PR sets (pytorch/test-infra#9820 for 2.16.0). A previously completed step is not rechecked. A
timeout or server error writes no row, preserving the prior state. Informational checks
are skipped. Step 2.12 is informational until the docs team supplies an RC-specific
signal: the current preview URL cannot establish which RC's docs were built.

Step 4.6 applies only to minor releases. `url_exists` checks the stable documentation page's
redirect to the release minor (`url=../<major>.<minor>/index.html`). A versioned docs page can
answer 200 before GA, so its availability does not establish publication. The release-tag check
is its dependency, so this redirect is not evaluated before the release exists. Patch releases
share the minor's docs URL and do not include this step.

Run `python3 tools/analytics/url_exists_scan.py --release 2.15.0` to print the
proposed rows without ClickHouse credentials.

`crcr_summary` is checked by `tools/analytics/crcr_scan.py` (the scan job of the CRCR release
dispatch workflow, after the dispatch) for each release in flight, at the newest RC that any
downstream repo has reported. That is the RC `crcr_release_dispatch.py` sent, which it does
not record. A release or RC that was not sent is not written, and one just sent shows nothing
until a repo reports. It lists every repo at
L2 or above with `release` in its allowlist `events`, from the reports in
`default.crcr_workflow_job`; a repo that reported nothing is `no_result`. Each job counts at
its newest report across runs, so a resent run that has not finished keeps the earlier
results; a repo fails when any job did not end in `success`, `skipped` or `neutral`. The step
is informational: done once every repo has reported.

### Artifact collection

`index_listing` is collected by `tools/analytics/index_listing_scan.py` in GitHub Analytics
Daily for configured releases with open milestones, including those that have shipped.
Each daily run regenerates expectations from a PyTorch checkout at the newest RC tag,
or at the GA tag once it exists. This collector covers torch wheels, libtorch archives,
RC and GA Docker images in GitHub Container Registry, and the pytorch/pytorch Docker Hub
images.
It records individual artifacts in
`misc.release_artifact_observation` and step status in `misc.release_event`.

The wheel set comes from PyTorch's build matrix at that commit. Tag builds exclude the
nightly-only ROCm preview lane. Libtorch expectations include the release's advertised
installation-selector URLs and planned extraction builds. The selector generator supplies
test URLs for the current candidate. Release-channel exclusions come from
`release_package_vars` in `release/release_versions.sh`; PyPI uses the staging workflow's
platform selection and the release's archived default CUDA choice (or the configured
default for the current candidate/stable release). RC Docker expectations (step 2.17) use the
test rows of test-infra's Docker matrix and inspect the public `pytorch/pytorch-test` GitHub
Container Registry package. GA Docker expectations (step 4.4) use the release rows and
inspect the public `pytorch/pytorch` package, which `docker-release.yml` pushes on the GA
tag. Docker Hub expectations (step 4.19) use the same release rows without the CPU image,
which `release-docker.yml` does not copy from GitHub Container Registry to Docker Hub,
independently of libtorch. The GA images are built from the GA tag, so steps 4.4 and 4.19
are not collected against an RC before the tag exists. 2.15.0 and 2.15.1 predate the split:
their step 4.4 keeps the Docker Hub check and they have no step 4.19. Each matrix must target the release's
configured candidate or stable version; otherwise the check leaves prior observations
unchanged until the publishing policy is updated.

Step 4.12 sets `require_sha256: true` on the release channel's download.pytorch.org
wheels. It is `done` when every expected torch wheel is listed in
`https://download.pytorch.org/whl/torch/` with a `#sha256=` fragment, which
`release-post-promotion.yml` fills in after promotion. The event details list the wheels
without one and the expected wheels that are not listed. The same scan records the
release wheels and libtorch archives in `misc.release_artifact_observation` once per run,
for step 4.1, which lists the same files. The collector
also records the number of missing wheels and archives in the 4.12 event. It keeps scanning
while that snapshot is incomplete, even when every wheel has a checksum.

Artifacts are identified by source, channel, package, project, accelerator, Python, OS,
architecture and variant. Expected files absent from a successful listing/check are
`missing`; additional observed files are `unexpected`. The step is `done` when no expected
files are missing. Unexpected files and size anomalies remain visible as warnings and
are included in the step evidence. Wheel links must belong to the requested channel and
accelerator directory. Rejected release-wheel links produce warnings with the URL and
expected directory, in the workflow logs and event details. Unrecognized wheel filenames
and Docker tags are retained as unexpected artifacts, with the full filename or tag in
the variant field. Access errors and exhausted retries leave that check's prior
observations unchanged. When a libtorch directory denies listing, exact expected URLs
are checked and the limitation on discovering unexpected files is reported.

Size anomalies are changes of **more than 35%** against the same coordinates, source and
variant in the previous GA release. Wheels selected for PyPI also have an absolute warning
size of **850 MB (850,000,000 bytes)**, checked both on download.pytorch.org before promotion
and on PyPI. This warning applies even without a previous-size baseline. Other wheels,
libtorch archives and Docker images retain the relative-size check. A missing comparison
has null previous size and delta, is counted in the evidence, and displays as unavailable
on the artifact page. Size warnings include the artifact URL, size and limit in event details.

RC attribution requires every generated binary workflow in the pinned checkout to finish
successfully for the latest RC tag and commit. Those workflows contain the wheel/libtorch
build, test and upload stages. Docker does not gate the download.pytorch.org check. This
follows the [RC attribution contract in #9592](https://github.com/pytorch/test-infra/issues/9592#issuecomment-7312164802).
The binary workflows do not gate the GitHub Container Registry check (2.17) either:
`docker-release.yml` builds the RC images on the RC tag push, so 2.17 depends on the RC
tag (2.1) and is collected even while the binary workflows are still running.
Test-channel filenames are reused between RCs, so a completed failed build can leave files
from an earlier RC. Failed, cancelled, missing or running binary workflows leave the RC
unattributed and write no download.pytorch.org artifact or step observations. The command exits nonzero and
reports the reasons in error annotations and a job summary, linking to the unsuccessful
workflow runs. Run discovery reads all pages and uses the latest run of each binary workflow.
Upload timestamps remain metadata and do not gate attribution. The event records workflow
IDs/URLs, attempts and conclusions, RC tag/commit, configuration/build revisions, previous
release and comparison coverage. The separate Validate Binaries check (2.5) continues to
depend on artifact availability (2.4).

The artifact reader selects the latest collection separately for each release, channel,
RC and source before applying package, OS or verdict filters. A snapshot is identified by
its shared observation time and run ID. Removed files and removed expectations therefore
disappear from both rows and counts, including when a manual collection reuses a run ID.

Scheduled collection stops when the milestone closes, the release is cancelled, or all
applicable release-channel `index_listing` checks have recorded `done` after GA. A GA tag
alone does not stop collection: download.pytorch.org, PyPI, GitHub Container Registry and
Docker Hub publication must still be checked. Target discovery and explicit writing commands enforce this rule using
the existing release-state reader. If completion state cannot be read, a writing run stops
without collecting or writing data. Collected history is retained; no new configuration
snapshot mechanism is introduced. Explicit dry runs remain available for historical releases.

For a dry run of a shipped release, without ClickHouse credentials:

```sh
git clone --depth 1 --branch v2.15.0 https://github.com/pytorch/pytorch.git /tmp/pytorch-2.15.0
python3 tools/analytics/index_listing_scan.py --release 2.15.0 --pytorch-path /tmp/pytorch-2.15.0
```

The command prints proposed rows. `--write-to-clickhouse` appends them, with the same
ClickHouse environment variables as the other collectors. Apply the artifact identity
migration described in `clickhouse_db_schema/misc.release_artifact_observation/README.md`
in production **before merging PR #9650**: merging deploys the updated reader and enables
the daily writer.

The snapshot integration tests execute the generated reader SQL on an isolated local
ClickHouse database. From `torchci/`, run:

```sh
CLICKHOUSE_LOCAL_BINARY=/path/to/clickhouse ./node_modules/.bin/jest --runInBand test/api/releases/artifactSnapshots.integration.test.ts
```

The integration suite is skipped when the binary is not configured; the regular API tests
still run without ClickHouse.

### Steps that apply only some of the time

- `types: [minor]` limits a step to minor releases (the default is both). A patch release
  has no branch cut, so those steps are left out of its resolved config, and any step that
  depended on them stops depending on them.
- `window: {opens: branch_cut, closes: ga}` limits when a step is live, by what can be
  observed: `branch_cut` is when the release branch exists, `ga` when the release tag
  `v<version>` exists. Either may be left out. Before it opens the step is to do and its
  check is not run; after it closes the step is done and its check is not run.

### Resources

`resources` in `steps.yml` lists the links a release's board shows besides its milestone,
tracker issue and validation issue: the wheels, libtorch, docs, release notes and build
matrix. A value is a URL, or `{test, release}` for one that moves when the release is out;
`{version}`, `{minor}` and `{branch}` are filled in.

### Template variables

Check parameters can use `{version}`, `{minor}`, `{branch}`, `{rc}`, `{tracker_issue}`,
`{validation_issue}`, `{release_notes_issue}`, `{google_colab_issue}`, `{milestone}` and
the corresponding `{tracker_issue_url}`, `{validation_issue_url}`,
`{release_notes_issue_url}` and `{google_colab_issue_url}` values. The issue and milestone
values come from the release file or discovery. `{triton_version}` is `versions.triton`. Any
other `{name}` is an error.

## releases/&lt;version&gt;.yml

```yaml
release: "2.16.0"            # matches the file name; the only required field
dates: {branch_cut: 2026-11-30, final_rc: 2026-12-07, ga: 2026-12-17}   # planned, or null
versions: {triton: "3.9.0", torchvision: "0.30.0", torchaudio: null}    # what ships (below)
remove: []                   # shared step ids to drop
override: {}                 # step id -> fields to replace (null drops a field)
add: []                      # complete steps for this release only
# Optional, only to override what is derived or discovered:
# type: minor                # derived: X.Y.0 is minor, X.Y.Z is patch
# branch: release/2.16       # derived: release/X.Y
# links: {milestone: "2.16.0", tracker_issue: 123456, validation_issue: 123457, release_notes_issue: 481}
```

The resolved config applies the file to `steps.yml` in this order: `remove`, then
`override`, then `add`. An override cannot change `id` or `phase`. The result is
validated as a whole, so removing a step another step depends on is an error.

### What is found on GitHub, and what is configured

A release file does not name the release's GitHub objects. The `discovery` block in
`steps.yml` finds them:

| Object | Rule |
| --- | --- |
| Milestone | the milestone in `pytorch/pytorch` titled exactly with the version, e.g. `2.16.0` |
| Tracker issue | an issue with the `release tracker` label titled `[v2.16.0] Release Tracker` (a dot after the `v` is accepted) |
| Validation issue | for a minor release, `Release 2.16 validations ...` or `Release 2.16.0 validations ...`; for a patch release, `Release 2.15.1 validations ...` |
| Release notes issue | an issue in `meta-pytorch/torch-release-notes` with the `release-notes-review` label whose title names the version, e.g. `[2.16.0] Release notes review`; if no title does, one whose description does (`match_body`). The version must not be part of a longer one |

The collector finds them for its own checks, and HUD finds them again when it draws a
release, from the same rules. If several issues match, the newest wins. If none matches, the link is empty and the steps
that need it show as to do, which is also how "tracker issue created" is observed. A
patch release does not pick up its minor release's validation issue. The rules were
checked against 2.9.0, 2.9.1, 2.12.1, 2.14.0, 2.14.1 and 2.15.0 and against 2.16.0, whose
milestone exists and whose tracker does not yet.

The planned **dates** are the one thing GitHub does not have: milestones carry no due
date. Actual dates come from the history of the branch and the tags. A link set in the
release file is used as is, for the case where a rule picks the wrong object.
For URL checks, a plain string such as `milestone: "2.16.0"` fills `{milestone}`
literally. Use a numeric override for a GitHub milestone URL that requires an ID.

### Versions

`versions` records what ships with the release besides pytorch itself:

```yaml
versions:
  triton: "3.9.0"        # required when `versions` is set
  torchvision: "0.29.2"  # a version, or null (or left out) when the release does not ship it
  torchaudio: "2.11.1"
```

The three versions are not derived from the pytorch version, and a release may ship
without torchvision or torchaudio, so they are written down. `versions` itself is
optional: a release whose versions are not decided yet leaves it out, and the resolved
config then has `null` for all three. Only these three names are allowed, and a version
is `X.Y.Z`. The resolved config and the release API carry them as `versions`. No step
uses them yet.

## Changing the process

The steps are expected to change from release to release, and to shrink as steps are
automated. Change `steps.yml` in a pull request when the change should apply to every
future release, and a release file when it applies to one.
