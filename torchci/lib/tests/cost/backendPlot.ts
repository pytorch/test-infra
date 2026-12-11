import type { BackendGroup } from "lib/tests/cost/backend";

// Rank once across the whole week so each backend keeps its paint and stack
// order every day. Neutrals don't displace a backend from the solid colors.
export function backendPlot(groups: BackendGroup[], days: string[]) {
  const totals = new Map<string, number>();
  for (const row of groups) {
    totals.set(row.backend, (totals.get(row.backend) ?? 0) + row.runner_ms);
  }
  const neutrals = ["Shared CI", "Unclassified"];
  const ranked = [...totals]
    .filter(([name]) => !neutrals.includes(name))
    .sort(([a, x], [b, y]) => y - x || a.localeCompare(b));
  const order = new Map(ranked.map(([name], i) => [name, i]));
  return {
    order,
    legend: [
      ...ranked,
      ...neutrals.flatMap((label) =>
        totals.has(label) ? [[label, totals.get(label)!] as const] : []
      ),
    ],
    columns: days.map((day) => {
      const rows = groups
        .filter((row) => row.day === day)
        .sort(
          (a, b) =>
            (order.get(a.backend) ??
              ranked.length + neutrals.indexOf(a.backend)) -
            (order.get(b.backend) ??
              ranked.length + neutrals.indexOf(b.backend))
        );
      return {
        day,
        rows,
        ms: rows.reduce((sum, row) => sum + row.runner_ms, 0),
      };
    }),
  };
}
