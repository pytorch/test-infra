// The simulator's inputs: the capacity map (capacityMap.json), label ->
// machine (machines.ts), and the /trend fold (data.ts), on the day-rollup
// ../trend.json (14 days of cells Oct 22 – Nov 4, March 1 in the daily totals
// only) and small synthetic answers (./synthetic.ts).
import { CostTrendSchema } from "lib/api/tests/cost/types";
import {
  CAPACITY_MAP,
  capacityOf,
  parseCapacityMap,
  UNMAPPED,
} from "lib/tests/cost/backpressure/capacity";
import {
  defaultSelected,
  olKey,
  prepare,
  provisionalFromAt,
  withMachines,
} from "lib/tests/cost/backpressure/data";
import {
  estimateMachine,
  labelMachines,
  type MachinesInput,
} from "lib/tests/cost/backpressure/machines";
import TREND_JSON from "../trend.json";
import { testCapacity, trendOf } from "./synthetic";

const answer = CostTrendSchema.parse(TREND_JSON);

describe("capacity map", () => {
  it("records its source and maps runner labels to buckets", () => {
    expect(CAPACITY_MAP.version).toBe(1);
    expect(CAPACITY_MAP.source.ci_infra_sha).toMatch(/^[0-9a-f]{7,}$/);
    const got = (label: string) => {
      const c = capacityOf(label);
      return [c.bucket, c.source];
    };
    expect(got("mt-l-x86iavx512-16-128")).toEqual(["elastic_cpu", "osdc"]);
    expect(got("lf-l-x86aavx2-11-41-l4")).toEqual(["elastic_gpu", "osdc"]);
    expect(got("mt-l-x86iamx-22-225-h100")).toEqual(["fixed", "osdc_reserved"]);
    expect(got("lf.linux.2xlarge")).toEqual(["elastic_cpu", "scale_config"]);
    expect(got("linux.rocm.gpu.mi300.1")).toEqual(["fixed", "default"]);
    expect(capacityOf("not-a-runner")).toBe(UNMAPPED);
  });

  it("reads an entry it doesn't understand as unmapped", () => {
    const map = parseCapacityMap({
      version: 1,
      source: { ci_infra_sha: "0" },
      labels: {
        a: { bucket: "elastic_cpu", source: "osdc", reason: "r" },
        b: { bucket: "spot", source: "osdc", reason: "r" },
        c: { bucket: "fixed", source: "guess", reason: "r" },
      },
    });
    expect([...map.labels.keys()]).toEqual(["a"]);
  });
});

describe("machines", () => {
  const list: MachinesInput["machines"] = [
    {
      machine: "Linux x86_64 avx512",
      family: "Linux CPU",
      short: "x86_64 avx512",
      labels: [],
    },
    {
      machine: "Linux x86_64 amx",
      family: "Linux CPU",
      short: "x86_64 amx",
      labels: [],
    },
    { machine: "NVIDIA L4", family: "CUDA", short: "L4", labels: [] },
  ];
  const row = (label: string, machine: string, runner_hours: number) => ({
    label,
    machine,
    runner_hours,
  });

  it("prefers the accelerator, else the machine with the most hours", () => {
    const got = labelMachines(["gpu", "cpu", "tie", "a,b"], {
      machines: list,
      rows: [
        row("gpu", "Linux x86_64 avx512", 100),
        row("gpu", "NVIDIA L4", 10),
        row("cpu", "Linux x86_64 avx512", 5),
        row("cpu", "Linux x86_64 amx", 4),
        row("cpu", "Linux x86_64 amx", 3),
        row("cpu", "", 50), // no machine
        row("tie", "Linux x86_64 amx", 2),
        row("tie", "Linux x86_64 avx512", 2),
        row("a,b", "NVIDIA L4", 1),
      ],
    });
    expect(got.get("gpu")).toEqual({
      machine: "NVIDIA L4",
      family: "CUDA",
      short: "L4",
      machineSource: "environment",
    });
    expect(got.get("cpu")!.machine).toBe("Linux x86_64 amx");
    expect(got.get("tie")!.machine).toBe("Linux x86_64 amx");
    expect(got.get("a,b")!.machine).toBe("NVIDIA L4");
  });

  it("estimates a machine from the label's name without reports", () => {
    expect(estimateMachine("mt-l-x86iavx512-45-172-t4-4")).toBe("Tesla T4");
    expect(estimateMachine("linux.rocm.gpu.mi300.4")).toBe(
      "AMD Instinct MI300X"
    );
    expect(estimateMachine("amd-dpx-linux.rocm.gpu.gfx950.2")).toBe(
      "AMD Instinct MI350X VF"
    );
    expect(estimateMachine("lf.linux.arm64.m8g.4xlarge")).toBe(
      "Linux aarch64 sve128"
    );
    expect(estimateMachine("lf.linux.c7i.2xlarge")).toBe("Linux x86_64 amx");
    expect(estimateMachine("linux.12xlarge")).toBe("Linux x86_64 avx512");
    const got = labelMachines(
      ["mt-l-x86aavx2-11-41-l4", "linux.s390x", "linux.idc.xpu"],
      null
    );
    expect([...got.values()]).toEqual([
      {
        machine: "NVIDIA L4",
        family: "CUDA",
        short: "L4",
        machineSource: "estimated",
      },
      {
        machine: "s390x",
        family: "Linux CPU",
        short: "s390x",
        machineSource: "estimated",
      },
      {
        machine: "linux.idc.xpu",
        family: "Other",
        short: "linux.idc.xpu",
        machineSource: "estimated",
      },
    ]);
  });
});

