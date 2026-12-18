import {
  commitFates,
  commitRed,
  disabledTests,
  disabledTestsStart,
  forceMerges,
  jobFigures,
  landingTime,
  lfRollover,
  logCaptures,
  mainPushes,
  mergeRetry,
  newestDisabledCount,
  newestDisabledWindow,
  queueGrid,
  strictLag,
  ttrsEvents,
  ttrsFigure,
  workflowLoad,
  workflowTts,
} from "lib/ciMetrics/data";
import { valueText } from "lib/ciMetrics/format";
import { DAY, HOUR, queryTime, rangeBetween } from "lib/ciMetrics/range";

// Two days in 3-hour buckets (16 buckets), ending 2026-12-11T12:00Z.
const STOP = Date.UTC(2026, 11, 11, 12) / 1000;
const START = STOP - 2 * DAY;
const range = rangeBetween(START, STOP, STOP + 30 * 60);
// The same two days read half an hour before they end: the last bucket is in
// progress.
const READ = STOP - 30 * 60;
const openRange = rangeBetween(START, STOP, READ);
const isoAt = (seconds: number) => `${queryTime(seconds).slice(0, 19)}Z`;
const at = (hours: number) => isoAt(START + hours * HOUR);

const statFields = (
  bucket: string | null,
  avg: number,
  [p50, p90, p95, p99, p100]: number[]
) => ({
  whole_range: bucket === null ? 1 : 0,
  bucket: bucket ?? "1970-01-01T00:00:00Z",
  avg,
  p50,
  p90,
  p95,
  p99,
  p100,
});

