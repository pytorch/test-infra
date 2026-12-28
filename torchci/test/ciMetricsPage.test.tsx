import MetricsPage from "components/ciMetrics/MetricsPage";
import HubSelect from "components/tests/HubSelect";
import dayjs from "dayjs";
import {
  act,
  create,
  ReactTestInstance,
  ReactTestRenderer,
} from "react-test-renderer";

type Params = Record<string, unknown>;
type MockAnswer = { rows: unknown[] } | { error: Error } | undefined;
type MockQuery = Record<string, string | string[]>;

let mockRoute = { pathname: "/metrics", query: {} as MockQuery, isReady: true };
const mockListeners = new Set<() => void>();
const mockNavigate = (query: MockQuery, isReady = true) => {
  mockRoute = { pathname: "/metrics", query, isReady };
  mockListeners.forEach((listener) => listener());
};
let mockHeld: (() => void)[] | null = null;
const mockReplace = jest.fn(
  (
    url: { pathname: string; query: MockQuery },
    _as?: unknown,
    _how?: unknown
  ) =>
    new Promise<boolean>((resolve) => {
      const land = () => {
        mockNavigate(url.query);
        resolve(true);
      };
      if (mockHeld === null) land();
      else mockHeld.push(land);
    })
);
jest.mock("next/router", () => {
  const { useSyncExternalStore } = jest.requireActual("react");
  return {
    __esModule: true,
    useRouter: () => {
      const route = useSyncExternalStore(
        (listener: () => void) => {
          mockListeners.add(listener);
          return () => mockListeners.delete(listener);
        },
        () => mockRoute
      );
      return { ...route, replace: mockReplace };
    },
  };
});

let mockAnswer: (_query: string, _params: Params) => MockAnswer;
let mockAsked: { query: string; params: Params }[] = [];
let mockRetried: string[] = [];

jest.mock("swr", () => ({
  __esModule: true,
  default: (url: string) => {
    const [path, search] = url.split("?parameters=");
    const query = decodeURIComponent(path.replace("/api/clickhouse/", ""));
    const params = JSON.parse(decodeURIComponent(search));
    mockAsked.push({ query, params });
    const answer = mockAnswer(query, params);
    return {
      data: answer && "rows" in answer ? answer.rows : undefined,
      error: answer && "error" in answer ? answer.error : undefined,
      mutate: async () => {
        mockRetried.push(query);
      },
    };
  },
}));

jest.mock("@mui/material", () => {
  const actual = jest.requireActual("@mui/material");
  const theme = actual.createTheme();
  return { ...actual, Menu: () => null, useTheme: () => theme };
});

jest.mock("@mui/x-date-pickers", () => {
  const React = jest.requireActual("react");
  return {
    LocalizationProvider: ({ children }: { children: unknown }) => children,
    DateTimePicker: (props: object) =>
      React.createElement("date-time-picker", props),
  };
});

// Opened at 07:30 UTC: 7d range ends with the hour in progress, at 08:00.
const NOW = Date.UTC(2026, 11, 11, 7, 30);
const HOUR_MS = 3600 * 1000;
const STOP_7D = "2026-12-11T08:00:00.000";
const START_7D = "2026-12-04T08:00:00.000";
const DISABLED_START_7D = "2026-12-03T00:00:00.000";

const BUCKET = "2026-12-10T00:00:00Z";
const LATEST = "2026-12-11T02:00:00Z";
const LATEST_SECONDS = Date.parse(LATEST) / 1000;
const JOB = "pull / linux-jammy-py3.10-gcc11 / build";

const statPair = (
  extra: Record<string, unknown>,
  stats: Record<string, number>,
  bucketRuns?: Record<string, unknown>
) =>
  ["1970-01-01T00:00:00Z", LATEST].map((bucket, i) => ({
    ...extra,
    ...(i === 1 ? bucketRuns : {}),
    whole_range: i === 0 ? 1 : 0,
    bucket,
    ...stats,
  }));

const PULL_STATS = {
  avg: 5000,
  p50: 4800,
  p90: 7000,
  p95: 7500,
  p99: 8000,
  p100: 9000,
};

const ROWS: Record<string, unknown[]> = {
  ci_metrics_pending_jobs: [
    "tts_pull",
    "tts_trunk",
    "ttrs",
    "load",
    "failed",
  ].map((metric) => ({ metric, time: LATEST_SECONDS })),
  ci_metrics_pending_merges: [{ time: LATEST_SECONDS }],
  main_commit_status_historical: [
    {
      granularity_bucket: BUCKET,
      green: 8,
      flaky: 1,
      red: 1,
      no_ci: 2,
      pending: 0,
      pending_with_failures: 0,
      total: 12,
    },
    {
      granularity_bucket: LATEST,
      green: 2,
      flaky: 1,
      red: 2,
      no_ci: 3,
      pending: 2,
      pending_with_failures: 1,
      total: 10,
    },
  ],
  main_pushes_historical: [
    {
      granularity_bucket: BUCKET,
      before_range: 0,
      reverts: 1,
      pushes: 10,
      first_push: "2026-12-10T00:05:00Z",
      last_push: "2026-12-10T00:55:00Z",
      longest_gap_s: 600,
    },
  ],
  strict_lag_sec: [{ strict_lag_sec: 7200 }],
  strict_lag_sec_historical: statPair(
    { readings: 36 },
    { avg: 3600, p50: 3960, p90: 4680, p95: 5040, p99: 5400, p100: 5400 }
  ),
  pr_landing_time_historical: statPair(
    { prs: 4 },
    { avg: 2, p50: 1.5, p90: 3, p95: 3.5, p99: 12.5, p100: 13 }
  ),
  force_merge_stats_historical: [
    {
      granularity_bucket: LATEST,
      total: 10,
      with_failures_cnt: 1,
      impatience_cnt: 2,
    },
  ],
  merge_retry_rate_historical: [
    { granularity_bucket: BUCKET, prs: 10, retried: 3 },
    // Rounding to the displayed 10.0% before counting would give 1,235.
    { granularity_bucket: LATEST, prs: 12345, retried: 1237 },
  ],
  disabled_test_historical: [
    { day: "2026-12-09", count: 300, new: 2, deleted: 1 },
    { day: "2026-12-10", count: 301, new: 3, deleted: 2 },
  ],
  last_branch_push: [{ push_seconds_ago: 900 }],
  last_successful_workflow: [{ last_success_seconds_ago: 3600 }],
  last_successful_jobs: [{ last_success_seconds_ago: 7200 }],
  queued_jobs_by_label: [
    {
      machine_type: "linux.2xlarge",
      count: 3,
      avg_queue_s: 5400,
      live_count: 3,
      live_max_queue_s: 5400,
      stale_count: 0,
    },
  ],
  // Buckets 22 and 27 (the one in progress) of the 7 days.
  queue_waits_historical: [
    {
      bucket: "2026-12-09T20:00:00Z",
      machine_type: "linux.2xlarge",
      started: 12,
      started_s: 7200,
      started_repo: "pytorch/pytorch",
      never_started: 0,
      never_started_s: 0,
      never_started_repo: "",
      queued: 0,
      queued_s: 0,
      queued_repo: "",
    },
    {
      bucket: LATEST,
      machine_type: "linux.2xlarge",
      started: 40,
      started_s: 600,
      started_repo: "pytorch/pytorch",
      never_started: 1,
      never_started_s: 1200,
      never_started_repo: "meta-pytorch/monarch",
      queued: 3,
      queued_s: 5400,
      queued_repo: "pytorch/vision",
    },
  ],
  queued_jobs: [
    {
      queue_s: 5400,
      repo: "pytorch/pytorch",
      name: JOB,
      html_url: "https://github.com/pytorch/pytorch/actions/runs/1/job/2",
      machine_type: "linux.2xlarge",
      head_sha: "0123456789abcdef0123456789abcdef01234567",
      head_branch: "main",
      event: "push",
      source_type: "main",
      ciflow_id: null,
      is_stale: 0,
    },
  ],
  lf_rollover_historical: [
    { granularity_bucket: BUCKET, lf_jobs: 30, jobs: 100, pending: 0 },
    { granularity_bucket: LATEST, lf_jobs: 1, jobs: 10, pending: 1 },
  ],
  ttrs_first_failures: [
    { start_time: BUCKET, ttrs_mins: 17 },
    { start_time: LATEST, ttrs_mins: 61 },
  ],
  workflow_duration_historical: [
    ...statPair({ name: "pull", runs: 40 }, PULL_STATS, { runs: 5 }),
    // Two runs in bucket 22: too few to draw.
    {
      name: "pull",
      whole_range: 0,
      bucket: "2026-12-09T20:00:00Z",
      runs: 2,
      ...PULL_STATS,
    },
    ...statPair(
      { name: "trunk", runs: 12 },
      {
        avg: 13500,
        p50: 13000,
        p90: 15000,
        p95: 16000,
        p99: 17000,
        p100: 20000,
      },
      { runs: 4 }
    ),
  ],
  // 1,000 job hours: slow holds 5% of them, lint and docs-build less.
  workflow_job_hours_historical: Object.entries({
    pull: 600,
    trunk: 300,
    slow: 50,
    lint: 30,
    "docs-build": 20,
  }).map(([name, hours]) => ({
    bucket: name === "pull" ? LATEST : "2026-12-10T02:00:00Z",
    name,
    seconds: hours * 3600,
  })),
  tts_percentile: [{ name: JOB, count: 10, tts_sec: 3600 }],
  tts_avg: [{ name: JOB, count: 10, tts_sec: 3700 }],
  job_duration_percentile: [{ name: JOB, count: 10, duration_sec: 1800 }],
  job_duration_avg: [{ name: JOB, count: 10, duration_sec: 1900 }],
  log_captures_count_historical: [
    {
      num: 3,
      example: "RuntimeError: the worker stopped before it answered",
      captures: ["RuntimeError"],
      buckets: [[Date.UTC(2026, 11, 10, 2) / 1000, 3]],
    },
  ],
};

