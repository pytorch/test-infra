import type { Backend, BackendGroup } from "lib/tests/cost/backend";
import { backendPlot, OTHER_BACKENDS } from "lib/tests/cost/backendPlot";

const days = ["2026-12-06", "2026-12-07", "2026-12-08"];
const names: Backend[] = [
  "QNN",
  "CUDA",
  "XNNPACK",
  "MLX",
  "OpenVINO",
  "Vulkan",
  "TOSA",
  "WebGPU",
];
const group = (
  day: string,
  backend: Backend,
  runner_ms: number
): BackendGroup => ({ day, backend, runner_ms, count: 1, families: [] });
const groups = [
  ...names.map((name, i) => group(days[0], name, 100 - i * 10)),
  group(days[1], "TOSA", 45), // TOSA overtakes Vulkan for the window, not just its spike day.
  group(days[0], "Shared CI", 1000),
  group(days[1], "Unclassified", 2000),
  group("2026-12-05", "WebGPU", 9999),
];

test("ranks the top six over the displayed week and preserves the other totals and missing days", () => {
  const { columns, order, legend, others } = backendPlot(groups, days);
  expect([...order.keys()]).toEqual([
    "QNN",
    "CUDA",
    "TOSA",
    "XNNPACK",
    "MLX",
    "OpenVINO",
  ]);
  expect(others).toEqual([
    ["Vulkan", 50],
    ["WebGPU", 30],
  ]);
  expect(legend.slice(-3)).toEqual([
    [OTHER_BACKENDS, 80],
    ["Shared CI", 1000],
    ["Unclassified", 2000],
  ]);
  expect(columns[0].members.map(({ backend }) => backend)).toEqual([
    "Vulkan",
    "WebGPU",
  ]);
  expect(
    columns[0].rows.find(({ backend }) => backend === OTHER_BACKENDS)
  ).toMatchObject({ runner_ms: 80, count: 2 });
  expect(columns[1].rows.map(({ backend }) => backend)).toEqual([
    "TOSA",
    "Unclassified",
  ]);
  expect(columns[2]).toMatchObject({ ms: 0, rows: [] });
});

test("focusing a smaller backend does not reorder the leaders or double-count its hours", () => {
  const base = backendPlot(groups, days);
  const { columns, order, legend } = backendPlot(groups, days, "WebGPU");
  expect([...order.entries()].slice(0, 6)).toEqual([...base.order.entries()]);
  expect(legend).toContainEqual(["WebGPU", 30]);
  expect(legend).toContainEqual([OTHER_BACKENDS, 50]);
  expect(columns[0].members.map(({ backend }) => backend)).toEqual(["Vulkan"]);
  for (const [i, column] of columns.entries()) {
    expect(column.ms).toBe(base.columns[i].ms);
    expect(column.rows.reduce((sum, row) => sum + row.runner_ms, 0)).toBe(
      column.ms
    );
  }
});

test("omits Other backends when six or fewer named backends are present", () => {
  const { legend, others } = backendPlot([group(days[0], "QNN", 10)], days);
  expect(legend).toEqual([["QNN", 10]]);
  expect(others).toEqual([]);
});
