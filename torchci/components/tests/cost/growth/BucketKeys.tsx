import CheckBoxIcon from "@mui/icons-material/CheckBox";
import CheckBoxOutlineBlankIcon from "@mui/icons-material/CheckBoxOutlineBlank";
import { Box, ButtonBase, Tooltip, useTheme } from "@mui/material";
import {
  CAPACITY_BUCKET_NAMES,
  CAPACITY_BUCKETS,
  type CapacityBucket,
} from "lib/tests/cost/capacity";
import { OPENS, type OwnerHours } from "lib/tests/cost/growth";
import { bucketColor, openColor } from "lib/tests/cost/growthColors";
import { ownerName } from "lib/tests/cost/growthView";
import { MONOSPACE_FONT_FAMILY } from "lib/tests/header";
import { forwardRef, type ReactNode } from "react";

// The labels a bucket's tooltip lists before it sums the rest.
const TOP_LABELS = 8;

export interface BucketKeysProps {
  // The buckets drawn, never none.
  buckets: readonly CapacityBucket[];
  onToggle: (_bucket: CapacityBucket) => void;
  hours: OwnerHours | null;
  window: number;
}

// The chart's legend, under the controls: first the buckets as checkbox
// chips, as Grafana's and ODS's legends toggle their series, each on or off
// on its own and the last one on staying on (one on, the chart rescales to
// it and labels its open line and baseline); under the pointer each tells
// which runner labels make it up for the owner, and the fixed one that it
// opens no alerts. Then, at the row's other end, the key to the marks.
export default function BucketKeys({
  buckets,
  onToggle,
  hours,
  window,
}: BucketKeysProps) {
  return (
    <Box
      sx={{
        display: "flex",
        flexWrap: "wrap",
        alignItems: "center",
        gap: "8px 20px",
      }}
    >
      <Box
        role="group"
        aria-label="Buckets drawn"
        sx={{
          display: "flex",
          flexWrap: "wrap",
          gap: 0.75,
          alignItems: "center",
        }}
      >
        {CAPACITY_BUCKETS.map((b) => {
          const on = buckets.includes(b);
          const last = on && buckets.length === 1;
          return (
            <Tooltip
              key={b}
              enterDelay={300}
              placement="bottom-start"
              title={
                <BucketLabels
                  hours={hours}
                  bucket={b}
                  note={last ? "The last bucket drawn stays on" : null}
                />
              }
              slotProps={{ tooltip: { sx: { maxWidth: 520 } } }}
            >
              <Chip bucket={b} on={on} last={last} onClick={() => onToggle(b)}>
                {CAPACITY_BUCKET_NAMES[b]}
              </Chip>
            </Tooltip>
          );
        })}
      </Box>
      <Box sx={{ mr: "auto" }} />
      <MarksKey window={window} />
    </Box>
  );
}

// A bucket's checkbox chip: a box, the bucket's line, its name; off, the
// line and the name fade. It takes the props and the ref a Tooltip gives
// it.
const Chip = forwardRef<
  HTMLButtonElement,
  {
    bucket: CapacityBucket;
    on: boolean;
    last: boolean;
    onClick: () => void;
    children: ReactNode;
  }
>(function Chip({ bucket, on, last, onClick, children, ...rest }, ref) {
  const theme = useTheme();
  const edge =
    theme.palette.mode === "dark"
      ? "rgba(255, 255, 255, 0.23)"
      : "rgba(0, 0, 0, 0.23)";
  const Check = on ? CheckBoxIcon : CheckBoxOutlineBlankIcon;
  return (
    <ButtonBase
      {...rest}
      ref={ref}
      role="checkbox"
      aria-checked={on}
      aria-disabled={last || undefined}
      onClick={onClick}
      sx={{
        display: "inline-flex",
        alignItems: "center",
        gap: "7px",
        height: 28,
        pl: 0.75,
        pr: 1.25,
        borderRadius: `${theme.shape.borderRadius}px`,
        border: `1px solid ${edge}`,
        fontSize: 13,
        whiteSpace: "nowrap",
        color: on ? "text.primary" : "text.secondary",
        cursor: last ? "default" : "pointer",
        "&:hover": { backgroundColor: theme.palette.action.hover },
        "&.Mui-focusVisible": {
          outline: `2px solid ${theme.palette.primary.main}`,
          outlineOffset: 2,
        },
      }}
    >
      <Check
        aria-hidden
        sx={{
          fontSize: 18,
          color: on ? "primary.main" : "text.secondary",
          opacity: on ? 1 : 0.7,
        }}
      />
      <Box
        component="i"
        sx={{
          width: 14,
          height: 3,
          borderRadius: "2px",
          backgroundColor: bucketColor(theme, bucket),
          opacity: on ? 1 : 0.4,
        }}
      />
      {children}
    </ButtonBase>
  );
});

