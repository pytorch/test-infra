# GreenLight's gate (`safety: gate`)

How GreenLight keeps its approval from counting for a commit it did not review, on a repo merged
through GitHub's own required approvals instead of pytorchbot. `safety` is set in each repo's own
`.github/greenlight/config.yml` ([REPOS.md](REPOS.md)); `pytorch/pytorch` keeps `pytorchbot`, whose
trymerge reads the ledger at land time.

GitHub counts an approval given on an older commit: unless the repo dismisses stale approvals, an
approval stays after a push. In pytorch/test-infra (1 approval required, stale dismissal off), 17 of
100 merged PRs sampled on 2026-11-17 merged with every approval on a commit older than the merged
head. Two parts close that gap for GreenLight's approval: a required workflow, the **gate**, that
holds a PR while GreenLight's approval is on a commit other than the head, and GreenLight's own checks
that keep its approval to the commit it reviewed.

**The contract, after a push to a PR GreenLight approved**: the gate holds until GreenLight's review
of the new head ends. A `LAND` replaces the approval with one on the new head, a `NO_LAND` withdraws
it, and either way the gate then passes. When that review fails, or GreenLight never reviews the new
head, the old approval stays, the gate fails at its timeout, and the land stays blocked. A PR with no
GreenLight approval passes at once, even while a first review runs: there is no stamp to keep or
withdraw, and it still needs an approval under the repo's own rules.

## The gate

**What it decides** (`approvals.gate_decision`): it **holds** while any live GreenLight review (state
`APPROVED`, from `pytorchgreenlight[bot]` exactly, user type `Bot`) is on a commit other than the
PR's head; otherwise it **passes**. It holds on any live approval on another commit, not only
GreenLight's latest review, since GitHub documents that a dismissal turns a review into a comment and
does not say how its count treats the approval before it. It also **passes** when reviewers with write
access, other than GreenLight, approved the head itself (each one's latest non-comment review is an
approval on the head, `approvals.head_approvers`) at least as many times as the branch's `pull_request`
rules require (`gate_rules.read_required_approvals`, at least 1): GreenLight's older stamp then decides
nothing, since those approvals alone satisfy the merge rule. It reads GitHub only (the reviews, the
branch's rules and each such reviewer's permission, `writers.holds_write`), never the ledger, so it runs
with the run's `GITHUB_TOKEN` alone, fork PRs included. It does not look at the PR's base: a base change
on the same head is the backing check's and the record job's to catch (below).

| GreenLight stamp | Writers approved the head as often as required | Gate |
| --- | --- | --- |
| none | either | passes |
| on the head | either | passes |
| on an older commit | no | holds |
| on an older commit | yes | passes |

**How it runs** (`greenlight gate-check`, `gate_check.py`): it reads the PR and every page of its
reviews with conditional requests (an unchanged page answers 304, which costs no rate-limit request)
and checks at once, then after 60, 120 and 240 seconds and every 300 seconds after. Any error counts as
holding. It passes as soon as no live GreenLight approval on another commit remains (GreenLight
dismissed it, or approved the head), or as soon as writers approved the head as often as the branch's
rules require. When the PR's head has stayed on another commit for 5 minutes, or
the PR is closed on two reads 60 seconds apart, the run exits failing: its commit no longer decides a
merge, and the run for the new head does. After `--timeout-minutes` (default 300, at most 340) it
fails, naming the approval that still stands. A ruleset workflow never runs on a review, so an approval
given while the run polls counts at its next check, and one given after the run failed needs the run
re-run by hand.

**The workflow** (`.github/workflows/greenlight-gate.yml`): one job, `gate`, named `greenlight-gate`
(`constants.GATE_CHECK_NAME`: the scan looks the gate up by that check-run name, below), with no `if`,
no `continue-on-error` and no concurrency group (a cancelled run would leave the required workflow
without a result). It checks that the workflow defining it is
`pytorch/test-infra/.github/workflows/greenlight-gate.yml` at a 40-hex commit (`job.workflow_*`, which
it logs), checks out `greenlight/` from that commit, installs Python 3.13 and uv from pinned actions
with no cache, and runs `gate-check` with the run's `GITHUB_TOKEN` (`contents: read`,
`pull-requests: read`). Every file it runs is code-owned: the workflow and `/greenlight/`
(`CODEOWNERS`). `tests/test_gate_workflow.py` keeps these properties. In test-infra it also runs on
every PR as an ordinary workflow that nothing requires.

## The trigger

