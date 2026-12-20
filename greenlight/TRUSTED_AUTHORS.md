# Trusted authors

greenlight lists the open PRs from the evaluation cohort — every one on a full tick; on a fast tick,
the recently updated ones plus the open `Reverted`-labelled ones (see the README's "Usage" and "Who
is evaluated, and whose verdict carries authority") — but reviews only those its author is eligible
for, and only such a review carries authority: only it can approve the PR, render in Dr. CI, or
satisfy the land-time merge gate. On `pytorch/pytorch`, the only repo Dr. CI checks eligibility
for, for a listed PR whose author is not eligible for it, Dr. CI says its changes can't be reviewed due to `merge_rules.yaml`
restrictions, or are too big to review when the PR is oversized. Either line also replaces
a greenlight verdict on an older commit, but never one on the PR's current head; in every other case
— an eligible author's PR that is not oversized, a draft, an author no rule names, a failed check —
an outdated verdict stays. Eligibility comes from the repo's eligibility source (its merge rules,
or write permission), the PR's changed files (for path-scoped merge rules) and its base, and an
ineligible author is what `--allow-untrusted-author` calls untrusted: that local-only
flag reviews such a PR anyway, in shadow. This document covers who is eligible, onboarding and
offboarding, and the risks this design accepts.

## The rule

A PR is authoritative only when one rule in its repo's `merge_rules.yaml` both names its
author and covers every file the PR changes (`cohort.assess_coverage`), and trymerge accepts its base
(`merge_authz.accepts_base`): a PR based on `main`, a ghstack PR, one whose head branch is named
`gh/<user>/<N>/head`, or a PR in a GitHub-native stack whose trunk is `main`. On a `safety: gate`
repo ([GATE.md](GATE.md)) the repo's default branch must be `main` and the base `main` or a
GitHub-native stack whose trunk is `main` (`merge_authz.accepts_base_for`): ghstack bases count only
where pytorchbot's trymerge lands the PR. Team refs are expanded
to their members, approver membership is exact-case against the author's login as GitHub reports it,
and file patterns keep trymerge's own semantics (`merge_authz.MergeRule.covers`, compiled once by
`merge_authz.compile_rule`). This is the merge-authority boundary: the "Greenlight Review Bot" rule
(patterns `*`) lets greenlight's approval alone merge any file, so greenlight approves only a PR
whose files a rule naming its author covers. Whether the changes need a human is the review's call;
the size gate in `greenlight-pr-review.yml` declines a diff over 2000 lines or 200 files with a
canned `NO_LAND`.

A rule whose patterns include `*` or `**` and no `-` exclusion covers every path, so an author it
names qualifies without greenlight reading the PR's files. For an author only path-scoped rules
name, the PR's files decide (`merge_authz.changed_files`). Each listed file counts with its path
and, for a rename, its previous path, which the rename deletes; trymerge checks only the new path,
but greenlight's approval satisfies the `*` rule, so greenlight's check is the one that bounds what
it authorizes. The listing is not checked, and the author is not eligible, when GitHub lists more
than 200 files (counted as listed entries, before renames add their previous paths), none, or a
number of distinct filenames other than the PR's own changed-file count, which trymerge also refuses
to merge on. Each
rule must cover every file alone: two rules naming the author that cover the PR only together do
not qualify it.

A repo whose `.github/greenlight/config.yml` says `eligibility: write_permission` ([REPOS.md](REPOS.md)) has no
merge rules to read: its writers stand in for them (`writers.py`). The scan lists every collaborator
with push access, of any affiliation, keeps only User accounts (never a Bot or an App), and treats
them as one valid catch-all rule (`**`, `covers_all`), so the cohort, the fingerprint's comment
filter, the human-decided skip, `cohort.assess_rules` and `cohort.assess_coverage` work as above
without reading PR files. The verdict asks GitHub for the author's own permission (one call): it
must be `admin` or `write`, which includes `maintain`, and the PR's author must be a User account;
`cohort.assess_rules` then applies the bot and greenlight exclusions. Write permission is broader
than any merge rule, and that breadth is accepted.

