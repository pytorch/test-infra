import {
  bucketIndex,
  bucketSeconds,
  bucketSpan,
  bucketStarting,
  DAY,
  HOUR,
  moveSpanEnd,
  parseQueryTime,
  queryTime,
  rangeBetween,
  rangeFraction,
  rangeOfLastDays,
  rangeOfYearToDate,
  rangeOrigin,
  rangeParams,
  rollupSteps,
  yearStart,
} from "lib/ciMetrics/range";

const NOW = Date.UTC(2026, 11, 11, 12, 53, 20) / 1000;
const NOON = Date.UTC(2026, 11, 11, 12) / 1000;

describe("the /metrics page's ranges", () => {
  test("a bucket by the range's length", () => {
    const expected: [number, number][] = [
      [1, HOUR],
      [3, 3 * HOUR],
      [7, 6 * HOUR],
      [14, 12 * HOUR],
      [30, 12 * HOUR],
      [90, DAY],
      [365, 7 * DAY],
    ];
    for (const [days, step] of expected) {
      expect(bucketSeconds(days)).toBe(step);
      expect(rangeOfLastDays(days, NOW).step).toBe(step);
    }
  });

  test("rollups keep the range endpoints and use whole query rows", () => {
    const week = rangeOfLastDays(7, NOW);
    const daily = rangeOfLastDays(7, NOW, DAY);
    expect(daily).toMatchObject({
      start: week.start,
      stop: week.stop,
      step: DAY,
      n: 7,
      open: 1,
      trendSteps: 2,
      trendWords: "2d",
    });
    expect(bucketSpan(daily, 6)).toEqual({
      from: week.stop - DAY,
      to: week.stop,
    });
    const year = rangeOfYearToDate(NOW, DAY);
    expect(rollupSteps(year)).toEqual([DAY, 7 * DAY]);
    expect(year.n).toBe(345);
    expect(rangeOfYearToDate(NOW, HOUR)).toEqual(rangeOfYearToDate(NOW));
    const short = rangeBetween(NOON - 5 * HOUR, NOON, NOW, DAY);
    expect(rollupSteps(short)).toEqual([HOUR, 3 * HOUR]);
    expect(short.step).toBe(HOUR);
  });

  test("manual rollups allow 400 buckets and always leave the automatic choice", () => {
    const hours = (n: number) => rangeBetween(NOON - n * HOUR, NOON, NOW, HOUR);
    expect(hours(400).n).toBe(400);
    expect(rollupSteps(hours(401))).not.toContain(HOUR);
    expect(hours(401).step).toBe(12 * HOUR);
    expect(rangeOfLastDays(14, NOW, HOUR).n).toBe(336);
    expect(rangeOfLastDays(365, NOW, DAY).n).toBe(365);
    const long = rangeOfLastDays(3000, NOW, DAY);
    expect(rollupSteps(long)).toEqual([7 * DAY]);
    expect(long.step).toBe(7 * DAY);
  });

  test("the last 7 days end with the hour in progress, in 6-hour buckets", () => {
    const range = rangeOfLastDays(7, NOW);
    expect(range.stop).toBe(NOON + HOUR);
    expect(range.start).toBe(NOON + HOUR - 7 * DAY);
    expect(range.granularity).toBe("hour");
    expect(range.step).toBe(6 * HOUR);
    expect(range.n).toBe(28);
    expect(range.open).toBe(1);
    expect(range.trendSteps).toBe(4);
    expect(range.trendWords).toBe("1d");
    expect(rangeParams(range)).toEqual({
      startTime: "2026-12-04T13:00:00.000",
      stopTime: "2026-12-11T13:00:00.000",
    });
    // The same range all through the hour, from its first second.
    expect(rangeOfLastDays(7, NOON)).toEqual(rangeOfLastDays(7, NOON + 1));
    expect(rangeOfLastDays(7, NOON).stop).toBe(NOON + HOUR);
    expect(rangeOfLastDays(7, NOON - 1).stop).toBe(NOON);

    const day = rangeOfLastDays(1, NOW);
    expect(day.n).toBe(24);
    expect(day.step).toBe(HOUR);
    expect(day.open).toBe(1);
    expect(day.trendSteps).toBe(6);
  });

  test("past a month a range is asked by the UTC day and ends with the day in progress", () => {
    const range = rangeOfLastDays(90, NOW);
    expect(range.granularity).toBe("day");
    expect(range.stop).toBe(Date.UTC(2026, 11, 12) / 1000);
    expect(range.step).toBe(DAY);
    expect(range.n).toBe(90);
    expect(range.open).toBe(1);
    const early = rangeOfLastDays(90, Date.UTC(2026, 11, 11, 2, 30) / 1000);
    expect(early).toEqual(range);
  });

  test("a year's first bucket is short: buckets end at the range's end", () => {
    const range = rangeOfLastDays(365, NOW);
    expect(range.step).toBe(7 * DAY);
    expect(range.n).toBe(53);
    expect(rangeOrigin(range)).toBe(range.stop - 53 * 7 * DAY);
    expect(rangeOrigin(range)).toBeLessThan(range.start);
    expect(bucketSpan(range, 0)).toEqual({
      from: range.start,
      to: rangeOrigin(range) + 7 * DAY,
    });
    expect(bucketSpan(range, 52).to).toBe(range.stop);
    expect(bucketIndex(range, range.start)).toBe(0);
    expect(bucketIndex(range, range.stop - 1)).toBe(52);
  });

  test("the year to date starts with the UTC year, and ends as any range does", () => {
    // Through Dec 11: 345 days (49 weeks + 2 days), so bucket 0 is Jan 1-2.
    const range = rangeOfYearToDate(NOW);
    expect(yearStart(NOW)).toBe(Date.UTC(2026, 0, 1) / 1000);
    expect(range.start).toBe(Date.UTC(2026, 0, 1) / 1000);
    expect(range.stop).toBe(Date.UTC(2026, 11, 12) / 1000);
    expect(range.days).toBe(345);
    expect(range.granularity).toBe("day");
    expect(rangeParams(range)).toEqual({
      startTime: "2026-01-01T00:00:00.000",
      stopTime: "2026-12-12T00:00:00.000",
    });
    expect(range.step).toBe(7 * DAY);
    expect(range.n).toBe(50);
    expect(range.open).toBe(1);
    expect(bucketSpan(range, 0)).toEqual({
      from: range.start,
      to: range.start + 2 * DAY,
    });
    expect(bucketSpan(range, 49).to).toBe(range.stop);
  });

  test("a young year is read to the hour, from its first hour on", () => {
    const range = rangeOfYearToDate(Date.UTC(2027, 0, 20, 8, 30) / 1000);
    expect(range.start).toBe(Date.UTC(2027, 0, 1) / 1000);
    expect(range.stop).toBe(Date.UTC(2027, 0, 20, 9) / 1000);
    expect(range.granularity).toBe("hour");
    expect(range.step).toBe(12 * HOUR);
    // From an hour's first second on, that hour is the one in progress.
    expect(rangeOfYearToDate(Date.UTC(2027, 0, 20, 8) / 1000)).toEqual(range);
    expect(
      rangeOfYearToDate(Date.UTC(2027, 1, 1, 8, 30) / 1000).granularity
    ).toBe("day");

    const first = rangeOfYearToDate(Date.UTC(2027, 0, 1, 5, 30) / 1000);
    expect(first.start).toBe(Date.UTC(2027, 0, 1) / 1000);
    expect(first.stop).toBe(Date.UTC(2027, 0, 1, 6) / 1000);
    expect(first.n).toBe(6);

    // The year's first hour is a range by itself, in progress.
    const none = rangeOfYearToDate(Date.UTC(2027, 0, 1, 0, 30) / 1000);
    expect(none.start).toBe(Date.UTC(2027, 0, 1) / 1000);
    expect(none.stop).toBe(Date.UTC(2027, 0, 1, 1) / 1000);
    expect(none.n).toBe(1);
    expect(none.open).toBe(1);
    expect(yearStart(Date.UTC(2026, 11, 31, 23, 59, 59) / 1000)).toBe(
      Date.UTC(2026, 0, 1) / 1000
    );
  });

  test("a bucket a query counted back from the stop may start before the range", () => {
    const range = rangeOfLastDays(365, NOW);
    const first = rangeOrigin(range);
    expect(first).toBeLessThan(range.start);
    expect(bucketStarting(range, first)).toBe(0);
    expect(bucketStarting(range, first + 7 * DAY)).toBe(1);
    expect(bucketStarting(range, range.stop - 7 * DAY)).toBe(52);
    expect(bucketStarting(range, range.stop)).toBe(-1);
    expect(bucketStarting(range, first - 7 * DAY)).toBe(-1);
    expect(bucketIndex(range, first)).toBe(-1);
  });

  test("a time falls in one bucket, or in none outside the range", () => {
    const range = rangeOfLastDays(7, NOW);
    expect(bucketIndex(range, range.start)).toBe(0);
    expect(bucketIndex(range, range.start + 6 * HOUR - 1)).toBe(0);
    expect(bucketIndex(range, range.start + 6 * HOUR)).toBe(1);
    expect(bucketIndex(range, range.stop - 1)).toBe(27);
    expect(bucketIndex(range, range.stop)).toBe(-1);
    expect(bucketIndex(range, range.start - 1)).toBe(-1);
    expect(rangeFraction(range, range.start)).toBe(0);
    expect(rangeFraction(range, range.stop)).toBe(1);
  });

  test("a range set by hand takes the whole hours its ends fall in and holds a bucket", () => {
    // A stop in the hour in progress runs through it, as the page's ranges do.
    const range = rangeBetween(NOON - 2 * DAY + 1234, NOON + 59, NOW);
    expect(range.start).toBe(NOON - 2 * DAY);
    expect(range.stop).toBe(NOON + HOUR);
    expect(range.step).toBe(3 * HOUR);
    expect(range.n).toBe(17);
    expect(range.open).toBe(1);
    // A stop on the hour is that hour; one past now is held to the hour in
    // progress.
    expect(rangeBetween(NOON - 2 * DAY, NOON, NOW).stop).toBe(NOON);
    expect(rangeBetween(NOON - 2 * DAY, NOON, NOW).open).toBe(0);
    expect(rangeBetween(NOON - 2 * DAY, NOW + 5 * DAY, NOW).stop).toBe(
      NOON + HOUR
    );
    // A range that ended days ago takes its stop's hour too.
    const past = rangeBetween(NOON - 9 * DAY, NOON - 2 * DAY + 59, NOW);
    expect(past.stop).toBe(NOON - 2 * DAY + HOUR);
    expect(past.open).toBe(0);
    // Past a month, the UTC day its stop falls in.
    const long = rangeBetween(NOON - 60 * DAY, NOON - 2 * DAY, NOW);
    expect(long.granularity).toBe("day");
    expect(long.stop).toBe(Date.UTC(2026, 11, 10) / 1000);
    const empty = rangeBetween(NOON, NOON, NOW);
    expect(empty.stop - empty.start).toBe(HOUR);
    expect(empty.n).toBe(1);
  });

  test("an end of a range set by hand moved past the other takes it along", () => {
    const span = { start: NOON - 3 * DAY, stop: NOON - DAY };
    expect(moveSpanEnd(span, "start", NOON - 2 * DAY, NOW)).toEqual({
      start: NOON - 2 * DAY,
      stop: NOON - DAY,
    });
    expect(moveSpanEnd(span, "stop", NOON - 2 * DAY, NOW)).toEqual({
      start: NOON - 3 * DAY,
      stop: NOON - 2 * DAY,
    });
    expect(moveSpanEnd(span, "stop", NOON - 5 * DAY, NOW)).toEqual({
      start: NOON - 7 * DAY,
      stop: NOON - 5 * DAY,
    });
    expect(moveSpanEnd(span, "start", NOON - DAY, NOW)).toEqual({
      start: NOON - DAY,
      stop: NOW,
    });
    expect(moveSpanEnd(span, "stop", NOW + DAY, NOW)).toEqual({
      start: NOON - 3 * DAY,
      stop: NOW,
    });
    expect(moveSpanEnd(span, "start", NOW + DAY, NOW)).toEqual({
      start: NOW - HOUR,
      stop: NOW,
    });
  });

  test("times go to the queries and come back in UTC", () => {
    expect(queryTime(NOON)).toBe("2026-12-11T12:00:00.000");
    expect(parseQueryTime("2026-12-11T12:00:00Z")).toBe(NOON);
    expect(parseQueryTime("2026-12-11T12:00:00.000000000Z")).toBe(NOON);
    expect(parseQueryTime("2026-12-11T12:00:00.000")).toBe(NOON);
    expect(parseQueryTime("2026-12-11")).toBe(Date.UTC(2026, 11, 11) / 1000);
  });
});