**An organization ruleset "Require workflows to pass before merging"** requires the gate: source
repository `pytorch/test-infra`, path `.github/workflows/greenlight-gate.yml`, pinned to a commit SHA
(no branch), targeting the gate repos' default branch. Only an org owner creates or changes it, and a
PR cannot change the pinned workflow, so a test-infra merge alone does not change any repo's gate.

How a ruleset workflow behaves (GitHub docs):

- It runs on `opened`, `synchronize` and `reopened` only, never on a review. A PR open when the
  ruleset is created, or when its pin moves, and a PR retargeted to the default branch, has no run
  until a push, an update of its branch, or a close and reopen.
- It does not run on events a `GITHUB_TOKEN` triggers: a PR such automation pushes stays blocked; push
  it with an App or user token instead.
- It blocks direct pushes to the branches it targets, except by its bypass actors.
- A first-time contributor's fork run waits for a maintainer's approval; a PR with a merge conflict
  has no `pull_request` run until the conflict is resolved.
- In test-infra the same file also runs as an ordinary workflow on every PR; the ruleset counts only
  its own run.

**Rejected alternatives:**

- **GitHub's native stale-review dismissal** (`dismiss_stale_reviews_on_push`): it withdraws every
  approval on a push, human ones included, which repos such as pytorch/test-infra keep off on purpose.
- **A caller workflow with a required status check**, through `pull_request_target` (its check does
  land on the PR head) or a `pull_request` caller pinned by SHA. Any person or integration with write
  access can set any status check, and a writer can post a passing check run of the gate's name from a
  workflow on another branch; code owners on `.github/workflows/` stop such a workflow from merging,
  not from running. Writers are the cohort GreenLight serves.
- **A check run GreenLight's App posts**: GreenLight would have to see and answer every push of every
  PR, those it never reviews included, with `checks: write`, and every merge in the repo would depend
  on GreenLight being up. It stays the fallback should org rulesets not fit a repo.

## GreenLight's side

On every repo, `pytorch/pytorch` included (`land_approval.py`, called from `verdict`):