A write_permission repo's owners can narrow it with `minimum_role: maintain` in the same file
(the default, `write`, is the push access described above). The scan then lists only collaborators with the
maintain or admin role, and the verdict reads the author's raw permission object and requires
GitHub's `user.permissions.maintain` boolean to be true (which it is for maintain and admin), falling
back to `role_name` (`maintain` or `admin`) when `user.permissions.maintain` is absent and raising if
neither is present. The legacy `permission` field cannot be used there, since it reports maintain as
`write`. The scan keeps a separate eligibility cache per role.

A rule with any pattern trymerge rejects — a brace, parenthesis, bracket or backslash, or patterns
that do not compile as a regex — is logged and qualifies nobody (`merge_authz.MergeRule.valid`).
The base test matches trymerge's base rule by branch names alone: GitHub's pull request object
reports a native stack's trunk as `stack.base.ref` and has no `stack` for a PR in no stack, and a
head branch named like a ghstack head passes whatever repository it comes from. GitHub's single-PR
endpoint (`GET /pulls/{n}`) omits `stack` for some callers, the GreenLight App among them, so for a
live PR on neither `main` nor a ghstack head without one `stack_lookup` asks GraphQL
(`pullRequest.stack.baseRefName`), then the pulls listing filtered by its head branch. Once a fallback
finds a trunk, every lookup starts there for 3 hours. A lookup no method answers fails the read: the
PR is undetermined, never refused.

Where it is checked:

