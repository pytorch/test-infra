# Repos GreenLight serves (`.github/greenlight/config.yml`)

Each repo GreenLight serves holds its own config at `.github/greenlight/config.yml` on its default
branch. The directory also holds the repo's GreenLight review policy file. The modules involved are
listed under "Modules" below.

Every repo's review policy is `.github/greenlight/SKILL.md` on its default branch. The reviewer
workflow reads it from a trusted sparse checkout of the reviewed repo's `main` and stages it at
`.claude/skills/greenlight-review/SKILL.md` before the model runs
(`.claude/hooks/greenlight/stage-policy.py stage`), so a PR cannot change the policy it is reviewed
under. A PR that touches `.github/greenlight/` (the path itself or anything under it, on either side
of a rename or copy) is declined with a `not_trivial` NO_LAND before the policy is staged, and no
model runs.

The staged policy must be a regular, non-empty UTF-8 file inside the checkout, with no symlink on
its path (`.github`, `.github/greenlight` or the file itself), and must pass the reason-bullet
contract `stage-policy.py check-policy` enforces: exactly one line-initial `- LAND:` bullet, offering
only `clean`, and exactly one line-initial `- NO_LAND:` bullet whose backticked codes, at least one,
are all codes other than `clean` in `.claude/hooks/greenlight/verdict-schema.json`'s reason enum (a
bullet's wrapped continuation lines count as part of it). A missing or invalid policy:

- on `pytorch/pytorch` fails the review job, so the run records a `FAILED` marker rather than a
  verdict: a bad merge to its `main` then stamps no NO_LAND on the PRs reviewed meanwhile.
- on any other repo has the review job write a canned `review_error` NO_LAND
  (`.claude/hooks/greenlight/no-policy-verdict.json`) instead of running the model, so a misconfigured
  repo fails closed and the record job dismisses any prior GreenLight approval.

The drift tests that parse the policy read it from `GREENLIGHT_SKILL_PATH` when set,
else from `.claude/skills/greenlight-review/SKILL.md`, and skip without one; their reason-bullet
check is the same `check-policy` code. The reusable action
`.github/actions/greenlight-config-check`, run by pytorch/pytorch's `greenlight-config-check`
workflow on changes to `.github/greenlight/`, runs them against the PR's policy, and test-infra's
`greenlight-tests.yml` runs them against pytorch/pytorch main's policy. Each side checks against the
other's `main`, so the checks only bind in the direction that keeps live reviews working:

- Reason codes: the policy may offer only codes GreenLight accepts. A new code lands in test-infra
  first, then in the policy; a retired code leaves the policy first, then test-infra.
- Budget figures and the final-tier wording (`test_budget_reminder.py`): pytorch/pytorch's check
  enforces them, test-infra CI only warns. A budget change lands in test-infra first, then in the
  policy.

A PR checked before the other side's change reached `main` needs its check re-run.

A repo's own config decides whom GreenLight approves there, so its owners should protect the
directory with both a CODEOWNERS line for `/.github/greenlight/` and branch protection's "Require
review from Code Owners" on the default branch: a CODEOWNERS line alone only requests their review.
The same owners must own the CODEOWNERS file itself (`/CODEOWNERS`, `/.github/CODEOWNERS` or
`/docs/CODEOWNERS`, whichever the repo uses), or a PR that drops the `/.github/greenlight/` line
needs no owner review. GreenLight itself must never be a code owner of either.

```yaml
status_comment: greenlight    # drci | greenlight
safety: gate                  # pytorchbot | gate
eligibility: merge_rules      # merge_rules | write_permission
mode: shadow                  # shadow | active | off
# minimum_role: maintain      # write | maintain; optional, only with eligibility: write_permission
# change_source: clickhouse   # github | clickhouse; optional, github when absent
# full_tick_minutes: 240      # 60 to 1440; optional, only with change_source: clickhouse
```

- `status_comment`: `drci` leaves the status to Dr. CI's comment (and pokes Dr. CI after each
  row); `greenlight` has GreenLight post its own comment. Shadow rows get no GreenLight comment on
  any repo.
- `safety`: `pytorchbot` relies on pytorchbot's trymerge reading the ledger at land time
  (`greenlight_guard.py`); `gate` is for repos without pytorchbot: a required workflow and the
  scan's approval-backing check keep GreenLight's approval to the commit it reviewed
  ([GATE.md](GATE.md), which also holds the onboarding steps).
