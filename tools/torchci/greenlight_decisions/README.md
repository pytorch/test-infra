# greenlight_decisions

Exports one CSV row per pull request that greenlight has recorded state for, so
its verdicts can be reviewed in a spreadsheet. Verdicts, PR status, human
reviews and PR size all come from one ClickHouse query; the size of the diff
each verdict actually judged comes from the GitHub compare API.

## Running

```bash
cd tools/torchci
pip install -r requirements.txt
pip install -e .
python -m torchci.greenlight_decisions
```

`pip install -e .` alone is not enough — `pyproject.toml` declares no
dependencies, so the ClickHouse driver comes from `requirements.txt`.

Runtime requirements:

- `CLICKHOUSE_ENDPOINT`, `CLICKHOUSE_USERNAME`, `CLICKHOUSE_PASSWORD`. If your
  shell already defines `CLICKHOUSE_HOST` instead (the variable the greenlight
  tooling uses), pass `CLICKHOUSE_ENDPOINT="$CLICKHOUSE_HOST"`. The host must be
  reachable over HTTPS from wherever you run this.
- The `gh` CLI, authenticated. It is not in any requirements file because it is
  not a Python package. `--skip-loc` is the only mode that does not need it.

Everything the tool does is read-only.

| flag | default | effect |
| --- | --- | --- |
| `--repo` | `pytorch/pytorch` | repository to export |
| `--as-of` | now | bound **what greenlight recorded** to this ISO-8601 instant. Bounds nothing else — see misreading 2 |
| `--output` | `greenlight_decisions_<as-of>.csv` | destination |
| `--skip-loc` | off | skip every GitHub call and leave the LOC columns blank |
| `--sample-frac` | off | export only this share of the pull requests, in (0, 1], rounded up |
| `--sample-cap` | off | export at most this many pull requests |
| `--seed` | `0` | which sample; pass the replay's `--seed` |

The default output lands in the current directory. Run from inside the repo and
you get an untracked CSV in your working tree; `.gitignore` covers
`greenlight_decisions_*.csv`, but pointing `--output` somewhere outside the
checkout is tidier.

`--skip-loc` turns the export into a pure SQL read that finishes in seconds. A
full run makes one GitHub compare call per decided PR, plus a second only for
those whose head moved after the verdict — about 1.2 calls per PR today, two in
the worst case.

`--sample-frac`, `--sample-cap` or both export a reproducible sample instead:
`min(cap, ceil(frac * n))` of the `n` pull requests the query returned, chosen
before any GitHub call, so only the sampled ones are measured. Each is ranked by
the sha256 of the seed and its `repo` and `pr_number` cells, and the lowest
ranks are kept in the query's order. `greenlight_replay` samples by that same
key, so under the same `--seed` its `--sample-n` draw from a sampled export is
its draw from the full export whenever at least that many sampled rows survive
its frame, and a subset of it otherwise. Without either flag `--seed` does
nothing.

Exit codes: `0` success; `1` nothing was written (could not connect, query
failed, no rows, or the file could not be written); `3` the CSV was written but
more than half the attempted LOC measurements failed, so the LOC and
`verdict_staleness` columns describe the outage rather than the pull requests.
The output file is built beside its destination and moved into place, so a
failed or interrupted run never leaves a truncated CSV or destroys a previous
one.

## Five ways to misread this file

**1. `loc` is the size of what greenlight judged, not the size of what shipped.**
The diff is measured at `decision_head_sha`, the head the verdict covers. For PR
192258 greenlight judged 71 lines and 18 shipped. Summing `loc` over landed rows
does not give "lines greenlight approved into main"; it gives the size of the
diffs it looked at, which is a different number. `pr_loc` is the other question —
the PR's own current size — and the two are deliberately separate columns.

**2. `--as-of` bounds what greenlight recorded, and nothing else.** It applies
`version <= as_of` to `misc.greenlight_pr_state`, so every column read off that
table moves with the cutoff — the verdict, `n_terminal_decisions`,
`lifecycle_status`, and `is_shadow`, which aggregates the rows the cutoff
admitted and nothing later. Replay with an `--as-of` before
`2026-09-10T00:52:30Z` and every row reads `is_shadow = false`, because no
shadow row existed yet. It does **not** bound:

- `pr_status` — the latest value in the `default.pull_request` mirror
- `landed` — derived from main's current history
- `reverted` — derived from main's current history
- `final_head_sha`, and therefore `verdict_staleness` — also the latest
  mirrored value

