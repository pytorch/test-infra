// Runner label -> capacity bucket, from ci_cost/runner-label-buckets.json
// (written by python3 -m torchci.ci_cost buckets update from the runner
// definitions): elastic CPU and elastic GPU are autoscaled runners, fixed is
// everything else. A label missing from the map reads as fixed and is flagged
// (source "unmapped"), so a new runner shows up rather than vanishing from a
// bucket.
import { priceKey } from "lib/tests/cost/rates";
import CAPACITY_JSON from "../../../../ci_cost/runner-label-buckets.json";

// The buckets in their fixed order. Not runnerHours.ts' owner buckets
// (unattributed:*), which are pseudo-owners.
export const CAPACITY_BUCKETS = [
  "elastic_cpu",
  "elastic_gpu",
  "fixed",
] as const;
export type CapacityBucket = (typeof CAPACITY_BUCKETS)[number];
export const isCapacityBucket = (x: unknown): x is CapacityBucket =>
  (CAPACITY_BUCKETS as readonly unknown[]).includes(x);

export const CAPACITY_BUCKET_NAMES: Record<CapacityBucket, string> = {
  elastic_cpu: "Elastic CPU",
  elastic_gpu: "Elastic GPU",
  fixed: "Fixed",
};

// Where a label's bucket came from: an OSDC runner (osdc_reserved when its
// instance type is reserved), a scale-config runner type, neither (default),
// or not in the map at all (unmapped).
export type CapacitySource =
  | "osdc"
  | "osdc_reserved"
  | "scale_config"
  | "default"
  | "unmapped";

export interface Capacity {
  bucket: CapacityBucket;
  source: CapacitySource;
  reason: string;
}

// The label prefixes tools/torchci/ci_cost/buckets.py writes the map with:
// OSDC runner prefixes, and the scale configs' runner-type prefixes (lf., c.,
// lf.c.).
export interface CapacityPrefixes {
  osdc: readonly string[];
  scale_config: readonly string[];
}

export interface CapacityMap {
  version: number;
  source: { ci_infra_sha: string };
  prefixes: CapacityPrefixes;
  labels: ReadonlyMap<string, Capacity>;
}

interface CapacityJson {
  version: number;
  source: { ci_infra_sha: string };
  prefixes: CapacityPrefixes;
  labels: Record<string, { bucket: string; source: string; reason: string }>;
}

const SOURCES: readonly CapacitySource[] = [
  "osdc",
  "osdc_reserved",
  "scale_config",
  "default",
];

export function parseCapacityMap(json: CapacityJson): CapacityMap {
  const labels = new Map<string, Capacity>();
  for (const [label, e] of Object.entries(json.labels)) {
    const source = SOURCES.find((s) => s === e.source);
    // An entry this page can't read counts as unmapped.
    if (isCapacityBucket(e.bucket) && source)
      labels.set(label, { bucket: e.bucket, source, reason: e.reason });
  }
  return {
    version: json.version,
    source: json.source,
    prefixes: json.prefixes,
    labels,
  };
}

export const CAPACITY_MAP: CapacityMap = parseCapacityMap(CAPACITY_JSON);

export const UNMAPPED: Capacity = {
  bucket: "fixed",
  source: "unmapped",
  reason: "not in the capacity map",
};

export type CapacityLookup = (_label: string) => Capacity;

// A label as the cost answers write it (runner labels, comma-separated) is
// read by its one label without self-hosted, as rates price it (priceKey) and
// tools/torchci/ci_cost/buckets.py lists it. A scale-config alias the map
// lacks reads as its runner type, as buckets.py derives it: without its
// longest prefix.
export function capacityLookup(map: CapacityMap): CapacityLookup {
  const prefixes = map.prefixes.scale_config
    .filter((p) => p !== "")
    .sort((a, b) => b.length - a.length);
  return (label) => {
    const key = priceKey(label);
    if (key === null) return UNMAPPED;
    const entry = map.labels.get(key);
    if (entry) return entry;
    const prefix = prefixes.find((p) => key.startsWith(p));
    const base =
      prefix === undefined
        ? undefined
        : map.labels.get(key.slice(prefix.length));
    return base?.source === "scale_config" ? base : UNMAPPED;
  };
}

export const capacityOf: CapacityLookup = capacityLookup(CAPACITY_MAP);
