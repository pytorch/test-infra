import { Box, Typography, useTheme } from "@mui/material";
import {
  OTHER,
  type WhatChanged as Evidence,
  type WindowStats,
} from "lib/tests/cost/backpressure/evidence";
import {
  dayLabel,
  ownerName,
  perCommit,
  rangeText,
} from "lib/tests/cost/backpressure/format";
import { signedPct, signedPerCommit } from "lib/tests/cost/backpressure/noise";
import { MONOSPACE_FONT_FAMILY } from "lib/tests/header";

const hours = (v: number) =>
  Number.isFinite(v)
    ? v.toLocaleString("en-US", { maximumFractionDigits: 0 })
    : "–";
const rate = (v: number) => (Number.isFinite(v) ? v.toFixed(1) : "–");

const SHAPE_WORDS: Record<Evidence["shape"]["kind"], string> = {
  step: "step: stays above the level before",
  spike: "spike: back within half the rise",
  ramp: "ramp: still rising",
  mixed: "mixed",
  unknown: "unknown",
  pending: "pending: fewer than 3 settled days after",
};

// "What changed" for one event, from the evidence module: the two windows
// the rule compared (dates, Σ hours, Σ pushes, per-day rates and the
// h/commit), the signed runner-label contributions to the change (Other
// included, so they add up), the clustered series' top member owners, the
// shape after it and a calendar note. Labelled evidence, not a cause.
export default function WhatChanged({ wc }: { wc: Evidence }) {
  const theme = useTheme();
  const surge = wc.rule === "surge";
  const table = {
    width: "100%",
    borderCollapse: "collapse",
    typography: "body2",
    fontVariantNumeric: "tabular-nums",
    "& th": {
      textAlign: "right",
      fontWeight: 500,
      color: "text.secondary",
      borderBottom: `1px solid ${theme.palette.divider}`,
      px: 0.75,
      py: 0.375,
      whiteSpace: "nowrap",
    },
    "& td": { textAlign: "right", px: 0.75, py: 0.25, whiteSpace: "nowrap" },
    "& th:first-of-type, & td:first-of-type": {
      textAlign: "left",
      pl: 0,
      whiteSpace: "normal",
    },
    "& tr.sum td": { borderTop: `1px solid ${theme.palette.divider}` },
  } as const;
  const windowRow = (name: string, w: WindowStats) => (
    <tr key={name}>
      <td>
        {name}
        <Box
          component="span"
          sx={{ color: "text.secondary", whiteSpace: "nowrap" }}
        >
          {" "}
          {w.n === 1 ? dayLabel(w.from) : rangeText({ from: w.from, to: w.to })}
        </Box>
      </td>
      <td>{w.n}</td>
      <td>{hours(w.hours)}</td>
      <td>{hours(w.pushes)}</td>
      <td>{rate(w.hoursPerDay)}</td>
      <td>{rate(w.pushesPerDay)}</td>
      <Box component="td" sx={{ fontWeight: 600 }}>
        {perCommit(w.value)}
      </Box>
    </tr>
  );
  const parts = (title: string, rows: Evidence["labels"], mono: boolean) => (
    <Box component="table" sx={{ ...table, mt: 1 }}>
      <thead>
        <tr>
          <th>{title}</th>
          <th>Before</th>
          <th>After</th>
          <th>Change</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((c) => (
          <tr key={c.id}>
            <Box
              component="td"
              sx={
                mono && c.id !== OTHER
                  ? {
                      fontFamily: MONOSPACE_FONT_FAMILY,
                      fontSize: "0.75rem",
                      wordBreak: "break-all",
                    }
                  : { color: c.id === OTHER ? "text.secondary" : undefined }
              }
            >
              {mono || c.id === OTHER ? c.id : ownerName(c.id)}
            </Box>
            <td>{perCommit(c.before)}</td>
            <td>{perCommit(c.after)}</td>
            <Box component="td" sx={{ fontWeight: 600 }}>
              {signedPerCommit(c.delta)}
            </Box>
          </tr>
        ))}
        <tr className="sum">
          <Box component="td" sx={{ color: "text.secondary" }}>
            Sum = the change
          </Box>
          <td>{perCommit(wc.before.value)}</td>
          <td>{perCommit(wc.after.value)}</td>
          <Box component="td" sx={{ fontWeight: 600 }}>
            {signedPerCommit(wc.change)}
          </Box>
        </tr>
      </tbody>
    </Box>
  );
  const post = wc.shape.post.map((p) => perCommit(p.value)).join(" · ");
  return (
    <Box>
      <Box component="table" sx={table} aria-label="Windows compared">
        <thead>
          <tr>
            <th>Window</th>
            <th>Days</th>
            <th>Σ h</th>
            <th>Σ pushes</th>
            <th>h/day</th>
            <th>pushes/day</th>
            <th>h/commit</th>
          </tr>
        </thead>
        <tbody>
          {windowRow(
            surge ? `${wc.before.n}-day reference` : "Baseline",
            wc.before
          )}
          {windowRow(
            surge ? "Checked weekdays" : `${wc.P.win}-day pooled`,
            wc.after
          )}
          <tr className="sum">
            <Box component="td" sx={{ color: "text.secondary" }}>
              Change
            </Box>
            <td />
            <td />
            <td />
            <td>{signedPct(wc.hoursPerDayPct)}</td>
            <td>{signedPct(wc.pushesPerDayPct)}</td>
            <Box component="td" sx={{ fontWeight: 600 }}>
              {signedPerCommit(wc.change)}
            </Box>
          </tr>
        </tbody>
      </Box>
      {wc.labels.length > 0 &&
        parts("Runner label (h/commit)", wc.labels, true)}
      {wc.owners && wc.owners.length > 0 && (
        <>{parts(`Member owners (${wc.members})`, wc.owners, false)}</>
      )}
      <Typography
        variant="body2"
        component="p"
        sx={{ m: 0, mt: 1, lineHeight: 1.6 }}
      >
        <Box component="span" sx={{ color: "text.secondary" }}>
          Shape{" "}
        </Box>
        {SHAPE_WORDS[wc.shape.kind]}
        {post && (
          <Box component="span" sx={{ color: "text.secondary" }}>
            {" "}
            · before {perCommit(wc.shape.pre)} · after {post}
          </Box>
        )}
        <br />
        <Box component="span" sx={{ color: "text.secondary" }}>
          Calendar{" "}
        </Box>
        {wc.calendar.note ?? "no weekday / push-volume coincidence"}
      </Typography>
      <Typography variant="caption" color="text.secondary">
        Evidence and hypotheses from these figures, not a root cause. Each part
        is its hours over the window&apos;s pushes, so the parts add up.
      </Typography>
    </Box>
  );
}
