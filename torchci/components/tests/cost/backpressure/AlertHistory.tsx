import { Box, ButtonBase, Typography, useTheme } from "@mui/material";
import { alpha } from "@mui/material/styles";
import CostFrame from "components/tests/cost/CostFrame";
import KeyButton from "components/tests/cost/KeyButton";
import type { Day } from "lib/api/tests/cost/contracts";
import {
  provisionalBandColor,
  ruleColors,
} from "lib/tests/cost/backpressure/colors";
import {
  perCommit,
  rangeText,
  seriesName,
} from "lib/tests/cost/backpressure/format";
import {
  type FlatEvent,
  isEligible,
  type RunResult,
} from "lib/tests/cost/backpressure/types";
import type { Rule } from "lib/tests/cost/backpressure/urlState";
import type { HistoryRow, Split } from "lib/tests/cost/backpressure/view";
import { weekendBandColor } from "lib/tests/gridColors";
import { PILL_HEIGHT } from "lib/tests/layout";
import { useState } from "react";
import FleetStrip from "./FleetStrip";

// The fleet's counts, once on the page: Issues opened by each rule (the
// provisional and what-if ones apart), the eligible series and the days.
export function historyNote(
  R: Pick<RunResult, "series" | "days" | "ev0" | "ev1">,
  splits: { sustained: Split; surge: Split }
): string {
  const apart = (s: Split) => {
    const p = [];
    if (s.provisional) p.push(`${s.provisional} provisional`);
    if (s.whatIf) p.push(`${s.whatIf} what-if`);
    return p.length ? ` (${p.join(" · ")})` : "";
  };
  const eligible = R.series.filter((s) => isEligible(s.role)).length;
  return `${splits.sustained.all} sustained${apart(splits.sustained)} · ${
    splits.surge.all
  } surge Issues${apart(splits.surge)} · ${eligible} series · ${rangeText({
    from: R.days[R.ev0],
    to: R.days[R.ev1],
  })}`;
}

// Rows shown before "Show all".
const FIRST_ROWS = 10;
// Series chips on the folded band before "+ N".
const CHIPS = 6;

export interface AlertHistoryProps {
  open: boolean;
  onOpenChange: (_open: boolean) => void;
  R: RunResult | null;
  loading: boolean;
  rule: Rule;
  history: {
    rows: HistoryRow[];
    shown: number;
    total: number;
    individual: number;
  } | null;
  // The eligible series with an opening of the rule, the long tail hidden
  // when it is.
  eligible: readonly HistoryRow[];
  splits: { sustained: Split; surge: Split } | null;
  perDay: readonly number[];
  selectedKey: string | null;
  onSelect: (_key: string) => void;
  tail: boolean;
  onTail: (_shown: boolean) => void;
  individuals: boolean;
  onIndividuals: (_shown: boolean) => void;
  cutoff: number;
  baseline: { from: Day; to: Day };
  provisionalFrom: Day | null;
  whatIf: (_e: FlatEvent) => boolean;
}

