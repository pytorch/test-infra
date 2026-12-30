# ci_cost

Per-owner CI usage baselines for pytorch/pytorch, the growth allowed over
them, and the runner-label buckets they are computed under. Git is the source
of truth: each change is reviewed in a PR.

## Files

- `owner-growth.json`: for each tracked owner (a test file owner, as
  `ci.owners` names it):
  - `window`, `days`, `excluded_days`, `main_pushes`: the whole days the
    baseline was computed over, the incomplete days left out, and the pushes to
    main in them;
  - `baseline`: push:main runner-hours per push to main (h/commit) by capacity
    bucket (`elastic_cpu`, `elastic_gpu`, `fixed`), under both attributions
    (`occupancy`, `test_ratio`). Values are frozen: they change only when the
    owner is proposed again;
  - `growth_pct`: the growth allowed over the baseline per bucket, a whole
    percent from 0 to 300, or `null` for not alerted;
  - `runner_label_buckets`: the sha256 of `runner-label-buckets.json` the
    baseline was computed under;
  - `note`: free text.

  `alerts.attribution` (`occupancy` or `test_ratio`) is the attribution alerts
  compare against, and the one the CLI ranks and shows owners by.

  No owners are tracked yet: the first ones are proposed in their own PR.

- `runner-label-buckets.json`: each runner label's capacity bucket
  (`elastic_cpu`, `elastic_gpu` or `fixed`), with its source and reason,
  derived from the runner definitions: pytorch/ci-infra's OSDC runners and
  nodepools, and this repository's scale configs. `source.ci_infra_sha` is the
  ci-infra commit it was derived from. The cost page imports it, and the CLI
  computes baselines with it.

## Editing

The CLI writes both files, each in one canonical form; CI rejects any other
bytes. Run it from `tools/`:

```bash
python3 -m torchci.ci_cost propose OWNER... --from DAY --to DAY       # (re)compute those owners' baselines
python3 -m torchci.ci_cost propose --top N --from DAY --to DAY        # the N owners with the most elastic CPU + GPU h/commit
python3 -m torchci.ci_cost propose --min-hours H --from DAY --to DAY  # every owner at or above H elastic CPU + GPU h/commit
python3 -m torchci.ci_cost set OWNER... --growth PCT                  # also --growth-cpu, --growth-gpu, --growth-fixed (PCT or none), --note
python3 -m torchci.ci_cost remove OWNER...
python3 -m torchci.ci_cost show [OWNER...] [--ref REV] [--envs]
python3 -m torchci.ci_cost check [--base REV]

python3 -m torchci.ci_cost buckets update --ci-infra PATH            # rederive runner-label-buckets.json
python3 -m torchci.ci_cost buckets check [--ci-infra PATH]           # valid and canonical; with --ci-infra, not stale
python3 -m torchci.ci_cost buckets diff [--ref REV]                  # labels added, removed or moved since REV (default HEAD)
```

- `propose` reads ClickHouse (`CLICKHOUSE_ENDPOINT`, `CLICKHOUSE_USERNAME`,
  `CLICKHOUSE_PASSWORD`), and so does `show --envs`. The other commands only
  read and write files; only `sync` (below) writes ClickHouse.
- `propose` keeps an owner's growth and note unless given. A new owner gets 25%
  for elastic CPU and GPU, and `null` for fixed.
- Mutating commands print the diff and rewrite the file. Commit it in a PR.
- `alerts.attribution` has no command: switch it by editing that one line. The
  bytes stay canonical, and `check --base` reports the switch.
- `buckets update` records the ci-infra checkout's full HEAD commit. To use
  another commit, check it out; `--ci-infra-sha` (all 40 hex digits) is only
  for a copy that isn't a git checkout, and it refuses runner definitions the
  checkout hasn't committed. It refuses (exit 2) runner definitions
  that don't say one bucket, and a label that would change bucket unless
  `--accept-bucket-changes`; when the checkout isn't at the commit the map
  records, the refusal says so (an older checkout would undo newer runners).
  Labels are never dropped. Owner entries keep the sha256 they were proposed
  under: a regeneration re-baselines no one.
- To go back to an older map exactly, restore it with git
  (`git restore --source REV -- ci_cost/runner-label-buckets.json`).
- `--file` points any command at a copy, e.g. one in `/tmp` to try things on.
  `show --ref`, `check --base` and `buckets diff --ref` then read the
  checkout's file at REV.
- CI (`.github/workflows/torchci.yml`) runs `check` and `buckets check`. On a
  PR it also runs `check --base` against the PR's base: a new or re-baselined
  owner must name the current `runner-label-buckets.json` sha256.

## Sync

Alert rules read the files from ClickHouse's `cost_config`
(`clickhouse_db_schema/ci/000010-cost-config.sql`), never from git:

```bash
python3 -m torchci.ci_cost sync --database fortesting [--file PATH] [--buckets-file PATH]            # what it would insert
python3 -m torchci.ci_cost sync --database fortesting [--file PATH] [--buckets-file PATH] --execute
```

- Only `fortesting` for now. `ci` will be synced by a workflow from main's
  commits only.
- A sync inserts both files in one synchronous INSERT, one row each under one
  `synced_at`, byte for byte (`json`, and its `sha256`), with the checkout's
  HEAD (`git_sha`) and the pull request its subject names (`pull_request`,
  else NULL).