So replaying an old `--as-of` gives you the verdicts as they stood then, judged
against the world as it is now. A PR that was open at that instant and has since
landed and been reverted shows its old verdict beside `landed=true,
reverted=true`. That is usually the question people want — "what did greenlight
say, and what became of it" — but "as of" implies a snapshot and this is not
one.

**3. One row per PR keeps only one of a PR's verdicts.** greenlight re-reviews on
new pushes, so a PR accumulates verdicts and the row carries a single one. PR
192132 recorded fifteen terminal verdicts over about five days, spanning both
`LAND` and `NO_LAND` under two different reasons; its row shows one of them —
`NO_LAND` — on a pull request that landed.

The information lost is smaller than that suggests: most discarded verdicts
repeat the `(status, reason)` the surviving row already reports, and only a
small minority of PRs ever changed verdict at all. `verdict_flipped` marks those,
and `n_terminal_decisions` above 1 marks a row that summarises a sequence. Two
consequences hold regardless — a reason histogram from this CSV under-counts
distinct `(PR, status, reason)` combinations, so read it as a ranking rather
than a census; and no row should be quoted as "what greenlight said" about a PR
without checking those two columns first.

**4. `verdict_staleness = exact` does not guarantee greenlight approved what
shipped.** PR 194741 matched exactly, and mergebot's rebase still dropped half
the change because a sibling PR had bumped the same pin minutes earlier. The
comparison is between the judged head and the final head of *this* PR; a landrace
against a sibling is invisible to it. This tool cannot detect that class at all.

**5. `is_shadow = false` over the older half of the file is a default, not a
measurement.** `misc.greenlight_pr_state` starts 2026-07-31; its `shadow` column
was added later, with `DEFAULT false` backfilling every row that already
existed. The first row recording a real shadow evaluation is
`2026-09-10T00:52:30Z`. Before that instant no `false` can be told apart from
its backfill, and it would carry no information either way, because greenlight
was still listing only PRs from trusted authors. The two halves are different
populations. Split on that instant by each PR's earliest state row, as of
2026-09-17: 203 PRs before it, 0 shadow; 162 after it, 82 shadow. So a shadow
rate over the whole file is 82/365 — 22% — and over the half where the question
exists, 51%. The 22% is not wrong about the rows it counts, only about what it
is a rate of.

Those figures come from `misc.greenlight_pr_state` and cannot be reproduced from
the CSV. No column carries a PR's earliest state row; `decision_version`, the
nearest thing, timestamps the *selected* verdict and is blank on the 31 rows
that never reached one. Split on it instead and you get 188 before and 146
after, 57 shadow, a rate of 39%, and 31 rows you cannot place at all.

Both rates also count PRs greenlight never looked at. 25 of the 82 hold one
state row and no more: the `REVERTED` exclusion the scan's revert guard writes
for a PR already reverted when it was listed. No review ran and no verdict
exists, so the flag there is a statement about the PR's authority rather than
about an evaluation — a correct one: as of 2026-09-17 no such author was a
trusted author. Those 25 are exactly the after-half rows reading
`lifecycle_status = never-reviewed`; excluding them puts the 51% at 57/137, or
41.6%.

The shadow half may be a sample rather than a census besides. Until the third
era (see `is_shadow` below), `PYTORCH_GREENLIGHT_SHADOW_ROLLOUT` admitted a
stable sha256-keyed fraction of the shadow PRs to the fingerprint fan-out, and a
held-out PR was never evaluated — though it still reached the revert guard, so
it can enter this file carrying a `REVERTED` row and nothing else. **The
deployed values are in the history of pytorch-gha-infra-2's
`runners/regions/us-east-1/lambdas/greenlight-scan.tf`, and each scan logged the
value it ran with.** That file's commits set `0.0` (f6f527f, 2026-09-09),
`0.1` (a8f4477, 2026-09-10), `0.2` (3a0a123, 2026-09-14), `0.5` (e1129cb,
2026-09-17) and `1.0` (41c9d33, 2026-09-18) — UTC commit dates; each value took
effect when it was applied. At `1.0` the denominator was the whole evaluation
cohort; below it, only what the dial admitted. That bounds who reaches this
file; it is not a property of the column.

## How the verdict is chosen