const answered = (query: string): MockAnswer => {
  if (!(query in ROWS)) throw new Error(`No rows for ${query} in this test.`);
  return { rows: ROWS[query] };
};

function answerWith(rows: Record<string, unknown[]>) {
  mockAnswer = (query) =>
    query in rows ? { rows: rows[query] } : answered(query);
}

const ofRange = (params: Params) => "startTime" in params;
const opening = (params: Params) =>
  !ofRange(params) ||
  (params.stopTime === STOP_7D &&
    (params.startTime === START_7D || params.startTime === DISABLED_START_7D));

beforeEach(() => {
  jest.useFakeTimers();
  jest.setSystemTime(NOW);
  mockAnswer = answered;
  mockAsked = [];
  mockRetried = [];
  mockRoute = { pathname: "/metrics", query: {}, isReady: true };
  mockListeners.clear();
  mockHeld = null;
  mockReplace.mockClear();
});

afterEach(() => {
  jest.useRealTimers();
});

function render(query: MockQuery = {}, isReady = true): ReactTestRenderer {
  mockRoute = { pathname: "/metrics", query, isReady };
  let renderer!: ReactTestRenderer;
  act(() => {
    renderer = create(<MetricsPage />);
  });
  return renderer;
}

const textOf = (node: ReactTestInstance | string): string =>
  typeof node === "string"
    ? node
    : node.props.hidden
    ? ""
    : node.children.map(textOf).join("");

const elements = (
  renderer: ReactTestRenderer,
  test: (_node: ReactTestInstance) => boolean
) =>
  renderer.root.findAll((node) => typeof node.type === "string" && test(node));

const parts = (renderer: ReactTestRenderer) =>
  elements(renderer, (node) => node.props["aria-busy"] !== undefined);
const busy = (renderer: ReactTestRenderer) =>
  parts(renderer).filter((node) => node.props["aria-busy"] === true);
const titleOf = (part: ReactTestInstance) => textOf(part.findByType("h3"));
const titles = (list: ReactTestInstance[]) => list.map(titleOf).sort();

function part(renderer: ReactTestRenderer, title: string): ReactTestInstance {
  const found = parts(renderer).filter((node) => titleOf(node) === title);
  expect(found).toHaveLength(1);
  return found[0];
}

const hasClass = (node: ReactTestInstance, name: string) =>
  String(node.props.className ?? "")
    .split(" ")
    .includes(name);
const shimmers = (node: ReactTestInstance) =>
  node.findAll(
    (child) => typeof child.type === "string" && hasClass(child, "shimmer")
  ).length;

const fillZones = (node: ReactTestInstance) =>
  node
    .findAll((child) => hasClass(child, "fill"))
    .map((zone) => zone.props.style);

function reading(renderer: ReactTestRenderer, title: string, metric?: string) {
  return part(renderer, title).find(
    (node) =>
      node.type === "button" &&
      (metric
        ? node.props["aria-label"]?.startsWith(metric + ". ")
        : hasClass(node, "reading"))
  );
}

const captions = (renderer: ReactTestRenderer, title: string) =>
  part(renderer, title).findByType("hgroup").findAllByType("p").map(textOf);
const workflowNote = "Based on workflows which block viable/strict upgrade";
const readingLines = (node: ReactTestInstance) => node.children.map(textOf);

const tip = (renderer: ReactTestRenderer) =>
  elements(renderer, (node) => node.props.role === "status")[0];

const table = (renderer: ReactTestRenderer) =>
  tip(renderer)
    .findAllByType("tr")
    .map((row) =>
      row
        .findAll((node) => node.type === "th" || node.type === "td")
        .map(textOf)
    );

function choose(renderer: ReactTestRenderer, label: string, value: string) {
  const menu = renderer.root.find(
    (node) => node.type === HubSelect && node.props.label === label
  );
  act(() => menu.props.onChange(value));
}

const asked = (query: string) =>
  mockAsked.filter((question) => question.query === query);

const RANGE_PARTS = [
  "% force merges due to failed PR checks",
  "% force merges due to impatience",
  "Commits on main",
  "Disabled tests",
  "Failed Jobs Log Classifications",
  "Job durationavg",
  "Job time-to-signalavg",
  "Last main push",
  "Linux Foundation rollover",
  "Merge retry rate",
  "PR landing timeavg",
  "Queue times historical",
  "Reverts",
  "Time to Red Signalavg",
  "Workflow load",
  "pull TTSavg",
  "trunk TTSavg",
  "viable/strict lag",
];
const NOW_PARTS = [
  "Jobs in Queue",
  "Last docker build",
  "Last docs push",
  "Last nightly push",
  "Queued Jobs by Machine Type",
];
const ALL_PARTS = [...RANGE_PARTS, ...NOW_PARTS].sort();

