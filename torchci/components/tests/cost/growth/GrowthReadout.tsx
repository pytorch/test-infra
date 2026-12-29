import EditOutlinedIcon from "@mui/icons-material/EditOutlined";
import { Box, ButtonBase, useTheme } from "@mui/material";
import BaselineEditor from "components/tests/cost/growth/BaselineEditor";
import { type Day, type DayRange, daysIn } from "lib/api/tests/cost/contracts";
import {
  CAPACITY_BUCKET_NAMES,
  type CapacityBucket,
} from "lib/tests/cost/capacity";
import {
  baselineShortcuts,
  type BucketGrowth,
  type OwnerHours,
} from "lib/tests/cost/growth";
import { bucketColor, openColor } from "lib/tests/cost/growthColors";
import {
  closedFromText,
  pctOver,
  pctText,
  perCommitText,
  riseText,
} from "lib/tests/cost/growthView";
import { dayLabel, rangeText } from "lib/tests/cost/select";
import { type ReactNode, useEffect, useState } from "react";

// The runs above the open line the days column names before "…".
const RUNS_NAMED = 2;

export interface GrowthReadoutProps {
  days: readonly Day[];
  // The three buckets, in CAPACITY_BUCKETS order, and the ones drawn.
  growth: readonly BucketGrowth[];
  buckets: readonly CapacityBucket[];
  window: number;
  growthPct: number;
  baseline: DayRange | null;
  hours: OwnerHours;
  // A kept answer's numbers, for other choices than the URL's: no editor
  // opens, and an open one closes.
  stale?: boolean;
  // A baseline typed in for a bucket, or the bucket's dropped.
  onEnter: (_bucket: CapacityBucket, _value: number) => void;
  onReset: (_bucket: CapacityBucket) => void;
  // The editor opened or closed.
  onEditing?: (_open: boolean) => void;
}

