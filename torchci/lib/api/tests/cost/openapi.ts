import { errorResponses } from "lib/api/handler";
import {
  ApiResource,
  errorResponse,
  jsonResponse,
  type SchemaRef,
} from "lib/api/schema";
import {
  costBackendQueryParameters,
  costCasesQueryParameters,
  costCoverageJobsQueryParameters,
  costCoverageQueryParameters,
  costOwnersQueryParameters,
  costQueryParameters,
  costScopeQueryParameters,
  costSeriesQueryParameters,
  costTrendQueryParameters,
} from "lib/api/tests/cost/parameters";
import {
  CasesLaneSchema,
  ContributorSchema,
  CostBackendsSchema,
  CostCasesSchema,
  CostCoverageJobsSchema,
  CostCoverageSchema,
  CostMachineSchema,
  CostOwnersSchema,
  CostScopeSchema,
  CostSeriesSchema,
  CostSignalSchema,
  CostTrendSchema,
  RunnerHoursRowSchema,
  RunnerHoursSchema,
  ScopeChildInfoSchema,
  ScopePieceSchema,
  ScopeSideSchema,
  UnprobedLabelSchema,
  WorkflowPresetSchema,
} from "lib/api/tests/cost/types";

const INVALID =
  "A missing, malformed or unsupported parameter (invalid_parameters).";

// The errors of an endpoint that runs a heavy query (app/api/README.md,
// Heavy queries): the database's queue for them can refuse it.
function heavyErrorResponses(ref: SchemaRef) {
  return {
    ...errorResponses(ref, INVALID),
    "429": errorResponse(
      ref,
      "The database's queue for heavy queries is full; retry after the Retry-After seconds (overloaded)."
    ),
  };
}

