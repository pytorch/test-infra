import { Box, useTheme } from "@mui/material";
import type { DayRange } from "lib/api/tests/cost/contracts";
import { CAPACITY_BUCKET_NAMES } from "lib/tests/cost/capacity";
import type { BucketGrowth, GrowthCalendar } from "lib/tests/cost/growth";
import { perCommitText, weekdayLabel } from "lib/tests/cost/growthView";
import { Fragment, memo, useState } from "react";

export interface GrowthDailyProps {
  calendar: GrowthCalendar;
  // The buckets drawn.
  growth: readonly BucketGrowth[];
  // The first calendar index shown.
  first: number;
  window: number;
  growthPct: number;
  baseline: DayRange | null;
}

// The chart's numbers as a table, folded under the readout: one row per
// day shown with data, newest first, its pushes and per bucket drawn the
// day's ratio and the N-day value (marked where above the open line), the
// baseline's days shaded and a day still filling marked; the baseline and
// the open line close it. Folded, it mounts no rows; GrowthPanel gives it
// the committed baseline and X, so a gesture never redraws it.
export default memo(function GrowthDaily({
  calendar,
  growth,
  first,
  window,
  growthPct,
  baseline,
}: GrowthDailyProps) {
  const theme = useTheme();
  const [open, setOpen] = useState(false);
  const { days } = calendar;
  const cell = {
    px: 1.25,
    py: "3px",
    textAlign: "right",
    borderBottom: `1px solid ${theme.palette.divider}`,
    whiteSpace: "nowrap",
  } as const;
  const head = { ...cell, fontWeight: 500, color: "text.secondary" } as const;
  const inBaseline = (i: number) =>
    baseline !== null && days[i] >= baseline.from && days[i] <= baseline.to;
  return (
    <Box
      component="details"
      onToggle={(e) => setOpen((e.currentTarget as HTMLDetailsElement).open)}
      sx={{
        fontSize: 13,
        "& > summary": {
          cursor: "pointer",
          color: "text.secondary",
          fontSize: 12.5,
        },
      }}
    >
      <summary>Daily values as a table</summary>
      {open && (
        <Box sx={{ overflowX: "auto" }}>
          <Box
            component="table"
            sx={{
              backgroundColor: "transparent",
              borderCollapse: "collapse",
              mt: 1,
              fontSize: 12,
              fontVariantNumeric: "tabular-nums",
              "& td:first-of-type, & th:first-of-type": {
                textAlign: "left",
                pl: 0,
              },
            }}
          >
            <thead>
              <tr>
                <Box component="th" sx={head}>
                  Day (UTC)
                </Box>
                <Box component="th" sx={head}>
                  Pushes
                </Box>
                {growth.map((g) => (
                  <Fragment key={g.bucket}>
                    <Box component="th" sx={head}>
                      {CAPACITY_BUCKET_NAMES[g.bucket]} · day
                    </Box>
                    <Box component="th" sx={head}>
                      {CAPACITY_BUCKET_NAMES[g.bucket]} · {window}d
                    </Box>
                  </Fragment>
                ))}
              </tr>
            </thead>
            <tbody>
              {days
                .map((day, i) => ({ day, i }))
                .slice(Math.max(0, first))
                .reverse()
                .map(({ day, i }) => (
                  <Box
                    component="tr"
                    key={day}
                    sx={{
                      backgroundColor: inBaseline(i)
                        ? theme.palette.action.hover
                        : undefined,
                    }}
                  >
                    <Box component="td" sx={cell}>
                      {weekdayLabel(day)}
                      {inBaseline(i) ? " · baseline" : ""}
                      {calendar.filling[i] ? " · filling" : ""}
                    </Box>
                    <Box component="td" sx={cell}>
                      {calendar.totals[i] ? calendar.pushes[i] : "—"}
                    </Box>
                    {growth.map((g) => (
                      <Fragment key={g.bucket}>
                        <Box component="td" sx={cell}>
                          {perCommitText(g.daily[i])}
                        </Box>
                        <Box component="td" sx={cell}>
                          {perCommitText(g.value[i])}
                          {g.above[i] ? " · above" : ""}
                        </Box>
                      </Fragment>
                    ))}
                  </Box>
                ))}
              <tr>
                <Box component="td" sx={cell}>
                  Baseline
                </Box>
                <Box component="td" sx={cell} />
                {growth.map((g) => (
                  <Fragment key={g.bucket}>
                    <Box component="td" sx={cell} />
                    <Box component="td" sx={cell}>
                      {perCommitText(g.baseline)}
                      {g.entered ? " · entered" : ""}
                    </Box>
                  </Fragment>
                ))}
              </tr>
              <tr>
                <Box component="td" sx={cell}>
                  Open line (X = {growthPct}%)
                </Box>
                <Box component="td" sx={cell} />
                {growth.map((g) => (
                  <Fragment key={g.bucket}>
                    <Box component="td" sx={cell} />
                    <Box component="td" sx={cell}>
                      {perCommitText(g.open)}
                    </Box>
                  </Fragment>
                ))}
              </tr>
            </tbody>
          </Box>
        </Box>
      )}
    </Box>
  );
});