describe("query rows as the page's charts", () => {
  test("a pull request's landing time is read at the page's Percentile", () => {
    const landing = (
      bucket: string | null,
      prs: number,
      avg: number,
      quantiles: number[]
    ) => ({ prs, ...statFields(bucket, avg, quantiles) });
    const rows = [
      landing(null, 9, 8.326, [2.85, 21.7, 46.85, 97, 150.45]),
      landing(at(0), 2, 1.5, [1, 2, 2, 2, 2]),
      landing(at(3), 4, 6.25, [3, 12, 12, 12, 12]),
      landing(at(45), 3, 20, [5, 50, 50, 50, 50]),
    ];
    const median = landingTime(rows, range, "p50");
    expect(median.figure).toBe(2.85);
    expect(median.of).toBe(9);
    expect(median.values.slice(0, 3)).toEqual([1, 3, null]);
    expect(median.values[15]).toBe(5);
    expect(median.counts.slice(0, 3)).toEqual([2, 4, 0]);
    expect(median.counts[15]).toBe(3);

    const p90 = landingTime(rows, range, "p90");
    expect(p90.figure).toBe(21.7);
    expect(p90.values.slice(0, 2)).toEqual([2, 12]);
    expect(landingTime(rows, range, "p100").figure).toBe(150.45);
    const mean = landingTime(rows, range, "avg");
    expect(mean.figure).toBe(8.326);
    expect(mean.values.slice(0, 2)).toEqual([1.5, 6.25]);

    // Sub-minute means stay unrounded so they format as seconds rather than 0.
    const quick = landingTime(
      [landing(null, 3, 15 / 3600, [0, 0, 0, 0, 0])],
      range,
      "avg"
    );
    expect(quick.figure).toBe(15 / 3600);
    expect(valueText(quick.figure, "h")).toBe("15.0s");

    // Short first bucket counted back before range.start maps to index 0;
    // out-of-range buckets are dropped.
    const early = rangeBetween(START + HOUR, STOP, STOP + 30 * 60);
    expect(early.n).toBe(16);
    const shifted = landingTime(
      [
        landing(null, 2, 4, [4, 4, 4, 4, 4]),
        landing(at(0), 2, 4, [4, 4, 4, 4, 4]),
        landing(at(-3), 1, 9, [9, 9, 9, 9, 9]),
        landing(at(48), 1, 9, [9, 9, 9, 9, 9]),
      ],
      early,
      "p50"
    );
    expect(shifted.values[0]).toBe(4);
    expect(shifted.values.filter((value) => value !== null)).toEqual([4]);

    // An empty range still emits a whole_range row with prs=0 and 0 quantiles.
    for (const stat of ["avg", "p50", "p100"] as const) {
      const none = landingTime(
        [{ ...landing(null, 0, 0, [0, 0, 0, 0, 0]), avg: null }],
        range,
        stat
      );
      expect(none.figure).toBeNull();
      expect(none.of).toBe(0);
      expect(none.values.every((value) => value === null)).toBe(true);
    }
    expect(landingTime([], range, "p50").figure).toBeNull();
  });

  test("hourly rows add up into the chart's buckets", () => {
    const fate = (
      hours: number,
      red: number,
      flaky: number,
      pending: number,
      green: number
    ) => ({
      granularity_bucket: at(hours),
      red,
      flaky,
      pending,
      green,
      total: red + flaky + pending + green,
    });
    const fates = commitFates(
      [
        fate(0, 1, 0, 0, 2),
        fate(2, 0, 1, 0, 1),
        fate(3, 2, 0, 0, 0),
        fate(47, 0, 0, 4, 1),
        fate(48, 9, 9, 9, 9), // outside range
      ],
      range
    );
    expect(fates.series.red.slice(0, 2)).toEqual([1, 2]);
    expect(fates.series.green.slice(0, 2)).toEqual([3, 0]);
    expect(fates.series.pending[15]).toBe(4);
    expect(fates.total).toEqual({
      green: 4,
      flaky: 1,
      red: 3,
      pending: 4,
      all: 12,
    });
  });

  test("% commits red: broken trunk and flaky, by the tiles' rule", () => {
    const { red, flaky } = commitRed(
      [
        {
          granularity_bucket: at(0),
          commits: 4,
          broken_trunk_red: 1,
          any_red: 2,
        },
        {
          granularity_bucket: at(1),
          commits: 6,
          broken_trunk_red: 2,
          any_red: 2,
        },
        {
          granularity_bucket: at(9),
          commits: 10,
          broken_trunk_red: 0,
          any_red: 5,
        },
      ],
      range
    );
    // 3/20 broke trunk (last attempt); (9 - 3)/20 = 30% were flaky only.
    expect(red.figure).toBeCloseTo(15);
    expect(red.hits).toBe(3);
    expect(red.of).toBe(20);
    expect(flaky.figure).toBeCloseTo(30);
    expect(red.values[0]).toBeCloseTo(30);
    expect(red.counts[0]).toBe(10);
    expect(flaky.values[3]).toBeCloseTo(50);
    expect(red.values[1]).toBeNull();
    expect(commitRed([], range).red.figure).toBeNull();
  });

  test("force merges, the retry rate and the rollover: a share of each bucket's and of the range's", () => {
    const merges = forceMerges(
      [
        {
          granularity_bucket: at(0),
          total: 10,
          with_failures_cnt: 1,
          impatience_cnt: 2,
        },
        {
          granularity_bucket: at(30),
          total: 30,
          with_failures_cnt: 3,
          impatience_cnt: 0,
        },
      ],
      range
    );
    expect(merges.failures.figure).toBeCloseTo(10);
    expect(merges.impatience.figure).toBeCloseTo(5);
    expect(merges.impatience.values[10]).toBe(0);

    const retry = mergeRetry(
      [
        { granularity_bucket: at(0), prs: 3, retried: 1 },
        { granularity_bucket: at(2), prs: 5, retried: 3 },
        { granularity_bucket: at(30), prs: 12, retried: 3 },
        { granularity_bucket: at(48), prs: 9, retried: 9 }, // outside range
      ],
      range
    );
    expect(retry.figure).toBeCloseTo(35);
    expect(retry.hits).toBe(7);
    expect(retry.of).toBe(20);
    expect(retry.values[0]).toBeCloseTo(50);
    expect(retry.hitsByBucket[0]).toBe(4);
    expect(retry.counts[0]).toBe(8);
    expect(retry.values[10]).toBeCloseTo(25);
    expect(retry.values[1]).toBeNull();
    expect(mergeRetry([], range).figure).toBeNull();

    const lf = lfRollover(
      [{ granularity_bucket: at(0), lf_jobs: 3, jobs: 12 }],
      range
    );
    expect(lf.figure).toBe(25);
  });

  test("pushes to main: commits, reverts and the longest time without a push", () => {
    const push = (hours: number, values: object = {}) => ({
      granularity_bucket: at(Math.floor(hours)),
      before_range: 0,
      commits: 1,
      reverts: 0,
      pushes: 1,
      first_push: at(hours),
      last_push: at(hours),
      longest_gap_s: 0,
      ...values,
    });
    const pushes = mainPushes(
      [
        push(-1, { before_range: 1, commits: 0, pushes: 1 }),
        push(2, {
          commits: 5,
          reverts: 1,
          pushes: 2,
          last_push: at(2.5),
          longest_gap_s: 1800,
        }),
        push(10),
      ],
      range
    );
    expect(pushes.totalCommits).toBe(6);
    expect(pushes.totalReverts).toBe(1);
    expect(pushes.totalPushes).toBe(3);
    expect(pushes.commits.slice(0, 4)).toEqual([5, 0, 0, 1]);
    // Bucket 0 [0,3): -1h -> 2h = 3h. Bucket 1 [3,6): 2.5h -> 6h = 3.5h.
    // Bucket 3 [9,12): 2.5h -> 10h = 7.5h. Bucket 15 [45,48): 10h -> 48h = 38h.
    expect(pushes.longestWait[0]).toBe(3 * HOUR);
    expect(pushes.longestWait[1]).toBe(3.5 * HOUR);
    expect(pushes.longestWait[2]).toBe(6.5 * HOUR);
    expect(pushes.longestWait[3]).toBe(7.5 * HOUR);
    expect(pushes.longestWait[15]).toBe(38 * HOUR);
    expect(mainPushes([push(10)], range).longestWait.slice(0, 4)).toEqual([
      null,
      null,
      null,
      2 * HOUR,
    ]);

    // A wait still running in the bucket in progress runs to the reading
    // (47.5h), not to the bucket's end (48h): 44h -> 47.5h.
    expect(openRange.open).toBe(1);
    expect(mainPushes([push(44)], openRange, READ).longestWait[15]).toBe(
      3.5 * HOUR
    );
    // A bucket that is over is measured to its end, whenever it is read.
    expect(mainPushes([push(44)], openRange, READ).longestWait[14]).toBe(HOUR);
    expect(mainPushes([push(44)], range, READ).longestWait[15]).toBe(4 * HOUR);
    // A reading clock behind the bucket's push: no wait, not a negative one.
    expect(
      mainPushes([push(47)], openRange, START + 46 * HOUR).longestWait[15]
    ).toBe(0);
  });

  test("viable/strict lag converts the selected statistic from seconds to hours", () => {
    // Seconds, as the query says them; the chart is in hours.
    const read = (
      bucket: string | null,
      readings: number,
      avg: number,
      quantiles: number[]
    ) => ({ readings, ...statFields(bucket, avg, quantiles) });
    const rows = [
      read(null, 54, 7200, [5400, 10800, 12600, 14400, 16200]),
      read(at(0), 18, 5400, [3600, 7200, 7200, 9000, 9000]),
      read(at(3), 18, 9000, [7200, 14400, 14400, 16200, 16200]),
      read(at(45), 18, 7200, [5400, 10800, 10800, 12600, 12600]),
    ];
    const mean = strictLag(rows, range, "avg");
    expect(mean.figure).toBe(2);
    expect(mean.values.slice(0, 3)).toEqual([1.5, 2.5, null]);
    expect(mean.values[15]).toBe(2);
    expect(mean.counts.slice(0, 3)).toEqual([18, 18, 0]);
    expect(mean.of).toBe(54);

    const p90 = strictLag(rows, range, "p90");
    expect(p90.figure).toBe(3);
    expect(p90.values.slice(0, 2)).toEqual([2, 4]);
    const most = strictLag(rows, range, "p100");
    expect(most.figure).toBe(4.5);
    expect(most.values.slice(0, 2)).toEqual([2.5, 4.5]);

    // Buckets outside the range are dropped.
    const outside = strictLag(
      [
        read(at(-3), 18, 3600, [3600, 3600, 3600, 3600, 3600]),
        read(at(48), 18, 3600, [3600, 3600, 3600, 3600, 3600]),
      ],
      range,
      "p50"
    );
    expect(outside.values.every((value) => value === null)).toBe(true);

    // A range with no reading still has its whole_range row, of nothing.
    for (const stat of ["avg", "p50", "p100"] as const) {
      const none = strictLag(
        [{ ...read(null, 0, 0, [0, 0, 0, 0, 0]), avg: null }],
        range,
        stat
      );
      expect(none.figure).toBeNull();
      expect(none.of).toBe(0);
      expect(none.values.every((value) => value === null)).toBe(true);
    }
    expect(strictLag([], range, "avg").figure).toBeNull();
  });

  const DISABLED_ROWS = [
    { day: "2026-12-08", count: 200, new: 0, deleted: 0 },
    { day: "2026-12-09", count: 204, new: 6, deleted: 2 },
    { day: "2026-12-10", count: 210, new: 7, deleted: 1 },
    { day: "2026-12-11", count: 203, new: 1, deleted: 8 },
  ];

  test("# disabled tests: a count a day, held until the next", () => {
    expect(queryTime(disabledTestsStart(range))).toBe(
      "2026-12-08T00:00:00.000"
    );
    const disabled = disabledTests(DISABLED_ROWS, range);
    expect(disabled.values.slice(0, 5)).toEqual([204, 204, 204, 204, 210]);
    expect(disabled.values[15]).toBe(203);
    // Range starts at noon on Dec 9, so Dec 9's daily changes are excluded.
    expect(disabled.added).toBe(8);
    expect(disabled.removed).toBe(9);
    expect(disabled.days.map((day) => day.day)).toEqual([
      "2026-12-10",
      "2026-12-11",
    ]);
    expect(disabled.addedAt).toEqual([
      ...Array(4).fill(null),
      ...Array(8).fill(7),
      ...Array(4).fill(1),
    ]);
    expect(disabledTests([], range).values.every((x) => x === null)).toBe(true);

    // Starting on UTC midnight includes that first day's changes.
    const midnight = Date.UTC(2026, 11, 9) / 1000;
    const two = disabledTests(
      DISABLED_ROWS,
      rangeBetween(midnight, midnight + 2 * DAY)
    );
    expect(two.days.map((day) => day.day)).toEqual([
      "2026-12-09",
      "2026-12-10",
    ]);
    expect([two.added, two.removed]).toEqual([13, 3]);
    const one = disabledTests(
      DISABLED_ROWS,
      rangeBetween(midnight + DAY, midnight + 2 * DAY)
    );
    expect(one.days.map((day) => day.day)).toEqual(["2026-12-10"]);
    expect([one.added, one.removed]).toEqual([7, 1]);
    expect(one.addedAt.every((added) => added === 7)).toBe(true);
  });

  test("# disabled tests: a bucket of a week says its seven days' new tests", () => {
    const stop = Date.UTC(2026, 11, 11) / 1000;
    const half = rangeBetween(stop - 180 * DAY, stop);
    expect([half.step, half.n]).toEqual([7 * DAY, 26]);
    const rows = Array.from({ length: 9 }, (_, k) => ({
      day: `2026-12-${String(3 + k).padStart(2, "0")}`,
      count: 200 + k,
      new: k + 1,
      deleted: 0,
    }));
    const disabled = disabledTests(rows, half);
    // Bucket 25 covers Dec 4–10 (2 + ... + 8 = 35); Dec 3 is in bucket 24.
    expect(disabled.addedAt[25]).toBe(35);
    expect(disabled.addedAt[24]).toBe(1);
    expect(disabled.addedAt[23]).toBeNull();
    expect(disabled.added).toBe(36);
    expect(disabled.values[25]).toBe(207);
  });

  test("# disabled tests: the figure is the newest day's count", () => {
    expect(
      newestDisabledCount([
        { day: "2026-12-10", count: 210, new: 7, deleted: 1 },
        { day: "2026-12-11", count: 203, new: 1, deleted: 8 },
        { day: "2026-12-09", count: 204, new: 6, deleted: 2 },
      ])
    ).toBe(203);
    expect(newestDisabledCount([])).toBeNull();
    const window = newestDisabledWindow(Date.UTC(2026, 11, 11, 8, 30) / 1000);
    expect(queryTime(window.start)).toBe("2026-12-06T00:00:00.000");
    expect(queryTime(window.stop)).toBe("2026-12-11T00:00:00.000");
  });

  test("Time to Red Signal: the query's own percentile, rounded as it rounds", () => {
    const ttrs = ttrsEvents(
      [
        { start_time: at(1), ttrs_mins: 10.2 },
        { start_time: at(4), ttrs_mins: 16.5 },
        { start_time: at(47.5), ttrs_mins: 33.5 },
        // Pre-range event still counts in figure (as in ttrs_percentiles), not dots.
        { start_time: at(-2), ttrs_mins: 21 },
      ],
      range
    );
    expect(ttrs.count).toBe(4);
    expect(ttrs.events.map((event) => event.bucket)).toEqual([0, 1, 15]);
    expect(ttrs.events[0].x).toBeCloseTo(1 / 48);
    // floor(0.5 * 4) = 2 -> 21; 33.5 rounds half-to-even -> 34; mean 20.3 -> 20.
    expect(ttrs.figure("p50")).toBe(21);
    expect(ttrs.figure("p100")).toBe(34);
    expect(ttrs.figure("avg")).toBe(20);
    expect(ttrsEvents([], range).figure("p50")).toBeNull();
  });

  test("Time to Red Signal uses only the last bucket for the headline", () => {
    const ttrs = ttrsEvents(
      [
        { start_time: at(44), ttrs_mins: 80 },
        { start_time: at(45), ttrs_mins: 19 },
        { start_time: at(46), ttrs_mins: 14 },
      ],
      range
    );
    const latest = ttrs.byBucket[range.n - 1];
    expect(latest).toEqual([14, 19]);
    expect(ttrsFigure(latest, "avg")).toBe(16);
    expect(ttrsFigure(latest, "p90")).toBe(19);
    expect(ttrs.figure("p90")).toBe(80);
    expect(ttrsFigure(ttrs.byBucket[0], "avg")).toBeNull();
  });

  const ttsRow = (
    name: string,
    whole: number,
    bucket: string,
    runs: number,
    p50: number
  ) => ({
    name,
    runs,
    ...statFields(whole ? null : bucket, p50 + 1, [
      p50,
      p50 * 2,
      p50 * 2,
      p50 * 2,
      p50 * 3,
    ]),
  });

  test("TTS: a workflow's statistic over the range, and in each bucket with runs enough", () => {
    const rows = [
      ttsRow("pull", 1, at(0), 100, 3000),
      ttsRow("trunk", 1, at(0), 50, 12000),
      ttsRow("pull", 0, at(0), 10, 2800),
      ttsRow("trunk", 0, at(0), 5, 13000),
      ttsRow("pull", 0, at(3), 12, 3100),
      // <3 runs in a bucket: excluded from values, kept in counts.
      ttsRow("trunk", 0, at(3), 2, 50000),
      ttsRow("trunk", 0, at(6), 2, 50000),
      ttsRow("pull", 0, at(6), 1, 100),
    ];
    const trunk = workflowTts(rows, range, "trunk", "p50");
    expect(trunk.figure).toBe(12000);
    expect(trunk.of).toBe(50);
    expect(trunk.values.slice(0, 4)).toEqual([13000, null, null, null]);
    expect(trunk.counts.slice(0, 4)).toEqual([5, 2, 2, 0]);
    const pull = workflowTts(rows, range, "pull", "p90");
    expect(pull.figure).toBe(6000);
    expect(pull.of).toBe(100);
    expect(pull.values.slice(0, 4)).toEqual([5600, 6200, null, null]);
    expect(pull.counts.slice(0, 3)).toEqual([10, 12, 1]);
    expect(workflowTts(rows, range, "pull", "avg").figure).toBe(3001);
    const none = workflowTts(rows, range, "docs-build", "p50");
    expect([none.figure, none.of]).toEqual([null, 0]);
    expect(none.values.every((value) => value === null)).toBe(true);

    // Whole-range figure has no minimum-run cutoff.
    const thin = workflowTts(
      [ttsRow("trunk", 1, at(0), 2, 99999)],
      range,
      "trunk",
      "p50"
    );
    expect([thin.figure, thin.of]).toEqual([99999, 2]);
    expect(workflowTts([], range, "pull", "p50").figure).toBeNull();

    // Short first bucket counted back from stop before range.start maps to index 0.
    const stop = Date.UTC(2026, 11, 12) / 1000;
    const half = rangeBetween(stop - 180 * DAY, stop);
    const first = stop - 26 * 7 * DAY;
    const tts = workflowTts(
      [
        ttsRow("pull", 1, isoAt(0), 30, 3000),
        ttsRow("pull", 0, isoAt(first), 10, 2000),
        ttsRow("pull", 0, isoAt(first + 7 * DAY), 20, 4000),
      ],
      half,
      "pull",
      "p50"
    );
    expect(tts.values.slice(0, 3)).toEqual([2000, 4000, null]);
    expect(tts.counts.slice(0, 3)).toEqual([10, 20, 0]);
  });

  test("TTS: a name written two ways is two workflows to the queries, and the figure the larger", () => {
    // Larger spelling placed first to verify max (not last-row-wins).
    const rows = [
      ttsRow("Pull", 1, at(0), 4, 9000),
      ttsRow("pull", 1, at(0), 100, 3000),
      ttsRow("Pull", 0, at(0), 4, 9100),
      ttsRow("pull", 0, at(0), 10, 2800),
      ttsRow("Pull", 0, at(3), 2, 9100),
      ttsRow("pull", 0, at(3), 2, 100),
    ];
    const pull = workflowTts(rows, range, "pull", "p50");
    expect([pull.figure, pull.of]).toEqual([9000, 104]);
    expect(pull.values.slice(0, 2)).toEqual([9100, null]);
    expect(pull.counts.slice(0, 2)).toEqual([4, 2]);
  });

  test("workflow load: job hours by workflow, the largest first", () => {
    const load = workflowLoad(
      [
        { bucket: at(0), name: "trunk", seconds: 3 * HOUR },
        { bucket: at(0), name: "pull", seconds: 10 * HOUR },
        { bucket: at(3), name: "pull", seconds: 5 * HOUR },
        { bucket: at(3), name: "inductor", seconds: 7.5 * HOUR },
        { bucket: at(48), name: "pull", seconds: 99 * HOUR }, // outside range
      ],
      range
    );
    expect(load.workflows.map((flow) => [flow.name, flow.total])).toEqual([
      ["pull", 15],
      ["inductor", 7.5],
      ["trunk", 3],
    ]);
    expect(load.workflows[0].series.slice(0, 2)).toEqual([10, 5]);
    expect(load.total).toBe(25.5);
  });

  test("the queue grid: waiting now first, then by the latest long wait", () => {
    // A machine type's 3-hour bucket: the longest wait, in hours, of the jobs
    // a runner took, of those that ended without one, and of those still
    // waiting when it ended.
    const cell = (
      bucket: number,
      machine_type: string,
      [started = 0, neverStarted = 0, queued = 0]: number[]
    ) => ({
      bucket: at(bucket * 3),
      machine_type,
      started: started > 0 ? 2 : 0,
      started_s: started * 3600,
      started_repo: started > 0 ? "pytorch/pytorch" : "",
      never_started: neverStarted > 0 ? 1 : 0,
      never_started_s: neverStarted * 3600,
      never_started_repo: neverStarted > 0 ? "pytorch/pytorch" : "",
      queued: queued > 0 ? 1 : 0,
      queued_s: queued * 3600,
      queued_repo: queued > 0 ? "pytorch/pytorch" : "",
    });
    const rows = [
      cell(0, "old", [6]),
      cell(1, "old", [2]),
      cell(15, "got one now", [5]),
      cell(15, "waiting now", [0.5, 0, 1.25]),
      cell(15, "waiting briefly", [0, 0, 0.5]),
      cell(3, "waiting briefly", [3]),
      cell(10, "calm", [0.4]),
      // Three minutes is no queue: this type is in neither count.
      cell(10, "brief", [0.05]),
      // A cell is its longest group, whichever that is: jobs got a runner at
      // once here while one waited a day and ended without one.
      cell(11, "passed over", [0.01, 0, 18]),
      cell(12, "passed over", [0.01, 24]),
    ];
    const grid = queueGrid(rows, range);
    expect(grid.rows.map((row) => row.name)).toEqual([
      "got one now",
      "waiting now",
      "passed over",
      "waiting briefly",
      "old",
    ]);
    expect(grid.calm).toBe(1);
    const old = grid.rows[4];
    expect(old.hours.slice(0, 3)).toEqual([6, 2, 0]);
    // A cell keeps the row behind it, for its readout.
    expect(old.cells.slice(0, 3)).toEqual([rows[0], rows[1], null]);
    const passed = grid.rows[2];
    expect([passed.hours[11], passed.hours[12]]).toEqual([18, 24]);

    // Rows of a bucket the range does not hold are left out, and a type that
    // only they name is no row.
    const outside = queueGrid(
      [
        ...rows,
        { ...cell(0, "earlier", [9]), bucket: isoAt(START - 3 * HOUR) },
        { ...cell(0, "old", [9]), bucket: isoAt(STOP) },
      ],
      range
    );
    expect(outside.rows.map((row) => row.name)).toEqual(
      grid.rows.map((row) => row.name)
    );
    expect(outside.rows[4].hours.slice(0, 3)).toEqual([6, 2, 0]);

    // The same rows in a range read before it ends: the last bucket is the
    // present, and a type whose jobs have been queued an hour or more by now
    // leads one whose longer wait is over. Half an hour so far promotes
    // nothing.
    const open = queueGrid(rows, openRange);
    expect(open.rows.map((row) => [row.name, row.hours[15]])).toEqual([
      ["waiting now", 1.25],
      ["got one now", 5],
      ["passed over", 0],
      ["waiting briefly", 0.5],
      ["old", 0],
    ]);

    // Rows whose latest long wait is the same bucket: the longer wait in
    // that bucket leads, whatever shorter waits came after it; and with
    // nothing else to tell them apart, the name does.
    const tied = queueGrid(
      [
        cell(5, "b", [2]),
        cell(5, "a", [2]),
        cell(5, "c", [4]),
        cell(9, "a", [0.01]),
        cell(12, "b", [0.9]),
      ],
      range
    );
    expect(tied.rows.map((row) => row.name)).toEqual(["c", "a", "b"]);
    expect(tied.calm).toBe(0);
  });

  test("job charts: all branches beside pushes to main, in the first's order", () => {
    const jobs = jobFigures(
      [
        { name: "pull / build", count: 10, tts_sec: 100 },
        { name: "pull / test", count: 4, tts_sec: 50 },
      ],
      [{ name: "pull / build", count: 3, tts_sec: 120 }],
      "tts_sec"
    );
    expect(jobs).toEqual([
      { name: "pull / build", all: 100, allRuns: 10, main: 120, mainRuns: 3 },
      { name: "pull / test", all: 50, allRuns: 4, main: null, mainRuns: 0 },
    ]);
  });

  test("failure classifications: each one's series, and all together", () => {
    const start = (bucket: number) => START + bucket * 3 * HOUR;
    const captures = logCaptures(
      [
        {
          num: 5,
          example: "line",
          captures: ["a", "b"],
          buckets: [
            [start(0), 2],
            [start(15), 3],
          ],
        },
        { num: 1, example: "", captures: [], buckets: [[start(15), 1]] },
      ],
      range
    );
    expect(captures.total).toBe(6);
    expect(captures.rows[0].series[0]).toBe(2);
    expect(captures.rows[0].series[15]).toBe(3);
    expect(captures.series[15]).toBe(4);
    expect(captures.rows[1].captures).toEqual([]);
  });
});
