# PyTorch Green Light cheatsheet

Command reference for the `greenlight` service. Run every command from the `greenlight/`
directory. `just` is the front-end for every workflow — run `just` or
`just --list` to see all recipes.

PyTorch Green Light runs one iteration of its `review` phase and exits (cron-like), or
loops as a daemon with `--loop`; in production the scheduled scan runs as the `greenlight-scan`
AWS Lambda (EventBridge `rate(2 minutes)`; a planner invokes one worker per configured repo), with
the CLI modes kept for local use. It also has the
one-shot `verdict`, `drci-poke`, `check-config`, and `target` subcommands:

- `review` — scan the open PRs from the evaluation cohort in `--repo` (default `pytorch/pytorch`;
  its `.github/greenlight/config.yml` decides the mode, `check-config PATH --repo R` validates one, [REPOS.md](REPOS.md)) (every
  `approved_by` login in `merge_rules.yaml`, team refs expanded, or on a `write_permission` repo every
  User account with push access, or maintain with `minimum_role: maintain`, minus bots and minus greenlight
  itself); for each, compute its fingerprint (`eval_hash`), read its latest state from
  `misc.greenlight_pr_state`, and dispatch the reviewer workflow
  (`greenlight-pr-review.yml` on `pytorch/test-infra`) for new or changed eligible PRs. A full tick
  lists every open PR — on every tick until one completes, and again 15 minutes (less 30 s of
  tolerance) after the start of the last full tick that completed (a capped scan cut short by its
  soft deadline or `--max` cap completes once every unfinished-review PR was decided and dispatched,
  or held back by a filled cap) — and the fast ticks between list the PRs updated inside the review window plus the open `Reverted`-labelled PRs. A PR whose place in
  GitHub's updated order lags its `updated_at`, and an idle PR reverted only by its recorded row, wait
  for the next full tick; so does a PR idle longer than the review window (24 h by default) whose
  review is unfinished: a failed, cancelled or stuck one is retried at the first full tick after its
  `--timeout-minutes` timer (45 minutes by default), and an in-flight one whose fingerprint changed
  without bumping `updated_at` is re-dispatched there. A repo with `change_source: clickhouse`
  (REPOS.md) lists in full only every `full_tick_minutes` (240 by default) and reads its fast ticks
  from HUD's ClickHouse webhook tables, which also list those idle PRs; when the feed is stale, fails
  or has no rows for the repo, the tick lists from GitHub, in full once 15 minutes have passed since
  the last full tick. Once a listing tick's fan-out finishes, the
  process keeps only the fingerprint results that tick reused and those it fetched (a hash only when
  read at the listed head), plus those of the listed PRs it left unchecked, when the listed `updated_at` was at least two minutes old at the clock
  read after the listing, before the fan-out, keyed on that `updated_at`, the listed head and the
  merge-authorized login set (on a feed tick also the PR's count of review and comment events); a fast tick decides a PR whose key is unchanged on its kept result and
  fingerprints afresh any PR that would dispatch, so a dispatch never carries a cached head or hash.
  Full ticks never reuse a result, so what the key cannot see waits at most for the next full tick
  (a feed tick also catches a dismissal and an inline comment edit or deletion):
  an inline review comment edit (never bumps `updated_at`) or deletion (unmeasured), a conversation
  comment deletion that does not bump it (unmeasured; the one observed case bumped), an approver's
  login rename or account deletion, and a review dismissal that does not bump it. A bump that shows
  up only after the result was stored leaves the PR decided on that result until the bump becomes
  visible (one observed case lagged between 8 s and several minutes), and at most until the next
  full tick. Each bump, a bot's comment edit such as Dr. CI's included, costs a fresh fetch on every
  tick until one finds it at least two minutes old: at most two with ticks two minutes or more apart,
  more on a `--loop` daemon (60 s apart by default). A change to the approver set refetches every PR
  on the next tick, and a `--loop` host needs a synced clock. The Lambda keeps each repo's tick
  memory, kept fingerprints included, in its DynamoDB state table between invocations; a CLI one-shot always lists in full, and `--pr`
  never lists or touches the kept fingerprints. A reverted PR —
  labeled `Reverted`, or with a `REVERTED` row already recorded — is excluded permanently on every
  path: greenlight revokes its own approving review, records the `REVERTED` row unless it is
  already the PR's latest, and drops the PR. Removing the label does not restore eligibility, and `@greenlight recheck` is not exempt (it
  is skipped silently, with no comment). Needs PR write and the App's `BOT_LOGIN`. Draft PRs are
  dropped from the listing scan entirely — never fingerprinted or dispatched — though an explicit
  `@greenlight recheck` (the `--pr` path) still reviews a draft. A PR whose
  `updated_at` is older than `PYTORCH_GREENLIGHT_REVIEW_WINDOW_HOURS` (default 24), or that carries
  the `Stale` label, is skipped without fingerprinting unless a review is in-flight or retry-eligible
  (cancelled/failed); an explicit `@greenlight recheck` (the `--pr` path) reviews it regardless. A PR a
  human has already decided — approved by a `merge_rules.yaml` approver or, on a `write_permission` repo,
  a holder of its minimum role (bots excluded) or with
  changes requested by any non-bot reviewer — is also skipped without fingerprinting or dispatch,
  and no state is written, so the scan resumes if that changes. Needs
  `PYTORCH_GREENLIGHT_GITHUB_TOKEN`; any scan with at least one PR also reads ClickHouse
  (`CLICKHOUSE_*`). Only a PR on a base trymerge accepts by branch name — `main`, a ghstack PR's, or
  a GitHub-native stack's whose trunk is `main` — and whose author is named by one valid
  `merge_rules.yaml` rule that covers every file it changes (or, on a `write_permission` repo, a User
  with write access, or maintain per `minimum_role`, covering every path) is fingerprinted and dispatched: the same
  rule the verdict and the `--pr` gate apply, checked at the head the files were read at, so a review
  it dispatches is recorded in shadow only after a retarget, a push past that head, or a `--pr` race. An author no catch-all rule names costs one files read per PR per pass. Every other listed PR is still
  state-read and revert-guarded but not dispatched, and when it is inside the review window and not labelled `Stale`, and its
  latest recorded row is a `LAND`, the scan dismisses greenlight's approval. A shadow review — a
  repo whose config is not served and `active` (`mode: shadow`, `mode: off`, or safety-only), the
  verdict's record-time downgrade, `verdict --shadow`, or a local `--allow-untrusted-author` run —
  is never approved, always dismisses any prior greenlight approval, posts no GreenLight status
  comment (shadow markers included), is filtered out of both Dr. CI's render and the land-time merge
  gate, and is not poked to Dr. CI; a `REVERTED` row on a PR with a recorded row is never shadow. `--requester` needs a login in the evaluation cohort, and
  `--pr` needs an eligible target (see below). Onboarding or offboarding
  an author is a `merge_rules.yaml` change in the repo (on a `write_permission` repo, a change to who holds
  its minimum role: push access, or maintain with `minimum_role: maintain`), live on the scan once its cached rules are
  `PYTORCH_GREENLIGHT_MERGE_RULES_TTL_SECONDS` old (kept between scans in one process); an
  author no rule names drops out of the listing and keeps any approval until it is dismissed by
  hand. [TRUSTED_AUTHORS.md](TRUSTED_AUTHORS.md) has the details. Every listing tick that reaches its
  dispatch phase without a rate limit also supersedes, restores or re-applies the `GL/*` labels of its
  reverted and `Stale` PRs, and of those the review window keeps (updated inside it, or with an in-flight or
  retry-eligible review), after its dispatches: best-effort writes, made only on a transition, in a
  time-boxed pass ([STATUS_LABELS.md](STATUS_LABELS.md)).
