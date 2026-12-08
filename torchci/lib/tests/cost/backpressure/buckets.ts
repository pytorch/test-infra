// The Buckets view as pure functions: the days it reads (the baseline
// window, or the last 5 or 28 whole days), every owner's push:main hours
// per commit there as a tree (capacity bucket, then machine, runner label
// and owner; or bucket, runner label and owner), each node's share of its
// parent, and the facts the view's chips state: each bucket's total, the
// unattributed share of elastic GPU and the labels missing from the
// capacity map.
import type { Day } from "lib/api/tests/cost/contracts";
import { olLabel, olOwner } from "lib/tests/cost/backpressure/data";
import {
  BUCKET_NAMES,
  groupName,
  ownerName,
} from "lib/tests/cost/backpressure/format";
import {
  type Bucket,
  BUCKETS,
  type Capacity,
  type Params,
  type Prepared,
} from "lib/tests/cost/backpressure/types";
import type {
  TreeOrder,
  TreeWindow,
} from "lib/tests/cost/backpressure/urlState";

export interface TreeDays {
  from: Day;
  to: Day;
  i0: number;
  i1: number;
  pushes: number; // pushes to main on the available days
  missing: number; // days without daily totals, left out
}

const LAST: Record<Exclude<TreeWindow, "baseline">, number> = {
  last5: 5,
  last28: 28,
};

// The days a tree reads: the baseline window, or the last 5 or 28 whole
// days (fewer when the data is shorter). Null without pushes there.
export function treeDays(
  prep: Pick<Prepared, "days" | "pushes" | "available">,
  P: Pick<Params, "bw0" | "bw1">,
  which: TreeWindow
): TreeDays | null {
  let i0: number;
  let i1: number;
  if (which === "baseline") {
    i0 = prep.days.indexOf(P.bw0);
    i1 = prep.days.indexOf(P.bw1);
  } else {
    i1 = prep.days.length - 1;
    i0 = Math.max(0, i1 - LAST[which] + 1);
  }
  if (i0 < 0 || i1 < i0) return null;
  let pushes = 0;
  let missing = 0;
  for (let i = i0; i <= i1; i++)
    if (prep.available[i]) pushes += prep.pushes[i];
    else missing++;
  if (!(pushes > 0)) return null;
  return { from: prep.days[i0], to: prep.days[i1], i0, i1, pushes, missing };
}

export type NodeKind = "bucket" | "machine" | "label" | "owner";

export interface TreeNode {
  id: string; // its path from the bucket: "elastic_gpu/m:NVIDIA L4/l:3/o:5"
  kind: NodeKind;
  name: string;
  bucket: Bucket;
  perCommit: number; // push:main h/commit over the days
  share: number; // of its parent; a bucket's of every bucket
  machines: number; // under it
  labels: number;
  owners: number;
  // A machine: its labels whose machine is estimated from their names; a
  // label: 1 when its own is.
  estimated: number;
  capacity?: Capacity; // a label's bucket, source and reason
  unattributed?: boolean; // an unattributed:* owner (never alerted)
  children: TreeNode[];
}

interface Cell {
  o: number;
  l: number;
  h: number; // h/commit
}

const LEVELS: Record<TreeOrder, readonly NodeKind[]> = {
  machine: ["bucket", "machine", "label", "owner"],
  label: ["bucket", "label", "owner"],
};

// Each owner x label's push:main h/commit over the days (available days
// only), where it has some.
function cellsOf(
  prep: Pick<Prepared, "ol" | "stride" | "available">,
  d: TreeDays
): Cell[] {
  const cells: Cell[] = [];
  for (const [key, arr] of prep.ol) {
    let s = 0;
    for (let i = d.i0; i <= d.i1; i++) if (prep.available[i]) s += arr[i];
    if (s > 0)
      cells.push({
        o: olOwner(prep, key),
        l: olLabel(prep, key),
        h: s / d.pushes,
      });
  }
  return cells;
}

