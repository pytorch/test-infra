import { Box, Link, Stack, Typography, useTheme } from "@mui/material";
import CostFrame from "components/tests/cost/CostFrame";
import type { CommitJob } from "lib/api/tests/commit/jobs/types";
import {
  BACKEND_NAMES,
  commitBackendGroups,
  EXECUTORCH_REPO,
  type Backend,
  type BackendGroup,
} from "lib/tests/cost/backend";
import { useMemo, useState } from "react";

export function CommitBackendHistogram({ jobs }: { jobs: CommitJob[] }) {
  const [open, setOpen] = useState(false);
  const groups = useMemo(
    () => (open ? commitBackendGroups(jobs) : []),
    [jobs, open]
  );
  return (
    <CostFrame
      title="Backend runner-hours"
      note="· this commit · completed jobs only"
      open={open}
      onOpenChange={setOpen}
    >
      {groups.length ? (
        <BackendHistogram groups={groups} />
      ) : (
        <Typography role="status">
          No completed jobs reported for this commit.
        </Typography>
      )}
    </CostFrame>
  );
}

const formatHours = (ms: number) =>
  ms < 36_000
    ? "<0.01 h"
    : `${(ms / 3_600_000).toLocaleString("en-US", {
        maximumFractionDigits: 2,
      })} h`;

// Cost bins by UTC day; Tests bins by backend for one commit. Both use the
// same runner-hours scale, colors and keyboard-accessible segment drill.
export default function BackendHistogram({
  groups,
  days,
}: {
  groups: BackendGroup[];
  days?: string[];
}) {
  const theme = useTheme();
  const [active, setActive] = useState<string>();
  const key = (group: BackendGroup) => `${group.day}:${group.backend}`;
  const selected = groups.find((g) => key(g) === active);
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
  const columns = days
    ? days.map((day) => ({
        label: day.slice(5),
        groups: groups
          .filter((g) => g.day === day)
          .sort((a, b) => order.get(a.backend)! - order.get(b.backend)!),
      }))
    : groups.map((g) => ({ label: g.backend, groups: [g] }));
  const amounts = columns.map((column) =>
    column.groups.reduce((n, g) => n + g.runner_ms, 0)
  );
  const max = Math.max(1, ...amounts);
  return (
    <Stack spacing={1}>
      <Box sx={{ overflowX: "auto" }}>
        <Box
          sx={{
            display: "flex",
            gap: 1,
            minWidth: columns.length * (days ? 48 : 82),
          }}
        >
          {columns.map((column, i) => (
            <Box
              key={column.label}
              sx={{ flex: 1, minWidth: 0, textAlign: "center" }}
            >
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
                    height: `${(amounts[i] / max) * 100}%`,
                  }}
                >
                  {column.groups.map((g) => {
                    const label = `${g.backend}${
                      g.day ? ` on ${g.day} UTC` : ""
                    }: ${formatHours(g.runner_ms)}. Show jobs`;
                    return (
                      <Box
                        component="button"
                        type="button"
                        key={key(g)}
                        title={label}
                        aria-label={label}
                        aria-pressed={active === key(g)}
                        onClick={() =>
                          setActive(active === key(g) ? undefined : key(g))
                        }
                        sx={{
                          flex: g.runner_ms,
                          minHeight: 0,
                          border: 0,
                          p: 0,
                          bgcolor: color(g.backend),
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
                {column.label}
              </Typography>
              <Typography variant="caption" color="text.secondary">
                {amounts[i] > 0 ? formatHours(amounts[i]) : "No data"}
              </Typography>
            </Box>
          ))}
        </Box>
      </Box>
      {days && (
        <Stack direction="row" flexWrap="wrap" gap={1}>
          {ranked.map(([backend, amount]) => (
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
              {backend} · {formatHours(amount)}
            </Typography>
          ))}
        </Stack>
      )}
      {selected && (
        <Box sx={{ typography: "body2" }}>
          <strong>
            {selected.backend}
            {selected.day ? ` · ${selected.day} UTC` : ""}
          </strong>
          {` — showing ${selected.jobs.length} of ${selected.count} jobs by runner time`}
          <Box
            component="ul"
            sx={{ my: 0.5, pl: 2.5, overflowWrap: "anywhere" }}
          >
            {selected.jobs.map((j) => (
              <li key={j.id}>
                <Link
                  href={`https://github.com/${EXECUTORCH_REPO}/actions/runs/${j.run_id}/job/${j.id}`}
                >
                  {j.name}
                </Link>
                {" · "}
                {formatHours(j.runner_ms)}
              </li>
            ))}
          </Box>
        </Box>
      )}
    </Stack>
  );
}