- `eligibility`: whose PRs carry authority. `merge_rules` reads the repo's own
  `.github/merge_rules.yaml`; a missing or broken file fails that repo's scan, never falling back
  to anything else. `write_permission` counts every User account with push access to the repo
  (`writers.py`); a listing with none fails that repo's scan. Both are described in
  [TRUSTED_AUTHORS.md](TRUSTED_AUTHORS.md).
- `mode`: see "Modes" below.
- `minimum_role`: optional, for `eligibility: write_permission` only. `write` (the default when the
  key is absent) counts push access; `maintain` counts only the maintain and admin roles.
- `change_source`: optional. `github` (the default) lists PRs from GitHub on every tick: in full
  every 15 minutes, the recently updated ones in between. `clickhouse` lists the ticks in between
  from HUD's ClickHouse webhook tables instead (`change_feed.py`), and lists in full from GitHub
  only every `full_tick_minutes`; whenever the feed is stale, unreachable or has no rows for the
  repo, that tick lists from GitHub as `github` would. The scan's ClickHouse user then needs
  `SELECT` on `default.pull_request`, `default.pull_request_review`,
  `default.pull_request_review_comment` and `default.issue_comment`, and the repo needs pytorchbot's
  webhooks, which feed those tables.
- `full_tick_minutes`: optional, for `change_source: clickhouse` only: an integer from 60 to 1440,
  240 when absent.

The file names no repo: it belongs to the repo it sits in. Every value but `full_tick_minutes` (an
integer) is read as a string: a bare `off` is the mode `off`, not a YAML boolean. `greenlight check-config PATH --repo OWNER/NAME`
validates a file offline as the scan would read it, printing every problem and exiting non-zero on
any.

## Outcomes

Every problem is logged and reported by the scan.

| The file | Any other repo | `pytorch/pytorch` |
| --- | --- | --- |
| absent (a 404) | not configured: no work | served under the built-in entry, no problem |
| valid | served | served under the built-in entry with the file's `mode`, `change_source` and `full_tick_minutes` |
| valid with an unknown key | safety-only | served (the key is ignored) |
| invalid | refused: no work | safety-only under the built-in entry |
| unreadable | the last settings read; with none, no work | the last settings read; with none, served under the built-in entry |
| rate limited | the scan stops | the scan stops |

