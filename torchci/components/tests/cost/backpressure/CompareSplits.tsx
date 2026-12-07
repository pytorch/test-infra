import { Box, ButtonBase, Typography, useTheme } from "@mui/material";
import { alpha } from "@mui/material/styles";
import CostFrame from "components/tests/cost/CostFrame";
import InfoTip from "components/tests/cost/InfoTip";
import LoadError from "components/tests/LoadError";
import TextButton from "components/tests/TextButton";
import type { DayRange } from "lib/api/tests/cost/contracts";
import { TREND_SPLITS, type TrendSplit } from "lib/api/tests/cost/windows";
import { hueColors } from "lib/tests/blockColors";
import {
  BOTH_INFO,
  BOTH_LABEL,
  bothCountsText,
  bothNote,
  type CompareCell,
  countsText,
  notAppliedNote,
  otherSplit,
  type SplitComparison,
  trackedNote,
} from "lib/tests/cost/backpressure/compare";
import {
  rangeText,
  seriesName,
  SPLIT_LABELS,
  SPLIT_NAMES,
} from "lib/tests/cost/backpressure/format";
import { useState } from "react";

// "Occupancy vs test-time share".
const PAIR = `${SPLIT_LABELS[TREND_SPLITS[0]]} vs ${
  SPLIT_NAMES[TREND_SPLITS[1]]
}`;
// Rows shown before "Show all".
const FIRST_ROWS = 10;

export interface CompareSplitsProps {
  open: boolean;
  onOpenChange: (_open: boolean) => void;
  shown: TrendSplit; // the page's split
  comparison: SplitComparison | null; // null while folded or loading
  loading: boolean;
  error: unknown;
  onRetry: () => void;
  // Why the other split's replay could not run; null when it ran.
  insufficient: string | null;
  range: DayRange | null; // the days evaluated
  selectedKey: string | null;
  onSelect: (_key: string) => void;
}