// The fleet's alert history, folded by default: the band says how many
// Issues each rule opened over the evaluated days and lists the eligible
// series with Issues of the rule shown, each a chip that shows its series.
// Open, the fleet strip of that rule, the long tail's visibility (the
// clustered series and the owners under the cutoff on the baseline; the
// replay is unchanged) and, when asked for, the owners under the cutoff
// that would breach if tracked individually.
export default function AlertHistory({
  open,
  onOpenChange,
  R,
  loading,
  rule,
  history,
  eligible,
  splits,
  perDay,
  selectedKey,
  onSelect,
  tail,
  onTail,
  individuals,
  onIndividuals,
  cutoff,
  baseline,
  provisionalFrom,
  whatIf,
}: AlertHistoryProps) {
  const theme = useTheme();
  const colors = ruleColors(theme);
  const [all, setAll] = useState(false);
  const note = R && splits ? historyNote(R, splits) : undefined;
  const chips = (
    <Box sx={{ display: "flex", flexWrap: "wrap", gap: 0.75 }}>
      {eligible.slice(0, CHIPS).map(({ rec }) => {
        const on = rec.key === selectedKey;
        return (
          <ButtonBase
            key={rec.key}
            aria-pressed={on}
            onClick={() => onSelect(rec.key)}
            sx={{
              height: PILL_HEIGHT,
              px: 1.25,
              gap: 0.5,
              borderRadius: "13px",
              border: `1px solid ${
                on ? theme.palette.primary.main : theme.palette.divider
              }`,
              backgroundColor: on
                ? alpha(
                    theme.palette.primary.main,
                    theme.palette.action.selectedOpacity
                  )
                : "background.default",
              typography: "body2",
              whiteSpace: "nowrap",
              "&:hover": { borderColor: theme.palette.text.secondary },
              "&.Mui-focusVisible": {
                outline: `2px solid ${theme.palette.primary.main}`,
              },
            }}
          >
            <Box
              component="span"
              aria-hidden
              sx={{
                color:
                  rule === "sustained"
                    ? colors.sustainedText
                    : colors.surgeText,
              }}
            >
              {rule === "sustained" ? "▬" : "◆"}
            </Box>
            {seriesName(rec)}
          </ButtonBase>
        );
      })}
      {eligible.length > CHIPS && (
        <Typography
          variant="body2"
          sx={{ color: "text.secondary", alignSelf: "center" }}
        >
          +{eligible.length - CHIPS}
        </Typography>
      )}
    </Box>
  );
  const rows = history?.rows ?? [];
  const shownRows = all ? rows : rows.slice(0, FIRST_ROWS);
  const swatch = (background: string) => (
    <Box
      component="span"
      aria-hidden
      sx={{
        display: "inline-block",
        width: 12,
        height: 10,
        borderRadius: "2px",
        background,
        border: `1px solid ${theme.palette.divider}`,
      }}
    />
  );
  const legend = [
    { mark: swatch(weekendBandColor(theme)), text: "weekend" },
    { mark: swatch(provisionalBandColor(theme)), text: "provisional" },
    {
      mark: swatch(
        `repeating-linear-gradient(135deg, ${theme.palette.text.secondary} 0 1.5px, transparent 1.5px 4px)`
      ),
      text: "synthetic",
    },
    ...(rule === "sustained"
      ? [
          {
            mark: (
              <Box component="span" sx={{ color: colors.sustained }}>
                ▬
              </Box>
            ),
            text: "Issue open → closed",
          },
        ]
      : [
          {
            mark: (
              <Box component="span" sx={{ color: colors.surge }}>
                ◆
              </Box>
            ),
            text: "Issue opened",
          },
          {
            mark: (
              <Box component="span" sx={{ color: colors.surgeEdge }}>
                ◇
              </Box>
            ),
            text: "breach while an Issue is open",
          },
        ]),
  ];
  return (
    <CostFrame
      title="Alert history"
      note={note}
      keys={eligible.length > 0 ? chips : undefined}
      open={open}
      onOpenChange={onOpenChange}
      loading={loading}
    >
      {R === null || history === null ? (
        <Typography variant="body2" color="text.secondary">
          {loading
            ? "Loading…"
            : "No replay: pick at least one group to track."}
        </Typography>
      ) : (
        <Box sx={{ display: "flex", flexDirection: "column", gap: 1 }}>
          <Box
            sx={{
              display: "flex",
              flexWrap: "wrap",
              alignItems: "center",
              columnGap: 1.5,
              rowGap: 0.75,
            }}
          >
            <Box
              component="ul"
              aria-label="Legend"
              sx={{
                display: "flex",
                flexWrap: "wrap",
                gap: 1.5,
                m: 0,
                p: 0,
                listStyle: "none",
              }}
            >
              {legend.map((l) => (
                <Box
                  component="li"
                  key={l.text}
                  sx={{
                    display: "inline-flex",
                    alignItems: "center",
                    gap: 0.5,
                    typography: "caption",
                    color: "text.secondary",
                  }}
                >
                  {l.mark}
                  {l.text}
                </Box>
              ))}
            </Box>
            <Box
              sx={{
                ml: "auto",
                display: "flex",
                flexWrap: "wrap",
                alignItems: "center",
                gap: 0.75,
              }}
            >
              <KeyButton
                title={
                  tail
                    ? "Hide the clustered long tail and its owners"
                    : "Show the clustered long tail and its owners"
                }
                active={tail}
                onClick={() => onTail(!tail)}
              >
                Long tail &lt; {perCommit(cutoff)} h · {rangeText(baseline)}
              </KeyButton>
              <KeyButton
                title={
                  individuals
                    ? "Hide the owners under the cutoff"
                    : "List the owners under the cutoff that would breach if tracked individually"
                }
                active={individuals}
                onClick={() => onIndividuals(!individuals)}
              >
                Would breach if tracked individually
              </KeyButton>
              <Typography
                variant="caption"
                sx={{ color: "text.secondary", whiteSpace: "nowrap" }}
              >
                {history.shown} shown of {history.total}
                {history.individual > 0
                  ? ` · +${history.individual} would breach`
                  : ""}
              </Typography>
            </Box>
          </Box>
          <FleetStrip
            R={R}
            rule={rule}
            rows={shownRows}
            selectedKey={selectedKey}
            onSelect={onSelect}
            provisionalFrom={provisionalFrom ?? R.days[R.days.length - 1]}
            whatIf={whatIf}
            perDay={perDay}
            tailHidden={!tail}
          />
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
        </Box>
      )}
    </CostFrame>
  );
}
