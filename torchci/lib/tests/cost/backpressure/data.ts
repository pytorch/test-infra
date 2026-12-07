// A /api/tests/cost/trend?rollup=day answer folded for the simulator: owner x
// runner label x day push:main hours (the answer's top-level cells, at the
// endpoint's precision), pushes to main, and the groups of each grain. Whole
// days only: the days run on a contiguous calendar from the first day with
// data through the last whole day, so the engine's day windows are calendar
// windows; a day missing from the daily totals or still filling is marked
// not available, and its hours count in no pooled window.
import { addDays, type Day } from "lib/api/tests/cost/contracts";
import type { CostTrend } from "lib/api/tests/cost/types";
import { DEFAULT_TREND_SPLIT } from "lib/api/tests/cost/windows";
import {
  capacityOf,
  type CapacityLookup,
} from "lib/tests/cost/backpressure/capacity";
import {
  isCpuFamily,
  labelMachines,
  type MachinesInput,
} from "lib/tests/cost/backpressure/machines";
import {
  BUCKETS,
  type Bucket,
  type Capacity,
  type Grain,
  type Group,
  type LabelInfo,
  type MachineInfo,
  type Prepared,
} from "lib/tests/cost/backpressure/types";

// A day's runner-hours settle SETTLE_DAYS days after it, at 21:30 UTC;
// until then it is provisional.
export const SETTLE_DAYS = 3;
const DAY_MS = 24 * 60 * 60 * 1000;
const SETTLE_MS = SETTLE_DAYS * DAY_MS + (21 * 60 + 30) * 60 * 1000;

// The first day not yet settled at `now` (ms since the epoch).
export function provisionalFromAt(now: number): Day {
  const lastSettled = Math.floor((now - SETTLE_MS) / DAY_MS) * DAY_MS;
  return new Date(lastSettled + DAY_MS).toISOString().slice(0, 10);
}

type Strided = Pick<Prepared, "stride">;
export const olKey = (prep: Strided, owner: number, label: number): number =>
  owner * prep.stride + label;
export const olOwner = (prep: Strided, key: number): number =>
  Math.floor(key / prep.stride);
export const olLabel = (prep: Strided, key: number): number =>
  key % prep.stride;

export interface PrepareOptions {
  capacity?: CapacityLookup;
  machines?: MachinesInput | null; // the cost answer's machines and rows
  now?: number; // the clock the provisional days are read at; Date.now()
}

export function prepare(trend: CostTrend, opts: PrepareOptions = {}): Prepared {
  if (trend.rollup !== "day") throw new Error("prepare needs rollup=day");
  const filling = new Set(trend.daily.filling ?? []);
  const pushesOf = new Map<Day, number>();
  trend.daily.days.forEach((d, i) => {
    // The cells cover the periods only, from start.
    if (d >= trend.start && d < trend.end)
      pushesOf.set(d, trend.daily.pushes?.[i] ?? 0);
  });
  const held = [...pushesOf.keys()].sort();
  const whole = held.filter((d) => !filling.has(d));
  const firstDay = held[0] ?? null;
  const lastWhole = whole[whole.length - 1] ?? null;
  const days: Day[] = [];
  if (firstDay !== null && lastWhole !== null)
    for (let d = firstDay; d <= lastWhole; d = addDays(d, 1)) days.push(d);
  const index = new Map(days.map((d, i) => [d, i]));
  const available = days.map((d) => pushesOf.has(d) && !filling.has(d));
  const pushes = days.map((d, i) => (available[i] ? pushesOf.get(d)! : 0));

  // A filling day's hours are partial: left out. A day missing from the
  // daily totals keeps its hours, unavailable to any pooled window.
  const stride = Math.max(1, trend.labels.length);
  const ol = new Map<number, Float64Array>();
  for (const [p, o, l, , main] of trend.cells) {
    const day = trend.periods[p];
    const j = index.get(day);
    if (j === undefined || filling.has(day) || !(main > 0)) continue;
    const key = o * stride + l;
    let a = ol.get(key);
    if (!a) ol.set(key, (a = new Float64Array(days.length)));
    a[j] += main;
  }

  const capacity = opts.capacity ?? capacityOf;
  return assemble(
    {
      repo: trend.repo,
      end: trend.end,
      // An answer from before the split was asked for is occupancy's.
      split: trend.split ?? DEFAULT_TREND_SPLIT,
      days,
      pushes,
      available,
      owners: trend.owners,
      ol,
      stride,
      firstDay: days[0] ?? null,
      lastWhole,
      filling: held.filter((d) => filling.has(d)),
      provisionalFrom: provisionalFromAt(opts.now ?? Date.now()),
    },
    trend.labels.map((name) => ({ name, ...capacity(name) })),
    opts.machines ?? null
  );
}