// The tree of the days' h/commit: buckets in their order (each one shown,
// even empty), every other level largest first.
export function bucketTree(
  prep: Prepared,
  d: TreeDays,
  order: TreeOrder
): TreeNode[] {
  const levels = LEVELS[order];
  const cells = cellsOf(prep, d);
  const keyOf = (kind: NodeKind, c: Cell): string =>
    kind === "bucket"
      ? prep.labels[c.l].bucket
      : kind === "machine"
      ? `m:${prep.labels[c.l].machine}`
      : kind === "label"
      ? `l:${c.l}`
      : `o:${c.o}`;
  const machineName = (name: string) => {
    const g = prep.grains.machine.find((x) => x.id === `m:${name}`);
    return g ? groupName(g) : name;
  };
  const build = (
    list: readonly Cell[],
    depth: number,
    path: string,
    parent: number
  ): TreeNode[] => {
    const kind = levels[depth];
    const groups = new Map<string, Cell[]>();
    if (kind === "bucket") for (const b of BUCKETS) groups.set(b, []);
    for (const c of list) {
      const k = keyOf(kind, c);
      if (!groups.has(k)) groups.set(k, []);
      groups.get(k)!.push(c);
    }
    const nodes = [...groups.entries()].map(([k, cs]): TreeNode => {
      const h = cs.reduce((s, c) => s + c.h, 0);
      const labels = new Set(cs.map((c) => c.l));
      const first = cs[0];
      const L = first ? prep.labels[first.l] : null;
      const id = path ? `${path}/${k}` : k;
      const node: TreeNode = {
        id,
        kind,
        name: "",
        bucket: kind === "bucket" ? (k as Bucket) : L!.bucket,
        perCommit: h,
        share: parent > 0 ? h / parent : 0,
        machines: new Set(cs.map((c) => prep.labels[c.l].machine)).size,
        labels: labels.size,
        owners: new Set(cs.map((c) => c.o)).size,
        estimated: [...labels].filter(
          (l) => prep.labels[l].machineSource === "estimated"
        ).length,
        children: depth + 1 < levels.length ? build(cs, depth + 1, id, h) : [],
      };
      if (kind === "bucket") node.name = BUCKET_NAMES[k as Bucket];
      else if (kind === "machine") node.name = machineName(L!.machine);
      else if (kind === "label") {
        node.name = L!.name;
        node.capacity = {
          bucket: L!.bucket,
          source: L!.source,
          reason: L!.reason,
        };
      } else {
        const owner = prep.owners[first!.o];
        node.name = ownerName(owner);
        node.unattributed = owner.startsWith("unattributed:");
      }
      return node;
    });
    if (kind === "bucket") return nodes;
    return nodes.sort(
      (a, b) => b.perCommit - a.perCommit || a.name.localeCompare(b.name)
    );
  };
  const total = cells.reduce((s, c) => s + c.h, 0);
  return build(cells, 0, "", total);
}

export interface BucketFacts {
  perCommit: Record<Bucket, number>;
  total: number;
  // The unattributed owners' share of elastic GPU's h/commit.
  unattributedGpu: number;
  // Labels with hours on these days that the capacity map lacks (read as
  // fixed).
  unmapped: string[];
}

export function bucketFacts(
  prep: Pick<Prepared, "ol" | "stride" | "available" | "labels" | "owners">,
  d: TreeDays
): BucketFacts {
  const perCommit: Record<Bucket, number> = {
    elastic_cpu: 0,
    elastic_gpu: 0,
    fixed: 0,
  };
  let unattributed = 0;
  const unmapped = new Set<string>();
  for (const c of cellsOf(prep, d)) {
    const L = prep.labels[c.l];
    perCommit[L.bucket] += c.h;
    if (L.source === "unmapped") unmapped.add(L.name);
    if (
      L.bucket === "elastic_gpu" &&
      prep.owners[c.o].startsWith("unattributed:")
    )
      unattributed += c.h;
  }
  const total = BUCKETS.reduce((s, b) => s + perCommit[b], 0);
  return {
    perCommit,
    total,
    unattributedGpu:
      perCommit.elastic_gpu > 0 ? unattributed / perCommit.elastic_gpu : 0,
    unmapped: [...unmapped].sort(),
  };
}
