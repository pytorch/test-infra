# ci_cost

Per-owner CI usage baselines for pytorch/pytorch, and the growth allowed over
them. Git is the source of truth: each change is reviewed in a PR.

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
  - `runner_label_buckets`: the sha256 of the runner-label map the baseline was
    computed under;
  - `note`: free text.

  `alerts.attribution` (`occupancy` or `test_ratio`) is the attribution alerts
  compare against, and the one the CLI ranks and shows owners by.

  No owners are tracked yet: the first ones are proposed in their own PR.

The runner-label map (runner label to capacity bucket) is
`torchci/lib/tests/cost/capacityMap.json` for now.

## Editing

The CLI writes the owner entries, in one canonical form; CI rejects any other
bytes. Run it from `tools/`:

```bash
python3 -m torchci.ci_cost propose OWNER... --from DAY --to DAY       # (re)compute those owners' baselines
python3 -m torchci.ci_cost propose --top N --from DAY --to DAY        # the N owners with the most elastic CPU + GPU h/commit
python3 -m torchci.ci_cost propose --min-hours H --from DAY --to DAY  # every owner at or above H elastic CPU + GPU h/commit
python3 -m torchci.ci_cost set OWNER... --growth PCT                  # also --growth-cpu, --growth-gpu, --growth-fixed (PCT or none), --note
python3 -m torchci.ci_cost remove OWNER...
python3 -m torchci.ci_cost show [OWNER...] [--ref REV] [--envs]
python3 -m torchci.ci_cost check [--base REV]
```

- `propose` reads ClickHouse (`CLICKHOUSE_ENDPOINT`, `CLICKHOUSE_USERNAME`,
  `CLICKHOUSE_PASSWORD`), and so does `show --envs`. The other commands only
  read and write the file. Nothing writes ClickHouse.
- `propose` keeps an owner's growth and note unless given. A new owner gets 25%
  for elastic CPU and GPU, and `null` for fixed.
- Mutating commands print the diff and rewrite the file. Commit it in a PR.
- `alerts.attribution` has no command: switch it by editing that one line. The
  bytes stay canonical, and `check --base` reports the switch.
- `--file` points any command at a copy, e.g. one in `/tmp` to try things on.
  `show --ref` and `check --base` then read `ci_cost/owner-growth.json` at REV.
- CI (`.github/workflows/torchci.yml`) runs `check`. On a PR it also runs
  `check --base` against the PR's base: a new or re-baselined owner must name
  the current runner-label map's sha256.

## Later

- The runner-label map moves here as `runner-label-buckets.json`.
- The cost page's Growth tab takes each owner's baseline, growth and window
  from `owner-growth.json` as its defaults.
- Growth alerts: on merge, the files are copied verbatim into ClickHouse, and
  the alert rules read the latest copy. Changing a value here doesn't reset an
  alert.