- `verdict` — record a PR-review verdict to `misc.greenlight_pr_state` (storing the
  passed-in `eval_hash` verbatim) and, for `LAND`/`NO_LAND`, act on the PR (approve, or
  dismiss greenlight's prior approval, then set the `GL/approved` or `GL/human` label unless
  shadow). It also upserts the status comment, except for a shadow row and on a `status_comment: drci`
  repo (`pytorch/pytorch`), where Dr. CI renders that state in its own comment instead. `--shadow`
  records the verdict with no authority, as does a repo whose config, read at record time, is not served and
  `active`; for `LAND`/`NO_LAND` the flag is OR-ed with an eligibility
  check at record time (one valid rule naming the author covering every changed file, or on a `write_permission`
  repo a User holding its minimum role, and the PR still at the reviewed head on a
  base trymerge accepts), so a disagreement withholds the approval, and a check that cannot complete fails the
  command with no row emitted. Runs once, never as a daemon.
- `drci-poke` — ask Dr. CI to rebuild one PR's comment now rather than at its next
  15-minute sweep. Waits `PYTORCH_GREENLIGHT_DRCI_POKE_DELAY_SECONDS` first so the
  just-written state row reaches ClickHouse. Never fails: every error is logged and
  swallowed. Runs once, never as a daemon.