- **invalid**: not valid YAML (any exception while parsing, deeply nested brackets included), an
  anchor or alias anywhere, a key given twice (including equivalent non-string keys such as `null`
  and `~`, or `16` and `0x10`) or an unhashable key, its top level not a mapping, over
  `CONFIG_MAX_BYTES` (8192 bytes), a directory, a non-file entry (such as a submodule or dangling
  symlink; GitHub's contents API resolves symlinks to regular repo files as `file`, while local
  `check-config` rejects any symlink), a non-base64 encoding, or any tag written in the file (`!!str`, `!!merge`, a `%TAG` handle,
  a verbatim `!<...>` tag): no valid config needs one. A bare `<<` is a plain, unknown key. For any repo but
  `pytorch/pytorch` also: a field missing or outside its values; `pytorchbot` outside
  `constants.PYTORCHBOT_GUARDED_REPOS`; `drci` outside `constants.DRCI_STATUS_COMMENT_REPOS`;
  `safety: gate` with `mode: active` outside `constants.GATE_ACTIVE_REPOS` (a test-infra change under
  GreenLight's code owners: [GATE.md](GATE.md)); `minimum_role` with
  any `eligibility` but `write_permission`; `change_source` outside its values; `full_tick_minutes`
  not an integer from 60 to 1440, or with any `change_source` but `clickhouse`. Only
  `minimum_role`, `change_source` and `full_tick_minutes` may be absent.
- **safety-only**: the repo gets its safety work by its known fields and nothing else. An unknown
  key makes a repo safety-only so a newer config never takes safety work away from an older pinned
  release, and an older release never serves a file it does not fully understand.
- **unreadable**: any read failure but a 404 or a rate limit (a GitHub 5xx, a network error or
  timeout, a 403). The scan then serves the settings of the repo's last read that was not
  unreadable, kept in the repo's scan memory, so a failed read neither stops a repo nor
  turns an `off` or `shadow` one `active`; the scan still fails after its work. With nothing kept (a
  cold start, a `--pr` recheck), `pytorch/pytorch` is served under the built-in entry, so a config
  failure never stops it, and any other repo gets no work.

## `pytorch/pytorch`

The primary repo is never refused. Its `status_comment`, `safety`, `eligibility` and `minimum_role`
are pinned to the built-in entry (`drci`, `pytorchbot`, `merge_rules`, `write`, mode `active`): a
different or missing value is logged and ignored (an absent `minimum_role` is not reported), so a
config edit cannot widen whom GreenLight approves there. Unknown keys on it are logged and ignored
too; only its `mode`, `change_source` and `full_tick_minutes` come from the file. An invalid
`change_source` or `full_tick_minutes` there is logged and ignored, leaving that key at its default,
so a typo costs GitHub requests but never stops reviews. Its file spells out
the built-in values with mode `active`, and `greenlight check-config` reports every value it pins
or ignores as a problem, so a CI check running it can keep the file truthful.

When its file is invalid, or its `mode` is missing or invalid, `pytorch/pytorch` is
safety-only: the revert guard and the ineligible revoke run under the built-in entry, nothing is
dispatched, and the scan fails every tick until the file is fixed. A broken attempt to
turn it off therefore stops its dispatches rather than keeping them going. With no file at all it
is served under the built-in entry.

## Dr. CI as the status surface (`status_comment: drci`)

Dr. CI renders a repo's GreenLight section only when the repo is in torchci's `GREENLIGHT_REPOS`
(`torchci/lib/greenlight/greenlightConfig.ts`), which must equal
`constants.DRCI_STATUS_COMMENT_REPOS`. It reads the section from the ledger in one ClickHouse
query per sweep.

- `pytorch/pytorch` (`GREENLIGHT_PRIMARY_REPO`, equal to `constants.TARGET_REPO`) also gets the
  eligibility lines ("waiting", too big, `merge_rules.yaml`), which Dr. CI checks over the GitHub
  API against `pytorch/pytorch`'s merge rules.
- Every other `drci` repo gets only its recorded non-shadow rows: an outdated verdict stays marked
  outdated, and a PR with no row or only shadow rows gets no section. Dr. CI sends no GitHub request
  for GreenLight on these repos.

To make a repo `drci`, in this order:

1. A test-infra PR adds it to `constants.DRCI_STATUS_COMMENT_REPOS` and `GREENLIGHT_REPOS` (and to
   Dr. CI's own repo list and sweep, `isDrCIEnabled` and `update-drci-comments.yml`, if missing).
2. A pinned `greenlight-scan` release includes that PR.
3. The repo's `.github/greenlight/config.yml` sets `status_comment: drci`, while it is still in
   shadow.

## Policy replay for a repo's policy changes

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
the PR's author has write, maintain or admin on the repo (read with PyTorchBot, which must be installed
on it). The replay then needs the GreenLight App installed on the repo to comment there.
Other PRs, fork PRs from non-writers among them, are skipped with a notice. The replay workflow
itself only runs from `main`, re-checks the repo, the PR and the policy change (not the author, so a
test-infra writer can start one by hand, below), and runs the repo's config check on the PR's files
before any replay. The replay of the PR's current head cancels older heads' runs unless one of them already
compares the same `SKILL.md` change, and a push that changes neither the PR's `SKILL.md` nor `main`'s since
the GreenLight App's last comparison replays nothing.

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
from the commit trailers pytorchmergebot writes. A repo with no recorded decisions gets a "no recorded
GreenLight decisions" comment; one whose PRs land otherwise fails the export's trailer check and gets
a "could not start" comment, before any replay runs.

## Live checks

Before any work on the scan, and before recording a `LAND` or `NO_LAND` in `verdict` (after a
`NO_LAND` has already dismissed prior approvals), GreenLight checks what GitHub reports for the repo
(`GET /repos/{repo}`): the name must match the canonical `full_name` exactly, the repo must be
public, and its default branch must be `main`, the base every repo's rule judges PRs against
(`merge_authz.accepts_base_for`: on a `gate` repo, `main` or a GitHub-native stack on it). A repo failing one gets no work on that scan and no row from `verdict`, and the command
fails.

## Reviewing a repo's PRs

The reviewer workflow (`greenlight-pr-review.yml`) takes an optional `repo` input, the repository
to review as `owner/name`; empty means `pytorch/pytorch`, and the scan sends it only for other repos
(`dispatch.py`). Its concurrency group stays `greenlight-pr-review-<pr>` for `pytorch/pytorch` and is
`greenlight-pr-review-<repo>:<pr>` for any other repo.

Each of its three jobs first runs `greenlight target` (`workflow_target.py`) on the dispatch's `repo`,
`pr_number` and `head_sha`, before it mints any token or checks the PR out, and from then on uses only
that step's outputs:

- `--strict` (`announce_start`, the review job, and the record job when neither of them exported a
  repo): the inputs' shapes (the repo `pytorch/<name>`, the PR number a positive decimal integer, the
  head SHA 40 hex characters, lowercased), then, for any repo but `pytorch/pytorch`, with the job's
  read-only `GITHUB_TOKEN`, the live checks (above) and a readable, served config whose `mode` is not
  `off`. `pytorch/pytorch` makes no read.
