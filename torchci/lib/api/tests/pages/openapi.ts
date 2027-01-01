import { parameterQueryParameters } from "lib/api/parameters";
import { ApiResource, pathParameter } from "lib/api/schema";
import {
  COST_PAGE_PARAMETER_DEFINITIONS,
  COST_PAGE_PATH,
  CostPageQuerySchema,
} from "lib/api/tests/cost/page";
import {
  COMMIT_PAGE_PARAMETER_DEFINITIONS,
  COMMIT_PAGE_PATH,
  COMMIT_PAGE_PATH_PARAMETERS,
  CommitPageQuerySchema,
  PULL_PAGE_PATH,
  PULL_PAGE_PATH_PARAMETERS,
  TEST_PAGE_PARAMETER_DEFINITIONS,
  TEST_PAGE_PATH,
  TEST_PAGE_PATH_PARAMETERS,
  TestPageQuerySchema,
  TESTS_PAGE_PAGING_PARAMETERS,
  TESTS_PAGE_PARAMETER_DEFINITIONS,
  TESTS_PAGE_PATH,
  TESTS_PAGE_PATH_PARAMETERS,
  TESTS_PAGE_UNSUPPORTED_PARAMETERS,
  TestsPageQuerySchema,
} from "lib/api/tests/pages/parameters";
import {
  GROWTH_PAGE_PARAMETER_DEFINITIONS,
  GROWTH_PAGE_PATH,
  GrowthPageQuerySchema,
} from "lib/tests/cost/growthUrl";

// The HUD pages built on the tests endpoints, in /api/openapi.json under the
// `pages` tag: HTML for people, listed so that a caller of the API can give
// a reader the page that shows what it fetched, and knows which parameters
// that page takes. Their parameters are generated from the same definitions
// the pages read their URLs with (pages/parameters.ts), the list's own for
// the table page. Nothing here is served by app/api; the pages are under
// pages/tests/.

export const PAGES_TAG = "pages";

// What every page's description says about itself: a page, not an API.
const PAGE_NATURE =
  "A HUD page, for people: HTML, not JSON. Give a reader its URL rather than fetching it. The page is public: it loads its data from the tests endpoints in the reader's browser, so the reader needs no token or sign-in, and a program fetching it gets the HTML shell or the bot challenge. The repository is two path segments, {organization}/{repo}, where the API takes one repo value, pytorch/pytorch.";

const HTML_RESPONSE = {
  description: "The page, as HTML.",
  content: { "text/html": { schema: { type: "string" } } },
};