- `check-config` — validate a repo's `.github/greenlight/config.yml` offline (`check-config PATH
  --repo OWNER/NAME`), reporting every problem and, for `pytorch/pytorch`, every value its built-in
  entry pins or ignores. Exits non-zero on any problem ([REPOS.md](REPOS.md)).
- `target` — the reviewer workflow's input check, run in each of its jobs before any App token is
  minted ([REPOS.md](REPOS.md#reviewing-a-repos-prs)). `--strict --repo R --pr N --head-sha SHA` checks the
  inputs' shapes (an empty `R` is `pytorch/pytorch`; any other must be `pytorch/<name>`) and, for any
  repo but `pytorch/pytorch`, reads with `PYTORCH_GREENLIGHT_GITHUB_TOKEN` the repo's live identity and
  its config, which must be readable, served and not `off`. `--offline --repo R --review-repo R2
  --drci-poke true|false --pr N --head-sha SHA` makes no read: the same shapes, with `R` (empty for
  `pytorch/pytorch`) equal to the `R2` the review job, or failing that `announce_start`, exported. On success it writes `repo`, `owner`, `name`,
  `pr_number`, `head_sha` (lowercased), `checkout` (`pytorch` for `pytorch/pytorch`, `target`
  otherwise: the directory the PR is checked out into) and `drci_poke` as `key=value` lines to
  `--github-output PATH`, or to stdout; on failure it writes none, prints one
  `greenlight target: ...` line on stderr and exits non-zero.

The delegation has a side the greenlight repo does not control: the HUD renders the Green Light
section for the repos in `GREENLIGHT_REPOS` (`torchci/lib/greenlight/greenlightConfig.ts`), and
greenlight suppresses its own comment for its `drci` entries, held to `constants.DRCI_STATUS_COMMENT_REPOS`. A
repo in the second list but not the first is auto-approved with no status anywhere, so change
both together; `greenlight/tests/test_render_sync.py` fails when they drift apart.

## Setup

The only manual prerequisite is [mise](https://mise.jdx.dev); it provisions
everything else.

```bash
mise trust     # trust greenlight/mise.toml (first use only)
mise install   # install python 3.13, uv, just, and the non-Python linters
just setup     # uv sync -> create .venv with the Python deps
```

`mise install` provides python 3.13, uv, just, node, shellcheck, shfmt, taplo,
and markdownlint-cli2. `just setup` then installs the Python tools (ruff, mypy,
pytest, yamllint) into `.venv`.

## Run

```bash
just review                          # one scan + dispatch iteration, then exit
just run <args>                      # pass arbitrary args to the greenlight CLI (review is a shortcut)
just review --pr 123                 # scan only PR #123 (it must be eligible)
just review --pr 123 --requester alice  # recheck PR #123 for alice (PR eligible, alice in the evaluation cohort)
just review --max 5                  # cap this iteration at 5 dispatches
just review --ref my-branch          # dispatch the reviewer workflow at this test-infra ref (default main)
just review --timeout-minutes 60     # re-dispatch an in-flight review after 60 min (default 45)
just review --pr 123 --allow-untrusted-author  # LOCAL ONLY: review an ineligible author's PR, in shadow
just run gate-check --repo pytorch/test-infra --pr 123 --head-sha "$SHA" --timeout-minutes 1
                                     # the gate's poll on one PR (GATE.md): exit 0 passes, 1 holds past the timeout
