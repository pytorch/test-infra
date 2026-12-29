import { Box, Paper, useTheme } from "@mui/material";
import type { DayRange } from "lib/api/tests/cost/contracts";
import { CAPACITY_BUCKET_NAMES } from "lib/tests/cost/capacity";
import type { BucketGrowth, GrowthCalendar } from "lib/tests/cost/growth";
import { bucketColor, openColor } from "lib/tests/cost/growthColors";
import {
  isWeekend,
  pctOver,
  pctText,
  perCommitText,
  riseText,
  weekdayLabel,
  windowPushes,
} from "lib/tests/cost/growthView";
import { rangeText } from "lib/tests/cost/select";

export interface GrowthTooltipProps {
  calendar: GrowthCalendar;
  // The buckets the chart draws.
  growth: readonly BucketGrowth[];
  index: number;
  window: number;
  // The baseline band's days, while the chart draws it.
  baseline: DayRange | null;
  // Where it sits in the chart, in px: beside the crosshair, on the side
  // with room.
  left?: number;
  right?: number;
  top: number;
}

// The day under the crosshair: its date and pushes, then per bucket the
// N-day value, the day's own ratio, the baseline (starred when typed in),
// the open line and the value's change over the baseline in hours and
// percent, a red dot where it is above the open line; under them the days
// the value pools, or why the day has none.
export default function GrowthTooltip({
  calendar,
  growth,
  index,
  window,
  baseline,
  left,
  right,
  top,
}: GrowthTooltipProps) {
  const theme = useTheme();
  const red = openColor(theme);
  const day = calendar.days[index];
  const { first, pushes } = windowPushes(calendar, index, window);
  const valued = growth.some((g) => g.value[index] !== null);
  const notes: string[] = [];
  if (valued) {
    notes.push(
      `${window}d: ${rangeText({
        from: calendar.days[first],
        to: day,
      })}, ${pushes} pushes`
    );
  } else if (calendar.filling[index]) {
    notes.push("still filling: in no value yet");
  } else {
    notes.push(`no ${window}d value: needs ${window} whole days`);
  }
  if (baseline !== null && day >= baseline.from && day <= baseline.to) {
    notes.push("inside baseline");
  }
  if (growth.some((g) => g.entered)) notes.push("* entered");
  const cell = { textAlign: "right", pl: 1.5, py: "2px", whiteSpace: "nowrap" };
  const head = {
    ...cell,
    fontWeight: 500,
    fontSize: 11,
    color: "text.secondary",
  };
  return (
    <Paper
      elevation={8}
      sx={{
        position: "absolute",
        zIndex: 2,
        pointerEvents: "none",
        left,
        right,
        top,
        px: 1.25,
        pt: 1,
        pb: 0.875,
        fontSize: 12.5,
        minWidth: 300,
        border: `1px solid ${theme.palette.divider}`,
        borderRadius: "6px",
      }}
    >
      <Box
        sx={{
          display: "flex",
          justifyContent: "space-between",
          gap: 2,
          mb: 0.5,
        }}
      >
        <Box component="b" sx={{ fontWeight: 600 }}>
          {weekdayLabel(day)}
          {isWeekend(day) ? " · weekend" : ""}
        </Box>
        <Box component="span" sx={{ color: "text.secondary" }}>
          {calendar.totals[index]
            ? `${calendar.pushes[index]} pushes that day`
            : "no daily totals"}
        </Box>
      </Box>
      <Box
        component="table"
        sx={{
          backgroundColor: "transparent",
          borderCollapse: "collapse",
          fontVariantNumeric: "tabular-nums",
          "& td:first-of-type, & th:first-of-type": {
            textAlign: "left",
            pl: 0,
          },
        }}
      >
        <thead>
          <tr>
            <Box component="th" sx={head} />
            <Box component="th" sx={head}>
              {window}d
            </Box>
            <Box component="th" sx={head}>
              day
            </Box>
            <Box component="th" sx={head}>
              baseline
            </Box>
            <Box component="th" sx={head}>
              open
            </Box>
            <Box component="th" sx={head} colSpan={2}>
              Δ vs baseline
            </Box>
          </tr>
        </thead>
        <tbody>
          {growth.map((g) => {
            const v = g.value[index];
            const change =
              v === null || g.baseline === null ? null : v - g.baseline;
            return (
              <tr key={g.bucket}>
                <Box component="td" sx={cell}>
                  <Box
                    component="i"
                    sx={{
                      display: "inline-block",
                      width: 10,
                      height: 10,
                      borderRadius: "2px",
                      mr: 0.75,
                      verticalAlign: "-1px",
                      backgroundColor: bucketColor(theme, g.bucket),
                    }}
                  />
                  {CAPACITY_BUCKET_NAMES[g.bucket]}
                </Box>
                <Box component="td" sx={{ ...cell, fontWeight: 600 }}>
                  {perCommitText(v)}
                </Box>
                <Box component="td" sx={{ ...cell, color: "text.secondary" }}>
                  {perCommitText(g.daily[index])}
                </Box>
                <Box component="td" sx={cell}>
                  {perCommitText(g.baseline)}
                  {g.entered ? "*" : ""}
                </Box>
                <Box component="td" sx={cell}>
                  {perCommitText(g.open)}
                </Box>
                <Box component="td" sx={cell}>
                  {g.above[index] && (
                    <Box
                      component="i"
                      aria-label="exceeds projected growth"
                      sx={{
                        display: "inline-block",
                        width: 8,
                        height: 8,
                        borderRadius: "50%",
                        mr: 0.625,
                        backgroundColor: red,
                      }}
                    />
                  )}
                  {change === null ? "—" : riseText(change)}
                </Box>
                <Box component="td" sx={cell}>
                  {change === null ? "" : pctText(pctOver(v, g.baseline))}
                </Box>
              </tr>
            );
          })}
        </tbody>
      </Box>
      <Box
        sx={{
          mt: 0.625,
          pt: 0.625,
          borderTop: `1px solid ${theme.palette.divider}`,
          color: "text.secondary",
          fontSize: 11.5,
        }}
      >
        h/commit · {notes.join(" · ")}
      </Box>
    </Paper>
  );
}
