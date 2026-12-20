import { durationDisplay } from "components/common/TimeUtils";
import {
  axisLabels,
  bucketText,
  durationFigure,
  durationText,
  figureParts,
  limitLabel,
  nearLabel,
  rangeWords,
  valueText,
} from "lib/ciMetrics/format";
import { DAY, HOUR, rangeBetween } from "lib/ciMetrics/range";
import { gridOf } from "lib/ciMetrics/scale";

const MINUTE = 60;

describe("a duration on the /metrics page", () => {
  test("a value held in hours, minutes or seconds is said the same way", () => {
    expect(durationText(-90)).toBe("1.5m");
    expect(durationText(null)).toBe("—");
    expect(durationText(undefined)).toBe("—");
    expect(durationText(NaN)).toBe("—");
    expect(valueText(43.9, "h")).toBe("1.8d");
    expect(valueText(0.5, "h")).toBe("30.0m");
    expect(valueText(17, "min")).toBe("17.0m");
    expect(valueText(90, "min")).toBe("1.5h");
    expect(valueText(3040, "s")).toBe("50.7m");
    expect(valueText(null, "s")).toBe("—");
    expect(valueText(12.34, "pct")).toBe("12.3%");
    expect(valueText(1234, "count")).toBe("1,234");
  });

  test("a figure is the same text, its unit apart to be set small", () => {
    expect(durationFigure(7.5 * HOUR)).toEqual({ digits: "7.5", unit: "h" });
    expect(durationFigure(158040)).toEqual({ digits: "1.8", unit: "d" });
    expect(figureParts(17, "min")).toEqual({ digits: "17.0", unit: "m" });
    expect(figureParts(3040, "s")).toEqual({ digits: "50.7", unit: "m" });
    for (const seconds of [0, 59, 60, 3599, 3600, DAY - 1, DAY, 40 * DAY]) {
      const parts = durationFigure(seconds);
      expect(`${parts?.digits}${parts?.unit}`).toBe(durationDisplay(seconds));
    }
    expect(durationFigure(null)).toBeNull();
    expect(durationFigure(NaN)).toBeNull();
    expect(figureParts(12.34, "pct")).toEqual({ digits: "12.3", sign: "%" });
    expect(figureParts(1234, "count")).toEqual({ digits: "1,234" });
    expect(figureParts(null, "h")).toBeNull();
  });
});

describe("a range's length in words", () => {
  const STOP = Date.UTC(2026, 11, 11, 8) / 1000;
  const of = (hours: number) =>
    rangeWords(rangeBetween(STOP - hours * HOUR, STOP));

  test("in days, and in hours under a day", () => {
    expect(of(7 * 24)).toBe("7 days");
    expect(of(24)).toBe("1 day");
    expect(of(18)).toBe("18 hours");
    expect(of(1)).toBe("1 hour");
    expect(of(36)).toBe("1.5 days");
    expect(of(60)).toBe("2.5 days");
  });
});