1. The approval is pinned to the reviewed commit (`commit_id`).
2. On a gate repo, the record job gets the base the review diffed against (`verdict --base-ref`, from
   the review job's diff step) and, for an authoritative `LAND`, reads the PR once more right before
   recording: a missing `--base-ref`, or a live base different from it (the review saw another diff),
   fails the job before any row or comment, so no row is uploaded and the scan reviews the PR again.
   Right after approving, it reads the PR again. When its base is no longer the reviewed base, its
   stack no longer ends on `main` (`merge_authz.accepts_base_for`), or `main` is no longer the repo's
   default branch, it dismisses the review it just created and, on a refused base, every other live
   GreenLight approval. When its head moved, it dismisses the review it just created; the older
   approvals stay, for the new head's gate to hold on and its own review to resolve. When that read
   fails, it dismisses the review it just created and fails. When posting the approval fails, it reads
   the PR and, on a base the rule refuses, dismisses every live GreenLight approval (otherwise none: an
   approval the failed post may have applied is the backing check's to dismiss), then fails, so a
   failed record job leaves an older approval standing and the gate holding. A `LAND` whose approval
   the re-read withdrew sets no `GL/*` label.
3. On a `pytorchbot` repo it keeps an existing approval whenever GreenLight's latest review (the one
   pytorchbot's trymerge reads) is an approval, on whatever commit, and posts nothing: a `LAND` after a
   push leaves the old approval standing, as trymerge's land guard checks the ledger's head, not the
   review's. Otherwise it approves, pinned, dismissing nothing, and does not read the PR again: that
   same guard lands a PR GreenLight alone authorizes only on a `LAND` for the exact head it lands, so a
   head that moved meanwhile gains nothing from the approval, and a failed read could only cost the PR
   its `LAND`. A failed approval just fails the job. On a gate repo it always approves again, first, and
   dismisses the live GreenLight approvals older than the new one only once the re-read confirms it
   stands on the head (a newer record job's approval stays): the new approval is newer than a
   re-review's in-flight ledger rows, so the backing check waits for its `LAND` instead of withdrawing
   an older approval.
4. A `NO_LAND`, or a `LAND` passed `--shadow`, dismisses every live GreenLight approval, those on older
   commits included.

**When the gate fails for everyone**, what it blocks depends on what broke. A broken workflow (a bad
action pin, a checkout or install that fails, a GitHub Actions outage) fails every run before
`gate-check` decides anything, so it blocks every PR on `main`, writer approvals included, until the
workflow's pin is fixed in the ruleset or Actions recover. A stalled or failing GreenLight with a
healthy gate blocks only the PRs that carry a GreenLight stamp on an older commit, until writers approve
the head as often as the rules require; a run that already timed out needs a re-run by hand after
that. A possible later improvement: GreenLight stops stamping new PRs on a repo while its gate runs keep
failing.

**Noise on a gate repo.** Every push that gets a new `LAND` costs a new approval and a dismissal of the
old one: the gate holds on any GreenLight approval on an older commit, so the stamp must leave it. A
re-review of an unchanged head costs the same, for the backing check's sake (item 3). A `pytorchbot`
repo posts nothing while GreenLight's latest counted review is an approval. A later option to cut this:
post the new approval without dismissing the older one, with the gate deciding on GreenLight's latest
review instead of on every live approval (one event a push; it needs a write-access check that GitHub
stops counting a reviewer's older approval once a newer review exists), possibly with the ruleset's
`require_last_push_approval`, which requires an approval of the latest push from someone other than its
pusher, so on a repo requiring one approval a lone approval given before a push no longer merges it.

## Gate repos

**The rules check** (`gate_rules.py`). The gate counts as enforced when the repo's default branch
(`main`) shows all of, through the rules API and the branches API:

- a `workflows` rule naming repository `pytorch/test-infra` (id 353143803), path
  `.github/workflows/greenlight-gate.yml`, a 40-hex `sha`, and no other `ref`;
- a `pull_request` rule requiring at least 1 approval;
- no `pull_request` rule restricting who can dismiss reviews: GreenLight must be able to withdraw its
  approval;
- no merge queue;
- no classic branch protection (`protection.enabled` false): rulesets alone, so the check sees every
  rule, a classic dismissal restriction included.

The rules API does not show a ruleset's bypass actors to GreenLight's token, so the check cannot see
them: onboarding checks them by hand (below).

The record job runs the check before its eligibility check, for a `LAND` that would carry authority,
and approves only as `pytorchgreenlight[bot]`, the account the gate watches; when the gate is not
enforced, or the job runs as another App, the verdict is recorded in shadow, and a failed read fails
the command. The scan reads the rules on every run of a gate repo and logs the answer (enforced, or the
problems): an `active` gate repo whose gate is not enforced, or whose read failed, gets only its safety
work that run (its error), so nothing new is dispatched.

**The approval-backing check** (`approval_backing.py`, `backing_judge.py`, `backing_reads.py`), safety
work the scan runs before the review for every gate repo that is not `off`. For each live GreenLight
approval, in order:

1. The gate is not enforced: it is dismissed.
2. Its base is not `main` and its GitHub-native stack does not end on `main` (the gate stack lookup,
   `NativeStackResolver.gate`): it is dismissed (no gate guards another base). A lookup that cannot tell
   leaves it waiting.
3. It is on a commit other than the head: it is **held**, left standing for the gate to hold on, until
   the head's own review approves again or withdraws it. It is dismissed only when a `greenlight-gate`
   check run on the PR's current head has completed with success: that run passed without seeing it,
   so it was posted after the gate's check (the push race below). A PR with a held approval is read
   again on every scan, so the scan sees the gate's run complete. The scan reads
   `GET /repos/{repo}/commits/{head}/check-runs` for that name, every run of it, at most once per head
   per scan; a gate repo is public, so its installation token needs no `checks` permission. A forged
   passing check run of that name only makes the scan dismiss, never keep. A failed read, or rules it
   could not read, leaves the approval waiting for the next scan.
4. It is on the head and the PR's base differs from the base the check recorded for that approval when it
   first saw it live: it is dismissed. The fingerprint covers the base, so the same scan reviews the PR
   again. A recorded base is never overwritten while its approval is live, so a scan whose stack lookup
   fails leaves the change for the next one; an approval first seen after a retarget only has its base
   recorded, as does a fresh approval posted on the new base. The check reads no event log: a rewritten
   lower branch, or a retarget there and back between two of its reads, keeps the base name and goes
   unseen (accepted by Jean, 2026-12-17).
5. It is on the head: it stands only when the PR's latest non-shadow ledger row (the one pytorch's land
   guard would read) is a `LAND` for that head. One wait: an approval whose latest row is missing, an
   in-flight marker, a `LAND` for another head, or a `NO_LAND`, `CANCELLED` or `FAILED` older than the
   approval, is kept while the ledger holds no row more than 2 minutes newer than the approval (its own
   `LAND` row may not be ingested yet), for at most 30 minutes. A newer non-`LAND` row, or a `REVERTED`
   one, dismisses it at once.

Each dismissal follows a fresh read of the PR and a second judgement on its fresh head and base. On an
`active` repo, each scan lists every open PR (drafts and every author included) and reads GreenLight's
reviews on every PR with a non-shadow verdict or a review in flight whose state (updated time, head,
base, latest row, the rules' answer) changed since it last read it, on every other PR it read before
whose state changed (a push, a retarget, a new review), on the PRs left waiting, and on a slice of a
sweep that reads every open PR within each 15-minute window (a sweep that misses its window is the
repo's error). A `shadow` repo never gets an approval from GreenLight, so its scans read only the PRs
with a ledger row (every PR GreenLight ever approved has one) and run no sweep. What the check knows
between scans is kept in the repo's stored scan memory, an optional `backing` key of it, left out while
empty so other repos' stored memory is unchanged. A scan starts no review read `BACKING_DEADLINE` (120
s) after the check started, nor past the scan's eligibility cutoff (`ScanDeadline.authority_at`); the
changed and waiting PRs get the first half of that (the PRs with a ledger row and the waiting ones
before the others, and in each group the ones never tried first, then the one tried longest ago), then
the sweep's slice, then the rest, and a changed or waiting PR left unread is the repo's error (it is
read next scan). The memory is saved right after the check. When ClickHouse cannot be read, the check
still reads the changed PRs it remembers with a ledger row, dismisses what the rules, the base or a
passed gate check dismiss, leaves the rest for the next scan, and reports the error. It logs, each scan,
how many PRs it read and how long it took.

A listing scan from the CLI runs the check too, so it needs `BOT_LOGIN=pytorchgreenlight[bot]` for a
gate repo: with another login the check fails the scan (after the review ran). `--pr` runs no check.

**The scan's time budget**: the backing check runs before the review, under the scan's soft deadline
(`guards.ScanDeadline`, README "Deployment"), with the cutoffs above, so the review's safety work keeps
its share of the tick. A sweep slice it leaves carries over; a changed or waiting PR it leaves is the
error above.

**Base rule**: in a gate repo the repo's default branch must be `main`, and the PR's base must be `main`
or the PR must sit in a GitHub-native stack (`gh stack`) whose trunk is `main`, in the listing, the
scan's eligibility, the `--pr` gate, the record job and its re-read (`merge_authz.accepts_base_for`).
GitHub evaluates every PR of a native stack against its trunk's rules, so each PR's own gate runs as if
it targeted `main`, and merging PR k merges it with every PR below it: the top PR's gate holds the whole
merge while its stamp is stale. The listing proves a base from its own payload (`main`, or a `stack`
trunk of `main`); any other PR gets one live read before its eligibility is judged, catch-all authors
included, through the gate stack lookup (`NativeStackResolver.gate`: its own fallback state, never
shared with pytorch/pytorch's, and "not in a stack" only on a confirmed answer). ghstack PRs and classic
branch stacks are refused: ghstack has no landing path on a gate repo (`ghstack land` pushes to `main`,
which the ruleset blocks), and a classic upper PR's stamp would count when merging into the branch below,
where the gate never runs. A refused PR is reviewed in shadow and never approved.

**Re-review after a base change**: on a gate repo the fingerprint covers the PR's base branch
(`pr_hash`), so a retarget changes the eval hash and the next scan reviews the PR again; a fresh
`LAND` approves after the base change and counts. pytorch/pytorch's fingerprint is unchanged. A base
change that ends on the same branch name (a rewritten lower branch, or a retarget there and back between
two scans) keeps the hash and the kept base, so nothing in GreenLight sees it: those two cases are
accepted, not protected (Jean, 2026-12-17).
After a partial merge of a native stack GitHub rebases the PRs above, so each gets a new head and a new
review.

**When the review of a new head does not end in a verdict** (it failed for good, the PR became a draft,
its author left the cohort, a human decided it, a `Stale` label), the old approval stays held and the
gate fails at its timeout; a re-run holds again. To land such a PR without GreenLight, writers approve
the head as often as the repo's rules require and re-run the gate, which then passes; or a writer
dismisses GreenLight's old approval and re-runs the gate, after which the PR still needs an approval
under the repo's own rules.

**Windows the gate does not close**, each withdrawn by the record job's re-read or the backing check's
next scan:

- an approval posted just after the gate passed on a newer commit (the push race: GitHub's read of the
  PR lagged the push, or the approval was posted between the push and the record job's re-read); the
  check dismisses it once it sees the gate's passed run on the head, about a scan (2 minutes) later, and
  the gate does not run again for a review;
- a retarget on the same head (by hand, or GitHub's automatic retarget after the PR below merges): the
  gate does not look at the base, and its earlier passed run stays passed on that commit, so the old
  stamp can merge until the backing check dismisses it, about a scan later; a change that keeps the
  base name (a force-push to the lower branch, or a retarget there and back between two scans) is not
  seen at all, and neither is a retarget before the backing check first saw the approval (it records the
  base it first sees); the base in the fingerprint still has the scan review such a PR again, and its
  `LAND` replaces the approval or its `NO_LAND` withdraws it (accepted by Jean, 2026-12-17);
- a PR retargeted from `main` or a stack to a branch whose own rules accept one approval but do not
  require the gate, or a PR unstacked onto such a branch (GitHub keeps approvals on a retarget unless the
  branch dismisses stale ones); the backing check's rule 2 dismisses the stamp on its next read;
- an approval an old record job posts when re-run by hand after a newer `NO_LAND`, which waits on the
  ledger like any fresh approval before it is withdrawn;
- a gate passed by writers' approvals of the head while GreenLight's old approval still stands: if a
  writer's approval is then dismissed without a push, the old stamp counts again until the backing
  check, which sees the gate's passed run on the head, dismisses it about a scan later.

**A withdrawal is not undone.** An approval withdrawn while its `LAND` still stands (the ledger stalled
past 30 minutes, the gate found not enforced) is not given again while the PR's fingerprint is
unchanged. It comes back with a push or a comment by a merge-authorized login (a new review), and a
human approval merges the PR meanwhile. So never take the gate's ruleset through `evaluate` or
`disabled`: edit its pinned SHA in place.

## Evidence

Checked read-only on 2026-11-17:

- an approval on an older commit counts toward required approvals (above);
- a GitHub App cannot satisfy code-owner review: code owners are people or teams with write access;
- the org can use ruleset workflows (Enterprise Cloud) and has no organization ruleset yet;
- `GET /repos/{o}/{r}/branches/main` shows classic protection to a read token (`protection.enabled`:
  false on test-infra and pytorch, true on executorch and vision);
- GitHub's native "dismiss stale approvals" withdraws every approval, human ones included, on a push;
- an ordinary `pull_request` run of the gate in test-infra reports `job.workflow_repository`
  `pytorch/test-infra`, `job.workflow_file_path` `.github/workflows/greenlight-gate.yml` and
  `job.workflow_sha` the PR's merge commit, and its checkout and `gate-check` run end to end (about 10 s
  to a pass on a PR with no GreenLight approval).

## Before a repo goes active

**Prerequisite**: the reviewer workflow (`.github/workflows/greenlight-pr-review.yml`) must review the
repo's PRs end to end before the repo is active: without it the gate holds after every push on an
approved PR and fails at its timeout. The workflow reviews any configured `pytorch/*` repo named by its
`repo` input ([REPOS.md](REPOS.md#reviewing-a-repos-prs)); during onboarding, before the repo goes
active, the onboarding owner links, in the repo's own PR that flips its config to `active`, a shadow
dispatch for the repo (`repo` input set) that ran all three jobs against it, staged that repo's own
`.github/greenlight/SKILL.md` from its `main`, and recorded its verdict. Going active needs no change
to test-infra.

Activating `pytorch/test-infra` itself also needs CODEOWNERS protection, with code-owner review
required on `main`, on GreenLight's privileged execution paths (`.github/actions/setup-uv`,
`greenlight/`, `.claude/hooks/greenlight/` and `.github/workflows/greenlight-pr-review.yml`) and on the
CODEOWNERS files themselves, at every location GitHub reads: `.github/CODEOWNERS`, `CODEOWNERS` and
`docs/CODEOWNERS`, searched in that order with the first found used, so an unowned
`.github/CODEOWNERS` would override an owned root file. In test-infra the reviewer's own code sits in
the repo it reviews, so without that protection a PR could change the reviewer that reviews it.

**Checks that need write access**, run once on the first gate repo during its onboarding, each recorded
here when done (they validate the gate itself; later repos record their evidence in their own
activation PR). Checks 1 to 3, 6 and 9 run in shadow, before the repo is active; checks 4, 5, 7, 8 and
10 need GreenLight's approvals, which only an active verdict posts, so they run right after the first
repo's controlled activation, before any other repo goes active:

1. `read_gate_rules` answers enforced on the repo once its ruleset is in place, and
   `protection.enabled` reads false under rulesets alone.
2. A ruleset run's `job.workflow_repository`, `job.workflow_file_path` and `job.workflow_sha` (the gate
   logs them) name `pytorch/test-infra`, the gate's path and the pinned SHA; anything else makes the
   gate fail on every PR. Its check run on the PR head is named `greenlight-gate`, as the backing check
   reads it.
3. A check run named like the gate's job, posted from another workflow, and test-infra's ordinary run of
   a PR's own copy of the gate, do not satisfy the workflows rule (this check posts a forged check run on
   a real PR, so it runs only on an explicit go from GreenLight's owners).
4. An App approval pinned to an older `commit_id` counts toward the required approval, the gate holds on
   it, and a failing gate blocks the merge.
5. After a push to an approved PR: a `LAND` re-approves and the gate passes; a `NO_LAND` withdraws and
   the gate passes, the PR then needing a human approval; a failed review leaves the gate holding.
6. An org owner confirms the gate ruleset has no bypass actors beyond org admins, and that every bypass
   actor also bypasses every rule requiring an approval; otherwise a bypasser merges on a stale approval.
7. A ruleset run's `GITHUB_TOKEN` reads the branch's rules and a reviewer's collaborator permission, so a
   writer's approval of the head passes the gate over GreenLight's stale stamp.
8. On a GitHub-native stack: the ruleset gate runs on every PR of the stack and is required for each,
   and a merge from the top PR is blocked while that PR's gate holds on a stale stamp.
9. The branches of a stack require no approvals of their own, so a stamp on a PR unstacked onto one
   authorizes nothing there.
10. End to end on an upper PR of a native stack: the scan dispatches it, the record job approves it
    with `--base-ref`, and a retarget dismisses the stamp and starts a new review.

## Onboarding a gate repo

1. The `greenlight-scan` Lambda's pinned release accepts `safety: gate` with `mode: active` for any
   configured repo and runs the backing check before any gate repo is `active`; an older release refuses
   it (or accepts it only for an allowlist of repos) and may have no backing check. Until that release is
   deployed and verified, keep every gate repo in `mode: shadow` and run manual
   `greenlight-pr-review.yml` dispatches with `shadow` set: the workflow runs test-infra's `main`, so
   it would record an active verdict before the scan could back it.
2. The repo's default branch is `main` and uses rulesets only (no classic protection), with at least 1
   required approval, no restriction on who can dismiss reviews, and no merge queue.
3. An org owner adds the repo to the gate's organization ruleset: the workflows rule at a pinned SHA of
   `pytorch/test-infra` (no branch), with check 6 above. Open PRs need a push, an update or a reopen to
   get their first run.
4. GreenLight's App is installed on the repo; its own `.github/greenlight/config.yml` (`safety: gate`,
   `mode: shadow`) and review policy land on its default branch ([REPOS.md](REPOS.md)).
5. In shadow, confirm the scan's rules line for the repo reads enforced (it names any missing rule; the
   record job does not run the check on a shadow verdict). On the first gate repo, run the shadow checks
   above now and the approval checks right after step 6; later repos run none of them again.
6. A config PR on the repo flips its file to `active`, linking the shadow evidence above; no test-infra
   PR or Lambda release is needed. What keeps a repo's maintainers from going active alone is the org
   ruleset (step 3, an org owner's change): without it the scan refuses an active repo's dispatches and
   the verdict posts no approval. For pytorch/test-infra, whose config file lives beside GreenLight's
   code, a CODEOWNERS line on `/.github/greenlight/` comes first.

**Moving the pin**: review the full diff, between the old and the new SHA, of the workflow and of
`greenlight/`, then edit the ruleset's SHA in place.

## Leaving

Each of these leaves a gate repo with no scan work at all, so its approvals would stand unchecked; switch
the repo to `mode: off` and wait for its drain to complete first:

- **Rolling the Lambda back** past the release that accepts `gate` with `active` for any repo: once this
  release has run, the repo's stored last valid config is the active one too, and an older release
  refuses both (an allowlist-bound release refuses every repo outside its allowlist).
- **Moving its default branch off `main`**: the scan's identity check then refuses the repo, drain
  included.