// The numbers under the chart, one row per bucket, those not drawn muted:
// the latest N-day value, the baseline, the open line with the rise it
// allows (and whether X or the floor set it), the latest value against the
// baseline, the peak rise over the days shown, the smallest X that would
// have stayed closed on all of them, and the days above the open line with
// their first stretches. A baseline cell opens an editor under it
// (BaselineEditor) that types one in for its bucket, which then counts
// everywhere for that bucket; once one is, each cell says where its value
// comes from, and a typed one has a way back to the computed. A computed
// baseline pooled over fewer whole days than its range holds says how many;
// one without any leaves the comparison unavailable, never "0 of N".
export default function GrowthReadout({
  days,
  growth,
  buckets,
  window,
  growthPct,
  baseline,
  hours,
  stale = false,
  onEnter,
  onReset,
  onEditing,
}: GrowthReadoutProps) {
  const theme = useTheme();
  const red = openColor(theme);
  const [editing, setEditing] = useState<{
    bucket: CapacityBucket;
    anchor: HTMLElement;
  } | null>(null);
  const edit = (next: typeof editing) => {
    if (stale && next !== null) return;
    setEditing(next);
    onEditing?.(next !== null);
  };
  useEffect(() => {
    if (stale) setEditing(null);
  }, [stale]);
  const latest = growth.find((g) => g.latest !== null)?.latest ?? null;
  const anyEntered = growth.some((g) => g.entered);
  const range = baseline === null ? "" : rangeText(baseline);
  const sub = (children: ReactNode) => (
    <Box
      component="span"
      sx={{ color: "text.secondary", fontSize: 12, ml: 0.5 }}
    >
      {children}
    </Box>
  );
  const th = {
    textAlign: "right",
    fontWeight: 500,
    fontSize: 12,
    color: "text.secondary",
    px: 1.25,
    py: 0.75,
    borderBottom: `1px solid ${theme.palette.divider}`,
    whiteSpace: "nowrap",
  } as const;
  const td = {
    textAlign: "right",
    px: 1.25,
    py: 0.875,
    borderBottom: `1px solid ${theme.palette.divider}`,
    whiteSpace: "nowrap",
  } as const;
  const shownTitle = "Over the days shown";
  const open =
    editing === null ? null : growth.find((g) => g.bucket === editing.bucket);
  return (
    <Box sx={{ overflowX: "auto" }}>
      <Box
        component="table"
        sx={{
          backgroundColor: "transparent",
          width: "100%",
          borderCollapse: "collapse",
          fontSize: 13,
          fontVariantNumeric: "tabular-nums",
          "& th:first-of-type, & td:first-of-type": {
            textAlign: "left",
            pl: 0,
          },
        }}
      >
        <thead>
          <tr>
            <Box component="th" sx={th}>
              Bucket
            </Box>
            <Box component="th" sx={th}>
              {window}d value
              {latest === null ? "" : ` · ${dayLabel(days[latest.index])}`}
            </Box>
            <Box component="th" sx={th}>
              Baseline{anyEntered || range === "" ? "" : ` · ${range}`}
            </Box>
            <Box component="th" sx={th}>
              Open line
            </Box>
            <Box component="th" sx={th}>
              Now vs baseline
            </Box>
            <Box component="th" sx={th} title={shownTitle}>
              Peak {window}d rise · shown range
            </Box>
            <Box component="th" sx={th} title={shownTitle}>
              Smallest X that stays closed
            </Box>
            <Box component="th" sx={th} title={shownTitle}>
              Days exceeding projected growth · shown range
            </Box>
          </tr>
        </thead>
        <tbody>
          {growth.map((g) => {
            const drawn = buckets.includes(g.bucket);
            const now = g.latest?.value ?? null;
            const runs = g.runs.map((r) =>
              rangeText({ from: days[r.first], to: days[r.last] })
            );
            const unavailable = g.open === null;
            const rangeDays = baseline === null ? 0 : daysIn(baseline);
            // Where the baseline comes from: typed in, or the range (named
            // once another is typed) and its whole days when fewer.
            const notes = g.entered
              ? ["entered"]
              : [
                  ...(anyEntered && range !== "" ? [range] : []),
                  ...(g.baselineDays < rangeDays
                    ? [`${g.baselineDays} of ${rangeDays} d`]
                    : []),
                ];
            const source =
              notes.length === 0
                ? null
                : (g.baseline === null ? notes : ["h/commit", ...notes]).join(
                    " · "
                  );
            const name = CAPACITY_BUCKET_NAMES[g.bucket];
            return (
              <Box
                component="tr"
                key={g.bucket}
                sx={{ color: drawn ? undefined : "text.secondary" }}
              >
                <Box component="td" sx={td}>
                  <Box
                    component="i"
                    sx={{
                      display: "inline-block",
                      width: 14,
                      height: 3,
                      borderRadius: "2px",
                      mr: 1,
                      verticalAlign: "3px",
                      backgroundColor: bucketColor(theme, g.bucket),
                      opacity: drawn ? 1 : 0.4,
                    }}
                  />
                  {name}
                  {!drawn && (
                    <Box
                      component="span"
                      sx={{ fontSize: 11, color: "text.secondary", ml: 0.75 }}
                    >
                      hidden
                    </Box>
                  )}
                </Box>
                <Box component="td" sx={td}>
                  <b>{perCommitText(now)}</b> h/commit
                </Box>
                <Box component="td" sx={{ ...td, py: 0.25 }}>
                  <ButtonBase
                    aria-haspopup="dialog"
                    aria-expanded={editing?.bucket === g.bucket}
                    title={`Type a baseline for ${name}`}
                    onClick={(e) =>
                      edit(
                        editing?.bucket === g.bucket
                          ? null
                          : { bucket: g.bucket, anchor: e.currentTarget }
                      )
                    }
                    sx={{
                      gap: 0.5,
                      px: 0.5,
                      py: 0.5,
                      font: "inherit",
                      color: "inherit",
                      borderRadius: "4px",
                      "&:hover": {
                        backgroundColor: theme.palette.action.hover,
                      },
                      "&.Mui-focusVisible": {
                        outline: `2px solid ${theme.palette.primary.main}`,
                      },
                    }}
                  >
                    <Box
                      component="span"
                      sx={{
                        borderBottom: `1px dashed ${theme.palette.text.secondary}`,
                        lineHeight: 1.3,
                      }}
                    >
                      {perCommitText(g.baseline)}
                    </Box>
                    {source !== null && sub(source)}
                    <EditOutlinedIcon
                      aria-hidden
                      sx={{ fontSize: 14, color: "text.secondary" }}
                    />
                  </ButtonBase>
                  {g.entered && (
                    <ButtonBase
                      aria-label={`${name}: back to the computed baseline`}
                      title={`Back to the computed baseline, ${perCommitText(
                        g.computed
                      )} h/commit${range === "" ? "" : ` (${range})`}`}
                      onClick={() => onReset(g.bucket)}
                      sx={{
                        ml: 0.25,
                        width: 22,
                        height: 22,
                        borderRadius: "50%",
                        fontSize: 16,
                        color: "text.secondary",
                        "&:hover": {
                          backgroundColor: theme.palette.action.hover,
                        },
                      }}
                    >
                      ↺
                    </ButtonBase>
                  )}
                </Box>
                <Box component="td" sx={td}>
                  {perCommitText(g.open)}
                  {g.rise !== null &&
                    sub(
                      `${riseText(g.rise)} · ${
                        g.floorBinds ? "floor" : `${growthPct}%`
                      }`
                    )}
                </Box>
                <Box component="td" sx={td}>
                  {now === null || g.baseline === null
                    ? "—"
                    : riseText(now - g.baseline)}
                  {now !== null &&
                    g.baseline !== null &&
                    sub(pctText(pctOver(now, g.baseline)))}
                </Box>
                <Box component="td" sx={td}>
                  {g.peak === null ? "—" : riseText(g.peak.rise)}
                  {g.peak !== null &&
                    sub(
                      `${pctText(g.peak.pct)} · ${dayLabel(days[g.peak.index])}`
                    )}
                </Box>
                <Box component="td" sx={td}>
                  {closedFromText(g.closedFrom, g.floor)}
                </Box>
                <Box component="td" sx={td}>
                  {unavailable ? (
                    <Box
                      component="span"
                      title="No baseline: no whole day with a push in its range"
                      sx={{ color: "text.secondary" }}
                    >
                      unavailable
                    </Box>
                  ) : g.daysAbove > 0 ? (
                    <>
                      <Box
                        component="i"
                        sx={{
                          display: "inline-block",
                          width: 9,
                          height: 9,
                          borderRadius: "50%",
                          mr: 0.75,
                          backgroundColor: red,
                        }}
                      />
                      <b>{g.daysAbove}</b> of {g.daysValued}
                      {sub(
                        `${runs.slice(0, RUNS_NAMED).join(", ")}${
                          runs.length > RUNS_NAMED ? ", …" : ""
                        }`
                      )}
                    </>
                  ) : (
                    `0 of ${g.daysValued}`
                  )}
                </Box>
              </Box>
            );
          })}
        </tbody>
      </Box>
      {!stale && editing !== null && open !== undefined && open !== null && (
        <BaselineEditor
          key={`${hours.owner}:${editing.bucket}`}
          anchor={editing.anchor}
          owner={hours.owner}
          growth={open}
          shortcuts={
            baseline === null
              ? []
              : baselineShortcuts(hours, editing.bucket, baseline)
          }
          growthPct={growthPct}
          onApply={(v) => {
            onEnter(editing.bucket, v);
            edit(null);
          }}
          onClose={() => edit(null)}
        />
      )}
    </Box>
  );
}