describe("the /metrics page", () => {
  test("asks every query at once, and every part shimmers until answered", () => {
    mockAnswer = () => undefined;
    const renderer = render();
    expect(
      [...new Set(mockAsked.map((question) => question.query))].sort()
    ).toEqual(
      Object.keys(ROWS)
        .filter(
          (query) =>
            query !== "tts_percentile" && query !== "job_duration_percentile"
        )
        .sort()
    );
    expect(titles(parts(renderer))).toEqual(ALL_PARTS);
    expect(titles(busy(renderer))).toEqual(ALL_PARTS);
    expect(captions(renderer, "Merge retry rate")).toEqual([]);
    expect(captions(renderer, "Commits on main")).toEqual([workflowNote]);
    for (const node of parts(renderer)) {
      expect(shimmers(node)).toBeGreaterThan(0);
    }
    expect(
      elements(renderer, (node) => node.props.role === "alert").map(textOf)
    ).toEqual([]);
  });

  test("asks for the last 7 days through the hour in progress, at the average", () => {
    render();
    for (const question of mockAsked.filter((q) => ofRange(q.params))) {
      expect(question.params.stopTime).toBe(STOP_7D);
    }
    expect(asked("ci_metrics_pending_jobs")[0].params).toEqual({
      startTime: START_7D,
      stopTime: STOP_7D,
    });
    expect(asked("ci_metrics_pending_merges")[0].params).toEqual({});
    expect(asked("main_commit_status_historical")[0].params).toEqual({
      startTime: START_7D,
      stopTime: STOP_7D,
      granularity: "hour",
      workflowNames: ["lint", "pull", "trunk", "docs-build"],
    });
    expect(asked("workflow_duration_historical")[0].params).toEqual({
      startTime: START_7D,
      stopTime: STOP_7D,
      bucketSeconds: 6 * 3600,
      workflowNames: ["pull", "trunk"],
    });
    expect(asked("pr_landing_time_historical")[0].params).toEqual({
      startTime: START_7D,
      stopTime: STOP_7D,
      bucketSeconds: 6 * 3600,
    });
    expect(asked("workflow_job_hours_historical")[0].params).toEqual({
      startTime: START_7D,
      stopTime: STOP_7D,
      bucketSeconds: 6 * 3600,
      repo: "pytorch/pytorch",
    });
    expect(asked("strict_lag_sec_historical")[0].params).toEqual({
      startTime: START_7D,
      stopTime: STOP_7D,
      bucketSeconds: 6 * 3600,
      head: "refs/heads/main",
      owner: "pytorch",
      repo: "pytorch",
    });
    expect(asked("merge_retry_rate_historical")[0].params).toEqual({
      startTime: START_7D,
      stopTime: STOP_7D,
      granularity: "hour",
    });
    // The queue's history covers the repositories its two tables cover.
    expect(asked("queue_waits_historical")[0].params).toEqual({
      startTime: START_7D,
      stopTime: STOP_7D,
      bucketSeconds: 6 * 3600,
      orgs: ["pytorch", "meta-pytorch"],
      repo: "",
    });
    expect(asked("tts_avg").map((question) => question.params.branch)).toEqual(
      expect.arrayContaining(["%", "main"])
    );
    expect(asked("tts_avg")[0].params.percentile).toBeUndefined();
    expect(asked("disabled_test_historical")[0].params).toMatchObject({
      startTime: DISABLED_START_7D,
      stopTime: STOP_7D,
    });
  });

  // 280px wide plot across 28 buckets at 7 days -> 10px per bucket.
  const pointer = (renderer: ReactTestRenderer, title: string) => {
    const plot = part(renderer, title).find(
      (node) => typeof node.type === "string" && hasClass(node, "plot")
    );
    const currentTarget = {
      matches: (selector: string) => selector === ":focus-visible",
      getBoundingClientRect: () => ({
        left: 0,
        top: 0,
        width: 280,
        height: 100,
      }),
    };
    return {
      at: (bucket: number) =>
        act(() =>
          plot.props.onPointerMove({
            stopPropagation: () => {},
            currentTarget,
            clientX: bucket * 10 + 5,
            clientY: 50,
          })
        ),
      focus: () => act(() => plot.props.onFocus({ currentTarget })),
      key: (key: string) =>
        act(() =>
          plot.props.onKeyDown({ currentTarget, key, preventDefault: () => {} })
        ),
      blur: () => act(() => plot.props.onBlur()),
      leave: () => act(() => plot.props.onPointerLeave()),
      readout: () => textOf(tip(renderer)),
    };
  };

  test("focus and hover show the last bucket and full range for each commit reading", () => {
    const renderer = render();
    const commits = "Commits on main";
    const count = reading(renderer, commits, commits);
    const red = reading(renderer, commits, "Red commit rate");
    const flaky = reading(renderer, commits, "Flaky commit rate");
    // No summary of the last bucket under the title: the readings say it.
    expect(captions(renderer, commits)).toEqual([workflowNote]);
    // Both rates are out of the 7 commits with CI: the 2 pending ones count
    // and the 3 no-CI ones do not.
    expect(readingLines(count)).toEqual(["Commits", "10"]);
    expect(readingLines(red)).toEqual(["Red", "28.6%"]);
    expect(readingLines(flaky)).toEqual(["Flaky", "14.3%"]);
    expect(count.props["aria-label"]).toContain("Full 7d, 22, 17 with CI");
    for (const node of [count, red, flaky]) {
      expect(node.props["aria-label"]).toContain(
        "Still filling: jobs are queued or running."
      );
    }
    expect(red.props["aria-label"]).toContain("Last 6h, 28.6%, 2 of 7");
    const event = {
      pointerType: "mouse",
      currentTarget: {
        getBoundingClientRect: () => ({
          left: 0,
          top: 0,
          width: 60,
          height: 40,
        }),
      },
    };
    const rows = () =>
      tip(renderer)
        .findAll((child) => hasClass(child, "readRow"))
        .map(textOf);
    act(() => red.props.onFocus(event));
    expect(hasClass(tip(renderer), "tipOn")).toBe(true);
    expect(textOf(tip(renderer))).toContain(
      "Still filling: jobs are queued or running."
    );
    expect(rows()).toEqual(["28.6%Last 6h2 of 7", "17.6%Full 7d3 of 17"]);
    act(() => red.props.onBlur());
    expect(hasClass(tip(renderer), "tipOn")).toBe(false);
    act(() => flaky.props.onPointerEnter(event));
    expect(hasClass(tip(renderer), "tipOn")).toBe(true);
    expect(rows()).toEqual(["14.3%Last 6h1 of 7", "11.8%Full 7d2 of 17"]);
    act(() => flaky.props.onPointerLeave(event));
    expect(hasClass(tip(renderer), "tipOn")).toBe(false);

    const noCi = reading(renderer, commits, "No CI commits");
    expect(textOf(noCi)).toBe("No CI");
    act(() => noCi.props.onFocus(event));
    expect(rows()).toEqual(["3Last 6h", "5Full 7d"]);
    expect(textOf(tip(renderer))).toContain("10 or fewer jobs");
  });

  // A latest rate needs three commits with CI. A pending commit counts as
  // one and a no-CI commit does not.
  test.each([
    [2, ["Red", "—"], "unavailable, 2 with CI · 3 needed", "8.3%, 1 of 12"],
    [3, ["Red", "0.0%"], "0.0%, 0 of 3", "7.7%, 1 of 13"],
  ] as const)(
    "zero red commits out of %i with CI in the last bucket",
    (withCi, headline, latest, full) => {
      mockAnswer = (query) =>
        query === "main_commit_status_historical"
          ? {
              rows: [
                ROWS[query][0],
                {
                  granularity_bucket: LATEST,
                  green: 1,
                  flaky: 0,
                  red: 0,
                  no_ci: 2,
                  pending: withCi - 1,
                  pending_with_failures: withCi === 2 ? 1 : 0,
                  total: withCi + 2,
                },
              ],
            }
          : answered(query);
      const renderer = render();
      const red = reading(renderer, "Commits on main", "Red commit rate");
      expect(readingLines(red)).toEqual(headline);
      expect(captions(renderer, "Commits on main")).toEqual([workflowNote]);
      expect(red.props["aria-label"]).toContain(
        `Last 6h, ${latest}. Full 7d, ${full}`
      );
    }
  );

  // Nothing has finished, yet a third pending commit is enough for both
  // rates. The no-CI commit in the bucket never makes up the three.
  // Early failures are said under the pointer, not under the title.
  test.each([
    [0, "—", null],
    [1, "—", "1 pending commit had at least one failed attempt."],
    [2, "—", "2 pending commits had at least one failed attempt."],
    [3, "0.0%", "3 pending commits had at least one failed attempt."],
  ] as const)(
    "reports early failures with %i pending and no finished commits",
    (pending, rate, failures) => {
      mockAnswer = (query) =>
        query === "main_commit_status_historical"
          ? {
              rows: [
                {
                  granularity_bucket: LATEST,
                  green: 0,
                  flaky: 0,
                  red: 0,
                  no_ci: 1,
                  pending,
                  pending_with_failures: pending,
                  total: pending + 1,
                },
              ],
            }
          : answered(query);
      const renderer = render();
      const title = "Commits on main";
      expect(captions(renderer, title)).toEqual([workflowNote]);
      expect(readingLines(reading(renderer, title, "Red commit rate"))).toEqual(
        ["Red", rate]
      );
      expect(
        readingLines(reading(renderer, title, "Flaky commit rate"))
      ).toEqual(["Flaky", rate]);
      const plot = pointer(renderer, title);
      plot.at(27);
      if (failures) expect(plot.readout()).toContain(failures);
      else expect(plot.readout()).not.toContain("failed attempt");
    }
  );

  test("switching Count and % preserves all commit categories and the headline rates", () => {
    const renderer = render();
    const title = "Commits on main";
    const card = part(renderer, title);
    const [count, share] = card
      .findByProps({ "aria-label": "Commits as" })
      .findAllByType("button");
    const columns = () => card.findAll((node) => hasClass(node, "stackCol"));
    const bands = () =>
      card.findAllByType("path").filter((path) => path.props.style?.fill);
    const contents = ([green, flaky, red, pending, none]: string[]) => [
      ["", "Commits", "Share"],
      ["All commits", "10", ""],
      ["Green", "2", green],
      ["Flaky", "1", flaky],
      ["Red", "2", red],
      ["Pending", "2", pending],
      ["No CI", "3", none],
    ];
    // Out of the 7 commits with CI, as the headline rates are. A share does
    // not apply to the no-CI ones.
    const inCount = contents(["28.6%", "14.3%", "28.6%", "28.6%", "N/A"]);
    // Out of all 10, as the bands are.
    const inPercent = contents(["20.0%", "10.0%", "20.0%", "20.0%", "30.0%"]);
    // The legend and the drawing keep the readout's order. Columns and bands
    // are drawn from the bottom up.
    const keys = card.findAll(
      (node) => node.type === "button" && hasClass(node, "lk")
    );
    expect(keys.map(textOf)).toEqual(inCount.slice(2).map(([label]) => label));
    expect(
      columns()[1]
        .findAll((node) => hasClass(node, "stackPart"))
        .map((node) => node.props.className.split(" ")[1])
    ).toEqual(["swBar", "pending", "red", "flaky", "green"]);
    expect(count.props["aria-pressed"]).toBe(true);
    expect(columns()).toHaveLength(2);
    expect(bands()).toHaveLength(0);
    const plot = pointer(renderer, title);
    plot.at(27);
    expect(table(renderer)).toEqual(inCount);
    expect(plot.readout()).toContain(
      "1 pending commit had at least one failed attempt."
    );
    plot.leave();
    act(() => share.props.onClick());
    expect(share.props["aria-pressed"]).toBe(true);
    expect(columns()).toHaveLength(0);
    expect(bands().map((path) => path.props.style.fill)).toEqual(
      ["data", "pending", "bad", "warn", "ok"].map((name) => `var(--${name})`)
    );
    // The headline rates stay out of the 7 in both views.
    expect(readingLines(reading(renderer, title, "Red commit rate"))).toEqual([
      "Red",
      "28.6%",
    ]);
    expect(readingLines(reading(renderer, title, "Flaky commit rate"))).toEqual(
      ["Flaky", "14.3%"]
    );
    // Keyboard focus starts at the newest bucket. The previous one is empty.
    plot.focus();
    expect(table(renderer)).toEqual(inPercent);
    expect(plot.readout()).toContain(
      "1 pending commit had at least one failed attempt."
    );
    plot.key("ArrowLeft");
    expect(table(renderer)).toContainEqual(["Red", "0", "—"]);
    expect(plot.readout()).not.toContain("failed attempt");
    expect(plot.readout()).not.toContain("Still filling");
    plot.key("ArrowRight");
    expect(table(renderer)).toEqual(inPercent);
    plot.blur();
    expect(hasClass(tip(renderer), "tipOn")).toBe(false);
    act(() => count.props.onClick());
    expect(columns()).toHaveLength(2);
    expect(bands()).toHaveLength(0);
    plot.at(27);
    expect(table(renderer)).toEqual(inCount);
  });

  test("only buckets with pending commits are marked, even across gaps and retries", () => {
    const title = "Commits on main";
    // Four six-hour buckets. The second to last one has finished even
    // though it overlaps the six-hour estimate used by other charts.
    const rows = (counts: number[]) =>
      counts.map((pending, i) => ({
        granularity_bucket: new Date(
          Date.parse(LATEST) - (3 - i) * 6 * HOUR_MS
        ).toISOString(),
        green: 3 - pending,
        flaky: 0,
        red: 0,
        no_ci: 0,
        pending,
        pending_with_failures: 0,
        total: 3,
      }));
    let commits = rows([1, 2, 0, 1]);
    mockAnswer = (query) =>
      query === "main_commit_status_historical"
        ? { rows: commits }
        : answered(query);
    const renderer = render();
    const card = part(renderer, title);
    const plot = pointer(renderer, title);
    const dimmed = () =>
      card
        .findAll((node) => hasClass(node, "stackCol"))
        .map((node) => hasClass(node, "colFilling"));
    const [count, share] = card
      .findByProps({ "aria-label": "Commits as" })
      .findAllByType("button");
    expect(dimmed()).toEqual([true, true, false, true]);
    for (const mode of [count, share]) {
      act(() => mode.props.onClick());
      expect(fillZones(card)).toEqual([
        { right: "7.14%", width: "7.14%" },
        { right: "0.00%", width: "3.57%" },
      ]);
      plot.at(26);
      expect(table(renderer)).toContainEqual(["Pending", "0", "0.0%"]);
      expect(plot.readout()).not.toContain("Still filling");
      plot.at(24);
      expect(plot.readout()).toContain("Still filling");
      plot.leave();
    }

    // A refresh can settle the bucket while the pointer is still on it.
    plot.at(27);
    expect(plot.readout()).toContain("Still filling");
    commits = rows([0, 0, 0, 0]);
    act(() => count.props.onClick());
    expect(fillZones(card)).toEqual([]);
    expect(dimmed()).toEqual([false, false, false, false]);
    expect(plot.readout()).not.toContain("Still filling");
    expect(table(renderer)).toContainEqual(["Pending", "0", "0.0%"]);
    for (const metric of [title, "Red commit rate", "Flaky commit rate"]) {
      expect(
        reading(renderer, title, metric).props["aria-label"]
      ).not.toContain("Still filling");
    }
  });

  test("a plot says its bucket under the pointer, and why it draws nothing", () => {
    const renderer = render();
    const { at, leave, readout } = pointer(renderer, "pull TTSavg");
    at(27);
    expect(readout()).toContain("pull TTS · average1.4h");
    expect(readout()).toContain("5 runs");
    expect(readout()).not.toContain("too few");
    at(22);
    expect(readout()).toContain("pull TTS · average—");
    expect(readout()).toContain("Only 2 runs in this bucket: too few to draw.");
    at(3);
    expect(readout()).toContain("No runs in this bucket.");
    leave();
  });

  test("the retry rate is drawn for a bucket of three merged pull requests or more", () => {
    mockAnswer = (query) =>
      query === "merge_retry_rate_historical"
        ? {
            rows: [
              {
                granularity_bucket: "2026-12-09T21:00:00Z",
                prs: 4,
                retried: 1,
              },
              {
                granularity_bucket: "2026-12-10T00:00:00Z",
                prs: 6,
                retried: 2,
              },
              {
                granularity_bucket: "2026-12-10T03:00:00Z",
                prs: 2,
                retried: 2,
              },
              {
                granularity_bucket: LATEST,
                prs: 2,
                retried: 1,
              },
            ],
          }
        : answered(query);
    const renderer = render();
    const retry = reading(renderer, "Merge retry rate");
    expect(readingLines(retry)).toEqual(["—"]);
    expect(captions(renderer, "Merge retry rate")).toEqual([
      "2 merges in the last 6h · 3 needed",
    ]);
    expect(retry.props["aria-label"]).toContain("2 merges · 3 needed");
    expect(retry.props["aria-label"]).toContain("Full 7d, 42.9%, 6 of 14");
    const { at, leave, readout } = pointer(renderer, "Merge retry rate");
    at(22);
    expect(readout()).toContain("Merge retry rate30.0%");
    expect(readout()).toContain("3 of 10 merges");
    // A percentage read from <3 events is suppressed from the readout too.
    at(23);
    expect(readout()).toContain("Merge retry rate—");
    expect(readout()).toContain(
      "Only 2 merges in this bucket: too few to draw."
    );
    expect(readout()).not.toContain("100");
    at(3);
    expect(readout()).toContain("No merges in this bucket.");
    leave();
  });

  test("the phrase under each title describes the headline's sample and interval", () => {
    const renderer = render();
    const phrases = {
      Reverts: "Total in the last 6h",
      "Workflow load": "Total in the last 6h",
      "PR landing timeavg": "4 merges in the last 6h",
      "% force merges due to failed PR checks": "1/10 in the last 6h",
      "% force merges due to impatience": "2/10 in the last 6h",
      "Merge retry rate": "1,237/12,345 in the last 6h",
      "viable/strict lag": "As of the last update",
      "Disabled tests": "As of the last update",
      "Linux Foundation rollover": "1/10 in the last 6h",
      "Time to Red Signalavg": "1 first failure in the last 6h",
      "pull TTSavg": "5 runs in the last 6h",
      "trunk TTSavg": "4 runs in the last 6h",
    };
    for (const [title, phrase] of Object.entries(phrases)) {
      expect(captions(renderer, title)).toEqual([phrase]);
    }
  });

  test("open and still-filling intervals do not claim an empty sample", () => {
    answerWith({
      merge_retry_rate_historical: [],
      workflow_duration_historical: [],
      ttrs_first_failures: [],
      lf_rollover_historical: [
        { granularity_bucket: LATEST, jobs: 0, lf_jobs: 0, pending: 1 },
      ],
      ci_metrics_pending_jobs: [
        { metric: "tts_pull", time: LATEST_SECONDS },
        { metric: "ttrs", time: LATEST_SECONDS },
      ],
    });
    const renderer = render();
    for (const title of [
      "Merge retry rate",
      "pull TTSavg",
      "Linux Foundation rollover",
      "Time to Red Signalavg",
    ]) {
      expect(captions(renderer, title)).toEqual(["Last 6h · Still filling"]);
      const stat = title.endsWith("avg") ? " · average" : "";
      expect(reading(renderer, title).props["aria-label"]).toContain(
        `Last 6h${stat}, unavailable. Full 7d${stat}`
      );
    }
    expect(reading(renderer, "Merge retry rate").props["aria-label"]).toContain(
      "this bucket is in progress"
    );
    // Equally recent, but no active trunk jobs.
    expect(captions(renderer, "trunk TTSavg")).toEqual([
      "No runs in the last 6h",
    ]);
    expect(reading(renderer, "trunk TTSavg").props["aria-label"]).not.toContain(
      "Still filling"
    );
    act(() => renderer.unmount());

    const past = render({
      startTime: "2026-12-05T20:30Z",
      stopTime: "2026-12-09T20:30Z",
    });
    expect(captions(past, "pull TTSavg")).toEqual(["No runs in the final 6h"]);
    expect(reading(past, "pull TTSavg").props["aria-label"]).toContain(
      "Final 6h · average, unavailable, No runs"
    );
    expect(reading(past, "pull TTSavg").props["aria-label"]).not.toContain(
      "Still filling"
    );
  });

  test("comparison notes distinguish unfinished intervals from current snapshots", () => {
    const renderer = render();
    const label = (title: string) =>
      reading(renderer, title).props["aria-label"];
    for (const title of ["pull TTSavg", "trunk TTSavg"]) {
      expect(label(title)).toContain(
        "Still filling: jobs are queued or running."
      );
    }
    for (const title of [
      "Time to Red Signalavg",
      "Workflow load",
      "Linux Foundation rollover",
    ]) {
      expect(label(title)).toContain("Still filling: jobs are running.");
    }
    expect(label("% force merges due to failed PR checks")).toContain(
      "Still filling: a merge is in progress."
    );
    expect(label("Reverts")).toContain(
      "Still filling: this bucket is in progress."
    );
    expect(label("Disabled tests")).not.toContain("Still filling");
    expect(label("viable/strict lag")).not.toContain("Still filling");
  });

  test("draws every part once its answer is in", () => {
    const renderer = render();
    expect(titles(busy(renderer))).toEqual([]);
    for (const node of parts(renderer)) expect(shimmers(node)).toBe(0);
    expect(
      elements(renderer, (node) => node.type === "h2").map(textOf)
    ).toEqual(["Trunk health", "Queue", "Time to signal", "Failures"]);

    expect(readingLines(reading(renderer, "Reverts"))).toEqual(["0"]);
    expect(reading(renderer, "Reverts").props["aria-label"]).toContain(
      "Full 7d, 1"
    );
    expect(
      readingLines(reading(renderer, "% force merges due to failed PR checks"))
    ).toEqual(["10.0%"]);
    expect(
      readingLines(reading(renderer, "% force merges due to impatience"))
    ).toEqual(["20.0%"]);
    const retry = reading(renderer, "Merge retry rate");
    expect(readingLines(retry)).toEqual(["10.0%"]);
    expect(retry.props["aria-label"]).toContain(
      "Last 6h, 10.0%, 1,237 of 12,345"
    );
    const lag = reading(renderer, "viable/strict lag");
    expect(readingLines(lag)).toEqual(["2.0h"]);
    expect(lag.props["aria-label"]).toContain("Now, 2.0h");
    expect(lag.props["aria-label"]).toContain("Full 7d · average, 1.0h");
    const disabled = reading(renderer, "Disabled tests");
    expect(readingLines(disabled)).toEqual(["301"]);
    expect(disabled.props["aria-label"]).toContain("Now, 301");
    expect(disabled.props["aria-label"]).toContain("+5 new · −3 removed");
    const lf = reading(renderer, "Linux Foundation rollover");
    expect(readingLines(lf)).toEqual(["10.0%"]);
    expect(lf.props["aria-label"]).toContain(
      "Last 6h, 10.0%, 1 of 10. Full 7d, 28.2%, 31 of 110"
    );
    const ttrs = reading(renderer, "Time to Red Signalavg");
    expect(readingLines(ttrs)).toEqual(["1.0h"]);
    expect(ttrs.props["aria-label"]).toContain(
      "Last 6h · average, 1.0h, 1 first failure. Full 7d · average, 39.0m, 2 first failures"
    );
    expect(textOf(part(renderer, "Queued Jobs by Machine Type"))).toContain(
      "linux.2xlarge31.5h"
    );
    expect(textOf(part(renderer, "Jobs in Queue"))).toContain(
      "linux-jammy-py3.10-gcc11 / build"
    );
    expect(reading(renderer, "pull TTSavg").props["aria-label"]).toContain(
      "Last 6h · average, 1.4h, 5 runs. Full 7d · average, 1.4h, 40 runs"
    );
    expect(reading(renderer, "trunk TTSavg").props["aria-label"]).toContain(
      "Last 6h · average, 3.8h, 4 runs. Full 7d · average, 3.8h, 12 runs"
    );
  });

  test("workflow load names a workflow with 5% of the job hours, and folds the rest", () => {
    const renderer = render();
    const load = textOf(part(renderer, "Workflow load"));
    const figure = reading(renderer, "Workflow load");
    expect(readingLines(figure)).toEqual(["600job hours"]);
    expect(figure.props["aria-label"]).toContain("Full 7d, 1,000, job hours");
    // slow takes the color inductor leaves free, and its place in the stack.
    expect(load).toContain("pull600hslow50htrunk300hother workflows50h");
    expect(load).not.toContain("lint");
    // The scale switch names the unit.
    expect(load).toContain("Hours%");
  });

  test("workflow load names five workflows at most: a sixth folds, however large", () => {
    // 280 job hours: six workflows hold 5% of them or more, g holds less.
    const hours = { a: 70, b: 60, c: 50, d: 40, e: 30, f: 20, g: 10 };
    mockAnswer = (query) =>
      query === "workflow_job_hours_historical"
        ? {
            rows: Object.entries(hours).map(([name, count]) => ({
              bucket: LATEST,
              name,
              seconds: count * 3600,
            })),
          }
        : answered(query);
    const load = textOf(part(render(), "Workflow load"));
    expect(load).toContain("280job hours");
    expect(load).toContain("a70hb60hc50hd40he30hother workflows30h");
  });

  test("a part whose query failed says so, and the others draw", () => {
    mockAnswer = (query) =>
      query === "main_commit_status_historical"
        ? { error: new Error("The query failed (HTTP 500).") }
        : answered(query);
    const renderer = render();
    expect(titles(busy(renderer))).toEqual([]);
    const failed = parts(renderer).filter(
      (node) =>
        node.findAll(
          (child) =>
            typeof child.type === "string" && child.props.role === "alert"
        ).length > 0
    );
    expect(titles(failed)).toEqual(["Commits on main"]);
    expect(textOf(failed[0])).toContain(
      "Could not load this. The query failed (HTTP 500)."
    );
    expect(readingLines(reading(renderer, "Reverts"))).toEqual(["0"]);

    const retry = failed[0].findByType("button");
    expect(textOf(retry)).toBe("Try again");
    act(() => retry.props.onClick());
    expect(mockRetried).toEqual(["main_commit_status_historical"]);
  });

  test("a part that reads two queries waits for both, and fails with either", () => {
    mockAnswer = (query) =>
      query === "strict_lag_sec_historical" ? undefined : answered(query);
    let renderer = render();
    expect(titles(busy(renderer))).toEqual(["viable/strict lag"]);
    act(() => renderer.unmount());

    mockAnswer = (query) =>
      query === "strict_lag_sec"
        ? { error: new Error("The query failed (HTTP 500).") }
        : answered(query);
    renderer = render();
    expect(titles(busy(renderer))).toEqual([]);
    expect(textOf(part(renderer, "viable/strict lag"))).toContain(
      "Could not load this."
    );
  });

  test("another range shimmers the parts of a range, not the readings of now", () => {
    mockAnswer = (query, params) =>
      opening(params) ? answered(query) : undefined;
    const renderer = render();
    expect(titles(busy(renderer))).toEqual([]);

    choose(renderer, "Time Range", "14");
    expect(asked("main_commit_status_historical").at(-1)!.params).toEqual({
      startTime: "2026-11-27T08:00:00.000",
      stopTime: STOP_7D,
      granularity: "hour",
      workflowNames: ["lint", "pull", "trunk", "docs-build"],
    });
    expect(titles(busy(renderer))).toEqual([...RANGE_PARTS].sort());
    for (const title of NOW_PARTS) {
      expect(shimmers(part(renderer, title))).toBe(0);
    }

    choose(renderer, "Time Range", "7");
    expect(titles(busy(renderer))).toEqual([]);
  });

  test("the range moving on by an hour keeps every part drawn", () => {
    mockAnswer = (query, params) =>
      opening(params) ? answered(query) : undefined;
    const renderer = render();
    expect(titles(busy(renderer))).toEqual([]);

    act(() => {
      jest.advanceTimersByTime(HOUR_MS);
    });
    expect(asked("main_commit_status_historical").at(-1)!.params.stopTime).toBe(
      "2026-12-11T09:00:00.000"
    );
    expect(titles(busy(renderer))).toEqual([]);
    expect(
      readingLines(reading(renderer, "Commits on main", "Commits on main"))
    ).toEqual(["Commits", "10"]);
    // 02:00 is still in the last bucket of the plot being kept on screen.
    expect(fillZones(part(renderer, "pull TTSavg"))).toEqual([
      { right: "0.00%", width: "3.57%" },
    ]);
    // The retained queue counts describe waits at 08:00, now in the past.
    expect(fillZones(part(renderer, "Queue times historical"))).toEqual([]);
  });

  test("the new hour requests fresh job status and clears settled windows", () => {
    const renderer = render();
    expect(fillZones(part(renderer, "pull TTSavg"))).toHaveLength(1);
    answerWith({ ci_metrics_pending_jobs: [] });
    act(() => {
      jest.advanceTimersByTime(HOUR_MS);
    });
    expect(asked("ci_metrics_pending_jobs").at(-1)!.params.stopTime).toBe(
      "2026-12-11T09:00:00.000"
    );
    expect(fillZones(part(renderer, "pull TTSavg"))).toEqual([]);
    expect(fillZones(part(renderer, "Time to Red Signalavg"))).toEqual([]);
  });

  test("job evidence marks only the affected hours and workflows, including gaps", () => {
    const hour = HOUR_MS / 1000;
    const previous = LATEST_SECONDS - hour;
    const older = LATEST_SECONDS - 12 * hour;
    answerWith({
      ci_metrics_pending_jobs: [
        { metric: "tts_pull", time: older },
        { metric: "tts_pull", time: LATEST_SECONDS },
        { metric: "tts_trunk", time: previous },
        // An active runner spans the two latest buckets.
        { metric: "load", time: previous },
        { metric: "load", time: LATEST_SECONDS },
        { metric: "load", time: LATEST_SECONDS + hour },
      ],
    });
    const renderer = render();
    const zones = (title: string) => fillZones(part(renderer, title));
    expect(zones("pull TTSavg")).toEqual([
      { right: "7.14%", width: "3.57%" },
      { right: "0.00%", width: "3.57%" },
    ]);
    expect(zones("trunk TTSavg")).toEqual([{ right: "3.57%", width: "3.57%" }]);
    expect(zones("Workflow load")).toEqual([
      { right: "0.00%", width: "7.14%" },
    ]);
    expect(zones("Time to Red Signalavg")).toEqual([]);
    expect(zones("Failed Jobs Log Classifications")).toEqual([]);
    expect(reading(renderer, "trunk TTSavg").props["aria-label"]).not.toContain(
      "Still filling"
    );
    const marked = (title: string) => {
      const plot = pointer(renderer, title);
      const hits = [25, 26, 27].filter((i) => {
        plot.at(i);
        return plot.readout().includes("Still filling");
      });
      plot.leave();
      return hits;
    };
    expect(marked("pull TTSavg")).toEqual([25, 27]);
    expect(marked("trunk TTSavg")).toEqual([26]);
  });

  test("both force charts follow a pending request even after its interval closes", () => {
    answerWith({
      ci_metrics_pending_merges: [{ time: Date.parse(BUCKET) / 1000 }],
    });
    const renderer = render();
    choose(renderer, "Time Range", "90");
    for (const title of [
      "% force merges due to failed PR checks",
      "% force merges due to impatience",
    ]) {
      expect(fillZones(part(renderer, title))).toEqual([
        { right: "1.11%", width: "1.11%" },
      ]);
      expect(reading(renderer, title).props["aria-label"]).not.toContain(
        "Still filling"
      );
    }
  });

  test("missing activity data never blocks a chart or invents pending work", () => {
    mockAnswer = (query) => {
      if (query === "ci_metrics_pending_jobs")
        return { rows: ROWS[query], error: new Error("HTTP 500") };
      if (query === "ci_metrics_pending_merges") return undefined;
      if (query === "lf_rollover_historical") {
        return {
          rows: [
            { granularity_bucket: LATEST, lf_jobs: 1, jobs: 10, pending: 0 },
          ],
        };
      }
      return answered(query);
    };
    const renderer = render();
    expect(busy(renderer)).toHaveLength(0);
    expect(
      elements(renderer, (node) => node.props.role === "alert")
    ).toHaveLength(0);
    for (const title of [
      "% force merges due to failed PR checks",
      "% force merges due to impatience",
      "Linux Foundation rollover",
      "Time to Red Signalavg",
      "Workflow load",
      "pull TTSavg",
      "trunk TTSavg",
      "Failed Jobs Log Classifications",
    ]) {
      expect(fillZones(part(renderer, title))).toEqual([]);
    }
    expect(readingLines(reading(renderer, "pull TTSavg"))).toEqual(["1.4h"]);
    expect(
      readingLines(reading(renderer, "Linux Foundation rollover"))
    ).toEqual(["10.0%"]);
    expect(fillZones(part(renderer, "Commits on main"))).toHaveLength(1);
  });

  test("a range that runs to now marks unfinished buckets on each chart", () => {
    const renderer = render();
    const zones = (title: string) =>
      fillZones(part(renderer, title)).map((zone) => zone.width);
    // 28 buckets of 6 hours. Only the last bucket has work in flight.
    const inProgress = "3.57%";
    const noTimeAxis = ["Job durationavg", "Job time-to-signalavg"];
    for (const title of RANGE_PARTS) {
      if (noTimeAxis.includes(title)) {
        expect([title, zones(title)]).toEqual([title, []]);
      } else if (title === "Failed Jobs Log Classifications") {
        // Both the summary and the one inline plot in this fixture.
        expect(zones(title)).toEqual([inProgress, inProgress]);
      } else {
        expect([title, zones(title)]).toEqual([title, [inProgress]]);
      }
    }
    // Bars, dots and cells keep their colours behind a dotted edge; lines
    // are veiled.
    const edged = RANGE_PARTS.filter(
      (title) =>
        part(renderer, title).findAll(
          (child) =>
            typeof child.type === "string" && hasClass(child, "fillEdge")
        ).length > 0
    );
    expect(edged).toEqual([
      "Commits on main",
      "Failed Jobs Log Classifications",
      "Queue times historical",
      "Reverts",
      "Time to Red Signalavg",
      "Workflow load",
    ]);
    const keys = elements(renderer, (node) => hasClass(node, "lk")).map(textOf);
    expect(keys).toContain("Pending");
    expect(keys).not.toContain("still filling");

    const grid = part(renderer, "Queue times historical");
    // Its bucket in progress holds the jobs still waiting (1.5h so far).
    const cells = grid.findAll(
      (child) => typeof child.type === "string" && hasClass(child, "cell")
    );
    expect(cells).toHaveLength(28);
    expect(
      cells.flatMap((cell, i) => (hasClass(cell, "cellWarn") ? [i] : []))
    ).toEqual([22, 27]);
    for (const title of ["Reverts", "Disabled tests"]) {
      const { at, leave, readout } = pointer(renderer, title);
      at(27);
      expect(readout()).toContain("Still filling: this bucket is in progress.");
      at(26);
      expect(readout()).not.toContain("Still filling");
      leave();
    }
    // A cell says its longest wait, then tables the jobs behind it: the same
    // three rows on every cell, a row with no job included.
    const cell = pointer(renderer, "Queue times historical");
    const head = ["", "Count", "Queue time", "Repo"];
    cell.at(27);
    expect(cell.readout()).toContain("linux.2xlarge1.5h");
    expect(cell.readout()).toContain("Still filling: jobs are queued.");
    expect(table(renderer)).toEqual([
      head,
      ["Started", "40", "10.0m", "pytorch"],
      ["Never started", "1", "20.0m", "meta-pytorch/monarch"],
      ["Queued", "3", "1.5h", "vision"],
    ]);
    cell.at(22);
    expect(cell.readout()).toContain("linux.2xlarge2.0h");
    expect(cell.readout()).not.toContain("Still filling");
    expect(table(renderer)).toEqual([
      head,
      ["Started", "12", "2.0h", "pytorch"],
      ["Never started", "0", "—", "—"],
      ["Queued", "0", "—", "—"],
    ]);
    cell.at(21);
    expect(cell.readout()).toContain("linux.2xlargeno queue");
    expect(table(renderer)).toEqual([
      head,
      ["Started", "0", "—", "—"],
      ["Never started", "0", "—", "—"],
      ["Queued", "0", "—", "—"],
    ]);
    cell.leave();
    // Only the last column is dimmed on the summary and inline plots.
    const failures = part(renderer, "Failed Jobs Log Classifications");
    expect(
      failures.findAll(
        (child) =>
          typeof child.type === "string" && hasClass(child, "colFilling")
      )
    ).toHaveLength(2);
    const header = () =>
      elements(renderer, (node) => hasClass(node, "hubUpdated"))[0];
    expect(textOf(header())).toContain("series to now");
    expect(header().props.title).toContain("still in progress");

    // A range that ended days ago has nothing in progress: no chart marks a
    // bucket, the grid has no job still waiting, and the page says when
    // its series end.
    act(() =>
      mockNavigate({
        startTime: "2026-12-02T08:00Z",
        stopTime: "2026-12-09T08:00Z",
      })
    );
    for (const title of RANGE_PARTS) {
      expect([title, zones(title)]).toEqual([title, []]);
    }
    expect(
      elements(renderer, (node) => hasClass(node, "colFilling"))
    ).toHaveLength(0);
    expect(textOf(header())).toContain("series to ");
    expect(textOf(header())).not.toContain("series to now");
    expect(header().props.title).toContain("every series ends at the second");
  });

  test("historical queue counts never mark a machine as still waiting", () => {
    // The jobs queued at 08:00 are now in the previous interval.
    jest.setSystemTime(NOW + 6 * HOUR_MS);
    const renderer = render();
    const title = "Queue times historical";
    const check = (i: number) => {
      expect(fillZones(part(renderer, title))).toEqual([]);
      const cell = pointer(renderer, title);
      cell.at(i);
      expect(table(renderer)).toContainEqual(["Queued", "3", "1.5h", "vision"]);
      expect(cell.readout()).not.toContain("Still filling");
      cell.leave();
    };
    check(26);
    // The same count is still historical when it ends the selected range.
    act(() =>
      mockNavigate({ startTime: START_7D + "Z", stopTime: STOP_7D + "Z" })
    );
    check(27);
  });

  test("a wait still running in the bucket in progress is measured to the reading", () => {
    // One push to main, 20 minutes before the page was opened at 07:30. The
    // bucket in progress ends at 08:00, 50 minutes after the push.
    mockAnswer = (query) =>
      query === "main_pushes_historical"
        ? {
            rows: [
              {
                granularity_bucket: "2026-12-11T07:00:00Z",
                before_range: 0,
                reverts: 0,
                pushes: 1,
                first_push: "2026-12-11T07:10:00Z",
                last_push: "2026-12-11T07:10:00Z",
                longest_gap_s: 0,
              },
            ],
          }
        : answered(query);
    const renderer = render();
    const { at, leave, readout } = pointer(renderer, "Last main push");
    at(27);
    expect(readout()).toContain("Longest without a push20.0m");
    leave();
  });

  test("lag labels the selected statistic even when the pointer stays in one bucket", () => {
    const renderer = render();
    const title = "viable/strict lag";
    const plot = pointer(renderer, title);
    for (const [stat, label, value] of [
      ["avg", "average", "1.0h"],
      ["p50", "p50", "1.1h"],
      ["p90", "p90", "1.3h"],
      ["p95", "p95", "1.4h"],
      ["p99", "p99", "1.5h"],
      ["p100", "peak", "1.5h"],
    ]) {
      choose(renderer, "Percentile", stat);
      plot.at(27);
      expect(plot.readout()).toContain(`${title} · ${label}${value}`);
      expect(reading(renderer, title).props["aria-label"]).toContain(
        `Now, 2.0h, 6h limit. Full 7d · ${label}, ${value}`
      );
    }
    plot.leave();
  });

  test("duration plots and comparisons name the same statistic without relabeling rates", () => {
    mockAnswer = (query) =>
      query === "ttrs_first_failures"
        ? {
            rows: [10, 20, 30].map((ttrs_mins) => ({
              start_time: LATEST,
              ttrs_mins,
            })),
          }
        : answered(query);
    const renderer = render();
    const red = pointer(renderer, "Time to Red Signalavg");
    red.at(27);
    expect(red.readout()).toContain("Time to Red Signal · average20.0m");
    expect(red.readout()).toContain("First failures3");
    red.leave();
    choose(renderer, "Percentile", "p90");
    for (const [title, value] of [
      ["PR landing time", "3.0h"],
      ["Time to Red Signal", "30.0m"],
      ["pull TTS", "1.9h"],
      ["trunk TTS", "4.2h"],
    ]) {
      const plot = pointer(renderer, title + "p90");
      plot.at(27);
      expect(plot.readout()).toContain(`${title} · p90${value}`);
      const comparison = reading(renderer, title + "p90").props["aria-label"];
      expect(comparison).toContain(`Last 6h · p90, ${value}`);
      expect(comparison).toContain("Full 7d · p90");
      plot.leave();
    }
    const retry = pointer(renderer, "Merge retry rate");
    retry.at(27);
    expect(retry.readout()).not.toContain("p90");
    retry.leave();
  });

  test("another percentile asks only for the job charts", () => {
    mockAnswer = (query, params) =>
      params.percentile === undefined || params.percentile === 0.5
        ? answered(query)
        : undefined;
    const renderer = render();
    expect(titles(busy(renderer))).toEqual([]);
    const landing = (stat: string) => part(renderer, `PR landing time${stat}`);
    expect(textOf(landing("avg"))).toContain("2.0h");
    expect(
      reading(renderer, "PR landing timeavg").props["aria-label"]
    ).toContain("Full 7d · average, 2.0h, 4 merges");
    expect(hasClass(landing("avg"), "near")).toBe(false);
    const landingQuestions = () =>
      new Set(
        asked("pr_landing_time_historical").map((q) => JSON.stringify(q.params))
      ).size;
    expect(landingQuestions()).toBe(1);
    // The selected statistic changes historical lag while the live value stays put.
    const lag = () =>
      reading(renderer, "viable/strict lag").props["aria-label"];
    expect(lag()).toContain("Full 7d · average, 1.0h");
    mockAsked = [];

    choose(renderer, "Percentile", "p90");
    expect(titles(busy(renderer))).toEqual([
      "Job durationp90",
      "Job time-to-signalp90",
    ]);
    expect(textOf(part(renderer, "pull TTSp90"))).toContain("1.9h");
    expect(textOf(landing("p90"))).toContain("3.0h");
    expect(lag()).toContain("Now, 2.0h");
    expect(lag()).toContain("Full 7d · p90, 1.3h");
    const lagPlot = pointer(renderer, "viable/strict lag");
    lagPlot.at(27);
    expect(lagPlot.readout()).toContain("viable/strict lag · p901.3h");
    lagPlot.leave();
    const again = new Set(
      mockAsked.map((question) => JSON.stringify(question))
    );
    const fresh = [...again]
      .map((question) => JSON.parse(question))
      .filter((question) => question.params.percentile === 0.9);
    expect(fresh.map((question) => question.query).sort()).toEqual([
      "job_duration_percentile",
      "job_duration_percentile",
      "tts_percentile",
      "tts_percentile",
    ]);

    // p100 is 13h, past the 12h warning.
    choose(renderer, "Percentile", "p100");
    expect(textOf(landing("p100"))).toContain("13.0h");
    expect(hasClass(landing("p100"), "near")).toBe(true);
    // The lag's p100 is its peak, said once.
    expect(lag()).toContain("Full 7d · peak, 1.5h");
    expect(lag()).not.toContain("p100");

    choose(renderer, "Percentile", "p50");
    for (const query of ["tts_percentile", "job_duration_percentile"]) {
      expect(asked(query).at(-1)!.params.percentile).toBe(0.5);
    }
    expect(titles(busy(renderer))).toEqual([]);
    expect(textOf(part(renderer, "pull TTSp50"))).toContain("1.3h");
    expect(textOf(landing("p50"))).toContain("1.5h");
    expect(landingQuestions()).toBe(1);
    expect(lag()).toContain("Full 7d · p50, 1.1h");
    // Its rows hold every statistic: the menu asks nothing new of it.
    expect(
      new Set(
        asked("strict_lag_sec_historical").map((q) => JSON.stringify(q.params))
      ).size
    ).toBe(1);
  });

  const pickers = (renderer: ReactTestRenderer) =>
    renderer.root.findAllByType("date-time-picker" as any);
  const pick = (renderer: ReactTestRenderer, label: string, time: string) =>
    act(() =>
      pickers(renderer)
        .find((picker) => picker.props.label === label)!
        .props.onChange(dayjs(time))
    );
  const settle = () =>
    act(() => {
      jest.advanceTimersByTime(1000);
    });
  const held = (renderer: ReactTestRenderer) =>
    pickers(renderer).map((picker) => picker.props.value.toISOString());
  const rangeAsked = () => {
    const { startTime, stopTime } = asked("main_commit_status_historical").at(
      -1
    )!.params;
    return [startTime, stopTime];
  };

  test("a range set by hand starts from the page's, and cannot pass now", () => {
    mockAnswer = (query, params) =>
      opening(params) ? answered(query) : undefined;
    const renderer = render();
    expect(held(renderer)).toEqual([]);

    choose(renderer, "Time Range", "-1");
    expect(pickers(renderer).map((picker) => picker.props.label)).toEqual([
      "Start Time",
      "Stop Time",
    ]);
    // The page's range ends with the hour in progress; by hand it stops at
    // the present, and asks for the same hours.
    expect(held(renderer)).toEqual([
      "2026-12-04T08:00:00.000Z",
      "2026-12-11T07:30:00.000Z",
    ]);
    settle();
    expect(titles(busy(renderer))).toEqual([]);
    expect(rangeAsked()).toEqual([START_7D, STOP_7D]);

    pick(renderer, "Start Time", "2026-12-05T20:30:00Z");
    settle();
    expect(rangeAsked()).toEqual(["2026-12-05T20:00:00.000", STOP_7D]);
    expect(titles(busy(renderer))).toEqual(RANGE_PARTS);

    pick(renderer, "Stop Time", "2026-12-14T08:00:00Z");
    settle();
    expect(held(renderer)[1].slice(0, 16)).toBe("2026-12-11T07:30");
    expect(rangeAsked()).toEqual(["2026-12-05T20:00:00.000", STOP_7D]);
    pick(renderer, "Start Time", "2026-12-14T08:00:00Z");
    settle();
    expect(rangeAsked()).toEqual(["2026-12-11T06:00:00.000", STOP_7D]);
  });

  const displays = (renderer: ReactTestRenderer) =>
    renderer.root
      .findAllByType(HubSelect)
      .map((menu) => `${menu.props.label}: ${menu.props.display}`);
  const writes = () => mockReplace.mock.calls.length;
  const written = () => mockReplace.mock.calls.at(-1)![0].query;
  const startsAsked = () => [
    ...new Set(
      asked("main_commit_status_historical").map(
        (question) => question.params.startTime
      )
    ),
  ];

  test("rollup regroups local rows and requests matching buckets without changing the range", () => {
    const renderer = render();
    const commits = () =>
      reading(renderer, "Commits on main", "Commits on main").props[
        "aria-label"
      ];
    expect(commits()).toContain("Last 6h, 10");
    // The latest commit in the fixture falls outside the last 3h.
    mockAnswer = (query, params) =>
      params.bucketSeconds === 3 * 3600 ? undefined : answered(query);
    choose(renderer, "Rollup", "3h");
    expect(written()).toEqual({ rollup: "3h" });
    expect(rangeAsked()).toEqual([START_7D, STOP_7D]);
    expect(commits()).toContain("Last 3h, 0");
    expect(commits()).toContain("Full 7d, 22");
    expect(captions(renderer, "Reverts")).toEqual(["Total in the last 3h"]);
    expect(
      asked("workflow_duration_historical").at(-1)!.params.bucketSeconds
    ).toBe(3 * 3600);
    expect(titles(busy(renderer))).toContain("pull TTSavg");

    choose(renderer, "Percentile", "p90");
    expect(written()).toEqual({ rollup: "3h", percentile: "p90" });
    choose(renderer, "Time Range", "14");
    expect(written()).toEqual({ timeRange: "14", percentile: "p90" });
    expect(displays(renderer)[1]).toBe("Rollup: 12h");
    expect(commits()).toContain("Last 12h, 10");
  });

  test("a dense shared rollup falls back to Auto before any queries run", () => {
    const renderer = render({ timeRange: "30", rollup: "1h" });
    const menu = renderer.root.find(
      (node) => node.type === HubSelect && node.props.label === "Rollup"
    );
    expect(menu.props.display).toBe("12h");
    expect(menu.props.options).not.toContainEqual(
      expect.objectContaining({ value: "1h" })
    );
    expect(asked("queue_waits_historical")[0].params.bucketSeconds).toBe(
      12 * 3600
    );
  });

  test.each(["1h", "6h", "3h"])(
    "choosing %s while dates settle writes the new range and rollup together",
    (step) => {
      const renderer = render({
        startTime: "2026-12-05T08:00Z",
        stopTime: "2026-12-09T08:00Z",
        rollup: "12h",
      });
      pick(renderer, "Start Time", "2026-12-07T08:00Z");
      expect(displays(renderer)[1]).toBe("Rollup: 3h");
      expect(writes()).toBe(0);
      choose(renderer, "Rollup", step);
      expect(writes()).toBe(1);
      expect(written()).toEqual({
        startTime: "2026-12-07T08:00Z",
        stopTime: "2026-12-09T08:00Z",
        ...(step === "3h" ? {} : { rollup: step }),
      });
      settle();
      expect(writes()).toBe(1);
      expect(displays(renderer)[1]).toBe(`Rollup: ${step}`);
      expect(captions(renderer, "Reverts")).toEqual([
        `Total in the final ${step}`,
      ]);
    }
  );

  test("a shared rollup can be reset to automatic or changed after editing a custom range", () => {
    const renderer = render({
      startTime: "2026-12-05T08:00Z",
      stopTime: "2026-12-09T08:00Z",
      rollup: "12h",
    });
    expect(displays(renderer)[1]).toBe("Rollup: 12h");
    expect(captions(renderer, "Reverts")).toEqual(["Total in the final 12h"]);
    choose(renderer, "Rollup", "6h");
    expect(written()).not.toHaveProperty("rollup");
    choose(renderer, "Rollup", "1h");
    pick(renderer, "Start Time", "2026-12-07T08:00Z");
    settle();
    expect(displays(renderer)[1]).toBe("Rollup: 3h");
    expect(written()).not.toHaveProperty("rollup");
    choose(renderer, "Rollup", "1h");
    expect(captions(renderer, "Reverts")).toEqual(["Total in the final 1h"]);
  });

  test("the page opens on what its URL says", () => {
    const renderer = render({ timeRange: "30", percentile: "p90" });
    expect(displays(renderer)).toEqual([
      "Time Range: Last Month",
      "Rollup: 12h",
      "Percentile: p90",
    ]);
    expect(rangeAsked()).toEqual(["2026-11-11T08:00:00.000", STOP_7D]);
    expect(startsAsked()).toEqual(["2026-11-11T08:00:00.000"]);
    expect(
      reading(renderer, "Commits on main", "Commits on main").props[
        "aria-label"
      ]
    ).toContain("Last 12h");
    expect(captions(renderer, "Reverts")).toEqual(["Total in the last 12h"]);
    expect(titles(parts(renderer))).toContain("PR landing timep90");
    expect(titles(parts(renderer))).not.toContain("PR landing timeavg");
    expect(mockReplace).not.toHaveBeenCalled();
    act(() => renderer.unmount());

    mockAsked = [];
    const year = render({ timeRange: "ytd" });
    expect(displays(year)).toEqual([
      "Time Range: Year to Date",
      "Rollup: 7d",
      "Percentile: avg",
    ]);
    expect(asked("main_commit_status_historical").at(-1)!.params).toEqual({
      startTime: "2026-01-01T00:00:00.000",
      stopTime: "2026-12-12T00:00:00.000",
      granularity: "day",
      workflowNames: ["lint", "pull", "trunk", "docs-build"],
    });
    expect(
      reading(year, "Commits on main", "Commits on main").props["aria-label"]
    ).toContain("Last 7d");
    expect(captions(year, "Reverts")).toEqual(["Total in the last 7d"]);
    act(() => year.unmount());

    mockAsked = [];
    const odd = render({ timeRange: "180", percentile: "0.9" });
    expect(displays(odd)).toEqual([
      "Time Range: Last 7 Days",
      "Rollup: 6h",
      "Percentile: avg",
    ]);
    expect(rangeAsked()).toEqual([START_7D, STOP_7D]);
    expect(mockReplace).not.toHaveBeenCalled();
    act(() => odd.unmount());

    // Custom range link opens with pickers, and asks for the whole hours
    // its two times fall in.
    mockAsked = [];
    const custom = render({
      startTime: "2026-12-05T20:30Z",
      stopTime: "2026-12-09T20:30Z",
    });
    expect(displays(custom)[0]).toBe("Time Range: Custom");
    expect(held(custom)).toEqual([
      "2026-12-05T20:30:00.000Z",
      "2026-12-09T20:30:00.000Z",
    ]);
    expect(rangeAsked()).toEqual([
      "2026-12-05T20:00:00.000",
      "2026-12-09T21:00:00.000",
    ]);
    expect(startsAsked()).toEqual(["2026-12-05T20:00:00.000"]);
    expect(mockReplace).not.toHaveBeenCalled();
    expect(reading(custom, "Reverts").props["aria-label"]).toContain(
      "Full 4d 1h"
    );
    expect(captions(custom, "Reverts")).toEqual(["Total in the final 6h"]);
    expect(reading(custom, "Reverts").props["aria-label"]).toContain(
      "Final 6h"
    );
    expect(captions(custom, "Disabled tests")).toEqual([
      "As of the last update",
    ]);
    act(() => custom.unmount());

    // A stop on the hour is that hour.
    mockAsked = [];
    const whole = render({
      startTime: "2026-12-05T20:00Z",
      stopTime: "2026-12-09T20:00Z",
    });
    expect(rangeAsked()).toEqual([
      "2026-12-05T20:00:00.000",
      "2026-12-09T20:00:00.000",
    ]);
    act(() => whole.unmount());

    mockAsked = [];
    render({
      startTime: "2026-12-10T08:00Z",
      stopTime: "2026-12-20T08:00Z",
    });
    expect(rangeAsked()).toEqual(["2026-12-10T08:00:00.000", STOP_7D]);
  });

  test("a range set by hand is in the URL by its two times, once its pickers are still", async () => {
    const renderer = render({ percentile: "p99" });
    choose(renderer, "Time Range", "-1");
    expect(written()).toEqual({
      percentile: "p99",
      startTime: "2026-12-04T08:00Z",
      stopTime: "2026-12-11T07:30Z",
    });
    const before = writes();
    mockAsked = [];
    pick(renderer, "Start Time", "2026-12-05T20:30:00Z");
    pick(renderer, "Start Time", "2026-12-06T20:30:00Z");
    expect(held(renderer)[0]).toBe("2026-12-06T20:30:00.000Z");
    expect(writes()).toBe(before);
    expect(mockAsked.filter((question) => ofRange(question.params))).toEqual(
      []
    );
    settle();
    expect(written()).toEqual({
      percentile: "p99",
      startTime: "2026-12-06T20:30Z",
      stopTime: "2026-12-11T07:30Z",
    });
    expect(startsAsked()).toEqual(["2026-12-06T20:00:00.000"]);
    expect(writes()).toBe(before + 1);
    settle();
    expect(writes()).toBe(before + 1);
    expect(held(renderer)).toEqual([
      "2026-12-06T20:30:00.000Z",
      "2026-12-11T07:30:00.000Z",
    ]);

    // Choosing a preset while a picker edit waits must cancel the pending write
    // even before the router finishes the preset navigation.
    pick(renderer, "Start Time", "2026-12-07T08:00:00Z");
    mockHeld = [];
    choose(renderer, "Time Range", "14");
    expect(written()).toEqual({ percentile: "p99", timeRange: "14" });
    const afterPreset = writes();
    settle();
    expect(writes()).toBe(afterPreset);
    await act(async () => {
      for (const land of mockHeld!.splice(0)) land();
    });
    expect(displays(renderer)[0]).toBe("Time Range: Last 14 Days");
    expect(held(renderer)).toEqual([]);
  });

  test("the page follows its URL: a link to the bare page is the page as it opens", () => {
    const renderer = render({ timeRange: "90", percentile: "p99" });
    expect(displays(renderer)).toEqual([
      "Time Range: Last Quarter",
      "Rollup: 1d",
      "Percentile: p99",
    ]);
    act(() => mockNavigate({}));
    expect(displays(renderer)).toEqual([
      "Time Range: Last 7 Days",
      "Rollup: 6h",
      "Percentile: avg",
    ]);
    expect(rangeAsked()).toEqual([START_7D, STOP_7D]);
    expect(titles(parts(renderer))).toContain("PR landing timeavg");
    expect(mockReplace).not.toHaveBeenCalled();

    // External navigation cancels any unsettled picker draft.
    choose(renderer, "Time Range", "-1");
    pick(renderer, "Start Time", "2026-12-05T20:30:00Z");
    const before = writes();
    act(() => mockNavigate({ timeRange: "3" }));
    settle();
    expect(writes()).toBe(before);
    expect(displays(renderer)[0]).toBe("Time Range: Last 3 Days");
    expect(held(renderer)).toEqual([]);

    // Same when navigating directly to another custom range link.
    act(() =>
      mockNavigate({
        startTime: "2026-12-05T20:30Z",
        stopTime: "2026-12-09T20:00Z",
      })
    );
    pick(renderer, "Start Time", "2026-12-06T20:30:00Z");
    const beforeCustom = writes();
    const link = {
      startTime: "2026-12-01T08:00Z",
      stopTime: "2026-12-03T08:00Z",
    };
    act(() => mockNavigate(link));
    expect(held(renderer)).toEqual([
      "2026-12-01T08:00:00.000Z",
      "2026-12-03T08:00:00.000Z",
    ]);
    settle();
    expect(writes()).toBe(beforeCustom);
    expect(mockRoute.query).toEqual(link);
    expect(rangeAsked()).toEqual([
      "2026-12-01T08:00:00.000",
      "2026-12-03T08:00:00.000",
    ]);
  });

  test("nothing is asked, and no choice offered, until the router knows the URL", () => {
    const renderer = render({}, false);
    expect(mockAsked).toEqual([]);
    expect(displays(renderer)).toEqual([]);
    expect(titles(parts(renderer))).toEqual([]);
    act(() => mockNavigate({ timeRange: "30", percentile: "p50" }));
    expect(displays(renderer)).toEqual([
      "Time Range: Last Month",
      "Rollup: 12h",
      "Percentile: p50",
    ]);
    expect(startsAsked()).toEqual(["2026-11-11T08:00:00.000"]);
    expect(titles(parts(renderer))).toContain("PR landing timep50");
    expect(mockReplace).not.toHaveBeenCalled();
  });

  test("the newest count of disabled tests is of now, whatever the range", () => {
    const renderer = render();
    const disabledAsked = () =>
      [
        ...new Set(
          asked("disabled_test_historical").map((question) =>
            JSON.stringify([
              question.params.startTime,
              question.params.stopTime,
            ])
          )
        ),
      ]
        .sort()
        .map((question) => JSON.parse(question));
    expect(disabledAsked()).toEqual([[DISABLED_START_7D, STOP_7D]]);
    expect(readingLines(reading(renderer, "Disabled tests"))).toEqual(["301"]);

    // A historical range cannot carry today's count, so a second recent window is fetched.
    choose(renderer, "Time Range", "-1");
    settle();
    mockAsked = [];
    pick(renderer, "Stop Time", "2026-12-09T08:00:00Z");
    settle();
    expect(disabledAsked()).toEqual([
      [DISABLED_START_7D, "2026-12-09T08:00:00.000"],
      ["2026-12-06T00:00:00.000", "2026-12-11T00:00:00.000"],
    ]);
    expect(readingLines(reading(renderer, "Disabled tests"))).toEqual(["301"]);
  });
});