// The same replay on both hours splits, folded by default (opening it
// asks for the other split's trend): each split's counts, then a row per
// series that opens an Issue under either, its Issues under each split,
// rows that differ marked and first, each name showing its series. With
// both answers, a third column: both must agree (occupancy's replay that
// opens only where the test-time share qualifies too), with why each
// occupancy Issue it leaves out did not open.
export default function CompareSplits({
  open,
  onOpenChange,
  shown,
  comparison,
  loading,
  error,
  onRetry,
  insufficient,
  range,
  selectedKey,
  onSelect,
}: CompareSplitsProps) {
  const theme = useTheme();
  const [all, setAll] = useState(false);
  const other = otherSplit(shown);
  const note = open
    ? `${PAIR} · same settings${range ? ` · ${rangeText(range)}` : ""}`
    : `${PAIR} · open to load`;
  const muted = { color: "text.secondary" } as const;

  let body;
  if (error !== undefined)
    body = (
      <LoadError
        what={`the ${SPLIT_NAMES[other]} trend`}
        error={error}
        onRetry={onRetry}
      />
    );
  else if (insufficient !== null)
    body = (
      <Typography variant="body2" sx={muted}>
        {`No replay under ${SPLIT_NAMES[other]}: ${insufficient}`}
      </Typography>
    );
  else if (comparison === null)
    body = (
      <Typography variant="body2" sx={muted}>
        {loading ? "Loading…" : "No replay: pick at least one group to track."}
      </Typography>
    );
  else {
    const { counts, rows, both } = comparison;
    const tracked = trackedNote(comparison);
    const bothLine = bothNote(comparison);
    const skipped = notAppliedNote(comparison);
    const differing = rows.filter((r) => r.differs).length;
    const shownRows = all ? rows : rows.slice(0, FIRST_ROWS);
    const mark = hueColors(theme, "yellow").text;
    const table = {
      width: "100%",
      tableLayout: "fixed",
      borderCollapse: "collapse",
      typography: "body2",
      "& th": {
        textAlign: "left",
        fontWeight: 500,
        color: "text.secondary",
        px: 0.75,
        py: 0.5,
        borderBottom: `1px solid ${theme.palette.divider}`,
      },
      "& td": {
        px: 0.75,
        py: 0.5,
        verticalAlign: "top",
        color: "text.secondary",
        borderBottom: `1px solid ${theme.palette.divider}`,
      },
      "& th:first-of-type, & td:first-of-type": { width: 20, px: 0 },
      // A differing row reads in the primary color, the rest muted.
      "& tr.differs td": { color: "text.primary" },
      "& tr td.mark": { color: mark, fontWeight: 600, textAlign: "center" },
      "& tr td.name": { color: "text.primary" },
      "& tr.selected td.name": { fontWeight: 600 },
      "& tr td.untracked": { fontStyle: "italic", color: "text.secondary" },
      "& .reason": {
        typography: "caption",
        color: "text.secondary",
      },
      "& tr.selected td": {
        backgroundColor: alpha(
          theme.palette.primary.main,
          theme.palette.action.selectedOpacity
        ),
      },
    } as const;
    body = (
      <Box sx={{ display: "flex", flexDirection: "column", gap: 1 }}>
        <Box sx={{ typography: "body2" }}>
          {TREND_SPLITS.map((s) => (
            <Box key={s}>
              <Box component="span" sx={{ fontWeight: 600 }}>
                {`${SPLIT_LABELS[s]}:`}
              </Box>{" "}
              {countsText(counts[s])}
            </Box>
          ))}
          {both && (
            <Box>
              <Box component="span" sx={{ fontWeight: 600 }}>
                {`${BOTH_LABEL}:`}
              </Box>{" "}
              {bothCountsText(both.counts)}
            </Box>
          )}
        </Box>
        {bothLine !== null && (
          <Typography variant="caption" component="p" sx={{ m: 0, ...muted }}>
            {bothLine}
          </Typography>
        )}
        <Typography variant="caption" component="p" sx={{ m: 0, ...muted }}>
          {rows.length === 0
            ? both
              ? "No series opens an Issue in any column."
              : "No series opens an Issue under either split."
            : differing === 0
            ? both
              ? "Every series opens the same Issues in every column."
              : "Every series opens the same Issues under both splits."
            : `≠ marks the ${differing} of ${rows.length} series whose Issues differ (listed first).`}
        </Typography>
        {rows.length > 0 && (
          <Box sx={{ overflowX: "auto" }}>
            <Box
              component="table"
              sx={table}
              aria-label="Issues by hours split"
            >
              <thead>
                <tr>
                  <th aria-label="Differs" />
                  <Box component="th" sx={{ width: both ? "22%" : "28%" }}>
                    Series
                  </Box>
                  {TREND_SPLITS.map((s) => (
                    <th key={s}>
                      {SPLIT_LABELS[s]}
                      {s === shown && (
                        <>
                          {" "}
                          <Box
                            component="span"
                            sx={{ ml: 0.25, typography: "caption" }}
                          >
                            shown
                          </Box>
                        </>
                      )}
                    </th>
                  ))}
                  {both && (
                    <th>
                      {BOTH_LABEL}
                      <InfoTip title={BOTH_INFO} placement="bottom-end" />
                    </th>
                  )}
                </tr>
              </thead>
              <tbody>
                {shownRows.map((r) => {
                  const name = seriesName(r.rec);
                  const selected = r.key === selectedKey;
                  return (
                    <tr
                      key={r.key}
                      className={
                        [r.differs && "differs", selected && "selected"]
                          .filter(Boolean)
                          .join(" ") || undefined
                      }
                    >
                      <td
                        className="mark"
                        title={
                          r.differs ? "Differs between the splits" : undefined
                        }
                      >
                        {r.differs ? "≠" : ""}
                      </td>
                      <td className="name">
                        <TextButton
                          label={`Show ${name}`}
                          onClick={() => onSelect(r.key)}
                          wrap
                        >
                          {name}
                        </TextButton>
                      </td>
                      {TREND_SPLITS.map((s) => (
                        <td
                          key={s}
                          className={
                            r.cells[s].tracked ? undefined : "untracked"
                          }
                        >
                          {r.cells[s].text}
                        </td>
                      ))}
                      {r.both && <BothCell cell={r.both} />}
                    </tr>
                  );
                })}
              </tbody>
            </Box>
          </Box>
        )}
        {rows.length > FIRST_ROWS && (
          <ButtonBase
            onClick={() => setAll(!all)}
            sx={{
              alignSelf: "flex-start",
              typography: "body2",
              color: "primary.main",
              "&:hover": { textDecoration: "underline" },
              "&.Mui-focusVisible": {
                outline: `2px solid ${theme.palette.primary.main}`,
              },
            }}
          >
            {all ? "Show fewer" : `Show all ${rows.length}`}
          </ButtonBase>
        )}
        {tracked !== null && (
          <Typography variant="caption" component="p" sx={{ m: 0, ...muted }}>
            {tracked}
          </Typography>
        )}
        {skipped !== null && (
          <Typography variant="caption" component="p" sx={{ m: 0, ...muted }}>
            {skipped}
          </Typography>
        )}
      </Box>
    );
  }
  return (
    <CostFrame
      title="Compare splits"
      note={note}
      open={open}
      onOpenChange={onOpenChange}
      loading={open && loading}
    >
      {body}
    </CostFrame>
  );
}

// A both-must-agree cell: its Issues, then why occupancy's other Issues
// did not open (the reason alone when it opens none), each "(Nov 25)" kept
// on one line.
function BothCell({ cell }: { cell: CompareCell }) {
  if (!cell.tracked) return <td className="untracked">{cell.text}</td>;
  if (!cell.reason) return <td>{cell.text}</td>;
  return (
    <td>
      {cell.text !== "—" && cell.text}
      <div className="reason">
        {cell.reason.replace(/\((\w+) (\d+)\)/g, "($1\u00a0$2)")}
      </div>
    </td>
  );
}