// The same folded hours with a machines answer: the page fetches it only
// for a machine view.
export function withMachines(
  prep: Prepared,
  machines: MachinesInput | null
): Prepared {
  const {
    labels,
    machines: _m,
    machinesFrom: _f,
    grains: _g,
    ...folded
  } = prep;
  return assemble(
    folded,
    labels.map(({ name, bucket, source, reason }) => ({
      name,
      bucket,
      source,
      reason,
    })),
    machines
  );
}

type Folded = Omit<Prepared, "labels" | "machines" | "machinesFrom" | "grains">;

function assemble(
  folded: Folded,
  capacities: readonly (Capacity & { name: string })[],
  machines: MachinesInput | null
): Prepared {
  const byLabel = labelMachines(
    capacities.map((c) => c.name),
    machines
  );
  const labels: LabelInfo[] = capacities.map((c) => {
    const m = byLabel.get(c.name)!;
    return { ...c, ...m, cpu: isCpuFamily(m.family) };
  });
  const machineList = machinesOf(labels);
  return {
    ...folded,
    labels,
    machines: machineList,
    machinesFrom: machines ? "list" : "names",
    grains: grainsOf(labels, machineList),
  };
}

// Each machine once, in its first label's bucket (labels come most
// runner-hours first); sorted by bucket, family and name.
function machinesOf(labels: readonly LabelInfo[]): MachineInfo[] {
  const byName = new Map<string, MachineInfo & { buckets: Set<Bucket> }>();
  for (const l of labels) {
    let m = byName.get(l.machine);
    if (!m) {
      m = {
        name: l.machine,
        family: l.family,
        short: l.short,
        bucket: l.bucket,
        mixed: false,
        estimated: true,
        cpu: l.cpu,
        buckets: new Set(),
      };
      byName.set(l.machine, m);
    }
    m.buckets.add(l.bucket);
    if (l.machineSource === "environment") m.estimated = false;
  }
  const order = (b: Bucket) => BUCKETS.indexOf(b);
  return [...byName.values()]
    .map(({ buckets, ...m }) => ({ ...m, mixed: buckets.size > 1 }))
    .sort(
      (a, b) =>
        order(a.bucket) - order(b.bucket) ||
        cmp(a.family, b.family) ||
        cmp(a.name, b.name)
    );
}

const cmp = (a: string, b: string) => (a < b ? -1 : a > b ? 1 : 0);

function group(grain: Grain, fields: Omit<Group, "grain" | "labelSet">): Group {
  return { ...fields, grain, labelSet: new Set(fields.labels) };
}

function grainsOf(
  labels: readonly LabelInfo[],
  machines: readonly MachineInfo[]
): Record<Grain, Group[]> {
  const where = (f: (_l: LabelInfo) => boolean) =>
    labels.flatMap((l, i) => (f(l) ? [i] : []));
  return {
    capacity: BUCKETS.map((b) => {
      const ls = where((l) => l.bucket === b);
      return group("capacity", {
        id: b,
        name: b,
        short: b,
        family: "",
        bucket: b,
        // The fixed bucket takes the CPU floor when all its labels are on
        // CPU machines, else the GPU floor.
        cpu:
          b === "elastic_cpu" ||
          (b === "fixed" && ls.length > 0 && ls.every((l) => labels[l].cpu)),
        labels: ls,
      });
    }),
    machine: machines.map((m) =>
      group("machine", {
        id: `m:${m.name}`,
        name: m.name,
        short: m.short,
        family: m.family,
        bucket: m.bucket,
        cpu: m.cpu,
        labels: where((l) => l.machine === m.name),
      })
    ),
    runner: labels.map((l, i) =>
      group("runner", {
        id: `l:${l.name}`,
        name: l.name,
        short: l.name,
        family: l.family,
        bucket: l.bucket,
        cpu: l.cpu,
        labels: [i],
      })
    ),
  };
}

// The elastic groups: what a grain tracks by default.
export const defaultSelected = (prep: Prepared, grain: Grain): Set<string> =>
  new Set(
    prep.grains[grain].filter((g) => g.bucket !== "fixed").map((g) => g.id)
  );
