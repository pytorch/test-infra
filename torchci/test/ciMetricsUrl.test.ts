import {
  CUSTOM_TIME_RANGE,
  DAY,
  HOUR,
  YEAR_TO_DATE,
} from "lib/ciMetrics/range";
import { STATS } from "lib/ciMetrics/stats";
import {
  choiceOfQuery,
  DEFAULT_DAYS,
  DEFAULT_STAT,
  instantText,
  parseInstant,
  queryOfChoice,
  RANGE_DAYS,
  sameSpan,
} from "lib/ciMetrics/url";

const at = (text: string) => Date.parse(text) / 1000;

describe("the /metrics page's choices in its URL", () => {
  test("each time range and percentile reads back as it was written", () => {
    expect(choiceOfQuery({})).toEqual({ days: 7, custom: null, stat: "avg" });
    expect([DEFAULT_DAYS, DEFAULT_STAT]).toEqual([7, "avg"]);

    let choices = 0;
    for (const stat of STATS) {
      for (const days of [...RANGE_DAYS, YEAR_TO_DATE]) {
        const choice = { days, custom: null, stat };
        const query = queryOfChoice(choice);
        expect(choiceOfQuery(query)).toEqual(choice);
        expect(query.timeRange === undefined).toBe(days === DEFAULT_DAYS);
        expect(query.percentile === undefined).toBe(stat === DEFAULT_STAT);
        expect([query.startTime, query.stopTime]).toEqual([
          undefined,
          undefined,
        ]);
        choices += 1;
      }
    }
    expect(choices).toBe(6 * 8);
    expect(queryOfChoice({ days: 30, custom: null, stat: "p90" })).toEqual({
      timeRange: "30",
      startTime: undefined,
      stopTime: undefined,
      percentile: "p90",
    });
    expect(
      queryOfChoice({ days: YEAR_TO_DATE, custom: null, stat: "p50" })
    ).toEqual({
      timeRange: "ytd",
      startTime: undefined,
      stopTime: undefined,
      percentile: "p50",
    });
  });

  test("rollup links use the same units as the button and ignore unknown intervals", () => {
    for (const step of [HOUR, 3 * HOUR, 6 * HOUR, 12 * HOUR, DAY, 7 * DAY]) {
      const choice = { ...choiceOfQuery({ timeRange: "14" }), rollup: step };
      expect(choiceOfQuery(queryOfChoice(choice))).toEqual(choice);
    }
    expect(choiceOfQuery({ rollup: "1d" }).rollup).toBe(DAY);
    for (const rollup of ["", "0h", "2h", "3600", "1m"]) {
      expect(choiceOfQuery({ rollup }).rollup).toBeUndefined();
    }
  });

  test("a range set by hand is its two times, in UTC to the minute", () => {
    const custom = {
      start: at("2026-12-01T08:00:00Z"),
      stop: at("2026-12-08T20:30:00Z"),
    };
    const query = queryOfChoice({
      days: CUSTOM_TIME_RANGE,
      custom,
      stat: "avg",
    });
    expect(query).toEqual({
      timeRange: undefined,
      startTime: "2026-12-01T08:00Z",
      stopTime: "2026-12-08T20:30Z",
      percentile: undefined,
    });
    expect(choiceOfQuery(query)).toEqual({
      days: CUSTOM_TIME_RANGE,
      custom,
      stat: "avg",
    });
    // Pickers hold minutes, so seconds are truncated and ignored in equality.
    expect(instantText(custom.start + 59.9)).toBe("2026-12-01T08:00Z");
    expect(
      sameSpan(custom, { start: custom.start + 30, stop: custom.stop + 59 })
    ).toBe(true);
    expect(
      sameSpan(custom, { start: custom.start + 60, stop: custom.stop })
    ).toBe(false);
    expect(
      sameSpan(custom, { start: custom.start, stop: custom.stop - 1 })
    ).toBe(false);
    expect(sameSpan(null, null)).toBe(true);
    expect(sameSpan(custom, null)).toBe(false);
    expect(
      queryOfChoice({ days: CUSTOM_TIME_RANGE, custom: null, stat: "avg" })
    ).toEqual({
      timeRange: undefined,
      startTime: undefined,
      stopTime: undefined,
      percentile: undefined,
    });
  });

  test("a time is read only as a link writes it", () => {
    expect(parseInstant("2026-12-01T08:00Z")).toBe(at("2026-12-01T08:00:00Z"));
    expect(parseInstant("2026-12-01T08:00:45Z")).toBe(
      at("2026-12-01T08:00:45Z")
    );
    expect(parseInstant("2026-12-01T08:00:45.500Z")).toBe(
      at("2026-12-01T08:00:45Z")
    );
    for (const bad of [
      undefined,
      "",
      "2026-12-01",
      "2026-12-01T08:00",
      "2026-12-01T08:00+01:00",
      "2026-12-01 08:00Z",
      // Calendar-invalid dates that Date.parse would silently roll over.
      "2026-02-30T08:00Z",
      "2026-13-01T08:00Z",
      "2026-12-01T24:30Z",
      "yesterday",
      "1796112000",
    ]) {
      expect(parseInstant(bad)).toBeNull();
    }
  });

  test("what a URL says in words the page does not have is the page's default", () => {
    expect(choiceOfQuery({ timeRange: "5", percentile: "p75" })).toEqual({
      days: 7,
      custom: null,
      stat: "avg",
    });
    for (const timeRange of ["-1", "-2", "180", "030", "30d", "YTD", ""]) {
      expect(choiceOfQuery({ timeRange, percentile: "p90" })).toEqual({
        days: 7,
        custom: null,
        stat: "p90",
      });
    }
    for (const percentile of ["P90", "0.9", "90", "median", ""]) {
      expect(choiceOfQuery({ timeRange: "30", percentile })).toEqual({
        days: 30,
        custom: null,
        stat: "avg",
      });
    }
    const start = "2026-12-01T08:00Z";
    const stop = "2026-12-08T08:00Z";
    for (const query of [
      { startTime: start },
      { stopTime: stop },
      { startTime: stop, stopTime: start },
      { startTime: start, stopTime: start },
      { startTime: start, stopTime: "soon" },
    ]) {
      expect(choiceOfQuery(query)).toEqual({
        days: 7,
        custom: null,
        stat: "avg",
      });
    }
    // Duplicate query parameters keep their first value.
    expect(
      choiceOfQuery({ timeRange: ["30", "90"], percentile: ["p99", "avg"] })
    ).toEqual({ days: 30, custom: null, stat: "p99" });
  });

  test("a range by name comes before one by its times, and a short one is an hour", () => {
    const times = {
      startTime: "2026-12-01T08:00Z",
      stopTime: "2026-12-01T08:20Z",
    };
    expect(choiceOfQuery({ timeRange: "30", ...times })).toEqual({
      days: 30,
      custom: null,
      stat: "avg",
    });
    // Invalid timeRange falls through to the times, clamped to 1 hour ending at stop.
    expect(choiceOfQuery({ timeRange: "-1", ...times })).toEqual({
      days: CUSTOM_TIME_RANGE,
      custom: {
        start: at("2026-12-01T07:20:00Z"),
        stop: at("2026-12-01T08:20:00Z"),
      },
      stat: "avg",
    });
    for (const query of [
      {},
      times,
      { timeRange: "ytd" },
      { timeRange: "90" },
    ]) {
      const choice = choiceOfQuery(query);
      expect(choice.custom !== null).toBe(choice.days === CUSTOM_TIME_RANGE);
    }
  });
});