```

`just review` scans the evaluation cohort's open PRs and, for each eligible PR that is new or changed
since its last recorded state, dispatches the reviewer workflow
(`greenlight-pr-review.yml` on `pytorch/test-infra`); an in-flight review (marked
`AI_REVIEW_STARTED`) is left alone until the `--timeout-minutes` window elapses. Without
`PYTORCH_GREENLIGHT_GITHUB_TOKEN` it raises and exits `1`; a scan that finds any PR also
reads ClickHouse, so the `CLICKHOUSE_*` credentials must be set. Log lines are `TIMESTAMP
LEVEL logger message`. Exit codes: `0` ok, `1` the phase raised, `3` another instance
holds the lock (`2` is an argparse usage error).

The scan flags combine: `--pr N` restricts the scan to one PR, `--max N` caps how many
dispatches a single iteration issues, `--ref` sets the `pytorch/test-infra` ref the
reviewer workflow is dispatched at (default `main`), and `--timeout-minutes` (default 45)
is how long an `AI_REVIEW_STARTED` review counts as in-flight before it is re-dispatched.
That 45 is above the reviewer workflow's own ~37-40 min budget, so with the default the
scanner lets a running review finish (or time out and record a verdict) before it
re-dispatches, rather than cancelling and restarting one that is still running; lower
`--timeout-minutes` in the deployment if you need a stuck review reclaimed sooner.

A recheck dispatches `greenlight-review.yml` as `--pr N --requester <login>`, by hand: no
`pytorch/pytorch` workflow turns an `@greenlight recheck` comment into that dispatch. The scan
is the sole authorizer: `--pr` refuses unless PR N is eligible, and `--requester`
refuses unless the commenter is in the evaluation cohort, matched case-insensitively. A refusal is
a clean exit 0, but a refused target with an author login still goes through the revert guard,
which can revoke and record, and a failure there fails the run. The
local-only `--allow-untrusted-author` waives the `--pr` refusal but not the check: eligibility is
still resolved and still decides shadow, so an ineligible PR is reviewed in shadow (recorded, never
approved) while an eligible one behaves exactly as in production. It is never a workflow input. A
recheck skips a PR already reviewed at its current fingerprint. Eligibility is not part of the
fingerprint, so a PR already reviewed in shadow, or one whose approval the scan dismissed while it
was ineligible, is not re-reviewed when it becomes eligible, whatever the cause: a rule naming its
author or covering its files, a retarget to `main`, or a change to the eligibility check. A push, a comment the
fingerprint covers, a description edit beyond what tools rewrite, or a local `just review --pr N --force` re-reviews it. Unlike the listing scan, `--pr` ignores an existing approval and reviews anyway; if the PR
has a changes-requested review it does not review but posts a single comment that it will not
re-review while a reviewer's requested changes stand, reconsidering once the reviewer dismisses or
resolves that review. That refusal comment carries its own marker and is posted by greenlight on
every non-shadow repo, `pytorch/pytorch` included — only the status comment is delegated to Dr. CI. The
command is not yet advertised in the status surface.

Daemon mode loops the phase on an interval:

```bash
just review --loop               # loop forever, default 60s interval
just review --loop --interval 30 # loop every 30s
```

The daemon logs `INFO greenlight.runner daemon starting with interval N seconds`,
runs each iteration, and on SIGTERM/SIGINT stops cleanly after the current
iteration (`INFO greenlight.runner daemon stopped`, exit `0`). Signals are observed
only between iterations.

Config comes from `PYTORCH_GREENLIGHT_*` env vars plus the unprefixed `BOT_LOGIN`; CLI flags
`--interval`, `--log-level`, and `--lock-path` override the matching env vars, and `review` adds
the scan flags `--repo`, `--pr`, `--max`, `--ref`, and `--timeout-minutes`.

| Variable | Default | Purpose |
| --- | --- | --- |
| `BOT_LOGIN` | unset | The App's own `<slug>[bot]` login; author-scopes the recheck-refusal comment and picks out greenlight's approvals to revoke on a reverted or ineligible PR. Must be App-shaped when set; either revocation refuses the scan without it |
| `PYTORCH_GREENLIGHT_GITHUB_TOKEN` | unset | GitHub token; `review` needs Actions: write (`workflow_dispatch`) on `pytorch/test-infra` plus Contents: read (its `.github/greenlight/config.yml`) and PR write on the scanned repo (to revoke its approval on a reverted or ineligible PR and to set the `GL/*` labels); `verdict` needs PR write (approval, dismissal, `GL/*` label) plus Contents: read on the PR's repo and Members: read on the `pytorch` org (for its merge-rule check); `target --strict` on any repo but `pytorch/pytorch` only reads that public repo's metadata and `.github/greenlight/config.yml` (the reviewer workflow passes the job's read-only `GITHUB_TOKEN`) |
| `PYTORCH_GREENLIGHT_INTERVAL_SECONDS` | `60` | Seconds between iterations in `--loop` mode |
| `PYTORCH_GREENLIGHT_LOG_LEVEL` | `INFO` | Logging level (`INFO`, `DEBUG`, ...) |
| `PYTORCH_GREENLIGHT_LOCK_PATH` | unset | Single-instance lock file (unset = no lock) |
| `PYTORCH_GREENLIGHT_MAX_RUNTIME_SECONDS` | `600` | Per-iteration hard timeout (`0` = disabled) |
| `PYTORCH_GREENLIGHT_BACKOFF_BASE_SECONDS` | `1` | Base backoff after a failed iteration (daemon) |
| `PYTORCH_GREENLIGHT_BACKOFF_MAX_SECONDS` | `60` | Max backoff between retries (daemon) |
| `PYTORCH_GREENLIGHT_REVIEW_WINDOW_HOURS` | `24` | `review` skips a PR whose `updated_at` is older than this many hours, unless a review is in-flight or retry-eligible (cancelled/failed); a fast tick's walk stops at the same edge |
| `PYTORCH_GREENLIGHT_DRCI_POKE_DELAY_SECONDS` | `10` | `drci-poke` waits this long for state ingestion before the request (`0` = no wait); `review`'s own poke always waits zero |
| `PYTORCH_GREENLIGHT_DRCI_TOKEN` | unset | Dr. CI endpoint key for `drci-poke` and `review`'s dispatch poke (`DRCI_BOT_KEY`); unset skips the poke |
| `PYTORCH_GREENLIGHT_DRCI_INTERNAL_TOKEN` | unset | Optional `x-hud-internal-bot` header value for either poke (`HUD_API_TOKEN`); clears HUD's bot challenge, not an endpoint credential |
| `PYTORCH_GREENLIGHT_MAX_DISPATCHES_PER_SCAN` | `30` | `greenlight-scan` Lambda only: dispatch cap for the scheduled pass, passed through as `review --max` (`0` fingerprints nothing afresh and dispatches nothing; the scan still lists, still revokes on reverted or ineligible PRs, and still runs its `GL/*` label pass, which then supersedes a human-decided PR only on a fast tick, from its kept result). Non-negative integer, with no upper bound enforced; the soft deadline defers what does not fit to the next tick; elsewhere use `--max` |
| `PYTORCH_GREENLIGHT_STATE_TABLE` | unset (required) | `greenlight-scan` Lambda only: DynamoDB table for leases, the rate-limit latch, discovery and per-repo scan state |
| `PYTORCH_GREENLIGHT_MAX_WORKERS` | `8` | `greenlight-scan` Lambda only: repo workers running at once (reserved concurrency = this + 2) |
| `PYTORCH_GREENLIGHT_DISCOVERY_TTL_SECONDS` | `600` | `greenlight-scan` Lambda only: how long the planner reuses its configured-repo list |

Raise verbosity with `--log-level DEBUG` (or `PYTORCH_GREENLIGHT_LOG_LEVEL=DEBUG`); DEBUG also
logs the resolved `Config`.

## Package and deploy

```bash
just package   # build dist/greenlight-scan.zip (linux x86_64 / cp313 wheels) for the Lambda
```

In production the scheduled scan runs as the `greenlight-scan` AWS Lambda
(`pytorch-gha-infra-2`, `us-east-1`, EventBridge `rate(2 minutes)`), not via the CLI or a GHA
workflow: each tick's planner invokes one worker per configured repo with no live lease (at most
`PYTORCH_GREENLIGHT_MAX_WORKERS`), every repo through the same path, state in the DynamoDB table
`PYTORCH_GREENLIGHT_STATE_TABLE` ([REPOS.md](REPOS.md) "Which repos the scheduled scan serves"),
checkpointed during the tick. A capped scan runs as a per-PR pipeline (eligibility checks feeding
fingerprints, one dispatch thread dispatching as decisions come), and each worker's lease and soft
deadline follow the time its invocation has left, so a slow tick still dispatches and saves its
state before the function timeout (README "Deployment"). The zip ships in test-infra's shared lambda release: a push to `main` touching
`greenlight/**` cuts a `v<timestamp>` tag whose Release carries `greenlight-scan.zip` alongside
the other lambda zips -> pin that tag in the `pytorch-gha-infra-2` `runners/common/Terrafile`
-> `terraform apply` in `runners/regions/us-east-1`.

## Simulate a run

The end-to-end flow, per cohort PR:

1. `review` reads `merge_rules.yaml` (or a `write_permission` repo's writers), then scans the open PRs it lists (every one on a full tick;
   on a fast tick, the recently updated ones plus the open `Reverted`-labelled ones),
   dropping any draft PR from the listing outright — never fingerprinted or dispatched, though
   a `--pr` run still reviews a draft. It
   also drops any reverted PR (labeled `Reverted`, or with a `REVERTED` row already recorded),
   first revoking greenlight's own approving review and recording the `REVERTED` row unless it is
   already the PR's latest, then poking Dr. CI if either changed anything. That exclusion is permanent, survives
   removal of the label, and is not waived by `@greenlight recheck` (which is skipped silently).
   For each remaining PR it computes its fingerprint (`eval_hash`) — unless
   the PR's `updated_at` is older than `PYTORCH_GREENLIGHT_REVIEW_WINDOW_HOURS` (default 24) or it
   carries the `Stale` label, and it has no in-flight or retry-eligible (cancelled/failed) review,
   or a human has already decided it (approved by a `merge_rules.yaml` approver or, on a
   `write_permission` repo, a holder of its minimum role, bots excluded,
   or changes requested by any non-bot reviewer), in which case it is skipped without fingerprinting
   (an explicit `@greenlight recheck` via `--pr` reviews it regardless). A PR that is not
   eligible is held out before that human-decision check — after the revert guard, so the
   exclusion above still applies to it, and never on the `--pr` path, where the target-author gate
   has already decided — and when it is inside the review window and not labelled `Stale`, and its
   latest recorded row is a `LAND`, the scan dismisses greenlight's approval instead of dispatching
   anything, even when a human has already approved it. On a fast tick, a PR whose listed
   `updated_at` and head and the approver set are unchanged since an earlier tick kept its
   fingerprint result is decided on that result instead, and fingerprinted afresh only when that
   decision would dispatch it or raises.
2. It reads the PR's latest recorded state from `misc.greenlight_pr_state`.
3. If the PR is new, or its fingerprint changed since that state, and no review is
   in-flight within the `--timeout-minutes` window, it dispatches the reviewer workflow
   (`greenlight-pr-review.yml` on `pytorch/test-infra`) and emits an `AI_REVIEW_DISPATCHED`
   row, then hands Dr. CI a poke to a background pool (no ingestion wait — the row is already
   in S3) so that first state surfaces immediately instead of on the next sweep. The scan does
   not wait on the poke; the pool is drained before the scan returns. After its dispatches, every
   listing tick that reaches its dispatch phase without a rate limit also supersedes, restores or re-applies
   the `GL/*` labels of its reverted and `Stale` PRs and of those the review window keeps; `--pr` never does.
4. The reviewer workflow's `announce_start` job records an `AI_REVIEW_STARTED` marker, so
   the next scan sees the review as in-flight and does not re-dispatch it.
5. Before the model runs, the workflow stages the reviewed repo's own policy from its `main`
   (`.github/greenlight/SKILL.md`, [REPOS.md](REPOS.md)) and sanitizes the untrusted checkout,
   `./pytorch` for `pytorch/pytorch` and `./target` for any other repo —
   stripping in-repo AI-assistant instruction files and restoring only the trusted `main`
   skills, with a deny-root detector that fails the review if any instruction file loads from
   the checkout (see the README's "Reviewer checkout sanitizing"). A diff touching
   `.github/greenlight/`, or outside `pytorch/pytorch` a missing or invalid policy, gets a canned
   `NO_LAND` instead of a review. Otherwise it reviews the PR and
   records its verdict through `verdict`, which emits a row to
   `s3://gha-artifacts/greenlight_pr_state/` (ingested into `misc.greenlight_pr_state`) and,
   for `LAND`/`NO_LAND`, approves or dismisses greenlight's prior approval and, unless shadow,
   sets the PR's `GL/approved` or `GL/human` label.
6. Both row-uploading jobs then run `drci-poke`, so Dr. CI rebuilds its comment — where the
   run's status is shown on `pytorch/pytorch` once both sides of the delegation gate are on —
   without waiting for its 15-minute sweep. The step is `continue-on-error`, and the sweep
   backstops a lost poke.

7. At land time, `pytorch/pytorch`'s merge path reads that recorded state back:
   `.github/scripts/greenlight_guard.py` (called from `trymerge.py`) fetches the latest
   non-shadow row over HTTP from `https://hud.pytorch.org/api/greenlight/pr_state` and compares
   its `head_sha` against the commit about to land, allowing a `LAND` for that exact commit and
   refusing or waiting otherwise.

A scan is live: it makes real GitHub and ClickHouse calls and will really dispatch the
reviewer workflow, whose verdict sets a real `GL/*` label; a listing run also writes labels
itself. Scope a trial run with `--pr N`, which skips the label pass, and cap it with `--max N`;
add `--log-level DEBUG` to watch the flow:

```bash
just review --pr 123 --max 1 --log-level DEBUG   # scan one PR, dispatch at most once
```

## Quality gates

These three are the definition-of-done gates; all must pass before a change is
complete.

```bash
just lint        # ruff (check + format), yamllint, taplo, shellcheck, shfmt, markdownlint
just typecheck   # mypy, strict
just test        # pytest + coverage
```

- `just lint` aggregates every linter's result and prints `All lint checks
  passed.` when all are clean (it exits non-zero and lists the failures if any
  fail).
- `just lint-fix` auto-fixes what it can: `ruff --fix`, `ruff format`,
  `shfmt -w`, `taplo fmt`, `markdownlint --fix`.
- `just typecheck` prints `Success: no issues found in N source files` (N = the
  number of files checked).
- `just test` prints the pass count and a coverage summary, and fails if coverage
  drops below the 97% floor (`fail_under` in `pyproject.toml`). It writes `.coverage`
  and `coverage.json` — run it for the current numbers.

## Clean

```bash
just clean   # remove build/test artifacts and the venv
```

Removes `.venv`, `.pytest_cache`, `.ruff_cache`, `.mypy_cache`, `.coverage`,
`coverage.json`, `htmlcov`, `dist`, `build`, `*.egg-info`, and all `__pycache__`
directories. Re-run `just setup` afterwards to recreate `.venv`.

## Database schema

The `misc.greenlight_pr_state` DDL lives in `greenlight/sql/`, applied by hand in
filename order — there is no automated migration tool (security does not permit
automated DDL), so @clee2000 or @huydhn apply them manually:

- `001_create_misc_greenlight_pr_state.sql` — create the table
- `002_alter_greenlight_pr_state_version_default.sql` — set the `version` DEFAULT. Never applied
  to production; the live `version` has no default, and nothing depends on one
- `003_alter_greenlight_pr_state_add_meta.sql` — add the `_meta` column the replicator needs
- `004_*.sql` — one in-place `ALTER` that adds the `run_id` and `emit_id` columns and
  extends the sort key to `(repo, pr_number, run_id, emit_id)`, keeping the
  `SharedReplacingMergeTree` engine (no new table, backfill, or `EXCHANGE`)
- `005_alter_greenlight_pr_state_add_shadow.sql` — add the `shadow` Bool (`DEFAULT false`,
  `AFTER emit_id`, deliberately *not* in the sort key)

Because a file exists here it does not follow that it was applied — confirm against
`system.columns` for `(database = 'misc', table = 'greenlight_pr_state')` before relying on any
column.

The table is append-only-equivalent: the `SharedReplacingMergeTree` never collapses a row
because the sort key `(repo, pr_number, run_id, emit_id)` ends in a per-emit UUID (`emit_id`),
so every verdict emit is retained as history. greenlight selects the authoritative row per PR
at read time by highest `run_id`, then latest `version` (`state.read_latest_states`) —
race-proof, so a superseded slower dispatch that finishes with a later `version` still loses to
the newer dispatch's higher `run_id`. Applying `004` and deploying the clickhouse-replicator-s3
Lambda adapter (which gains the matching `run_id` and `emit_id` columns) is a lockstep go-live:
a schema skew between them drops rows.

`005` is not lockstep — it is strictly ordered, DDL first. Two torchci readers reference `shadow`
unconditionally and deploy to Vercel on merge: `clickhouse_queries/greenlight_pr_states/query.sql`
(Dr. CI's render) and `pages/api/greenlight/pr_state.ts` (the route pytorch's land-time merge gate
reads). Against a table without the column that route returns 500, and since it is the gate's only
data source, every greenlight-authorized merge waits out the gate's 15-minute transport budget and
is then denied. Apply the DDL and verify the column via `system.columns` before merging either
reader.

The `verdict` subcommand does NOT write ClickHouse directly: it emits a gzipped JSON row
that the record workflow uploads to `s3://gha-artifacts/greenlight_pr_state/`, and the
clickhouse-replicator-s3 path ingests it into the table. greenlight reads ClickHouse via
`clickhouse_client.connect()` — the `review` scan looks up each PR's authoritative state
here, by `(repo, pr_number)` — using the standard `CLICKHOUSE_*` connection variables
(`CLICKHOUSE_HOST` or its `CLICKHOUSE_ENDPOINT` alias, `CLICKHOUSE_USERNAME`,
`CLICKHOUSE_PASSWORD`, and `CLICKHOUSE_PORT` default `8443`). `pytorch/pytorch`'s land-time gate
reads the same table, but never directly: it goes through the
`https://hud.pytorch.org/api/greenlight/pr_state` route, which applies the same row selection
plus a `shadow = false` filter. See the README's "Land-time verification".
