import { Box, Link, Stack, Typography, useTheme } from "@mui/material";
import {
  BACKEND_NAMES,
  type Backend,
  type BackendGroup,
} from "lib/tests/cost/backend";
import { useState } from "react";

const formatHours = (ms: number) =>
  ms < 36_000
    ? "<0.01 h"
    : `${(ms / 3_600_000).toLocaleString("en-US", {
        maximumFractionDigits: 2,
      })} h`;
const keyOf = ({ day, backend }: BackendGroup) => `${day}:${backend}`;

export default function BackendHistogram({
  repo,
  groups,
  days,
}: {
  repo: string;
  groups: BackendGroup[];
  days: string[];
}) {
  const theme = useTheme();
  const [active, setActive] = useState<string>();
  const selected = groups.find((g) => keyOf(g) === active);
  const totals = new Map<Backend, number>();
  for (const g of groups)
    totals.set(g.backend, (totals.get(g.backend) ?? 0) + g.runner_ms);
  const ranked = [...totals].sort(
    ([a, x], [b, y]) => y - x || a.localeCompare(b)
  );
  const order = new Map(ranked.map(([backend], i) => [backend, i]));
  const color = (backend: Backend) =>
    backend === "Unclassified"
      ? theme.palette.text.secondary
      : `hsl(${
          Math.round(BACKEND_NAMES.indexOf(backend) * 137.508) % 360
        }, 58%, ${theme.palette.mode === "dark" ? "61%" : "40%"})`;
  const columns = days.map((day) => {
    const rows = groups
      .filter((g) => g.day === day)
      .sort((a, b) => order.get(a.backend)! - order.get(b.backend)!);
    return { day, rows, ms: rows.reduce((n, row) => n + row.runner_ms, 0) };
  });
  const max = Math.max(1, ...columns.map(({ ms }) => ms));
  return (
    <Stack spacing={1}>
      <Box sx={{ overflowX: "auto" }}>
        <Box sx={{ display: "flex", gap: 1, minWidth: days.length * 48 }}>
          {columns.map(({ day, rows, ms }) => (
            <Box key={day} sx={{ flex: 1, minWidth: 0, textAlign: "center" }}>
              <Box
                sx={{
                  height: 126,
                  display: "flex",
                  alignItems: "flex-end",
                  borderBottom: 1,
                  borderColor: "divider",
                }}
              >
                <Box
                  sx={{
                    width: "100%",
                    display: "flex",
                    flexDirection: "column-reverse",
                    height: `${(ms / max) * 100}%`,
                  }}
                >
                  {rows.map((row) => {
                    const key = keyOf(row);
                    const label = `${row.backend} on ${day} UTC: ${formatHours(
                      row.runner_ms
                    )}. Show jobs`;
                    return (
                      <Box
                        component="button"
                        type="button"
                        key={key}
                        title={label}
                        aria-label={label}
                        aria-pressed={active === key}
                        onClick={() =>
                          setActive(active === key ? undefined : key)
                        }
                        sx={{
                          flex: row.runner_ms,
                          minHeight: 0,
                          border: 0,
                          p: 0,
                          bgcolor: color(row.backend),
                          cursor: "pointer",
                          "&:focus-visible, &[aria-pressed=true]": {
                            outline: `2px solid ${theme.palette.text.primary}`,
                            outlineOffset: "-2px",
                          },
                        }}
                      />
                    );
                  })}
                </Box>
              </Box>
              <Typography variant="caption" component="div">
                {day.slice(5)}
              </Typography>
              <Typography variant="caption" color="text.secondary">
                {ms > 0 ? formatHours(ms) : "No data"}
              </Typography>
            </Box>
          ))}
        </Box>
      </Box>
      <Stack direction="row" flexWrap="wrap" gap={1}>
        {ranked.map(([backend, ms]) => (
          <Typography key={backend} variant="caption">
            <Box
              component="span"
              aria-hidden
              sx={{
                display: "inline-block",
                width: 8,
                height: 8,
                mr: 0.5,
                bgcolor: color(backend),
              }}
            />
            {backend} · {formatHours(ms)}
          </Typography>
        ))}
      </Stack>
      {selected && (
        <Box sx={{ typography: "body2" }}>
          <strong>
            {selected.backend} · {selected.day} UTC
          </strong>
          {` — showing ${selected.jobs.length} of ${selected.count} jobs by runner time`}
          <Box
            component="ul"
            sx={{ my: 0.5, pl: 2.5, overflowWrap: "anywhere" }}
          >
            {selected.jobs.map((job) => (
              <li key={job.id}>
                <Link
                  href={`https://github.com/${repo}/actions/runs/${job.run_id}/job/${job.id}`}
                >
                  {job.name}
                </Link>
                {" · "}
                {formatHours(job.runner_ms)}
              </li>
            ))}
          </Box>
        </Box>
      )}
    </Stack>
  );
}