export const costApiOpenApi: ApiResource = {
  schemas: {
    RunnerHours: RunnerHoursSchema,
    RunnerHoursRow: RunnerHoursRowSchema,
    Contributor: ContributorSchema,
    CostMachine: CostMachineSchema,
    CostSignal: CostSignalSchema,
    UnprobedLabel: UnprobedLabelSchema,
    WorkflowPreset: WorkflowPresetSchema,
    CostTrend: CostTrendSchema,
    CostScope: CostScopeSchema,
    ScopeSide: ScopeSideSchema,
    ScopePiece: ScopePieceSchema,
    ScopeChildInfo: ScopeChildInfoSchema,
    CostSeries: CostSeriesSchema,
    CostCases: CostCasesSchema,
    CasesLane: CasesLaneSchema,
    CostCoverage: CostCoverageSchema,
    CostCoverageJobs: CostCoverageJobsSchema,
    CostBackends: CostBackendsSchema,
    CostOwners: CostOwnersSchema,
  },
  paths: (ref) => ({
    "/api/tests/cost": {
      get: {
        operationId: "getTestsCost",
        tags: ["tests"],
        summary:
          "A repository's CI runner-hours by owner, workflow and machine",
        description:
          "Returns the runner-hours (job wall time on its runner, no queue) of a repository's test jobs over the last 1, 3 or 7 whole UTC days (window), read from the test_cost rollup, as one small fact table: a row per owner, workflow, machine, machine source and runner label, so a caller sums any scope itself, or prices the hours by runner label. Each job's wall time is split among its test files by occupancy, then evenly among each file's owners (ci.owners); hours no owner can be given are unattributed:no_owner (files without owners) and unattributed:no_test_reports (test jobs without test reports). Builds and other jobs are not counted. A machine comes from the jobs' test reports (machine_source environment), is estimated from the runner label of test jobs without reports (runner_label), or is unknown (none, machine empty, its labels in unprobed_labels). days is how many of the window's days the rollup holds, what a daily average divides by. contributors lists the unattributed buckets by runner label or test file; machines gives each machine's family, short name and runner labels; time_to_signal gives HUD's time to signal for pull and trunk on pushes to main; workflow_presets names scopes such as the PR Critical Path.",
        parameters: costQueryParameters(),
        responses: {
          "200": jsonResponse("The runner-hours.", ref(RunnerHoursSchema)),
          ...errorResponses(
            ref,
            "A missing, malformed or unsupported parameter (invalid_parameters)."
          ),
        },
      },
    },
    "/api/tests/cost/trend": {
      get: {
        operationId: "getTestsCostTrend",
        tags: ["tests"],
        summary:
          "A repository's CI runner-hours by period, owner and runner label",
        description:
          "Returns the runner-hours of a repository's test jobs, read from the test_cost rollup as GET /api/tests/cost reads them, for each period of a rollup: the last 42 days, 26 weeks (from Monday) or 13 calendar months, UTC, the last period running through yesterday. Each period's hours are split by owner as GET /api/tests/cost splits them (unattributed:no_owner, unattributed:no_test_reports for hours no owner is given) and by runner label, so a caller compares periods and owners, or prices the hours by runner label, from one answer. Names come once each, in owners and labels; cells are [period, owner, label, runner_hours, main_runner_hours, pr_runner_hours] tuples of indexes, with the hours of pushes to main (trigger push:main) and of PR-triggered jobs (triggers pull_request and ciflow) apart. daily holds each day's runner-hours by label from daily.start, the earliest of January 1 of yesterday's year, the first period and 92 days before today, for the year to date, the last 92 days and the days each period has data: a period without every day in daily is partial. daily also gives each day's pushes to main and active pull requests (active_prs: the repository's distinct pull requests with a workflow run, or a re-run's attempt, started that day on a pull_request or pull_request_review event or a ciflow/ push, whatever the workflows asked for), what cost per commit and per active PR divide by, and the days whose latest computation has no PR-trigger split (pr_unclassified), whose PR hours read 0 for want of data. workflow narrows every hour to the workflows named. The API holds no prices.",
        parameters: costTrendQueryParameters(),
        responses: {
          "200": jsonResponse(
            "The runner-hours by period, owner and runner label.",
            ref(CostTrendSchema)
          ),
          ...errorResponses(
            ref,
            "A missing, malformed or unsupported parameter (invalid_parameters)."
          ),
        },
      },
    },
    "/api/tests/cost/scope": {
      get: {
        operationId: "getTestsCostScope",
        tags: ["tests"],
        summary:
          "The children of a drill scope of a repository's CI runner-hours in two periods",
        description:
          "Returns the runner-hours of a repository's test jobs in two periods of whole UTC days, A and B, read from the test_cost rollup as GET /api/tests/cost/trend reads them (each day as last computed, owners from ci.owners split evenly, the buckets unattributed:no_owner and unattributed:no_test_reports), inside a drill scope (trail: an owner, a machine and a test file, each optional) and split by its children (by): owners, machines, test files, lanes (environment and workflow) or runner label and workflow. A machine is the environment's when the jobs have test reports, else the machine the runner label's reporting jobs ran on most in that ISO week, else Unknown machine; GET /api/tests/cost/series names machines the same way. Cells are [side, piece, child, label, runner_hours, main_runner_hours, pr_runner_hours]: a piece is one side's days inside one ISO week and one calendar month, so a caller prices them by runner label with weekly or monthly rates, or with piece=day one day, for rates that change on any day. sides gives each side's days with data (what per-day figures divide by), their pushes to main and active pull requests (as GET /api/tests/cost/trend counts them), the days still filling and those without a PR-trigger split. With by=f or lane, tests gives each child's executed and skipped test hours. The answer echoes the request (trail canonical, workflows sorted). The API holds no prices.",
        parameters: costScopeQueryParameters(),
        responses: {
          "200": jsonResponse(
            "The scope's children in A and B.",
            ref(CostScopeSchema)
          ),
          ...errorResponses(ref, INVALID),
        },
      },
    },
    "/api/tests/cost/series": {
      get: {
        operationId: "getTestsCostSeries",
        tags: ["tests"],
        summary:
          "A drill scope's CI runner-hours by day, child and runner label",
        description:
          "Returns a drill scope's runner-hours (trail and by as GET /api/tests/cost/scope takes them, machines named the same way) for each day from from to to, at most 400 days, by child and runner label, all of them, those of pushes to main and those of PR-triggered jobs: the bars of the cost page below the owner root. days, pushes, filling, active_prs and pr_unclassified are the trend's for the same days. For files, lanes and labels the 30 children with the most hours are kept and the rest summed into a last child '' (rest). The answer echoes the request. The API holds no prices.",
        parameters: costSeriesQueryParameters(),
        responses: {
          "200": jsonResponse(
            "The scope's runner-hours by day.",
            ref(CostSeriesSchema)
          ),
          ...errorResponses(ref, INVALID),
        },
      },
    },
    "/api/tests/cost/owners": {
      get: {
        operationId: "getTestsCostOwners",
        tags: ["tests"],
        summary:
          "A repository's CI runner-hours over a range of days by owner, workflow, machine and runner label",
        description:
          "Returns the same rows as GET /api/tests/cost (a row per owner, workflow, machine, machine source and runner label) for any from..to of whole UTC days (at most 400) and workflow scope, read from the test_cost rollup as GET /api/tests/cost/scope reads it: each day as last computed, owners from ci.owners split evenly, the buckets unattributed:no_owner and unattributed:no_test_reports. A machine is the environment's when the jobs have test reports (machine_source environment), else the machine the runner label's reporting jobs ran on most in that ISO week (runner_label, an estimate), else unknown (none, machine empty, its labels in unprobed_labels), so its machines match the drill's. With piece=day, cells split each row's runner-hours by day, for rates that change on any day. days and filling are the range's days with data and those still filling. The answer echoes the request (workflows sorted). The API holds no prices.",
        parameters: costOwnersQueryParameters(),
        responses: {
          "200": jsonResponse(
            "The runner-hours by owner, workflow, machine and runner label.",
            ref(CostOwnersSchema)
          ),
          ...errorResponses(ref, INVALID),
        },
      },
    },
    "/api/tests/cost/cases": {
      get: {
        operationId: "getTestsCostCases",
        tags: ["tests"],
        summary:
          "A test file's configurations and test cases on one machine in two periods",
        description:
          "Returns a test file's runs on one machine (as GET /api/tests/cost/scope names it) in two periods, A and B, read from the runs table, which keeps 14 days: each side is clipped to the whole days still held (covered_from, covered_days). Every configuration (environment and env var set) is exact: distinct tests, attempts, skipped, failed, reruns and test milliseconds; of the test × configuration cells, the 200 that moved most in test time a day and B's 50 largest are returned (ranked_of counts them all). Workflows and triggers are not distinguished. A cheap gate first predicts the scan from the file's test count and the days covered: when it predicts more than 45 seconds the answer is status too_big and nothing is scanned. The runs are sorted by test, so one environment costs as much as all of them; fewer days cost less. A heavy query: the database may refuse it (429).",
        parameters: costCasesQueryParameters(),
        responses: {
          "200": jsonResponse(
            "The file's configurations and largest moves.",
            ref(CostCasesSchema)
          ),
          ...heavyErrorResponses(ref),
        },
      },
    },
    "/api/tests/cost/coverage": {
      get: {
        operationId: "getTestsCostCoverage",
        tags: ["tests"],
        summary:
          "What a repository's test-job runner-hours are made of, by day and runner label",
        description:
          "Returns a repository's test-job runner-hours from the test_cost rollup for each day from from to to (at most 400), by segment and runner label: running (the time test files ran, held_milliseconds), setup_idle (the rest of jobs with reports), no_reports (test jobs without test reports) and out_of_scope (test jobs outside the workflows asked for). with_reports_h and owned_h give the scope's hours with reports and, of them, those of files with an owner. The blue part of the cost page's coverage banner.",
        parameters: costCoverageQueryParameters(),
        responses: {
          "200": jsonResponse(
            "The test-job segments by day and label.",
            ref(CostCoverageSchema)
          ),
          ...errorResponses(ref, INVALID),
        },
      },
    },
    "/api/tests/cost/backends": {
      get: {
        operationId: "getTestsCostBackends",
        tags: ["tests"],
        summary: "ExecuTorch CI runner-hours by backend and day",
        description:
          "Completed ExecuTorch jobs on a runner, including builds and jobs without test reports, over the last seven whole UTC days. Attributes each job once using its job name. Workflow filters match known workflow files. Returns exact runner time and job counts by family and variant, including the time and count of jobs reported as timed out by GitHub. A heavy query: the database may refuse it (429).",
        parameters: costBackendQueryParameters(),
        responses: {
          "200": jsonResponse(
            "Backend runner time by job family and variant.",
            ref(CostBackendsSchema)
          ),
          ...heavyErrorResponses(ref),
        },
      },
    },
    "/api/tests/cost/coverage/jobs": {
      get: {
        operationId: "getTestsCostCoverageJobs",
        tags: ["tests"],
        summary:
          "An organization's CI job runner-hours by day, repository segment and runner label",
        description:
          "Returns the job wall time (start to finish) of the repository's organization's completed jobs on a runner, any job kind, GitHub-hosted runners included, by the day they started, from from to to (at most 28 days), as test_cost's job rules pick jobs: repo_all is the repository's every job, other_repos the organization's other repositories. Subtracting GET /api/tests/cost/coverage from repo_all gives the repository's builds, lint and other jobs. A heavy query of the jobs table: the database may refuse it (429).",
        parameters: costCoverageJobsQueryParameters(),
        responses: {
          "200": jsonResponse(
            "The organization's job hours by day, segment and label.",
            ref(CostCoverageJobsSchema)
          ),
          ...heavyErrorResponses(ref),
        },
      },
    },
  }),
};