describe("a scale of time", () => {
  test("its labels are said the same way, and its foot is a plain 0", () => {
    expect(axisLabels([0, 4, 8], "h")).toEqual(["0", "4.0h", "8.0h"]);
    expect(axisLabels([0, 10, 30], "min")).toEqual(["0", "10.0m", "30.0m"]);
    expect(axisLabels([0, 1800, 3600, 5400], "s")).toEqual([
      "0",
      "30.0m",
      "1.0h",
      "1.5h",
    ]);
    // Sixths of an hour must stay whole minutes despite float representation.
    expect(axisLabels([0, 1 / 6, 2 / 6, 3 / 6], "h")).toEqual([
      "0",
      "10.0m",
      "20.0m",
      "30.0m",
    ]);
    expect(axisLabels([0, 12, 24, 36, 48], "h")).toEqual([
      "0",
      "12.0h",
      "1.0d",
      "1.5d",
      "2.0d",
    ]);
    expect(axisLabels([0, 720, 1440], "min")).toEqual(["0", "12.0h", "1.0d"]);
    expect(axisLabels([0, DAY, 2 * DAY], "s")).toEqual(["0", "1.0d", "2.0d"]);
    expect(limitLabel(24, "h")).toBe("1.0d");
    expect(limitLabel(6, "h")).toBe("6.0h");
    expect(limitLabel(50, "min")).toBe("50.0m");
    expect(limitLabel(4 * HOUR, "s")).toBe("4.0h");
    expect(limitLabel(4.3, "count")).toBe("4.3");
  });

  test("where yellow starts is said as the limit is, three quarters of the way to it", () => {
    expect(nearLabel(15, "pct")).toBe("15%");
    expect(nearLabel(7.5, "pct")).toBe("7.5%");
    expect(nearLabel(6.375, "pct")).toBe("6.4%");
    expect(nearLabel(4.5, "h")).toBe("4.5h");
    expect(nearLabel(18, "h")).toBe("18.0h");
    expect(nearLabel(37.5, "min")).toBe("37.5m");
    expect(nearLabel(1.5 * HOUR, "s")).toBe("1.5h");
    expect(nearLabel(3 * HOUR, "s")).toBe("3.0h");
    expect(nearLabel(0.75 * ((10 * 30) / 7), "count")).toBe("32.1");
    // Float noise around a whole number must not emit a ".0".
    expect(30.000000000000004).not.toBe(30);
    expect(nearLabel(30.000000000000004, "count")).toBe("30");
  });

  test("a gridline stands where its label says, however far the scale reaches", () => {
    // Steps must be round in the displayed unit (days past 24h) so a 1-decimal
    // label never drifts from its gridline position.
    const held = { h: HOUR, min: MINUTE, s: 1 } as const;
    const said: Record<string, number> = { s: 1, m: MINUTE, h: HOUR, d: DAY };
    let lines = 0;
    for (const unit of ["h", "min", "s"] as const) {
      for (let reach = MINUTE; reach < 400 * DAY; ) {
        const grid = gridOf(
          { floor: 0, top: reach / held[unit], limit: null },
          unit
        );
        const labels = axisLabels(grid, unit);
        grid.forEach((line, i) => {
          const label = labels[i];
          const [, number, word] = /^([\d.]+)([a-z]*)$/.exec(label) ?? [];
          const seconds = line === 0 ? 0 : Number(number) * said[word];
          expect([unit, reach, label, Math.round(seconds)]).toEqual([
            unit,
            reach,
            label,
            Math.round(line * held[unit]),
          ]);
          lines++;
        });
        reach = Math.ceil(reach * 1.13);
      }
    }
    expect(lines).toBeGreaterThan(1000);
  });
});

describe("when a bucket was, under the pointer", () => {
  const at = (iso: string) => Date.parse(iso) / 1000;
  const week = rangeBetween(
    at("2026-12-04T00:00:00Z"),
    at("2026-12-11T00:00:00Z")
  );
  const quarter = rangeBetween(
    at("2026-09-12T00:00:00Z"),
    at("2026-12-11T00:00:00Z")
  );
  const day = rangeBetween(
    at("2026-12-10T00:00:00Z"),
    at("2026-12-11T00:00:00Z")
  );

  test("on a clock of whole hours: its day, and its hours", () => {
    expect(bucketText(week, 2, "UTC")).toBe("Fri, Dec 4, 12 PM – 6 PM");
    expect(bucketText(week, 3, "UTC")).toBe("Fri, Dec 4, 6 PM – 12 AM");
    expect(bucketText(day, 13, "UTC")).toBe("Thu, Dec 10, 1 PM");
    expect(bucketText(quarter, 0, "UTC")).toBe("Sat, Sep 12");
    expect(bucketText(week, 2, "America/Los_Angeles")).toBe(
      "Fri, Dec 4, 4 AM – 10 AM"
    );
    expect(bucketText(quarter, 0, "America/Los_Angeles")).toBe(
      "Fri, Sep 11, 5 PM – Sep 12, 5 PM"
    );
  });

  test("on a clock half an hour off UTC: the half hours it starts and ends on", () => {
    // 12:00–18:00 UTC is 17:30–23:30 IST; truncating minutes would shift by 30m.
    expect(bucketText(week, 2, "Asia/Kolkata")).toBe(
      "Fri, Dec 4, 5:30 PM – 11:30 PM"
    );
    expect(bucketText(week, 3, "Asia/Kolkata")).toBe(
      "Fri, Dec 4, 11:30 PM – Dec 5, 5:30 AM"
    );
    expect(bucketText(day, 13, "Asia/Kolkata")).toBe("Thu, Dec 10, 6:30 PM");
    expect(bucketText(quarter, 0, "Asia/Kolkata")).toBe(
      "Sat, Sep 12, 5:30 AM – Sep 13, 5:30 AM"
    );
    expect(bucketText(week, 2, "Asia/Kathmandu")).toBe(
      "Fri, Dec 4, 5:45 PM – 11:45 PM"
    );
  });
});
