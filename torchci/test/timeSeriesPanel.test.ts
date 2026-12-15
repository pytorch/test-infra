import { seriesWithInterpolatedTimes } from "components/metrics/panels/TimeSeriesPanel";
import dayjs from "dayjs";
import utc from "dayjs/plugin/utc";

jest.mock("lib/GeneralUtils", () => ({ fetcher: jest.fn() }));

dayjs.extend(utc);

describe("seriesWithInterpolatedTimes", () => {
  test("ignores timestamps outside the requested range", () => {
    const series = seriesWithInterpolatedTimes(
      [
        { day: "1970-01-01", repo: "epoch", total: 1 },
        { day: "2026-12-11", repo: "in-range", total: 2 },
        { day: "2026-12-12", repo: "in-range", total: 3 },
        { day: "2099-01-01", repo: "future", total: 4 },
      ],
      dayjs.utc("2026-12-10").startOf("day"),
      dayjs.utc("2026-12-12").endOf("day"),
      "day",
      "repo",
      "day",
      "total"
    );

    expect(series).toHaveLength(1);
    expect(series[0].name).toBe("in-range");
    expect(series[0].data).toEqual([
      ["2026-12-11T00:00:00.000Z", 2],
      ["2026-12-12T00:00:00.000Z", 3],
    ]);
  });
});
