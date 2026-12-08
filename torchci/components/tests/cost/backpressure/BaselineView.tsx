import { Box, Typography, useTheme } from "@mui/material";
import CostFrame from "components/tests/cost/CostFrame";
import { defaultSelected } from "lib/tests/cost/backpressure/data";
import { run } from "lib/tests/cost/backpressure/engine";
import {
  BUCKET_NAMES,
  ownerName,
  pctText,
  perCommit,
  rangeWithYear,
} from "lib/tests/cost/backpressure/format";
import { overrideText } from "lib/tests/cost/backpressure/noise";
import type {
  Params,
  Prepared,
  SeriesOverride,
} from "lib/tests/cost/backpressure/types";
import {
  ELASTIC,
  type FreezeCell,
  freezeRows,
} from "lib/tests/cost/backpressure/view";
import { Fragment, useMemo } from "react";

export interface BaselineViewProps {
  prep: Prepared;
  params: Params;
  overrides?: readonly SeriesOverride[];
}

const GRAIN_SHORT = { capacity: "", machine: "machine ", runner: "label " };

// What freezing the baseline would store, read-only: per owner × elastic
// bucket (tracked owners, then the clustered long tail), B over the
// baseline window, the allowed rise, the open line and whether the floor
// or the share of B sets the rise, with the owner's series overrides (by
// grain and group; a capacity one sets that cell's rise and lines).
// Observed hours only: what-ifs and approvals don't enter. Nothing is
// exported or saved.
export default function BaselineView({
  prep,
  params: P,
  overrides = [],
}: BaselineViewProps) {
  const theme = useTheme();
  const R = useMemo(
    () =>
      run(prep, P, {
        grain: "capacity",
        selected: defaultSelected(prep, "capacity"),
        overrides,
      }),
    [prep, P, overrides]
  );
  const overrideCell = (owner: string) => {
    const mine = overrides.filter((o) => o.owner === owner);
    if (mine.length === 0)
      return (
        <Box component="td" className="start" sx={{ color: "text.secondary" }}>
          –
        </Box>
      );
    return (
      <Box
        component="td"
        className="start"
        sx={{
          textAlign: "left !important",
          whiteSpace: "normal",
          minWidth: 180,
        }}
      >
        {mine.map((o, k) => (
          <Box
            key={k}
            sx={{
              color: o.grain === "capacity" ? "text.primary" : "text.secondary",
            }}
          >
            {GRAIN_SHORT[o.grain]}
            {o.grain === "capacity"
              ? BUCKET_NAMES[o.group as keyof typeof BUCKET_NAMES] ?? o.group
              : o.group.replace(/^[ml]:/, "")}
            : {overrideText(o.params, P)}
          </Box>
        ))}
      </Box>
    );
  };
  const rows = useMemo(() => freezeRows(R), [R]);
  const cells = (c: FreezeCell | undefined) =>
    c === undefined ? (
      <>
        <Box component="td" className="start" sx={{ color: "text.secondary" }}>
          –
        </Box>
        <td />
        <td />
        <td />
      </>
    ) : (
      <>
        <Box component="td" className="start" sx={{ fontWeight: 600 }}>
          {perCommit(c.B)}
        </Box>
        <td>{perCommit(c.A)}</td>
        <td>{perCommit(c.open)}</td>
        <Box
          component="td"
          sx={{
            color: "text.secondary",
            textAlign: "left !important",
            whiteSpace: "nowrap",
          }}
        >
          {c.floorBinds ? "floor" : `${pctText(c.pct)} × B`}
        </Box>
      </>
    );
  return (
    <CostFrame
      title="Baseline"
      note={`freeze preview · ${rangeWithYear(
        P.bw0,
        P.bw1
      )} · owners ≥ ${perCommit(P.cut)} h/commit tracked`}
    >
      <Box sx={{ display: "flex", flexDirection: "column", gap: 1 }}>
        <Typography variant="body2" color="text.secondary">
          Freezes would be stored per owner × capacity; nothing is saved here.
        </Typography>
        {R.insufficient !== null ? (
          <Typography variant="body2" color="text.secondary">
            Insufficient history: {R.insufficient}.
          </Typography>
        ) : (
          <Box
            component="table"
            aria-label="Baseline freeze preview"
            sx={{
              borderCollapse: "collapse",
              typography: "body2",
              fontVariantNumeric: "tabular-nums",
              "& th": {
                fontWeight: 500,
                color: "text.secondary",
                px: 1,
                py: 0.5,
                whiteSpace: "nowrap",
                textAlign: "right",
              },
              "& thead tr:last-of-type th": {
                borderBottom: `1px solid ${theme.palette.divider}`,
              },
              "& td": {
                textAlign: "right",
                px: 1,
                py: 0.25,
                borderBottom: `1px solid ${theme.palette.divider}`,
              },
              "& th:first-of-type, & td:first-of-type": {
                textAlign: "left",
                pl: 0,
              },
              "& .group": {
                textAlign: "left",
                borderLeft: `1px solid ${theme.palette.divider}`,
              },
              "& td.start, & th.start": {
                borderLeft: `1px solid ${theme.palette.divider}`,
              },
            }}
          >
            <thead>
              <tr>
                <th />
                {ELASTIC.map((b) => (
                  <th key={b} colSpan={4} className="group">
                    {BUCKET_NAMES[b]}
                  </th>
                ))}
                <th className="group" />
              </tr>
              <tr>
                <th>Owner</th>
                {ELASTIC.map((b) => [
                  <th key={`${b}B`} className="start">
                    B
                  </th>,
                  <th key={`${b}A`}>Allowed rise</th>,
                  <th key={`${b}O`}>Opens above</th>,
                  <Box
                    component="th"
                    key={`${b}S`}
                    sx={{ textAlign: "left !important" }}
                  >
                    Rise set by
                  </Box>,
                ])}
                <Box
                  component="th"
                  className="start"
                  sx={{ textAlign: "left !important" }}
                >
                  Override (grain, group)
                </Box>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.owner}>
                  <Box
                    component="td"
                    sx={{ fontStyle: r.clustered ? "italic" : "normal" }}
                  >
                    {ownerName(r.owner)}
                    {r.clustered && (
                      <Box component="span" sx={{ color: "text.secondary" }}>
                        {" "}
                        · {R.untracked.size} owners
                      </Box>
                    )}
                  </Box>
                  {ELASTIC.map((b) => (
                    <Fragment key={b}>{cells(r.cells[b])}</Fragment>
                  ))}
                  {overrideCell(r.owner)}
                </tr>
              ))}
            </tbody>
          </Box>
        )}
        <Typography variant="caption" color="text.secondary">
          h/commit, observed hours only (what-ifs and approvals don&apos;t
          enter). Allowed rise = max({pctText(P.pct)} × B, floor{" "}
          {perCommit(P.fc)} CPU · {perCommit(P.fg)} GPU); opens above B + the
          rise.
        </Typography>
      </Box>
    </CostFrame>
  );
}
