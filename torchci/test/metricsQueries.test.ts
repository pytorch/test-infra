import { readFileSync } from "fs";
import path from "path";

// Sibling queries (<name>_historical, ttrs_first_failures, main_pushes_historical)
// duplicate the counting rules of the saved queries they derive from. These tests
// pin the SQL text of each shared rule so an edit to one file cannot silently
// drift from the other. They do not execute SQL.

const queryPath = (name: string, file = "query.sql") =>
  path.resolve(__dirname, "..", "clickhouse_queries", name, file);

const read = (name: string) => readFileSync(queryPath(name), "utf-8");

const stripComments = (sql: string) => sql.replace(/--.*$/gm, "");

const normalize = (sql: string) =>
  stripComments(sql)
    .replace(/\s+/g, " ")
    .replace(/([({]) /g, "$1")
    .replace(/ ([)}])/g, "$1")
    .trim()
    .toLowerCase();

// Top-level CTEs of a query by name, matched by balanced parentheses.
function ctes(sql: string): Map<string, string> {
  const text = stripComments(sql);
  const closeOf = (open: number): number => {
    let depth = 0;
    for (let i = open; i < text.length; i++) {
      const char = text[i];
      if (char === "'") {
        for (i++; i < text.length && text[i] !== "'"; i++) {
          if (text[i] === "\\") i++;
        }
      } else if (char === "(") {
        depth++;
      } else if (char === ")" && --depth === 0) {
        return i;
      }
    }
    throw new Error("A bracket of the query is never closed.");
  };
  const found = new Map<string, string>();
  const head = /\b(\w+)\s+AS\s+\(/gi;
  let readTo = 0;
  for (let match = head.exec(text); match; match = head.exec(text)) {
    if (match.index < readTo) continue;
    const open = match.index + match[0].length - 1;
    const between = text.slice(readTo, match.index);
    const opened = (between.match(/\(/g) ?? []).length;
    const closed = (between.match(/\)/g) ?? []).length;
    if (opened !== closed) continue;
    const close = closeOf(open);
    found.set(match[1].toLowerCase(), normalize(text.slice(open + 1, close)));
    readTo = close + 1;
  }
  return found;
}

interface Edit {
  sibling: string;
  original: string;
  why: string;
}

interface Pin {
  original: string;
  sibling: string;
  same?: string[];
  edited?: Record<string, Edit[]>;
  holds?: string[];
}

const everyPr: Edit = {
  sibling: "main_pr_sha_rows",
  original: "merged_pr_sha_rows",
  why: "the chart counts every PR against main, the KPI the merged ones",
};

const PINS: Pin[] = [
  {
    original: "master_commit_red_avg",
    sibling: "main_commit_status_historical",
    holds: [
      "event != 'workflow_run'",
      "job.name != 'ciflow_should_run'",
      "job.name != 'generate-test-matrix'",
      "job.name not like '%rerun_disabled_tests%'",
      "job.name not like '%unstable%'",
      "name not like '%mem_leak_check%'",
      "job.conclusion in ('failure', 'timed_out', 'cancelled'), (job.run_attempt, job.id)",
    ],
  },
  {
    original: "pr_landing_time_avg",
    sibling: "pr_landing_time_historical",
    same: ["landings", "attempts", "landing_attempts", "pr_landing_times"],
  },
  {
    original: "pr_landing_time_historical",
    sibling: "merge_retry_rate_historical",
    same: ["landings", "attempts", "landing_attempts"],
  },
  {
    original: "weekly_force_merge_stats",
    sibling: "force_merge_stats_historical",
    same: [
      "issue_comments",
      "filtered_merges",
      "all_merges",
      "merges_identifying_force_merges",
    ],
    holds: [
      "force_merge = 1 and (failed_checks_count > 0 or ignored_checks_count > 0)",
      "sum(force_merge) - sum(force_merge_with_failures) as impatience_cnt",
    ],
  },
  {
    original: "merge_retry_rate",
    sibling: "merge_retry_rate_historical",
    same: ["landing_attempts"],
    edited: {
      landings: [
        {
          sibling:
            "head_commit.timestamp >= {starttime: datetime64(3)} - interval 365 day and head_commit.timestamp < {stoptime: datetime64(3)}",
          original: "head_commit.timestamp >= {starttime: datetime64(3)}",
          why: "sibling buckets by landing time and looks back 1 year for prior landings",
        },
      ],
      attempts: [
        {
          sibling:
            "created_at >= {starttime: datetime64(3)} - interval 365 day and created_at < {stoptime: datetime64(3)}",
          original: "created_at >= {starttime: datetime64(3)}",
          why: "same span as landings",
        },
      ],
    },
    holds: ["'pytorchupdatebot'"],
  },
  {
    original: "lf_rollover_percentage",
    sibling: "lf_rollover_historical",
    same: ["normalized_jobs"],
  },
  {
    original: "ttrs_percentiles",
    sibling: "ttrs_first_failures",
    same: [
      "pr_run_shas",
      "pr_shas",
      "failed_jobs",
      "commit_job_durations_steps",
      "workflow_failure",
    ],
    edited: {
      workflow_runs: [everyPr],
      commit_job_durations: [everyPr],
    },
  },
  {
    original: "workflow_duration_percentile",
    sibling: "workflow_duration_historical",
    holds: [
      "date_diff('second', workflow.created_at, workflow.updated_at) as duration_sec",
      "conclusion = 'success'",
      "and lower(workflow.name) in {workflownames: array(string)}",
      "and workflow.created_at >= {starttime: datetime64(3)}",
      "and workflow.created_at < {stoptime: datetime64(3)}",
      "and workflow.run_attempt = 1",
    ],
  },
  {
    original: "workflow_duration_avg",
    sibling: "workflow_duration_historical",
    holds: [
      "date_diff('second', workflow.created_at, workflow.updated_at)",
      "conclusion = 'success'",
      "and lower(workflow.name) in {workflownames: array(string)}",
      "and workflow.run_attempt = 1",
    ],
  },
  {
    original: "log_captures_count",
    sibling: "log_captures_count_historical",
    holds: [
      "and if(j.conclusion = '' and j.torchci_classification_temp.line != '', 'failure', j.conclusion) in ('cancelled', 'failure', 'time_out')",
      "and j.created_at >= {starttime: datetime64(3)} and j.created_at < {stoptime: datetime64(3)}",
      "prewhere conclusion in ('cancelled', 'failure', 'time_out', '') where",
      "prewhere conclusion in ('cancelled', 'failure', 'time_out', '') and run_id in (select arrayjoin(main_runs)) where",
      "from jobs j where j.run_id in (select arrayjoin(main_runs))",
      "select grouparray(id) from default.workflow_run final where",
      "and head_branch = 'main'",
      "and head_repository.full_name = 'pytorch/pytorch'",
      "and event != 'workflow_run'",
      "and event != 'repository_dispatch'",
    ],
  },
  {
    original: "num_commits_master",
    sibling: "main_commit_status_historical",
    holds: [
      "repository.full_name = 'pytorch/pytorch'",
      "ref = 'refs/heads/main'",
      "head_commit.'timestamp' >= {starttime: datetime64(3)}",
      "head_commit.'timestamp' < {stoptime: datetime64(3)}",
    ],
  },
  {
    original: "reverts",
    sibling: "main_pushes_historical",
    holds: [
      "ref in ('refs/heads/master', 'refs/heads/main')",
      "repository.owner.name = 'pytorch'",
      "repository.name = 'pytorch'",
      "like 'revert %'",
      "like 'back out%'",
      "limit 1 by ref, before, after",
    ],
  },
  {
    original: "last_branch_push",
    sibling: "main_pushes_historical",
    holds: ["repository.owner.name = 'pytorch'", "repository.name = 'pytorch'"],
  },
  {
    original: "strict_lag_sec",
    sibling: "strict_lag_sec_historical",
    holds: [
      "{head: string}",
      "'refs/heads/viable/strict'",
      "{owner: string}",
      "{repo: string}",
    ],
  },
];

describe("the /metrics page's sibling queries keep their originals' rules", () => {
  for (const pin of PINS) {
    describe(`${pin.sibling} and ${pin.original}`, () => {
      const original = read(pin.original);
      const sibling = read(pin.sibling);
      const originalCtes = ctes(original);
      const siblingCtes = ctes(sibling);

      for (const name of pin.same ?? []) {
        test(`${name} is the same in both`, () => {
          expect(originalCtes.get(name)).toBeDefined();
          expect(siblingCtes.get(name)).toEqual(originalCtes.get(name));
        });
      }

      for (const [name, edits] of Object.entries(pin.edited ?? {})) {
        test(`${name} is the original's but for ${
          edits.length
        } named difference${edits.length === 1 ? "" : "s"}`, () => {
          let text = siblingCtes.get(name);
          expect(text).toBeDefined();
          expect(originalCtes.get(name)).toBeDefined();
          for (const edit of edits) {
            expect(text).toContain(edit.sibling);
            text = text!.split(edit.sibling).join(edit.original);
          }
          expect(text).toEqual(originalCtes.get(name));
        });
      }

      if (pin.holds) {
        test("both hold the rule's lines", () => {
          for (const line of pin.holds!) {
            expect(normalize(original)).toContain(line);
            expect(normalize(sibling)).toContain(line);
          }
        });
      }
    });
  }

  test("a stranded job or an open run alone cannot mark a job interval", () => {
    const sql = normalize(read("ci_metrics_pending_jobs"));
    expect(sql).toContain(
      "status in ('queued', 'in_progress') and conclusion = ''"
    );
    expect(sql).toContain("status != 'completed' and conclusion = ''");
    expect(sql).toContain("j.run_id = r.id and j.run_attempt = r.run_attempt");
    expect(sql).toContain(
      "r.run_attempt = 1 and lower(r.name) in ('pull', 'trunk'), r.created_at"
    );
    expect(sql).toContain("'failed', if(r.on_main, j.created_at");
    expect(sql).toContain("'load', if(j.running, j.started_at");
  });

  test("red signal uses an eligible PR SHA and only backdates a running Test step", () => {
    const parts = ctes(read("ci_metrics_pending_jobs"));
    expect(parts.get("prs")).toContain(
      "event = 'pull_request' and name in ('pull', 'trunk', 'lint')"
    );
    const tests = parts.get("tests");
    expect(tests).toContain(
      "startswith(n, 'test') and s = 'in_progress' and t > 0"
    );
    expect(tests).toContain("run_id not in");
    expect(tests).toContain("run_attempt = 1 and conclusion = 'failure'");
    expect(tests).toContain("startswith(n, 'test') and s = 'failure'");
    expect(parts.get("events")).toContain(
      "if(t.test_start > 0, t.test_start, observed)"
    );
  });

  test("force merges mark the original request only while the linked run is active", () => {
    const sql = normalize(read("ci_metrics_pending_merges"));
    expect(sql).toContain(
      "(j.1, j.2) in (select id, run_attempt from default.workflow_run final"
    );
    expect(sql).toContain("in (select issue_url, run_id from active)");
    expect(sql).toContain(
      "(issue_url, id) in (select issue_url, comment_id from started)"
    );
    expect(sql).toContain("id not in (select comment_id from default.merges");
  });

  test("main_commit_status_historical checks pending before grading by latest attempt", () => {
    // The KPI lists what ends a pending job. The chart checks the inverse.
    const identity = ctes(read("master_commit_red")).get("job_identity");
    expect(identity).toContain(
      "max(raw_conclusion != ''), 'resolved', any(run_status) = 'completed', 'resolved', datediff('hour', max(created_at), now()) > 36, 'failed', 'pending'"
    );
    const parts = ctes(read("main_commit_status_historical"));
    const attempts = parts.get("attempts");
    expect(attempts).toContain(
      "max(job.conclusion != '') = 0 and any(run.status) != 'completed' and datediff('hour', max(job.created_at), now()) <= 36"
    );
    expect(attempts).toContain(
      "group by job.head_sha, job.name, job.run_id, job.run_attempt"
    );
    expect(attempts).not.toContain("mem_leak_check");
    expect(parts.get("by_name")).toContain(
      "argmaxmerge(last_attempt) as last_red from attempts group by sha, name"
    );
    const heads = parts.get("heads");
    expect(heads).toContain("maxif(ever_red, counted) as had_failure");
    expect(heads).toContain(
      "multiif(max(pending), 'pending', sumif(jobs, counted) <= 10, 'none', maxif(last_red, counted), 'red', had_failure, 'flaky', 'green')"
    );
    expect(normalize(read("main_commit_status_historical"))).toContain(
      "countif(h.outcome = 'pending' and h.had_failure) as pending_with_failures"
    );
  });

  test("main_commit_status_historical counts ungraded heads and non-head commits as No CI", () => {
    const sql = normalize(read("main_commit_status_historical"));
    expect(sql).toContain("commits.size0 as n");
    expect(sql).toContain("limit 1 by (ref, before, after)");
    expect(sql).toContain(
      "from pushes as p left join heads as h on h.sha = p.sha"
    );
    expect(sql).toContain(
      "sum(p.n) - green - flaky - red - pending as no_ci, sum(p.n) as total"
    );
  });

  // The chart shows a failure when it happens, so on any PR against main; the
  // KPI waits for the PR to merge. Both keep to the same repository and base
  // branches, and hand the same rows on.
  test("ttrs_first_failures counts every PR against main, ttrs_percentiles the merged ones", () => {
    const kpi = ctes(read("ttrs_percentiles"));
    const chart = ctes(read("ttrs_first_failures"));
    const merged = kpi.get("merged_pr_shas");
    const every = chart.get("main_pr_shas");
    expect(merged).toBeDefined();
    expect(every).toBeDefined();
    expect(chart.has("merged_pr_shas")).toBe(false);
    expect(merged).toContain("pr.closed_at != '' and label.name = 'merged'");
    for (const word of ["merged", "closed_at", "label"]) {
      expect(every).not.toContain(word);
    }
    const scope =
      "dynamokey like 'pytorch/pytorch/%' and (base.ref = 'master' or base.ref = 'main' or base.ref like 'gh/%/base')";
    expect(merged!.replace(/\bpr\./g, "")).toContain(`and ${scope}`);
    expect(every).toEqual(
      `select distinct pr.number as pr_number, s.url as url, s.sha from (select number from default.pull_request final where ${scope}) pr join pr_shas s on s.pr_number = pr.number`
    );
    expect(chart.get("main_pr_sha_rows")).toEqual(
      kpi.get("merged_pr_sha_rows")!.replace("merged_pr_shas", "main_pr_shas")
    );
  });

  // failed_jobs runs without FINAL as a pre-filter, so its filters must match
  // commit_job_durations' FINAL filters word for word.
  test("the first pass over the jobs says commit_job_durations' filters", () => {
    const found = ctes(read("ttrs_first_failures"));
    const first = found.get("failed_jobs");
    const durations = found.get("commit_job_durations");
    expect(first).toBeDefined();
    expect(durations).toBeDefined();
    const from = durations!.lastIndexOf(" where 1 = 1 and ");
    expect(from).toBeGreaterThan(0);
    const filters = durations!
      .slice(from + " where 1 = 1 and ".length)
      .replace(/\bj\./g, "");
    expect(filters).toEqual(
      "conclusion = 'failure' and run_attempt = 1 and name not like 'lintrunner%' and name not like '%unstable%'"
    );
    expect(first).toEqual(
      `select id from default.workflow_job prewhere run_id in (select id from workflow_runs) and ${filters}`
    );
    expect(durations).toContain(
      "from default.workflow_job final where id in (select id from failed_jobs)"
    );
    expect(found.get("workflow_runs")).toContain(
      "where name = {workflow: string}"
    );
  });

  test("merge_retry_rate_historical counts retried landings and excludes pytorchupdatebot", () => {
    const sql = normalize(read("merge_retry_rate_historical"));
    expect(sql).toContain("countif(length(own_attempts) > 1) as retried");
    expect(sql).toContain(
      "left anti join (select touint32(number) as pr_number from default.pull_request where dynamokey like 'pytorch/pytorch/%' and user.login = 'pytorchupdatebot')"
    );
  });

  test("workflow_job_hours_historical counts a job once, for the time it ran", () => {
    const sql = normalize(read("workflow_job_hours_historical"));
    // Finished and not skipped; not a re-run's copy; within the 7-day cap;
    // and on a runner: a job cancelled in the queue carries its wait instead.
    for (const rule of [
      "completed_at > started_at",
      "completed_at > created_at",
      "completed_at <= created_at + interval 7 day",
      "runner_id != 0",
    ]) {
      expect(sql).toContain(`and ${rule}`);
    }
    // That 7-day cap is what makes the 7-day lookback enough, both where the
    // ids are looked up and on the job rows.
    expect(
      sql.split("created_at >= {starttime: datetime64(3)} - interval 7 day")
    ).toHaveLength(3);
  });

  test("strict_lag_sec_historical reads the lag no later than the present", () => {
    // A range may end with its hour in progress: readings ahead of the
    // present would only say the newest lag again.
    expect(normalize(read("strict_lag_sec_historical"))).toContain(
      "least(tounixtimestamp({stoptime: datetime64(3)}), tounixtimestamp(now()))"
    );
  });

  test("strict_lag_sec_historical says every statistic of the readings, a bucket and the whole range", () => {
    const sql = normalize(read("strict_lag_sec_historical"));
    // A reading is the lag at one of the ten-minute marks.
    expect(sql).toContain(
      "date_diff('second', strict, master) as strict_lag_sec"
    );
    expect(sql).toContain("count(*) as readings, avg(strict_lag_sec) as avg");
    // Buckets are counted back from the stop, as the page draws them; a
    // percentile of the range cannot be made of the buckets' own.
    expect(sql).toContain(
      "todatetime(tounixtimestamp({stoptime: datetime64(3)}) - (intdiv(tounixtimestamp({stoptime: datetime64(3)}) - tounixtimestamp(at) - 1, {bucketseconds: uint32}) + 1) * {bucketseconds: uint32}) as bucket"
    );
    expect(sql).toContain("group by grouping sets ((bucket), ())");
    expect(sql).toContain("grouping(bucket) as whole_range");
    const spec = JSON.parse(
      readFileSync(
        queryPath("strict_lag_sec_historical", "params.json"),
        "utf-8"
      )
    );
    expect(Object.keys(spec.params).sort()).toEqual([
      "bucketSeconds",
      "head",
      "owner",
      "repo",
      "startTime",
      "stopTime",
    ]);
  });

  test("workflow_duration_historical's levels are the menu's, as Float32", () => {
    const levels = [0.5, 0.9, 0.95, 0.99].map((level) =>
      String(Math.fround(level))
    );
    expect(normalize(read("workflow_duration_historical"))).toContain(
      `quantilesexact(${levels.join(", ")}, 1)`
    );
    expect(normalize(read("pr_landing_time_historical"))).toContain(
      `quantilesexact(${levels.join(", ")}, 1)(landing_time_hours) as quantiles`
    );
    expect(normalize(read("strict_lag_sec_historical"))).toContain(
      `quantilesexact(${levels.join(", ")}, 1)(strict_lag_sec) as quantiles`
    );
    for (const original of [
      "workflow_duration_percentile",
      "tts_percentile",
      "job_duration_percentile",
    ]) {
      expect(normalize(read(original))).toContain("{percentile: float32}");
    }
  });
});

// queue_waits_historical reads job records where queued_jobs_by_label reads
// the queue as it stands, so that the grid and the table beside it name the
// same machine types and cover the same jobs.
describe("the queue's history keeps the live table's rules", () => {
  // The live table reads its jobs through a join, as `job.<column>`.
  const live = normalize(read("queued_jobs_by_label")).split("job.").join("");
  const history = normalize(read("queue_waits_historical"));

  test("a machine type is named the same way", () => {
    const named =
      "if(length(labels) = 0, if(runner_group_name is not null and runner_group_name != 'default' and runner_group_name != 'github actions' and runner_group_name != '' and runner_group_name != 'linux.rocm.gpu.group', runner_group_name, 'n/a'), if(length(labels) > 1, labels[2], labels[1])) as machine_type";
    expect(live).toContain(named);
    expect(history).toContain(named);
  });

  test("GitHub's own pools are told by the same signs, and hidden outside pytorch/pytorch", () => {
    const hosted =
      "runner_name != '' and length(labels) = 1 and (runner_group_name = 'github actions' or (startswith(runner_name, concat(labels[1], '-')) and match(substring(runner_name, length(labels[1]) + 2), '^\\\\d+$')))";
    expect(live).toContain(hosted);
    expect(history).toContain(`${hosted}) as github_pools`);
    expect(live).toContain(
      "and not (workflow.repo_full_name != 'pytorch/pytorch' and has((select pools from github_hosted_runner_pools), labels))"
    );
    expect(history).toContain(
      "and not (not startswith(dynamokey, 'pytorch/pytorch/') and has(github_pools, labels))"
    );
  });

  test("a job is still waiting by the same test, and queued from five minutes", () => {
    for (const rule of [
      "status = 'queued'",
      "conclusion = ''",
      "length(steps) = 0",
      "(run_attempt > workflow.run_attempt or (run_attempt = workflow.run_attempt and workflow.status != 'completed'))",
      "created_at < (current_timestamp() - interval 5 minute)",
    ]) {
      expect(live).toContain(`and ${rule}`);
    }
    // The same on a job's own row: no step, and its run, looked up apart, not
    // completed or still on record at an earlier attempt.
    expect(history).toContain(
      "(runner_id = 0 and conclusion = '' and status = 'queued' and steps.size0 = 0 and created_at > now() - interval 2 day and (run_id, run_attempt) in (select queued.run_id, queued.run_attempt from "
    );
    expect(history).toContain(
      "as workflow on workflow.id = queued.run_id where queued.run_attempt > workflow.run_attempt or (queued.run_attempt = workflow.run_attempt and workflow.status != 'completed'))))"
    );
    expect(history).toContain(
      "(select groupuniqarray((run_id, run_attempt)) from default.workflow_job where created_at > now() - interval 2 day and created_at < {stoptime: datetime64(3)} and status = 'queued' and runner_id = 0 and conclusion = '') as queued_attempts"
    );
    // Five minutes: every job a runner took counts, the others once queued.
    expect(history).toContain("where state = 1 or waited >= 300");
  });

  test("a wait is capped at the 48 hours the lookback reaches", () => {
    expect(history).toContain("and until - created <= 172800");
    expect(
      history.split("created_at >= {starttime: datetime64(3)} - interval 2 day")
    ).toHaveLength(3);
  });
});
