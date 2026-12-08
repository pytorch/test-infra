import { Box, Typography, useTheme } from "@mui/material";
import { alpha } from "@mui/material/styles";
import KeyButton from "components/tests/cost/KeyButton";
import type { Day } from "lib/api/tests/cost/contracts";
import { hueColors } from "lib/tests/blockColors";
import { ruleColors } from "lib/tests/cost/backpressure/colors";
import {
  dayLabel,
  rangeText,
  rangeWithYear,
} from "lib/tests/cost/backpressure/format";
import type { Params } from "lib/tests/cost/backpressure/types";
import {
  detectorLines,
  overlapsEvaluation,
  type Token,
} from "lib/tests/cost/backpressure/view";
import { accentTextColor } from "lib/tests/headerColors";

export interface RangeLineProps {
  params: Params;
  // The days evaluated, the last resolved (null until the trend is in).
  evaluate: { from: Day; to: Day } | null;
  // Anything differs from the defaults: settings, groups or what-ifs.
  changed: boolean;
  onReset: () => void;
}

// The detector's days in one muted line: the baseline (with its year) and
// the days evaluated, UTC (an end not known yet is "…"), an overlap flagged
// as retrospective; and a reset to the defaults once anything differs from
// them, keeping the hours split. The rules themselves are in the settings.
export function RangeLine({
  params: P,
  evaluate,
  changed,
  onReset,
}: RangeLineProps) {
  const theme = useTheme();
  const overlap = overlapsEvaluation(P);
  return (
    <>
      <Typography
        variant="body2"
        component="span"
        sx={{ color: "text.secondary", fontVariantNumeric: "tabular-nums" }}
      >
        Baseline {rangeWithYear(P.bw0, P.bw1)} · Evaluate{" "}
        {evaluate
          ? rangeText(evaluate)
          : P.ev1 !== null
          ? rangeText({ from: P.ev0, to: P.ev1 })
          : `${dayLabel(P.ev0)} – …`}
        {P.hz > 0 ? ` + ${P.hz} synthetic wk` : ""} · UTC
        {overlap && (
          <Box
            component="span"
            sx={{ color: hueColors(theme, "yellow").text, fontWeight: 600 }}
          >
            {" "}
            · retrospective (overlap)
          </Box>
        )}
      </Typography>
      {changed && (
        <KeyButton
          title="Reset the settings, tracked groups, what-ifs and series overrides to the defaults; keeps the hours split"
          onClick={onReset}
        >
          ↺ Defaults
        </KeyButton>
      )}
    </>
  );
}

// The detector's configuration: the two rules as formula lines generated
// from the settings in force, a changed value in the accent, and the
// identity of h/commit and who is tracked.
export function RuleLines({ params: P }: { params: Params }) {
  const theme = useTheme();
  const colors = ruleColors(theme);
  const lines = detectorLines(P);
  return (
    <Box
      sx={{
        display: "grid",
        gridTemplateColumns: "max-content minmax(0, 1fr)",
        columnGap: 1,
        rowGap: 0.5,
        typography: "body2",
        lineHeight: 1.5,
      }}
    >
      <Box sx={{ color: colors.sustainedText, fontWeight: 600 }}>▬</Box>
      <Tokens tokens={lines.sustained} />
      <Box sx={{ color: colors.surgeText, fontWeight: 600 }}>◆</Box>
      <Tokens tokens={lines.surge} />
      <Box />
      <Typography
        variant="caption"
        component="div"
        sx={{ color: "text.secondary" }}
      >
        <Tokens tokens={lines.tracking} />
      </Typography>
    </Box>
  );
}

function Tokens({ tokens }: { tokens: readonly Token[] }) {
  const theme = useTheme();
  return (
    <Box component="span">
      {tokens.map((tok, i) =>
        tok.value ? (
          <Box
            key={i}
            component="span"
            sx={{
              fontWeight: 600,
              fontVariantNumeric: "tabular-nums",
              ...(tok.changed
                ? {
                    color: accentTextColor(theme),
                    backgroundColor: alpha(
                      theme.palette.primary.main,
                      theme.palette.action.selectedOpacity
                    ),
                    borderRadius: "4px",
                    px: 0.375,
                  }
                : { color: "text.primary" }),
            }}
          >
            {tok.text}
          </Box>
        ) : (
          <span key={i}>{tok.text}</span>
        )
      )}
    </Box>
  );
}
