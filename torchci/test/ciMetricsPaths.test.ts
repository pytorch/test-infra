import { linePaths } from "lib/ciMetrics/paths";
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
