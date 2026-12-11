import {
  Box,
  ButtonBase,
  Link,
  Stack,
  Typography,
  useTheme,
} from "@mui/material";
import TrendHoverCard from "components/tests/cost/trends/TrendHoverCard";
import type { BackendGroup } from "lib/tests/cost/backend";
import { backendPlot } from "lib/tests/cost/backendPlot";
import {
  costBackendFill,
  hatch,
  otherMachinesColor,
} from "lib/tests/cost/colors";
import { fineAmountLabel, hoursLabel, shareLabel } from "lib/tests/cost/query";
import { dayLabel } from "lib/tests/cost/select";
import { niceTicks } from "lib/tests/cost/ticks";
import { useState } from "react";

const HOUR = 3_600_000;
const PLOT_HEIGHT = 220;
const formatHours = (ms: number) => fineAmountLabel("hours", ms / HOUR);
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
  const [selected, setSelected] = useState<string>();
  const [hover, setHover] = useState<{
    key: string;
    day: string;
    anchor: HTMLElement;
  }>();
  const [legendFocus, setLegendFocus] = useState<string>();
  const [legendPick, setLegendPick] = useState<string>();
  const emphasis = legendFocus ?? legendPick;
  const active = groups.find((g) => keyOf(g) === selected);
  const { columns, legend, order } = backendPlot(groups, days);
  const gray = otherMachinesColor(theme);
  const fill = (name: string) => {
    const rank = order.get(name);
    return rank !== undefined
      ? costBackendFill(theme, rank)
      : name === "Unclassified"
      ? hatch(gray)
      : gray;
  };
  const ticks = niceTicks(Math.max(...columns.map(({ ms }) => ms / HOUR)));
  const scale = ticks[ticks.length - 1] * HOUR;
  const hoverColumn = columns.find(({ day }) => day === hover?.day);

  return (
    <Stack spacing={1}>
      <Box sx={{ overflowX: "auto", pt: 1 }}>
        <Box
          sx={{
            display: "flex",
            minWidth: days.length * 48 + 58,
            position: "relative",
          }}
        >
          {ticks.map((tick) => (
            <Box
              key={tick}
              aria-hidden
              sx={{
                position: "absolute",
                top: PLOT_HEIGHT * (1 - (tick * HOUR) / scale),
                left: 0,
                right: 0,
                display: "flex",
                alignItems: "center",
                transform: "translateY(-50%)",
                pointerEvents: "none",
              }}
            >
              <Typography
                variant="caption"
                color="text.secondary"
                sx={{ width: 50, mr: 1, textAlign: "right" }}
              >
                {tick < 1 && tick > 0 ? tick : hoursLabel(tick)} h
              </Typography>
              <Box sx={{ flex: 1, borderTop: 1, borderColor: "divider" }} />
            </Box>
          ))}
          <Box sx={{ width: 58, flexShrink: 0 }} />
          {columns.map(({ day, rows, ms }) => (
            <Box
              key={day}
              sx={{ flex: 1, minWidth: 0, textAlign: "center", zIndex: 1 }}
            >
              <Box
                sx={{
                  height: PLOT_HEIGHT,
                  display: "flex",
                  alignItems: "flex-end",
                  mx: "13%",
                }}
              >
                <Box
                  sx={{
                    width: "100%",
                    display: "flex",
                    flexDirection: "column-reverse",
                    height: `${(ms / scale) * 100}%`,
                  }}
                >
                  {rows.map((row) => {
                    const key = keyOf(row);
                    const show = (anchor: HTMLElement) =>
                      setHover({ key, day, anchor });
                    return (
                      <Box
                        component="button"
                        type="button"
                        key={key}
                        aria-label={`${
                          row.backend
                        } on ${day} UTC: ${formatHours(
                          row.runner_ms
                        )}. Show jobs`}
                        aria-pressed={selected === key}
                        onPointerEnter={(e) => {
                          if (e.pointerType !== "touch") show(e.currentTarget);
                        }}
                        onPointerLeave={() => setHover(undefined)}
                        onFocus={(e) => {
                          if (e.currentTarget.matches(":focus-visible"))
                            show(e.currentTarget);
                        }}
                        onBlur={() => setHover(undefined)}
                        onKeyDown={(e) => {
                          if (e.key === "Escape") setHover(undefined);
                        }}
                        onClick={() => {
                          setSelected(selected === key ? undefined : key);
                          setHover(undefined);
                        }}
                        sx={{
                          flex: row.runner_ms,
                          minHeight: 0,
                          border: 0,
                          p: 0,
                          background: fill(row.backend),
                          cursor: "pointer",
                          opacity:
                            emphasis && emphasis !== row.backend ? 0.25 : 1,
                          "&:focus-visible, &:hover, &[aria-pressed=true]": {
                            outline: `2px solid ${theme.palette.text.primary}`,
                            outlineOffset: "-2px",
                          },
                        }}
                      />
                    );
                  })}
                </Box>
              </Box>
              <Typography
                variant="caption"
                component="div"
                color="text.secondary"
                sx={{ mt: 0.5 }}
              >
                {dayLabel(day)}
              </Typography>
              {ms === 0 && (
                <Typography variant="caption" color="text.secondary">
                  No data
                </Typography>
              )}
            </Box>
          ))}
        </Box>
      </Box>
      <Stack direction="row" flexWrap="wrap" gap={0.75}>
        {legend.map(([label, ms]) => (
          <ButtonBase
            key={label}
            aria-label={`Highlight ${label}`}
            aria-pressed={legendPick === label}
            onMouseEnter={() => setLegendFocus(label)}
            onMouseLeave={() => setLegendFocus(undefined)}
            onFocus={() => setLegendFocus(label)}
            onBlur={() => setLegendFocus(undefined)}
            onClick={() => {
              setLegendPick(legendPick === label ? undefined : label);
              setLegendFocus(undefined);
            }}
            sx={{
              typography: "caption",
              color: "text.secondary",
              px: 0.5,
              borderRadius: 0.5,
              "&.Mui-focusVisible, &[aria-pressed=true]": {
                outline: `1px solid ${theme.palette.text.secondary}`,
              },
            }}
          >
            <Box
              component="span"
              aria-hidden
              sx={{
                width: 11,
                height: 11,
                mr: 0.5,
                background: fill(label),
                borderRadius: "2px",
              }}
            />
            {label} · {formatHours(ms)}
          </ButtonBase>
        ))}
      </Stack>
      {hover && hoverColumn && (
        <TrendHoverCard anchor={hover.anchor} placement="right-start">
          <Box>
            <Stack
              direction="row"
              justifyContent="space-between"
              gap={1}
              sx={{ typography: "body2", fontWeight: 600, mb: 0.5 }}
            >
              <span>{dayLabel(hover.day)} UTC</span>
              <span>{formatHours(hoverColumn.ms)}</span>
            </Stack>
            {hoverColumn.rows.map((row) => (
              <Box
                key={row.backend}
                sx={{
                  display: "grid",
                  gridTemplateColumns: "12px 1fr auto 36px",
                  alignItems: "center",
                  columnGap: 1,
                  typography: "caption",
                  lineHeight: "18px",
                  fontWeight: keyOf(row) === hover.key ? 700 : undefined,
                }}
              >
                <Box
                  sx={{
                    width: 10,
                    height: 10,
                    background: fill(row.backend),
                    borderRadius: "2px",
                  }}
                />
                <span>{row.backend}</span>
                <Box component="span" sx={{ textAlign: "right" }}>
                  {formatHours(row.runner_ms)}
                </Box>
                <Box
                  component="span"
                  sx={{ color: "text.secondary", textAlign: "right" }}
                >
                  {shareLabel(row.runner_ms / hoverColumn.ms)}
                </Box>
              </Box>
            ))}
            <Typography
              variant="caption"
              component="div"
              color="text.secondary"
              sx={{ borderTop: 1, borderColor: "divider", mt: 0.5, pt: 0.5 }}
            >
              Select a segment to see its longest jobs
            </Typography>
          </Box>
        </TrendHoverCard>
      )}
      {active && (
        <Box sx={{ typography: "body2" }}>
          <strong>
            {active.backend} · {active.day} UTC
          </strong>
          {` — showing ${active.jobs.length} of ${active.count.toLocaleString(
            "en-US"
          )} jobs by runner time`}
          <Box
            component="ul"
            sx={{ my: 0.5, pl: 2.5, overflowWrap: "anywhere" }}
          >
            {active.jobs.map((job) => (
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
