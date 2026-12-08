// The Buckets view (lib/tests/cost/backpressure/buckets.ts) and the
// baseline freeze preview (view.ts freezeRows) on the golden fixture
// (./fixture.ts, one runner label per elastic bucket): the days a tree
// reads, every level adding up to its parent, the bucket facts, and what a
// freeze would store per owner × elastic bucket.
import {
  bucketFacts,
  bucketTree,
  treeDays,
  type TreeNode,
} from "lib/tests/cost/backpressure/buckets";
import { prepare } from "lib/tests/cost/backpressure/data";
import { DEFAULT_PARAMS, run } from "lib/tests/cost/backpressure/engine";
import type { Capacity } from "lib/tests/cost/backpressure/types";
import { freezeRows } from "lib/tests/cost/backpressure/view";
import { FETCHED_AT, goldenTrend } from "./fixture";

const CAPACITY: Record<string, Capacity> = {
  "elastic-cpu-runners": {
    bucket: "elastic_cpu",
    source: "osdc",
    reason: "OSDC: no GPU",
  },
  "elastic-gpu-runners": {
    bucket: "elastic_gpu",
    source: "osdc",
    reason: "OSDC: 1 GPU",
  },
};
const prep = prepare(goldenTrend(), {
  capacity: (l) => CAPACITY[l],
  now: FETCHED_AT,
});

const close = (a: number, b: number) => expect(a).toBeCloseTo(b, 9);
function sumsUp(nodes: readonly TreeNode[]) {
  for (const n of nodes) {
    if (n.children.length === 0) continue;
    close(
      n.children.reduce((s, c) => s + c.perCommit, 0),
      n.perCommit
    );
    close(
      n.children.reduce((s, c) => s + c.share, 0),
      n.perCommit > 0 ? 1 : 0
    );
    sumsUp(n.children);
  }
}

describe("the days a tree reads", () => {
  test("the baseline window, or the last 5 or 28 whole days", () => {
    const b = treeDays(prep, DEFAULT_PARAMS, "baseline")!;
    expect([b.from, b.to, b.missing]).toEqual(["2026-11-09", "2026-11-15", 0]);
    const p = prep.pushes.slice(b.i0, b.i1 + 1).reduce((s, x) => s + x, 0);
    expect(b.pushes).toBe(p);
    expect(treeDays(prep, DEFAULT_PARAMS, "last5")).toMatchObject({
      from: "2026-11-30",
      to: "2026-12-04",
    });
    expect(treeDays(prep, DEFAULT_PARAMS, "last28")).toMatchObject({
      from: "2026-11-07",
      to: "2026-12-04",
    });
  });

  test("a window outside the data has none", () => {
    expect(
      treeDays(prep, { bw0: "2026-01-01", bw1: "2026-01-07" }, "baseline")
    ).toBeNull();
  });
});

describe("the tree", () => {
  const d = treeDays(prep, DEFAULT_PARAMS, "baseline")!;

  test.each(["machine", "label"] as const)(
    "%s tree: every level adds up to its parent",
    (order) => {
      const tree = bucketTree(prep, d, order);
      expect(tree.map((n) => n.id)).toEqual([
        "elastic_cpu",
        "elastic_gpu",
        "fixed",
      ]);
      expect(tree.map((n) => n.name)).toEqual([
        "elastic CPU",
        "elastic GPU",
        "fixed",
      ]);
      close(
        tree.reduce((s, n) => s + n.share, 0),
        1
      );
      sumsUp(tree);
      const kinds = (n: TreeNode): string[] => [
        n.kind,
        ...(n.children[0] ? kinds(n.children[0]) : []),
      ];
      expect(kinds(tree[0])).toEqual(
        order === "machine"
          ? ["bucket", "machine", "label", "owner"]
          : ["bucket", "label", "owner"]
      );
    }
  );

  test("a label carries its bucket's source and reason; owners largest first", () => {
    const [cpu] = bucketTree(prep, d, "label");
    const label = cpu.children[0];
    expect(label.capacity).toEqual(CAPACITY["elastic-cpu-runners"]);
    expect(label.estimated).toBe(1); // no machines list: named from the label
    const owners = label.children.map((o) => o.perCommit);
    expect(owners).toEqual([...owners].sort((a, b) => b - a));
    expect(label.children.some((o) => o.unattributed)).toBe(true);
  });

  test("the facts: bucket totals, unattributed share of elastic GPU, unmapped labels", () => {
    const f = bucketFacts(prep, d);
    const tree = bucketTree(prep, d, "label");
    close(f.perCommit.elastic_cpu, tree[0].perCommit);
    close(f.perCommit.elastic_gpu, tree[1].perCommit);
    expect(f.perCommit.fixed).toBe(0);
    const gpuUn = tree[1].children[0].children
      .filter((o) => o.unattributed)
      .reduce((s, o) => s + o.perCommit, 0);
    close(f.unattributedGpu, gpuUn / f.perCommit.elastic_gpu);
    expect(f.unmapped).toEqual([]);
  });
});

describe("the baseline freeze preview", () => {
  const R = run(prep, DEFAULT_PARAMS);
  const rows = freezeRows(R);

  test("tracked owners by their largest B, then the clustered long tail", () => {
    expect(rows[rows.length - 1].clustered).toBe(true);
    expect(rows.filter((r) => r.clustered)).toHaveLength(1);
    expect(rows.length - 1).toBe(R.tracked.size);
  });

  test("each cell is the series' B, rise, open and close lines", () => {
    const f = rows.find((r) => r.owner === "functorch")!;
    const s = R.series.find((x) => x.key === "functorch|elastic_gpu")!;
    expect(f.cells.elastic_gpu).toEqual({
      B: s.B,
      A: s.A,
      open: s.B + s.A,
      close: s.B + 0.8 * s.A,
      floorBinds: false,
      pct: 0.25,
    });
    expect(f.cells.elastic_gpu!.open.toFixed(2)).toBe("1.37");
  });

  test("a series override sets its cell's rise and close line", () => {
    const O = run(prep, DEFAULT_PARAMS, {
      overrides: [
        {
          grain: "capacity",
          group: "elastic_gpu",
          owner: "functorch",
          params: { pct: 0.5, close: 0.5 },
        },
      ],
    });
    const cell = freezeRows(O).find((r) => r.owner === "functorch")!.cells
      .elastic_gpu!;
    const s = R.series.find((x) => x.key === "functorch|elastic_gpu")!;
    expect(cell.B).toBe(s.B);
    expect(cell.A).toBeCloseTo(0.5 * s.B, 12);
    expect(cell.close).toBeCloseTo(s.B + 0.5 * cell.A, 12);
    expect(cell.pct).toBe(0.5);
  });

  test("only a capacity-grain replay freezes", () => {
    expect(freezeRows({ ...R, grain: "machine" })).toEqual([]);
  });
});
