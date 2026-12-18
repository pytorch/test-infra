import { linePaths, sharePaths } from "lib/ciMetrics/paths";
import { PlotScale } from "lib/ciMetrics/scale";

const SCALE: PlotScale = { floor: 0, top: 100, limit: null };

describe("a line of the /metrics page", () => {
  test("runs from one edge of its plot to the other", () => {
    const { line, area, points } = linePaths([10, 20, 30], SCALE);
    // Midpoints at 0.5, 1.5, 2.5, with first/last levels held to edges 0 and 3.
    expect(line).toBe("M0 90.00L0.5 90.00L1.5 80.00L2.5 70.00L3 70.00");
    expect(area).toBe(`${line}V100H0Z`);
    expect(points).toBe("");
  });

  test("stops at the edge of a bucket that has no value", () => {
    const { line, points } = linePaths(
      [null, 10, 20, null, 30, 40, null],
      SCALE
    );
    expect(line).toBe(
      "M1 90.00L1.5 90.00L2.5 80.00L3 80.00" +
        "M4 70.00L4.5 70.00L5.5 60.00L6 60.00"
    );
    expect(points).toBe("");

    expect(
      linePaths([null, 10, null, null, 40, null], SCALE, { bridge: true }).line
    ).toBe("M1 90.00L1.5 90.00L4.5 60.00L5 60.00");

    // An isolated bucket between gaps is drawn as a point, not a zero-width line.
    const lone = linePaths([null, 10, null], SCALE);
    expect(lone).toEqual({ line: "", area: "", points: "M1.5 90.00h0" });
  });

  test("a stepped line holds each level through its bucket, edge to edge", () => {
    const { line, area } = linePaths([10, 20], SCALE, { step: true });
    expect(line).toBe("M0 90.00H1V80.00H2");
    expect(area).toBe("M0 90.00H1V80.00H2V100H0Z");
  });
});

describe("a stack of commit shares", () => {
  test("separates runs at empty buckets and gives isolated buckets their full width", () => {
    const [bottom, top] = sharePaths(
      [
        [1, 0, 3],
        [3, 0, 1],
      ],
      [4, 0, 4]
    );
    expect(bottom.edge).toBe(
      "M0 75.00L0.5 75.00L1 75.00M2 25.00L2.5 25.00L3 25.00"
    );
    expect(top.area).toBe(
      "M0 0.00L0.5 0.00L1 0.00L1 75.00L0.5 75.00L0 75.00Z" +
        "M2 0.00L2.5 0.00L3 0.00L3 25.00L2.5 25.00L2 25.00Z"
    );
    expect(bottom.dots).toEqual([75, null, 25]);
    expect(top.dots).toEqual([null, null, null]);
  });

  test("omits baseline strokes and duplicate dots where a band is empty", () => {
    const [bottom, middle] = sharePaths(
      [
        [0, 0, 1, 2],
        [2, 1, 0, 1],
        [0, 3, 1, 1],
      ],
      [2, 4, 2, 4]
    );
    expect(bottom.edge).toBe(
      "M0 100.00M0.5 100.00M1.5 100.00L2.5 50.00L3.5 50.00L4 50.00"
    );
    expect(bottom.dots).toEqual([null, null, 50, 50]);
    expect(middle.dots).toEqual([null, 75, null, 25]);
  });

  test("has no paths or markers for an empty range", () => {
    expect(sharePaths([[0, 0]], [0, 0])).toEqual([
      { area: "", edge: "", dots: [null, null] },
    ]);
  });
});
