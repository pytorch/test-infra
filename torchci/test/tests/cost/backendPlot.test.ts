import type { Backend, BackendGroup } from "lib/tests/cost/backend";
import { backendPlot } from "lib/tests/cost/backendPlot";

const day = "2026-12-06";
const names: Backend[] = [
  "QNN",
  "CUDA",
  "XNNPACK",
  "MLX",
  "OpenVINO",
  "Vulkan",
  "TOSA",
  "WebGPU",
  "Ethos-U",
  "Cortex-M",
  "Core ML",
  "Core AI",
  "NXP",
  "Shared CI",
  "Unclassified",
];

test("keeps every backend and shared bucket separately ranked across the week", () => {
  const groups: BackendGroup[] = names.map((backend, i) => ({
    day,
    backend,
    runner_ms: names.length - i,
    count: 1,
    jobs: [],
  }));
  groups[groups.length - 1].runner_ms = 100;
  const { columns, order, legend } = backendPlot(groups, [day, "2026-12-07"]);
  expect(legend.map(([label]) => label)).toEqual(names);
  expect(order.has("Shared CI")).toBe(false);
  expect(order.has("Unclassified")).toBe(false);
  expect(columns[0].rows).toEqual(groups);
  expect(columns[0].ms).toBe(
    groups.reduce((sum, row) => sum + row.runner_ms, 0)
  );
  expect(columns[1]).toMatchObject({ ms: 0, rows: [] });
});