A PR's row carries one terminal verdict (`LAND` or `NO_LAND`) out of however many
greenlight recorded. The winner is **the verdict whose head SHA matches the PR's
final head**, if one exists; otherwise the most recent verdict by run and
version. Head-match outranks recency deliberately — a verdict covering the code
as it now stands is more useful than a newer one that judged something else.
This is not last-writer-wins, and `verdict_staleness` tells you which case you
got.

## Columns

### Identity and outcome

- `repo`, `pr_number`, `pr_url` — which PR the row is about.
- `pr_status` — `open`, `closed-merged` or `closed-abandoned`. This is the PR's
  own state, **not** a did-this-ship predicate: pytorch reopens a PR when it is
  reverted, so a PR that landed can read `open`. Three do today (164128, 166813,
  185173 — landed, reverted, reopened). Use `landed` for that question. A PR
  closed as a duplicate reports as `closed-abandoned`, with no separate value,
  because closing as a duplicate is an issues-only action and GitHub's pull
  request object carries no `state_reason` to distinguish it.
- `landed` — whether the code reached `main`. True when GitHub reports the PR
  merged (the merge button, how release-branch PRs land) **or** when a commit on
  `main` carries the PR's `Pull Request resolved:` trailer (normal, ghstack and
  GitHub-native stack landings, where mergebot rebases and pushes rather than
  pressing merge).
  The export refuses a corpus with closed PRs but no trailer match on
  `pytorch/pytorch` only, which lands through mergebot; other repos may land by
  merge button alone, so no match is normal there.
  Neither branch alone is complete. `closed-merged` holds exactly when
  `landed AND NOT open`.
- `base_ref` — the branch the PR targets: `main`, a `release/*` branch, a
  `gh/<user>/<n>/base` branch for ghstack PRs, or the head branch of the PR below
  it for a PR in a GitHub-native stack. Different populations, worth splitting
  before drawing conclusions.
- `reverted` — whether the code was reverted off `main`, read from main's
  history and independent of which verdict the row selected. Every reverted PR
  is also `landed`. A `LAND` with `reverted = true` is a false approval, not a
  success.
