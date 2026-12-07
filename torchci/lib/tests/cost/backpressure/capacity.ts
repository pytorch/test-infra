// Runner label -> capacity bucket, from capacityMap.json (written by
// tools/torchci/capacity_map.py). A label missing from the map reads as
// fixed and is flagged (source "unmapped").
import {
  type Capacity,
  type CapacitySource,
  isBucket,
} from "lib/tests/cost/backpressure/types";
import CAPACITY_JSON from "./capacityMap.json";

export interface CapacityMap {
  version: number;
  source: { ci_infra_sha: string };
  labels: ReadonlyMap<string, Capacity>;
}

const SOURCES: readonly CapacitySource[] = [
  "osdc",
  "osdc_reserved",
  "scale_config",
  "default",
];

export function parseCapacityMap(json: {
  version: number;
  source: { ci_infra_sha: string };
  labels: Record<string, { bucket: string; source: string; reason: string }>;
}): CapacityMap {
  const labels = new Map<string, Capacity>();
  for (const [label, e] of Object.entries(json.labels)) {
    const source = SOURCES.find((s) => s === e.source);
    // An entry this page can't read counts as unmapped.
    if (isBucket(e.bucket) && source)
      labels.set(label, { bucket: e.bucket, source, reason: e.reason });
  }
  return { version: json.version, source: json.source, labels };
}

export const CAPACITY_MAP: CapacityMap = parseCapacityMap(CAPACITY_JSON);

export const UNMAPPED: Capacity = {
  bucket: "fixed",
  source: "unmapped",
  reason: "not in the capacity map",
};

export type CapacityLookup = (_label: string) => Capacity;

export const capacityOf: CapacityLookup = (label) =>
  CAPACITY_MAP.labels.get(label) ?? UNMAPPED;