export const testsPagesOpenApi: ApiResource = {
  schemas: {},
  paths: () => ({
    [TESTS_PAGE_PATH]: {
      get: {
        operationId: "testsPage",
        tags: [PAGES_TAG],
        summary: "HUD page: a repository's tests with their health",
        description: `The table built on listTests (GET /api/tests), one row per entry, under a band of the views of getTestOptions (GET /api/tests/options), each a way into the table with its figure from getTestSummary (GET /api/tests/summary). ${PAGE_NATURE} The page reads the parameters below and no other, each spelled, encoded and defaulted exactly as GET /api/tests reads it; a parameter it does not list is ignored, so a link must not carry ${TESTS_PAGE_UNSUPPORTED_PARAMETERS.join(
          ", "
        )}, for which the page has no equivalent, and ${TESTS_PAGE_PAGING_PARAMETERS.join(
          " and "
        )} have no meaning, since the page pages by itself. A value the catalogs do not hold falls back to the parameter's default. TestListPage.hud_url is this page's URL for a request, or null when the request used a parameter the page lacks; TestSummary.hud_url is its URL for a summary's window and languages, and TestViewFigure.hud_url its URL showing a view.`,
        parameters: [
          ...Object.entries(TESTS_PAGE_PATH_PARAMETERS).map(([name, schema]) =>
            pathParameter(name, schema)
          ),
          ...parameterQueryParameters(
            TestsPageQuerySchema,
            TESTS_PAGE_PARAMETER_DEFINITIONS
          ),
        ],
        responses: { "200": HTML_RESPONSE },
        security: [],
      },
    },
    [TEST_PAGE_PATH]: {
      get: {
        operationId: "testPage",
        tags: [PAGES_TAG],
        summary: "HUD page: one test, its runs by commit",
        description: `One test's page: its header from getTest (GET /api/tests/test/{test_id}) and the grid of its runs from listRuns (GET /api/tests/test/{test_id}/runs?group_by=commit), one lane per workflow and configuration, one column per commit. ${PAGE_NATURE} The test is addressed by its id, test.id in the API's responses, and TestRecord.hud_url is this page's URL with no parameters. ran_on and window are the grid endpoint's, with the page's own defaults; the other parameters are the page's own and name nothing the API filters on: environment and env_vars together mark a configuration among the others, they do not narrow the grid to it. TestHealthEntry.hud_url and RunGrid.hud_url are this page's URL for an entry's or a grid's runs.`,
        parameters: [
          ...Object.entries(TEST_PAGE_PATH_PARAMETERS).map(([name, schema]) =>
            pathParameter(name, schema)
          ),
          ...parameterQueryParameters(
            TestPageQuerySchema,
            TEST_PAGE_PARAMETER_DEFINITIONS
          ),
        ],
        responses: { "200": HTML_RESPONSE },
        security: [],
      },
    },
    [COMMIT_PAGE_PATH]: {
      get: {
        operationId: "commitPage",
        tags: [PAGES_TAG],
        summary: "HUD page: what happened to the tests on a commit",
        description: `One commit's page: its header and the whole commit's counts from getCommitSummary (GET /api/tests/commit/{sha}/summary), first in the header GreenLight's verdict on the commit, or that it has none, from getCommitGreenlight (GET /api/tests/commit/{sha}/greenlight); a timeline of the commit's jobs from listCommitJobs (GET /api/tests/commit/{sha}/jobs), in which a workflow, a build, a job, a test file or a test can be picked; and under it the runs of the pick, the whole commit's with none, from listCommitRuns (GET /api/tests/commit/{sha}) as one list in outcome order, failed, timed_out, flaky, passed, other, xfailed, skipped, and within each outcome in the page's sort, each run's attempts one click away. ${PAGE_NATURE} The commit is addressed by its full SHA, as the endpoints take it, and CommitSummary.hud_url, CommitGreenlight.hud_url and CommitRunListPage.hud_url are this page's URL with no parameters. The filters are the endpoint's own, spelled as it spells them; status and sort are the page's view: which outcomes are listed, and the rows' order within each; workflow, run_id, run_attempt, build, job_id, file, suite and case_name name what is picked in the timeline.`,
        parameters: [
          ...Object.entries(COMMIT_PAGE_PATH_PARAMETERS).map(([name, schema]) =>
            pathParameter(name, schema)
          ),
          ...parameterQueryParameters(
            CommitPageQuerySchema,
            COMMIT_PAGE_PARAMETER_DEFINITIONS
          ),
        ],
        responses: { "200": HTML_RESPONSE },
        security: [],
      },
    },
    [PULL_PAGE_PATH]: {
      get: {
        operationId: "pullPage",
        tags: [PAGES_TAG],
        summary: "HUD page: the tests on a pull request's newest commit",
        description: `Opens the commit page (commitPage) of a pull request's newest head commit, which it finds with getPullRequest (GET /api/tests/pull/{number}), in place of itself, so the browser's history keeps only the commit page. ${PAGE_NATURE} The pull request is addressed by its number, as GitHub's URL spells it, and PullRequestHead.hud_url is this page's URL with no parameters, a link that stays current as the pull request moves. The parameters are the commit page's, passed on to it.`,
        parameters: [
          ...Object.entries(PULL_PAGE_PATH_PARAMETERS).map(([name, schema]) =>
            pathParameter(name, schema)
          ),
          ...parameterQueryParameters(
            CommitPageQuerySchema,
            COMMIT_PAGE_PARAMETER_DEFINITIONS
          ),
        ],
        responses: { "200": HTML_RESPONSE },
        security: [],
      },
    },
    [COST_PAGE_PATH]: {
      get: {
        operationId: "testsCostPage",
        tags: [PAGES_TAG],
        summary:
          "HUD page: a repository's CI runner-hours, how they changed between two periods, and what share of the organization's CI they are",
        description: `Trends of a repository's test-job runner-hours by day, week or month, two periods A and B compared, and a drill-down by owner, machine, test file and configuration, summed in the browser from GET /api/tests/cost/trend, /scope, /series and /cases; a banner of what share of the organization's CI runner-hours the page covers over B (GET /api/tests/cost/coverage and /coverage/jobs); owner bars of B's runner-hours by owner and machine (getTestsCostOwners, GET /api/tests/cost/owners), with preset keys that set A and B; the PR signals and the workflows card over the last days of getTestsCost (GET /api/tests/cost). On repositories with backend attribution enabled, Backend runner-hours reads GET /api/tests/cost/backends for the last seven whole UTC days in the selected workflow scope. ${PAGE_NATURE} workflow, a, b (or cmp, a relative preset they win over) and trail are the parameters that change the numbers; the others are how the page draws them, and window the days of the PR signals and the workflows card. owner and machine are read from older links as the trail and never written. Names no answer holds are kept in the URL. Prices come from a rates file added in the browser and are never in the URL; nor is the owner bars' fold, kept in the browser's storage.`,
        parameters: [
          ...Object.entries(TESTS_PAGE_PATH_PARAMETERS).map(([name, schema]) =>
            pathParameter(name, schema)
          ),
          ...parameterQueryParameters(
            CostPageQuerySchema,
            COST_PAGE_PARAMETER_DEFINITIONS
          ),
        ],
        responses: { "200": HTML_RESPONSE },
        security: [],
      },
    },
    [GROWTH_PAGE_PATH]: {
      get: {
        operationId: "testsCostGrowthPage",
        tags: [PAGES_TAG],
        summary:
          "HUD page: one owner's push:main runner-hours per commit by capacity bucket, against a baseline, with the days it would have opened an alert",
        description: `The cost page's Growth view: for one test file owner, push:main runner-hours per commit pushed to main in each capacity bucket (elastic CPU, elastic GPU, fixed), each day's value pooled over the window's days (their runner-hours over their pushes), against a baseline pooled the same way over a range, from GET /api/tests/cost/trend (rollup=day, every workflow). A bucket would have opened an alert on a day its value is above the baseline plus the larger of X% of it and the bucket's floor (0.5 h/commit, 0.25 for elastic GPU); fixed is for information only, and close conditions are not modelled. Days still filling are in no value. ${PAGE_NATURE} owner, from and to default from the data: the owner with the most push:main runner-hours, and the first four weeks with data shown.`,
        parameters: [
          ...Object.entries(TESTS_PAGE_PATH_PARAMETERS).map(([name, schema]) =>
            pathParameter(name, schema)
          ),
          ...parameterQueryParameters(
            GrowthPageQuerySchema,
            GROWTH_PAGE_PARAMETER_DEFINITIONS
          ),
        ],
        responses: { "200": HTML_RESPONSE },
        security: [],
      },
    },
  }),
};
