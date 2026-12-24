import type { BackendGroup } from "lib/tests/cost/backend";

export const OTHER_BACKENDS = "Other backends";
const NEUTRALS = ["Shared CI", "Unclassified"];
const TOP_BACKENDS = 6;

// Rank once for the entire window. Focusing a small backend never changes
// the leading six or the total height of any bar.
export function backendPlot(
  groups: BackendGroup[],
  days: string[],
  focus?: string
) {
  const totals = new Map<string, number>();
  const inWindow = new Set(days);
  for (const row of groups) {
    if (!inWindow.has(row.day)) continue;
    totals.set(row.backend, (totals.get(row.backend) ?? 0) + row.runner_ms);
  }
  const ranked = [...totals]
    .filter(([name]) => !NEUTRALS.includes(name))
    .sort(([a, x], [b, y]) => y - x || a.localeCompare(b));
  const top = ranked.slice(0, TOP_BACKENDS);
  const others = ranked.slice(TOP_BACKENDS);
  const focused = others.find(([name]) => name === focus);
  const order = new Map(top.map(([name], i) => [name, i]));
  if (focused) order.set(focused[0], TOP_BACKENDS);
  const otherNames = new Set(others.map(([name]) => name));
  const remainder = others.reduce(
    (sum, [name, ms]) => (name === focused?.[0] ? sum : sum + ms),
    0
  );
  const legend = [
    ...top,
    ...(focused ? [focused] : []),
    ...(others.length > 0 ? [[OTHER_BACKENDS, remainder] as const] : []),
    ...NEUTRALS.flatMap((name) => {
      const ms = totals.get(name);
      return ms === undefined ? [] : [[name, ms] as const];
    }),
  ];
  return {
    order,
    legend,
    others,
    columns: days.map((day) => {
      const all = groups.filter((row) => row.day === day);
      const members = all
        .filter(
          ({ backend }) => otherNames.has(backend) && backend !== focused?.[0]
        )
        .sort(
          (a, b) =>
            b.runner_ms - a.runner_ms || a.backend.localeCompare(b.backend)
        );
      const byBackend = new Map(all.map((row) => [row.backend, row]));
      const rows = legend.flatMap(([backend]): BackendGroup[] => {
        if (backend === OTHER_BACKENDS && members.length > 0) {
          return [
            {
              day,
              backend,
              runner_ms: members.reduce((sum, row) => sum + row.runner_ms, 0),
              count: members.reduce((sum, row) => sum + row.count, 0),
              families: [],
            },
          ];
        }
        const row = byBackend.get(backend);
        return row ? [row] : [];
      });
      return {
        day,
        rows,
        members,
        ms: all.reduce((sum, row) => sum + row.runner_ms, 0),
      };
    }),
  };
}