- `--offline` (the record job once the review job, or failing that `announce_start`, exported its
  repo): the same shapes, the repo required to equal the one that job exported, and its `drci_poke`
  re-checked, with no read at all, so neither a transient GitHub failure nor the repo going `off` since
  the review started blocks the terminal row or a NO_LAND's dismissal.

`announce_start` and the record job mint GreenLight's App token, from the one App key, scoped to the
validated repo alone. The review job checks the PR out into `./pytorch` for `pytorch/pytorch` and
`./target` for any other repo, and takes `.claude/skills` and `.github/greenlight` from the sparse
checkout of the reviewed repo's `main` that the review policy is staged from (above). Before the
model, in this order, it writes a canned NO_LAND and skips the model for an oversized diff
(`scope_too_large`, [README.md](README.md#reviewer-checkout-sanitizing)), a diff touching
`.github/greenlight/` (`not_trivial`), and, on any repo but `pytorch/pytorch`, a missing or invalid
policy (`review_error`; on `pytorch/pytorch` it fails the review job instead, above). The record job
records and dismisses on a canned NO_LAND as on any other.

## Where the config is read

Always from the repo's default branch through the contents API, never from a PR head.

- **Scan**: on every scan, with the scan's token, so a mode change acts on the next tick. The last
  settings read are kept only for an unreadable read to serve. `review --repo` naming a repo with no
  file fails the scan.
- **Verdict** (the record job): at record time, with the job's token, through the patient client the
  eligibility check uses (it rides out a short rate limit). A `LAND` or `NO_LAND` on a
  repo with no usable settings (no file outside `pytorch/pytorch`, an invalid file, any read
  failure but a 404) fails with no row; a `NO_LAND` still dismisses GreenLight's approval first.
  An invalid `pytorch/pytorch` file makes the verdict shadow, as safety-only repos do.
- **Markers** (`CANCELLED`, `FAILED`, `AI_REVIEW_STARTED`) never fail closed on the read: on any
  failure, a missing token included, `pytorch/pytorch` falls back to its built-in entry, served,
  and any other repo's marker is shadow.

## Which repos the scheduled scan serves

The `greenlight-scan` Lambda serves every repo it discovers, all through the same planner/worker
path (`lambda_handler.py`); no repo has its own path or priority. Discovery (`discovery.py`) lists
the GitHub App installation's repos, skips private, archived and disabled ones, and reads each
one's config as above, keeping the repos it gives work to: a valid file (served or safety-only), an
invalid one (so its scan fails, and is reported, every tick), `pytorch/pytorch` with no file (its
built-in entry), and a repo it kept before whose read is now unreadable. Its answer is cached for
`PYTORCH_GREENLIGHT_DISCOVERY_TTL_SECONDS` (600 s), so a new or removed file takes effect within
that time; a mode change in a discovered repo still acts on the next tick, since the repo's own
scan reads its file every tick (conditionally on the last ETag, which costs no quota when
unchanged).

Each tick the planner invokes one worker per discovered repo that holds no live lease, at most
`PYTORCH_GREENLIGHT_MAX_WORKERS` (8) at once, least recently started first, so every repo is reached
however many there are. A worker takes its repo's lease for longer than the function timeout, so
one repo never has two scans at once, and its failure or slowness touches no other repo. A rate
limit any worker hits stops every repo's GitHub requests until it resets.

## Modes

- **active**: the scan reviews eligible PRs and the verdict carries authority.
- **shadow**: the scan reviews the same PRs, but every dispatch and marker row is shadow, and the
  verdict is shadow whatever the eligibility check says: no approval, any prior GreenLight approval
  dismissed, nothing Dr. CI or the land gate reads, no GreenLight comment. Existing approvals stay
  until a PR is re-reviewed; draining them is `off`'s job. On a `gate` repo the approval-backing check
  also keeps running on the PRs with a ledger row ([GATE.md](GATE.md)). A safety-only repo makes the
  verdict shadow too.
- **off**: the scan dispatches nothing and drains (`drain.py`), below.

### Switching from shadow to active

Nothing is re-reviewed at the switch. A PR whose latest verdict is a shadow one at an unchanged
fingerprint stays decided, and gets an authoritative review once it changes (a push or a human
comment), as any PR does.

### Draining a repo (`off`)

The drain does not trust the ledger, since an approval can exist with no row. Each tick it lists
every open PR (drafts and every author included) and works through a queue: the PRs that had a
ledger row when the pass started (falling back to open-PR order if the ledger read fails), then
every open PR by number, so a PR opened or recorded during the pass is still reached. It reads
GreenLight's reviews on at most `DRAIN_PRS_PER_TICK` (100) of them and dismisses every live
approval, recording each visited queue entry so the next tick resumes without skipping
lower-numbered PRs that appear mid-pass; a pass ends when every queue entry has been visited once. A PR found clean is skipped
for the rest of the pass while its `updated_at` is unchanged, and is remembered as clean only once
that `updated_at` is two minutes old (`FINGERPRINT_QUIET`).

The drain logs `drain complete` only after a whole pass that found no live approval, failed on no
PR, and started once no `greenlight-pr-review.yml` run created before the scan first saw the repo
off was still queued, waiting, pending, requested or in progress. Runs do not say which repo they
review, so every older unfinished run counts. Until then each tick logs
`pass N, checked K, dismissed M, not complete: <why>`. A cold start (no usable scan memory: none
saved, unreadable, or saved over an hour ago) moves the off time later, which only delays completion. Once the drain is complete no new pass
starts while the repo stays off: each later tick logs that it is complete and reads nothing.

To stop serving a non-primary repo: set its `mode` to `off`, wait for `drain complete` in the
scan's log, then remove the file (removing the file first leaves any approval GreenLight already
holds there in place). For `pytorch/pytorch`, keep `mode: off` in `.github/greenlight/config.yml`
instead: removing the file returns `pytorch/pytorch` to the built-in active entry.

## Change detection (`change_source`)

A repo whose config sets `change_source: clickhouse` runs its full GitHub listing every
`full_tick_minutes` (240 by default) instead of every 15 minutes, and its fast ticks read HUD's ClickHouse webhook
tables (`change_feed.py`) instead of GitHub: the open PRs updated since the review window's edge or
labelled `Reverted`, those with a review, inline review comment or conversation comment since that
edge, those whose recorded review is in flight or retry-eligible, and those that ever recorded a
`REVERTED` row, each taken from its newest webhook row. Such a fast tick also lists the idle
unfinished and recorded-reverted PRs a GitHub fast tick leaves to the next full tick. A PR in a
GitHub-native stack whose row's `stack.base.ref` is `main` is accepted on its base from the feed. A
PR whose base the feed cannot judge (neither `main`, a ghstack head nor such a stack: a stack on
another trunk, or a row without `stack`) has its base read from GitHub; an accepted base is kept until its head, base or head branch changes, or
the next full tick, and a refused one is read again every tick (a stale refusal would dismiss a
valid approval). A read that fails drops the PR from that tick and fails the scan. When any of the four
webhook tables is stale (no row for 10 minutes for PRs, 15 for conversation comments, 60 for reviews
and inline comments), a query fails or times out, or the repo has no webhook rows at all, the tick
lists from GitHub as a `github` repo would, in full when 15 minutes have passed since the last full
tick. Each feed tick also lists GitHub's open `Reverted` PRs, as a GitHub fast tick does, and takes
their labels, so a label whose webhook never reached the feed still reaches the revert guard on that
tick. A `Reverted` label from the feed is confirmed on the live PR before the revert guard acts on it.
The feed misses what its tables never hold: a deleted conversation comment whose webhook
keeps its old `updated_at`, a PR whose close never reached them (it keeps reading as open), and a PR
with no `pull_request` webhook row; the next full tick finds them.

## Caches and the TTL trade-off

The scan keeps, between scans (in the `greenlight-scan` Lambda's DynamoDB state table, or in one
`--loop` daemon's process), each repo's
eligibility source, one cache per repo, `eligibility` and `minimum_role`, kept for
`PYTORCH_GREENLIGHT_MERGE_RULES_TTL_SECONDS` (600 s). A transient failure (a GitHub 5xx, a network
error or timeout) serves the last eligibility snapshot for at most three TTLs; a broken or missing
source, or a rate limit, fails the repo's scan at once. `--pr` rechecks share the caches but never
the tick memory. A `gate` repo's approval-backing check keeps its own part of the repo's stored memory
(`backing_memory.py`: what each PR was last read at, when each was last tried, the sweep and the waiting
PRs); its rules are read on every scan, never cached.

So a change to `merge_rules.yaml`, or to who holds a write_permission repo's minimum role, reaches
the scan within the TTL rather than on the next tick. The record job's eligibility check reads the
rules, or the author's permission, live, so no new approval follows a removal. The ineligible revoke
reaches only listed PRs, and the listing keeps cohort authors only, so an author who leaves the
cohort keeps an approval already given until it is dismissed by hand.

## Modules

- `repo_config.py`: reads and judges a repo's config file (`Settings`), for the scan, the verdict,
  the markers and `check-config`.
- `repo_scan.py`: one repo's scan: its settings, the live checks, its eligibility cache, a gate
  repo's approval-backing check, then a review or a drain.
- `pr_listing.py`: which listing a tick runs (full, fast from GitHub, or the change feed) and the
  listings themselves; `pr_bases.py`: each listed PR's base (accepted, proven on a gate repo, or read
  live); `change_feed.py`: the ClickHouse change feed.
- `review.py`: the scan's safety work (listing, state read, revert guard, ineligible revoke), with
  `review_support.py` (its Dr. CI poke pool and LAND-tier stop);
  `review_finish.py`: its optional work (fingerprint fan-out, dispatch, label pass, refusals) and
  its error aggregation; `scan_pipeline.py`: a capped listing scan's per-PR pipeline (eligibility
  checks feeding the fingerprint pool, one dispatch thread dispatching as decisions come).