- **The scan** runs the full check before it dispatches (`authority.Authority`, through
  `cohort.assess_coverage`), at most once per PR per pass. It judges each PR's base from the pull
  request listing's own payload, with no extra request (`pr_listing`); a PR listed on a base trymerge
  refuses is shadow. An author a catch-all rule names costs no GitHub call; any other author named by
  a rule costs one read of the PR and its files, which also checks the base of a PR from the issues
  endpoint (the fast tick's `Reverted`-labelled supplement, which carries no base). A failed read
  leaves the PR undetermined: never dismissed, never dispatched, and the pass fails. A candidate whose
  fingerprint saw a head other than the one its files were read at is deferred to the next pass.
- **The `--pr` gate** (`authz_gates.admit_target`) runs the full check on the PR it fetches, reading
  its files for an author only path-scoped rules name. A refused target is never fingerprinted or
  dispatched, but one with an author login still goes through the revert guard.
- **The verdict** (`author_eligibility.has_eligible_author`) runs the full check again for every `LAND` or
  `NO_LAND` recorded without `--shadow`: once the author qualifies, one fresh read of the PR
  must find the reviewed head on a base the repo's rule accepts. On a `merge_rules` repo, for an author only
  path-scoped rules name, the files are listed from that read, and a second read after the listing
  must find the same head and base branch, on a base the repo's rule still accepts; on a `write_permission`
  repo no files are listed. Any failure fails the command before the row is written.

All three log their answer with a reason that names no rule, team or file: the scan
`PR #<n> by <login>: <reason>` and the `--pr` gate `--pr <n> by <login>: <reason>` for every PR they
check (`PR #<n> by <login>: base not accepted` and `--pr <n> by <login>: its base '<ref>' is not accepted`
for a refused base), the verdict `merge-rule eligibility on <repo>#<n>: author '<login>' is eligible`
(`write-permission eligibility` on a write_permission repo, `maintain-permission eligibility` with
`minimum_role: maintain`) or `... is not eligible: <reason>`. Besides `eligible`, a reason is one of
`no author`, `excluded (bot or greenlight)` and `no merge rule names '<login>' in exact case`
(followed by `; a rule names '<Variant>'` when a valid rule names a case variant); the scan, the
`--pr` gate and the verdict add `file listing unavailable` (more than 200 listed files, none, or a
count that differs from the PR's) and `no single merge rule naming this login covers all changed files (<N>)`,
and the verdict adds `head moved`, `base not accepted`, `head or base moved`, and on a
write_permission repo `account type '<type>' is not 'User'` and `no write permission`, which never
names the level, or `no maintain permission` with `minimum_role: maintain`. The scan's lines are in
the `greenlight-scan` Lambda's CloudWatch logs; for one PR, a `pytorch/test-infra` writer can
dispatch `greenlight-review.yml` with its `pr` input and read the run's log.

A `REVERTED` row can only deny, so on a PR with a recorded row it is stamped non-shadow whatever its
author, base or files show; on a PR with none it follows the PR's authority. A PR whose recorded rows are
all shadow therefore also gets a non-shadow `REVERTED` row and a Dr. CI poke.

## Onboarding and offboarding

Both are a `merge_rules.yaml` change in the repo, or on a write_permission repo a change to who
holds the repo's minimum role (push access, or maintain with `minimum_role: maintain`), with no
greenlight deploy. The scan resolves the source afresh once its cached copy, kept between scans in
one process (the Lambda's and a `--loop` daemon's), is older than
`PYTORCH_GREENLIGHT_MERGE_RULES_TTL_SECONDS`, and the verdict on every run.
A login gains authority only where a rule names it in its exact GitHub casing, and the per-PR reason
catches a miscased entry.

Eligibility is not part of the fingerprint, so a PR already reviewed in shadow, or one whose
approval the scan dismissed while it was ineligible, is not re-reviewed when it becomes eligible,
whatever the cause: a rule naming its author or covering its files, a retarget to `main`, or a
change to the eligibility check. A push, a comment the fingerprint covers, or a local
`just run review --pr <N> --force` re-reviews it.

Removing an author from a rule stops greenlight reviewing each of their PRs that no remaining valid
rule naming them covers. On its next pass that lists such a PR inside the review window and not labelled `Stale`,
the scan dismisses greenlight's approval when the PR's latest recorded row is a `LAND`, and a review
already in flight is recorded in shadow, which dismisses it too. A PR outside the window or labelled
`Stale` keeps its approval, and so does every PR of an author no rule names, since the scan does not
list them. To take a live approval back at once, dismiss greenlight's review by hand. The kill
switches are the "Greenlight Review Bot" rule in `merge_rules.yaml`, without which no greenlight
approval authorizes a merge, and the `greenlight-scan` Lambda, whose disabling stops the scheduled
scan.

## Accepted risks

- **A revert is caught only on a PR the scan lists.** The scheduled scan revert-guards the PRs it
  lists, the evaluation cohort's, eligible or not, so it misses a PR whose author no merge rule
  names, such as an author removed after greenlight approved the PR; a manual `--pr` run still
  covers any PR with an author login. Otherwise a reverted PR keeps greenlight's approval until
  someone dismisses it by hand.
- **Dr. CI can keep showing a stale approval.** When a PR loses eligibility with the head
  unchanged — a merge-rule change, or a retarget to a base trymerge refuses — the scan dismisses
  greenlight's approval on a listed PR inside the review window and not labelled `Stale`, but Dr. CI
  keeps showing the last authoritative `LAND`, not even marked outdated: it never replaces a verdict
  on the current head. Nothing lands on it once the approval is gone. Once the head moves, the
  outdated verdict gives way to the `merge_rules.yaml` or too-big line where one applies.
- **An approval can outlive eligibility.** The scan dismisses an approval only on a PR it lists
  inside the review window and not labelled `Stale`, and only while the PR's latest recorded row is
  a `LAND`. Every other approval stays: on a PR outside the window, labelled `Stale`, or by an author
  no rule names, and under a later `FAILED`, `CANCELLED` or in-flight row. pytorch's land-time gate
  honours only the PR's latest non-shadow row, and allows greenlight's approval only when that row
  is a `LAND` for the PR's current head; any other row holds or refuses the merge. Under a later
  non-shadow row the approval alone therefore cannot land the PR, but one whose `LAND` is still the
  latest non-shadow row, with the head unchanged, can, however its eligibility has changed since.
- **A dismissed approval is not restored.** A PR on a base trymerge refuses has greenlight's
  approval dismissed whoever wrote it. Retargeted to `main` later, its fingerprint is unchanged, since
  the base is not part of it, so the scan skips it and nothing approves it again until the
  fingerprint changes.
- **The `--pr` gate's file read is not pinned to a head.** A push between the gate and the
  fingerprint dispatches a review of a head whose files the gate never checked. The record job
  re-checks coverage at the reviewed head, so this costs a model run, never authority.
- **Silent changes.** A login can join or leave a merge rule with no human edit — a nightly pytorch
  job regenerates the catch-all Metamates rule, and a bot approves and merges the change — and its
  PRs then gain authority, lose it, or keep only what a narrower rule covers.
- **Inherited logins.** A login freed by a deleted or renamed account can be registered by someone
  else, who inherits its merge-rules entry and the eligibility that comes with it.
- **trymerge's pattern quirks are mirrored.** A pattern is an unanchored prefix, so `docs` also covers `docsx/`. Some odd patterns cover every
  file: an empty pattern list, an empty-string pattern, a list of only `-` exclusions (everything
  it does not exclude), a lone inline-flag pattern such as `?x` or `?i`, and a pattern with a
  leading or trailing `|`.
- **The base test reads branch names.** It is not pinned to a commit and mirrors trymerge's base
  rule by name alone, so a head branch merely named like a ghstack head passes it.
- **Moved heads and bases.** The verdict reads the head SHA and the base branch's name, never the
  base branch's commit, so a push to the base branch after the review goes unnoticed. On a ghstack
  PR the author controls the `gh/<user>/<N>/base` branch, so the file list can be shown against a
  base the author later restores; only a land-time check in trymerge would catch that. The files
  check is not pinned to a SHA either: GitHub lists the files of the current head, so a head that
  moves away and back (A->B->A) inside the listing window, seconds for a large PR, passes both reads
  while the listing may reflect B. A verdict recorded after a push to the head, or after a retarget
  to a base trymerge refuses, writes a shadow row. The scan judges the base from the listing and does
  not read the PR again before dispatch, so a retarget between the listing and the dispatch is not
  caught there: the verdict then records a
  shadow row, and the in-flight marker written at dispatch, which is not shadow, stays the PR's
  latest non-shadow row until the PR changes. Dr. CI then shows the review in progress, then not
  completed.
- **No author's base commit is bound.** Nothing records the base a review diffed, so a base change
  after the review — a retarget onto `main`, a push to a ghstack base, or a native-stack PR's base
  branch moved back along the PR's head history (trymerge refuses a head not built on that branch's
  tip) — can widen what lands beyond what the model reviewed, for every author; pytorch's land-time
  gate compares heads only. See the next two bullets.
- **ghstack branches are trusted.** As with human approvals, trymerge does not tie what it lands
  from a ghstack stack to the file list that was reviewed: anyone who can push `gh/*` branches,
  which is anyone with write access, can arrange before or after the review for unreviewed content
  in any path to land. An eligible author's ghstack PR needs no human approval.
- **Native-stack bases are trusted.** When trymerge lands a GitHub-native stack, merging one of its
  PRs lands every open PR of the stack up to it, bottom first, after checking each one's own file
  list against the merge rules; a PR above the bottom one lands the changes between the tip of its
  base branch, the head branch of the PR below, and its head. trymerge refuses the merge when a PR
  it lands moved while the merge was prepared, or when a PR's head is not built on the tip of its
  base branch, but nothing compares that base with the one greenlight reviewed: pytorch's land-time
  gate compares heads only, and the verdict reads the base branch's name, never its commit. The
  branch below is writable by anyone with write access, and moving it back along the PR's head
  history after the review makes the PR land changes its reviewed file list left to the PR below. An
  open PR below lands in the same merge and needs its own authorization: a human approval, which
  trymerge does not tie to a commit, so one given before the move still counts, or greenlight's,
  which the land-time gate accepts only with a `LAND` for the moved head. Without either, trymerge
  refuses the merge. A closed PR below has already landed, so only the changes it dropped before
  landing come with the PR. Moving the PR out of its stack onto `main` after the review needs no
  push: trymerge then merges it alone, checking only its own file list, which then holds the changes
  of every PR below it, against the merge rules, where greenlight's approval satisfies the rule
  covering every path, while the land-time gate still sees the reviewed head. Either way, the scan
  withdraws that approval only when its next pass finds no valid rule naming the author and covering
  the PR's own file list, or a base trymerge refuses, and only on a PR inside the review window and
  not labelled `Stale`. An eligible author's native-stack PR needs no human approval.
- **A drifted PR loses its approval only on a conclusive read.** A push that takes a path-scoped
  author's PR outside their rules, or past 200 files, changes the head; the scan reads the new head's
  files, dispatches nothing, and dismisses greenlight's approval when the PR is inside the review
  window, not labelled `Stale`, and still at that head when the dismissal runs. A listing that is
  empty or disagrees with its count decides nothing: the PR is not reviewed and keeps its approval.
  Either way the land-time gate holds or refuses the merge, since the standing `LAND` is for an
  older commit.
- **One team fails every verdict.** The verdict resolves the merge rules on every run, so a single
  team whose members cannot be read fails every `LAND` and `NO_LAND` recorded without `--shadow`,
  with no row. It fails closed.