- `is_shadow` — whether greenlight's evaluation of this PR carried no authority.
  A shadow run is not a dry run: greenlight fingerprints the PR, dispatches the
  reviewer and records the verdict exactly as it would otherwise. What it
  withholds is force — no approving review, any standing greenlight approval
  dismissed, and nothing the land-time merge gate sees, which reads the ledger
  over `shadow = false`. On `pytorch/pytorch` it withholds visibility too, and
  that is the whole of it: the repo is in `constants.DRCI_STATUS_COMMENT_REPOS`,
  so greenlight posts no status comment of its own and Dr. CI renders the
  recorded row instead — behind the same `shadow = false`. Nothing on the pull
  request shows a shadow evaluation happened; it exists only in the ledger this
  export and the HUD quality dashboard read. On a repo Dr. CI does not render,
  greenlight posts no comment for a shadow row either.

  Authority is decided per row, and the author and the PR's base are what
  normally decide it: the scan decides it before dispatch, a terminal verdict
  ORs the caller's `--shadow` against a fresh eligibility check of the
  reviewed commit, a marker row (`AI_REVIEW_STARTED`, `CANCELLED`, `FAILED`)
  takes `--shadow` verbatim, and a `REVERTED` row takes the scan's answer —
  except that a PR with a recorded row gets a non-shadow `REVERTED` row, because
  that row can only deny. **Who carries authority is set by pytorch's
  `merge_rules.yaml` as greenlight read it; read that rather than a list of
  logins here, which goes stale.** Its git history says how it stood. A PR
  carries authority only when a valid merge rule names the author, whatever
  files it changes, and it is based on `main`, is a ghstack PR, or is in a
  GitHub-native stack whose trunk is `main`. The native-stack case holds for
  the scan from the deployment of the `greenlight-scan` release that reviews
  such PRs, and for workflow runs dispatched on `main`, the verdict's
  included, from the merge (see dispatch refs below). Until the third era
  below, every other PR was shadow by default.
  `--shadow` — a CLI flag, and a `workflow_dispatch` input on the reviewer
  workflow — makes anyone shadow on demand.

  Those rules hold in the last of four eras — a hardcoded set, then the
  trusted-authors issue plus merge rules, then merge rules alone without shadow
  reviews, then any path — and a row follows the era it was written in:

  - **Hardcoded set.** Rows written before the issue went live were decided by
    the author alone, against `cohort.TRUSTED_AUTHORS`, a hardcoded set whose
    versions live in greenlight's git history.
  - **Issue plus merge rules**, from the deployment of the `greenlight-scan`
    release carrying pytorch/test-infra #8955 and #8956, both merged
    2026-10-02. Who carried authority was set by the trusted-authors issue,
    pytorch/test-infra #8945, as the scan read it, together with
    `merge_rules.yaml`: a PR carried authority only when its author was listed
    in that issue and a merge rule named the author and covered every file the
    PR changed, on a non-ghstack PR based on `main` if the rule was
    path-scoped. The `REVERTED` exception above applied only when the issue
    listed the PR's author. The issue's edit history and `merge_rules.yaml`'s
    git history say how they stood.
  - **Merge rules alone, without shadow reviews**, from the deployment of the
    `greenlight-scan` release that stops reading the issue. The deployed scan
    dispatches nothing for a PR without authority, so it gets no review rows;
    the revert guard's `REVERTED` row is the only row that scan can write for
    it. Shadow rows then come only from that `REVERTED` row, a terminal verdict
    whose fresh merge-rule check fails, `--shadow`, or a local
    `--allow-untrusted-author` run, and the HUD quality dashboard's totals in
    its default `all` mode drop from that day.
  - **Any path**, from the deployment of the `greenlight-scan` release that
    stops reading a PR's files. Before it, the merge rule naming the author
    also had to cover every file the PR changed, and the base test bound only
    authors whom path-scoped rules alone named.

  Runs of `.github/workflows/greenlight-review.yml` use the code at their
  dispatch ref, so a run dispatched on `main` crosses each boundary when its
  change merges, not when the `greenlight-scan` release is deployed.

  `is_shadow` describes the PR rather than the selected verdict: it is an OR
  over every state row the PR has, markers and `REVERTED` exclusions included.
  It answers "was this PR evaluated in shadow", which is a different question
  from "did the verdict in *this row* carry authority". The two diverge on any
  PR holding rows of both kinds:

  - one whose authority changed mid-review: its author added to or removed from
    the trusted-authors issue (issue plus merge rules), a push that moved its
    files into or out of the covering merge rule (before any path), a
    non-ghstack PR retargeted away from `main` other than into a GitHub-native
    stack on `main`, a non-ghstack PR on a base other than `main` leaving such
    a stack (unstacked, or its stack's trunk changed), or a merge-rules change;
    before any path, a base change counted for path-scoped authors only;
  - a verdict recorded after the head moved off the reviewed commit, or on a
    base the base test refuses, which is shadow; before any path, only a
    path-scoped author's, also when its base branch changed while it listed
    the files;
  - a `REVERTED` row stamped differently from the PR's other rows: non-shadow on
    a shadow PR (under merge rules alone, every one; under the issue plus merge
    rules, one whose author was listed), or shadow on a PR whose author was no
    longer listed (issue plus merge rules);
  - one `--shadow` dispatch against an authoritative PR.

  None had happened as of 2026-09-17, when every PR's rows agreed. The hardcoded
  trusted-author set also changed after the first recorded shadow row, and those
  later additions were not checked. **No column in this file bounds that risk, and
  `n_terminal_decisions` in particular does not**: it counts `LAND`/`NO_LAND`
  rows only, while the OR runs over all of them, so 61 of today's 82 shadow PRs
  are flagged by rows the count cannot see and carry at most one terminal
  decision. Checking it means going back to the ledger.

  Never blank — it aggregates the rows that define the corpus, so a PR that
  never reached a verdict still carries a real value, and 25 of today's 82 are
  exactly that. Before computing a rate from it, see misreading 5.

### The verdict

See misreading 3 before treating any of these as "what greenlight said".

- `decision` — `LAND`, `NO_LAND`, or empty when greenlight never reached a
  verdict.
- `decision_reason` — greenlight's machine-readable reason code.
- `decision_summary` — the first sentence of `decision_message`, capped at 200
  characters. For scanning; quote the full message, not this.
- `decision_message` — greenlight's full prose. LLM-authored.
- `n_terminal_decisions` — how many terminal verdicts this PR accumulated.
  Above 1 means the row summarises a sequence.
- `verdict_flipped` — whether this PR's verdicts were not all the same status.
  This is the honest "greenlight changed its mind" signal;
  `n_terminal_decisions > 1` alone usually just means it repeated itself.
- `lifecycle_status` — `decided` (a verdict exists, almost every row), or why
  `decision` is empty: `never-reviewed`, `in-flight` (a review started and never
  finished), `failed` (the review errored).

### Human review

- `human_approvals` — how many humans have a live approval.
- `human_approvers` — their logins, **semicolon-separated**. Splitting on `,`
  silently yields one field. Dismissed approvals are excluded; counting them
  would overstate approval, the worst direction for a land gate to be wrong in.
  Bots are excluded. greenlight's own author appears here, which is a confound
  for "an independent human approved".
- `human_change_requesters` — logins with live requested changes, same
  separator and same exclusions.
- `human_changes_requested` — **was zero on every row as of 2026-09-03.** A
  column of zeros is the finding, not a broken column: no human had requested
  changes on any greenlight-reviewed PR.

### Size

- `additions` / `deletions` / `changed_files` — GitHub's own counters for the
  pull request as it currently stands.
- `pr_loc` — `additions + deletions`. The size of the PR.
- `loc` — **added plus removed lines** in the diff greenlight judged, measured
  at `decision_head_sha`. Not a net change, and not the same question as
  `pr_loc`; the two disagree whenever the head moved after the verdict. See
  misreading 1.
- `sig_loc` — `loc` minus blank lines, comment lines and documentation files.
  Tests count as code.

### Provenance and diagnostics

- `decision_head_sha` — the head greenlight judged.
- `final_head_sha` — the PR's head as of the last mirror sync, not a live read.
- `base_sha` — the base the diff was measured against.
- `verdict_staleness` — how far the final head drifted from the judged one. The
  measured values come from `loc.STALENESS_*`; this export adds `none` on top.
  Three of them are findings about the code: `exact` (same head), `rebase-only`
  (different head, byte-identical content), `content-changed` (greenlight never
  saw what shipped). Two are not findings at all and must not be counted as
  drift: `not-measured` means the comparison could not be made, which is a
  statement about the tool or an unreachable GitHub, and `none` means there was
  no verdict to be stale against. A blank is a third non-finding — the
  measurement was never attempted, which `--skip-loc` produces. And `exact` is
  weaker than it sounds; see misreading 4.
- `files_changed_after_verdict` — how many files differ between the judged and
  final diffs. Blank, not `0`, when the comparison was not made.
- `decision_run_id` — which greenlight run emitted the selected verdict.
- `decision_version` — when it was emitted, to millisecond precision. Feeding
  this value straight back as `--as-of` reproduces the state including that
  verdict; the milliseconds are load-bearing for that, since truncating to
  seconds excludes it and the PR then reads as never decided.
- `loc_status` — whether the LOC measurement can be trusted, and if not, why.
  **The emitted set is defined in code, not here:
  `loc.LOC_STATUSES_BY_SEVERITY`, ordered least to most severe.** Read that
  tuple rather than a list in prose, which goes stale. What the categories mean
  for a consumer: `ok` is a complete measurement; `binary_skipped` and
  `truncated` are partial, so `loc` understates the diff; `missing_sha` and
  `parse_failed` mean nothing was measured, so `loc` is blank rather than small.
  On top of that closed set the export can emit a free-form
  `error: <Type>: <message>` when a lookup raised — so the column is **not** a
  closed enum. Filter with a prefix match on `error:` plus membership in the
  tuple; do not assume you have seen every value. One PR failing never aborts
  the export; it gets blank LOC columns and a status here. If most rows carry a
  failure the run exits 3 and the whole column is describing the run.
- `snapshot_at` — the `--as-of` value, repeated on every row. Second precision;
  unlike `decision_version` it is not used to reproduce anything.

## CSV handling

Written with a UTF-8 BOM: `decision_message` is prose and carries non-ASCII
characters (em-dashes, today), which Excel on Windows renders as mojibake
without one.

Any cell whose text begins with `=`, `+`, `-` or `@` is prefixed with an
apostrophe so Excel and Sheets do not evaluate it. The check looks past leading
whitespace and control bytes, because spreadsheets strip those before deciding
whether a cell is a formula. `decision_message` is LLM-authored and can
legitimately open with a `-` bullet. No column in this schema is ever negative,
so the guard has no numeric false positives.