- `drain.py`: the `off` drain; `drain_pass.py`: one pass of it, its stored form and the stored-form
  helpers; `scan_memory.py` keeps its progress between ticks.
- `snapshot_cache.py`: the TTL cache each repo's eligibility source is read through.
- `lambda_handler.py`: the scheduled planner and the per-repo worker, its lease and soft deadline
  sized from the invocation's remaining time; `lambda_state.py` saves and seeds its scan memory and
  eligibility snapshot; `discovery.py` finds the
  configured repos; `scan_store.py` keeps the leases, the rate-limit latch, the native-stack lookup's
  sticky fallback, the discovery answer and each repo's scan memory and eligibility snapshot in
  DynamoDB; `quota.py` gates every GitHub request on the shared rate-limit latch.
- `stack_lookup.py`: a live PR's native-stack trunk when GitHub's single-PR payload lacks `stack`
  (GraphQL, then the pulls listing by head branch, sticky for 3 hours).
- `writers.py`: `write_permission` eligibility: the holders of the repo's minimum role as one rule
  for the scan, and one author's role for the verdict.
- `author_eligibility.py`: the verdict's live eligibility check (`has_eligible_author`), from either
  source.
- The gate ([GATE.md](GATE.md)): `approvals.py`, GreenLight's review logic (live approvals, the
  gate's predicate, the review reader, dismissals); `gate_check.py`, `greenlight gate-check`, the poll
  the gate workflow runs; `gate_rules.py`, whether a gate repo's branch rules enforce the gate;
  `land_approval.py`, the record job's approval (pinned, and on a gate repo re-read and re-given after a push) and its gate
  check; `approval_backing.py`, a gate repo's scan check that dismisses every live approval neither the
  ledger backs nor the gate holds on; `backing_judge.py`, its rules for one approval; `backing_reads.py`,
  its reads in one scan; `backing_memory.py`, what it keeps between scans.