describe("prepare", () => {
  it("folds owner x label push:main hours on the periods' days", () => {
    const prep = prepare(answer, { now: Date.parse("2026-11-05T08:00:00Z") });
    // March 1 is before the periods; Nov 4 is the last whole day.
    expect([prep.firstDay, prep.lastWhole, prep.days.length]).toEqual([
      "2026-10-22",
      "2026-11-04",
      14,
    ]);
    expect(prep.pushes.slice(0, 2)).toEqual([10, 10]);
    expect(prep.available.every(Boolean)).toBe(true);
    // Nov 1 settled at Nov 4 21:30 UTC; Nov 2 not by Nov 5 08:00.
    expect(prep.provisionalFrom).toBe("2026-11-02");
    let main = 0;
    for (const [, , , , m] of answer.cells) main += m ?? 0;
    let folded = 0;
    prep.ol.forEach((a) => a.forEach((h) => (folded += h)));
    expect(folded).toBeCloseTo(main, 9);
    const dynamoCpu = prep.ol.get(olKey(prep, 0, 0))!;
    expect(dynamoCpu[prep.days.indexOf("2026-10-28")]).toBe(5);
    expect(
      prep.labels.map((l) => [l.bucket, l.machine, l.machineSource])
    ).toEqual([
      ["elastic_cpu", "Linux x86_64 avx512", "estimated"],
      ["elastic_gpu", "NVIDIA L4", "estimated"],
      ["elastic_gpu", "NVIDIA A10G", "estimated"],
      ["fixed", "linux.idc.xpu", "estimated"],
    ]);
    expect(prep.machinesFrom).toBe("names");
    expect([...defaultSelected(prep, "capacity")]).toEqual([
      "elastic_cpu",
      "elastic_gpu",
    ]);
    expect([...defaultSelected(prep, "runner")]).toEqual([
      "l:mt-l-x86iavx512-16-128",
      "l:mt-l-x86aavx2-11-41-l4",
      "l:mt-l-x86aavx2-11-41-a10g",
    ]);
  });

  it("keeps the endpoint's hours unrounded", () => {
    const t = trendOf({
      start: "2026-11-02",
      days: 4,
      pushes: 10,
      lines: [
        { owner: "a", label: "cpu", hours: [0.125, 0.135, 0.0001, 1.234] },
        { owner: "a", label: "gpu", hours: [0.0049, 0, 0.0001, 0] },
        { owner: "b", label: "cpu", hours: [0.004, 0.004, 0.004, 0.004] },
      ],
    });
    const prep = prepare(t, { capacity: testCapacity(capacityOf) });
    expect(Array.from(prep.ol.get(olKey(prep, 0, 0))!)).toEqual([
      0.125, 0.135, 0.0001, 1.234,
    ]);
    expect(Array.from(prep.ol.get(olKey(prep, 1, 0))!)).toEqual([
      0.004, 0.004, 0.004, 0.004,
    ]);
    // Every runner-hour of the answer, before and after grouping.
    let main = 0;
    for (const [, , , , m] of t.cells) main += m ?? 0;
    const grouped = prep.grains.capacity.reduce((sum, g) => {
      prep.ol.forEach((a, key) => {
        if (g.labelSet.has(key % prep.stride)) a.forEach((h) => (sum += h));
      });
      return sum;
    }, 0);
    expect(grouped).toBeCloseTo(main, 12);
  });

  it("marks days missing from the daily totals or filling as not available", () => {
    const t = trendOf({
      start: "2026-11-02",
      days: 6,
      filling: 1,
      pushes: 10,
      lines: [
        {
          owner: "a",
          label: "cpu",
          hours: (d) => (d === "2026-11-06" ? 1 : 4),
        },
      ],
    });
    // 11-04 is missing from the daily totals: no pushes, hours kept for
    // inspection. 11-06 is still filling inside the range: its partial
    // hours are left out.
    t.daily.days.splice(2, 1);
    t.daily.pushes.splice(2, 1);
    t.daily.filling = ["2026-11-06", "2026-11-08"];
    const prep = prepare(t, { capacity: testCapacity(capacityOf) });
    expect(prep.days).toEqual([
      "2026-11-02",
      "2026-11-03",
      "2026-11-04",
      "2026-11-05",
      "2026-11-06",
      "2026-11-07",
    ]);
    expect(prep.filling).toEqual(["2026-11-06", "2026-11-08"]);
    expect(prep.available).toEqual([true, true, false, true, false, true]);
    expect(prep.pushes).toEqual([10, 10, 0, 10, 0, 10]);
    expect(Array.from(prep.ol.get(olKey(prep, 0, 0))!)).toEqual([
      4, 4, 4, 4, 0, 4,
    ]);
    // A day in the totals with no pushes is available (a zero-push day).
    const zero = trendOf({
      start: "2026-11-02",
      days: 3,
      pushes: [10, 0, 10],
      lines: [{ owner: "a", label: "cpu", hours: () => 4 }],
    });
    expect(prepare(zero).available).toEqual([true, true, true]);
  });

  it("reads provisional days off the clock: a day settles 3 days later at 21:30 UTC", () => {
    expect(provisionalFromAt(Date.parse("2026-12-06T03:26:00Z"))).toBe(
      "2026-12-03"
    );
    expect(provisionalFromAt(Date.parse("2026-12-06T21:29:59Z"))).toBe(
      "2026-12-03"
    );
    expect(provisionalFromAt(Date.parse("2026-12-06T21:30:00Z"))).toBe(
      "2026-12-04"
    );
    // The answer's end and filling days don't move it.
    const t = trendOf({
      start: "2026-11-02",
      days: 6,
      pushes: 10,
      lines: [{ owner: "a", label: "cpu", hours: () => 4 }],
    });
    const now = Date.parse("2026-11-08T22:00:00Z");
    expect(prepare(t, { now }).provisionalFrom).toBe("2026-11-06");
    const filling = trendOf({
      start: "2026-11-02",
      days: 5,
      filling: 1,
      pushes: 10,
      lines: [{ owner: "a", label: "cpu", hours: () => 4 }],
    });
    expect(prepare(filling, { now }).provisionalFrom).toBe("2026-11-06");
  });

  it("groups by machine, each machine in its first label's bucket", () => {
    const t = trendOf({
      start: "2026-11-02",
      days: 3,
      pushes: 10,
      lines: [
        { owner: "a", label: "cpu-l4", hours: () => 1 },
        { owner: "a", label: "gpu-l4", hours: () => 1 },
        { owner: "a", label: "cpu-x", hours: () => 1 },
      ],
    });
    const machines: MachinesInput = {
      machines: [
        { machine: "NVIDIA L4", family: "CUDA", short: "L4", labels: [] },
        {
          machine: "Linux x86_64 amx",
          family: "Linux CPU",
          short: "x86_64 amx",
          labels: [],
        },
      ],
      rows: [
        { label: "cpu-l4", machine: "NVIDIA L4", runner_hours: 1 },
        { label: "gpu-l4", machine: "NVIDIA L4", runner_hours: 1 },
        { label: "cpu-x", machine: "Linux x86_64 amx", runner_hours: 1 },
      ],
    };
    const byNames = prepare(t, { capacity: testCapacity(capacityOf) });
    const prep = withMachines(byNames, machines);
    expect(prep.ol).toBe(byNames.ol);
    expect(prep.machinesFrom).toBe("list");
    expect(
      prep.machines.map((m) => [m.name, m.bucket, m.mixed, m.cpu])
    ).toEqual([
      // by bucket, then family (CUDA before Linux CPU), then name
      ["NVIDIA L4", "elastic_cpu", true, false],
      ["Linux x86_64 amx", "elastic_cpu", false, true],
    ]);
    expect(prep.grains.machine.map((g) => [g.id, g.labels])).toEqual([
      ["m:NVIDIA L4", [0, 1]],
      ["m:Linux x86_64 amx", [2]],
    ]);
    expect(prep.grains.capacity.map((g) => g.labels)).toEqual([
      [0, 2],
      [1],
      [],
    ]);
  });

  it("makes the fixed bucket a CPU group only when every label is on a CPU", () => {
    const fixed = (labels: string[]) => {
      const t = trendOf({
        start: "2026-11-02",
        days: 1,
        pushes: 10,
        lines: labels.map((label) => ({ owner: "a", label, hours: () => 1 })),
      });
      return prepare(t).grains.capacity.find((g) => g.id === "fixed")!.cpu;
    };
    expect(fixed(["linux.s390x"])).toBe(true);
    expect(fixed(["linux.s390x", "linux.rocm.gpu.mi300.1"])).toBe(false);
  });
});
