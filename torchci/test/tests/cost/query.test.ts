// The cost page's URL (lib/tests/cost/query.ts): a bare URL is the defaults,
// choices round-trip, and an older link's highlight becomes the trail.
import {
  costApiUrl,
  costUrlParams,
  resolveCostQuery,
} from "lib/tests/cost/query";
import { NOT_PROBED } from "lib/tests/cost/runnerHours";

describe("cost page query", () => {
  test("a bare URL is the defaults and writes back bare", () => {
    const query = resolveCostQuery({});
    expect(query).toMatchObject({ window: "7d", workflows: [] });
    expect(query.trends.rollup).toBe("day");
    expect(query.drill.trail).toEqual([]);
    expect(
      Object.values(costUrlParams(query)).filter((v) => v !== undefined)
    ).toEqual([]);
  });

  test("choices round-trip; the PR preset is two workflow parameters", () => {
    const query = resolveCostQuery({
      workflow: ["pull", "Trunk"],
      owner: "inductor",
      machine: ["NVIDIA L4", NOT_PROBED],
      split_by: "none",
      cells: "hours",
      only: "1",
      organization: "pytorch",
    });
    expect(query.workflows).toEqual(["pull", "trunk"]);
    // An older link's highlight is the trail now: its first owner and machine.
    expect(query.drill.trail).toEqual([
      { dim: "o", value: "inductor" },
      { dim: "m", value: "NVIDIA L4" },
    ]);
    expect(resolveCostQuery(costUrlParams(query) as never)).toEqual(query);
    expect(costUrlParams(query).workflow).toEqual(["pull", "trunk"]);
    expect(costUrlParams(query).owner).toBeUndefined();
    expect(costUrlParams(query).machine).toBeUndefined();
    // Retired parameters are neither read nor written.
    expect(query).not.toHaveProperty("cells");
    expect(query).not.toHaveProperty("only");
    for (const name of ["split_by", "cells", "only"]) {
      expect(costUrlParams(query)).not.toHaveProperty(name);
    }
    expect(costApiUrl("pytorch/pytorch", "3d")).toBe(
      "/api/tests/cost?repo=pytorch%2Fpytorch&window=3d"
    );
    expect(resolveCostQuery({ window: "3d" }).window).toBe("3d");
    expect(resolveCostQuery({ window: "14d" }).window).toBe("7d");
    expect(costUrlParams(resolveCostQuery({ window: "1d" })).window).toBe("1d");
  });

  test("the debug minslot round-trips in range, 0 included, and else reads as absent", () => {
    expect(resolveCostQuery({}).trends).not.toHaveProperty("minSlot");
    expect(costUrlParams(resolveCostQuery({})).minslot).toBeUndefined();
    for (const [raw, read] of [
      ["64", 64],
      ["0", 0],
      ["1000", 1000],
    ] as const) {
      const query = resolveCostQuery({ minslot: raw });
      expect(query.trends.minSlot).toBe(read);
      expect(costUrlParams(query).minslot).toBe(raw);
      expect(resolveCostQuery(costUrlParams(query) as never)).toEqual(query);
    }
    for (const raw of ["1001", "1500", "-1", "1.5", "abc", "", "1e2"]) {
      const query = resolveCostQuery({ minslot: raw });
      expect(query.trends).not.toHaveProperty("minSlot");
      expect(costUrlParams(query).minslot).toBeUndefined();
    }
    // It travels with the other choices.
    const both = resolveCostQuery({ minslot: "64", show: "14", rollup: "day" });
    expect(costUrlParams(both)).toMatchObject({ minslot: "64", show: "14" });
  });
});
