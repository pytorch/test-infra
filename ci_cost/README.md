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
  read and write files. Nothing writes ClickHouse.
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

## Later

- The cost page's Growth tab takes each owner's baseline, growth and window
  from `owner-growth.json` as its defaults.
- Growth alerts: on merge, the files are copied verbatim into ClickHouse, and
  the alert rules read the latest copy. Changing a value here doesn't reset an
  alert.
