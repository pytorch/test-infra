import { Box, Button, Typography, useTheme } from "@mui/material";
import CostFrame from "components/tests/cost/CostFrame";
import { ruleColors } from "lib/tests/cost/backpressure/colors";
import { type Grain, GRAINS } from "lib/tests/cost/backpressure/types";
import type { GrainResult } from "lib/tests/cost/backpressure/view";
import { HEADER_TITLE_STYLE } from "lib/tests/layout";
import { Fragment } from "react";

const GRAIN_NAMES: Record<Grain, string> = {
  capacity: "Capacity",
  machine: "Machine",
  runner: "Runner label",
};
const GROUP_NOUNS: Record<Grain, string> = {
  capacity: "buckets",
  machine: "machines",
  runner: "runner labels",
};

export type GrainCell = GrainResult | "loading" | "error";

export interface CompareGrainsProps {
  open: boolean;
  onOpenChange: (_open: boolean) => void;
  // null while folded.
  rows: Record<Grain, GrainCell> | null;
  current: Grain;
  onRetryMachines: () => void;
}

// The same detector at each grain, each tracking its elastic groups with
// the settings, dates, eligibility and what-ifs in force: how many series
// it evaluates, how many owners an Issue would reach and how many Issues
// each rule opens. Folded by default.
export default function CompareGrains({
  open,
  onOpenChange,
  rows,
  current,
  onRetryMachines,
}: CompareGrainsProps) {
  const theme = useTheme();
  const colors = ruleColors(theme);
  const head = (text: string, color?: string) => (
    <Typography
      variant="caption"
      sx={{
        ...HEADER_TITLE_STYLE,
        color: color ?? "text.secondary",
        textAlign: "right",
        "&:first-of-type": { textAlign: "left" },
      }}
    >
      {text}
    </Typography>
  );
  const num = (n: number, bold: boolean) => (
    <Box
      sx={{
        textAlign: "right",
        fontVariantNumeric: "tabular-nums",
        fontWeight: bold ? 600 : 400,
      }}
    >
      {n}
    </Box>
  );
  return (
    <CostFrame
      title="Compare grains"
      note="Detector results by grain · elastic groups · same settings"
      open={open}
      onOpenChange={onOpenChange}
    >
      <Box
        sx={{
          display: "grid",
          gridTemplateColumns:
            "minmax(120px, 1.4fr) repeat(5, minmax(72px, 1fr))",
          columnGap: 2,
          rowGap: 0.75,
          alignItems: "baseline",
          typography: "body2",
          maxWidth: 900,
        }}
      >
        {head("Grain")}
        {head("Groups")}
        {head("Evaluated series")}
        {head("Affected owners")}
        {head("▬ Sustained", colors.sustainedText)}
        {head("◆ Surge", colors.surgeText)}
        {GRAINS.map((g) => {
          const cell = rows?.[g];
          const bold = g === current;
          return (
            <Fragment key={g}>
              <Box sx={{ fontWeight: bold ? 600 : 400 }}>
                {GRAIN_NAMES[g]}
                {bold && (
                  <Box
                    component="span"
                    sx={{
                      ml: 0.75,
                      typography: "caption",
                      color: "text.secondary",
                    }}
                  >
                    shown
                  </Box>
                )}
              </Box>
              {cell === undefined || cell === "loading" ? (
                <Box sx={{ gridColumn: "span 5", color: "text.secondary" }}>
                  Loading machines…
                </Box>
              ) : cell === "error" ? (
                <Box sx={{ gridColumn: "span 5", color: "text.secondary" }}>
                  Could not load the machines.{" "}
                  <Button size="small" onClick={onRetryMachines}>
                    Retry
                  </Button>
                </Box>
              ) : (
                <>
                  <Box
                    sx={{
                      textAlign: "right",
                      fontVariantNumeric: "tabular-nums",
                      color: "text.secondary",
                    }}
                  >
                    {cell.groups} {GROUP_NOUNS[g]}
                  </Box>
                  {num(cell.series, bold)}
                  {num(cell.owners, bold)}
                  {num(cell.sustained, bold)}
                  {num(cell.surge, bold)}
                </>
              )}
            </Fragment>
          );
        })}
      </Box>
    </CostFrame>
  );
}