- It prints which bytes aren't HEAD's (an edited file, one not in HEAD, or
  `--file` or `--buckets-file`), but doesn't store it: only fortesting accepts
  such a copy, and `ci` will sync main's commits only.
- It refuses files that fail `check` or `buckets check`, and an owner file
  without owners. The committed one has none until the first owners are
  proposed, so sync a seeded copy with `--file`.
- It refuses files over 1 MiB together: the ClickHouse driver splits a larger
  insert into several blocks, and the one-block insert is what makes a sync
  whole or nothing. The insert also pins the block to all the rows.
- It skips (exit 0) when the latest sync has both files with the same
  sha256, so a rerun writes nothing. A revert is a new sync of the older bytes.
- After inserting, it reads the rows back and checks the files and their
  sha256 in ClickHouse. A bad read back exits 1; the rows stay, and the rules
  read a bad latest sync as no data, so sync again.
- Without `--execute` it prints the rows and whether it would skip, and
  writes nothing. `--execute` needs a writer's credentials.

## Alerts

One Grafana alert rule per alerted owner: an owner in the latest sync with an
elastic growth that isn't `null`. The rules live in folder `CI Growth Alerts` (uid `ftpx6r`),
group `growth`, and notify the canary receiver only (`tools/torchci/ci_cost/settings.py`,
`ALERT_*`; changing those is a reviewed PR).

```bash
python3 -m torchci.ci_cost alerts plan [OWNER...]                     # what apply would change, each bucket's growth used now, a plan hash
python3 -m torchci.ci_cost alerts apply [OWNER...] [--interval 2m]    # the same, then the command that carries it out
python3 -m torchci.ci_cost alerts apply [OWNER...] --execute --expect-plan HASH
python3 -m torchci.ci_cost alerts pause|resume OWNER... [--execute --expect-plan HASH]
python3 -m torchci.ci_cost alerts teardown --all [--execute --expect-plan HASH]
```

- Each rule's SQL is fixed text; only the owner's name differs. At every
  evaluation it reads the latest sync of both files from `cost_config`, so a
  sync (new baselines, growth, buckets or `alerts.attribution`) never changes a
  rule and never resets an alert. Only owners joining or leaving need
  `alerts apply`.
- A rule has two alert instances, one per elastic bucket (label `bucket`:
  `elastic_cpu` or `elastic_gpu`); each opens, closes and keeps its history on
  its own. Its query returns one row per bucket, `growth_used` = (current -
  baseline) / max(growth x baseline, floor), current being the last 5 whole
  days' push:main h/commit: the rise as a share of the rise allowed, at least
  the floor (`ALERT_FLOORS`). A bucket opens above 100% and closes below 80%.
  A bucket with `null` growth, or both buckets of an owner removed from the
  file, read 0 and close.
- The query returns both rows or none. None, so every instance keeps its
  state, unless the latest sync is whole and valid (one row per file, one
  `git_sha`, `json` hashing to `sha256`, known versions and attribution,
  owners and labels, and nothing `check` refuses in what the rules read), the
  owner's entry is well formed, and `ci.test_cost` is fresh.
- A detail query (refId D) is the same SQL, guards included, with two more
  columns: `detail`, the bucket's numbers in words for the summary, and
  `data`, both buckets' as JSON (annotation `ci_cost_data`). Grafana reads an
  empty or failed D as no data for the whole rule, holding every instance's
  state until the next evaluation; `alerts plan` refuses a D that disagrees
  with the query.
- Notifications group by folder and rule: one per owner, carrying whichever
  of its buckets fire (or just resolved); each one's `ci_cost_data` has both
  buckets' numbers. Routing to alerting-infra needs its group-aware Issue
  handling first (its Lambda reads `alerts[0]` only).
- The group evaluates every 6h (`ALERT_INTERVAL`); `--interval 2m` speeds a
  drill up. Don't switch a firing drill straight back to 6h: Alertmanager can
  expire its alerts before the next evaluation. Restore 6h after the drill
  resolves or is torn down.
- Every command reads the latest sync, never the checkout's file, refuses an
  invalid or missing one, and covers it in the plan hash. `plan` flags when
  the synced files differ from HEAD's (lag); `apply` refuses that outside
  `fortesting`, which takes syncs of any copy for drills.
- Without `--execute` nothing is written. `--execute` needs the plan hash the
  dry run printed, plans again, and refuses if anything changed.
- `apply` keeps every rule's paused flag (only `pause` and `resume` change
  one), needs `--allow-delete` to delete more than one rule, and never sends
  an empty group: only `teardown --all` deletes the group. Every write is read
  back.
- Every command refuses the whole group unless each rule in it is the tool's
  own: its UID the owner label's, exactly the allowed labels and receiver, and
  this folder and group with provenance `api` (the single-rule GET). A rule to
  create must not exist anywhere (a 404): a group write would move it here.
  Only a 404 reads as missing; any other answer without the group's rules is
  refused as incomplete, and redirects are never followed.
- Credentials: `GRAFANA_URL`, `GRAFANA_TOKEN` and the read-only `CLICKHOUSE_*`.

## Later

- The cost page's Growth tab takes each owner's baseline, growth and window
  from `owner-growth.json` as its defaults.
