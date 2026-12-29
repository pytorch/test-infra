// The capacity map (ci_cost/runner-label-buckets.json, written by
// tools/torchci/ci_cost/buckets.py): each kind of runner lands in its bucket,
// a label the map lacks reads as fixed and is flagged, and a job's runner
// labels are read without self-hosted.

import { readFileSync } from "fs";
import {
  CAPACITY_MAP,
  capacityLookup,
  capacityOf,
  parseCapacityMap,
  UNMAPPED,
} from "lib/tests/cost/capacity";
import * as path from "path";

describe("capacity map", () => {
  test("each source lands in its bucket", () => {
    const cases: [string, string, string][] = [
      ["mt-l-x86iavx512-16-128", "elastic_cpu", "osdc"],
      ["lf-l-arm64g4-16-62", "elastic_cpu", "osdc"],
      ["mt-l-x86aavx2-11-41-l4", "elastic_gpu", "osdc"],
      ["mt-l-x86iamx-22-225-h100", "fixed", "osdc_reserved"],
      ["windows.4xlarge.nonephemeral", "elastic_cpu", "scale_config"],
      // The canary fleets, including an LF canary-only GPU type.
      ["c.linux.2xlarge", "elastic_cpu", "scale_config"],
      ["lf.c.linux.g5.4xlarge.nvidia.gpu", "elastic_gpu", "scale_config"],
      ["lf.c.linux.16xlarge.nvidia.gpu", "elastic_gpu", "scale_config"],
      ["linux.rocm.gpu.mi350.dpx.1", "fixed", "default"],
      ["macos-m1-stable", "fixed", "default"],
    ];
    for (const [label, bucket, source] of cases) {
      expect([
        label,
        capacityOf(label).bucket,
        capacityOf(label).source,
      ]).toEqual([label, bucket, source]);
    }
    expect(CAPACITY_MAP.version).toBe(2);
    // The moved map records 8 hex digits; buckets update records all 40.
    expect(CAPACITY_MAP.source.ci_infra_sha).toMatch(
      /^[0-9a-f]{8}([0-9a-f]{32})?$/
    );
    expect(CAPACITY_MAP.prefixes).toEqual({
      osdc: ["c-mt-", "d-mt-", "lf-", "mt-"],
      scale_config: ["c.", "lf.", "lf.c."],
    });
  });

  test("a label the map lacks is fixed and flagged", () => {
    expect(capacityOf("linux.brand-new-runner")).toBe(UNMAPPED);
    expect(capacityOf("lf.c.linux.brand-new-runner")).toBe(UNMAPPED);
    expect(UNMAPPED).toMatchObject({ bucket: "fixed", source: "unmapped" });
  });

  test("runner labels are read without self-hosted", () => {
    expect(capacityOf("mt-l-x86aavx2-11-41-l4,self-hosted")).toBe(
      capacityOf("mt-l-x86aavx2-11-41-l4")
    );
    // Two real labels have no one bucket.
    expect(capacityOf("mt-l-x86aavx2-11-41-l4,mt-l-x86iavx512-16-128")).toBe(
      UNMAPPED
    );
  });

  test("an entry the page can't read counts as unmapped", () => {
    const map = parseCapacityMap({
      version: 2,
      source: { ci_infra_sha: "abc12345" },
      prefixes: { osdc: [], scale_config: [] },
      labels: {
        a: { bucket: "elastic_cpu", source: "osdc", reason: "r" },
        b: { bucket: "elastic_tpu", source: "osdc", reason: "r" },
        c: { bucket: "fixed", source: "guess", reason: "r" },
      },
    });
    expect([...map.labels.keys()]).toEqual(["a"]);
  });

  test("a scale-config alias the map lacks reads as its runner type", () => {
    const entry = {
      bucket: "elastic_gpu",
      source: "scale_config",
      reason: "r",
    };
    const lookup = capacityLookup(
      parseCapacityMap({
        version: 2,
        source: { ci_infra_sha: "abc12345" },
        prefixes: { osdc: ["mt-"], scale_config: ["c.", "lf.", "lf.c."] },
        labels: {
          "linux.gpu": entry,
          "c.linux.gpu": { ...entry, reason: "canary" },
          "linux.rocm": { bucket: "fixed", source: "default", reason: "r" },
          "l-cpu": { bucket: "elastic_cpu", source: "osdc", reason: "r" },
        },
      })
    );
    expect(lookup("c.linux.gpu").reason).toBe("canary");
    // The longest prefix: lf.c., not lf.
    expect(lookup("lf.c.linux.gpu,self-hosted").reason).toBe("r");
    // Only a scale-config runner type, and only scale-config prefixes.
    expect(lookup("lf.linux.rocm")).toBe(UNMAPPED);
    expect(lookup("mt-l-cpu")).toBe(UNMAPPED);
  });
});

// tools/torchci/tests/test_ci_cost_buckets.py writes this from its fixtures: a
// map built from labels as jobs report them, and what tools/torchci/ci_cost/buckets.py says
// each label (and some scale-config aliases the map lacks) reads as.
interface ReaderCases {
  map: Parameters<typeof parseCapacityMap>[0];
  expect: Record<string, { bucket: string; source: string; reason?: string }>;
}

const READER_CASES: ReaderCases = JSON.parse(
  readFileSync(
    path.resolve(
      __dirname,
      "..",
      "..",
      "..",
      "..",
      "tools",
      "torchci",
      "tests",
      "fixtures",
      "capacity_map",
      "reader_cases.json"
    ),
    "utf-8"
  )
);

describe("capacity map from the generator", () => {
  const lookup = capacityLookup(parseCapacityMap(READER_CASES.map));

  test("reads a non-empty fixture", () => {
    expect(Object.keys(READER_CASES.expect).length).toBeGreaterThan(0);
  });

  test.each(Object.entries(READER_CASES.expect))(
    "reads %s as torchci.ci_cost.buckets derives it",
    (label, want) => {
      const got = lookup(label);
      expect({ bucket: got.bucket, source: got.source }).toEqual({
        bucket: want.bucket,
        source: want.source,
      });
      if (want.reason !== undefined) expect(got.reason).toBe(want.reason);
    }
  );
});