// What a bucket is made of for the owner: its name ("Fixed · not alerted"),
// then its runner labels by their share of the bucket's push:main hours
// over the whole days, a label the capacity map lacks flagged (it is read
// as fixed).
function BucketLabels({
  hours,
  bucket,
  note,
}: {
  hours: OwnerHours | null;
  bucket: CapacityBucket;
  note: string | null;
}) {
  const labels =
    hours?.labels.filter((l) => l.capacity.bucket === bucket && l.total > 0) ??
    [];
  const total = labels.reduce((sum, l) => sum + l.total, 0);
  const shown = labels.slice(0, TOP_LABELS);
  const rest = labels.slice(TOP_LABELS).reduce((sum, l) => sum + l.total, 0);
  const pct = (h: number) => `${Math.round((h / total) * 100)}%`;
  return (
    <Box sx={{ fontSize: 12, py: 0.25 }}>
      <Box sx={{ fontWeight: 600 }}>
        {CAPACITY_BUCKET_NAMES[bucket]}
        {OPENS[bucket] ? "" : " · not alerted"}
      </Box>
      {note !== null && <Box sx={{ opacity: 0.85 }}>{note}</Box>}
      {hours !== null && (
        <Box sx={{ mt: 0.25, mb: 0.5, opacity: 0.85 }}>
          {total > 0
            ? `${ownerName(hours.owner)}'s top runner labels in it`
            : `No push:main hours of ${ownerName(hours.owner)} in it`}
        </Box>
      )}
      {total > 0 && (
        <Box
          component="table"
          sx={{ borderCollapse: "collapse", backgroundColor: "transparent" }}
        >
          <tbody>
            {shown.map((l) => (
              <tr key={l.label}>
                <Box
                  component="td"
                  sx={{ fontFamily: MONOSPACE_FONT_FAMILY, pr: 2 }}
                >
                  {l.label}
                  {l.capacity.source === "unmapped" &&
                    " (not in the capacity map)"}
                </Box>
                <Box component="td" sx={{ textAlign: "right" }}>
                  {pct(l.total)}
                </Box>
              </tr>
            ))}
            {rest >= total * 0.005 && (
              <tr>
                <Box component="td" sx={{ pr: 2 }}>
                  other labels
                </Box>
                <Box component="td" sx={{ textAlign: "right" }}>
                  {pct(rest)}
                </Box>
              </tr>
            )}
          </tbody>
        </Box>
      )}
    </Box>
  );
}

// The key to the chart's marks, in the secondary text color.
function MarksKey({ window }: { window: number }) {
  const theme = useTheme();
  const g = theme.palette.text.secondary;
  const red = openColor(theme);
  const mark = (inner: ReactNode) => (
    <svg width={22} height={12} aria-hidden style={{ overflow: "visible" }}>
      {inner}
    </svg>
  );
  const items: [ReactNode, string][] = [
    [
      <line key="l" x1={1} x2={21} y1={6} y2={6} stroke={g} strokeWidth={2} />,
      `${window}-day value (pooled)`,
    ],
    [
      <>
        <circle cx={6} cy={6} r={4} fill={g} fillOpacity={0.45} />
        <circle cx={16} cy={6} r={3.2} fill={g} fillOpacity={0.22} />
      </>,
      "daily ratio · weekends lighter",
    ],
    [
      <line
        key="b"
        x1={0}
        x2={22}
        y1={6}
        y2={6}
        stroke={g}
        strokeOpacity={0.6}
        strokeWidth={4}
      />,
      "baseline",
    ],
    [
      <line
        key="o"
        x1={0}
        x2={22}
        y1={6}
        y2={6}
        stroke={g}
        strokeWidth={1.75}
        strokeDasharray="7 5"
      />,
      "open line",
    ],
    [
      <circle key="a" cx={11} cy={6} r={4.5} fill={red} />,
      "exceeds projected growth",
    ],
  ];
  return (
    <Box
      sx={{
        display: "flex",
        flexWrap: "wrap",
        alignItems: "center",
        gap: "4px 16px",
        fontSize: 12,
        color: "text.secondary",
      }}
    >
      {items.map(([inner, words]) => (
        <Box
          component="span"
          key={words}
          sx={{
            display: "inline-flex",
            alignItems: "center",
            gap: 0.75,
            whiteSpace: "nowrap",
          }}
        >
          {mark(inner)}
          {words}
        </Box>
      ))}
    </Box>
  );
}
