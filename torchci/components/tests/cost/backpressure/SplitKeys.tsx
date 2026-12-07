import { Box, Typography } from "@mui/material";
import InfoTip from "components/tests/cost/InfoTip";
import KeyButton from "components/tests/cost/KeyButton";
import { TREND_SPLITS, type TrendSplit } from "lib/api/tests/cost/windows";
import { SPLIT_LABELS } from "lib/tests/cost/backpressure/format";

const TITLES: Record<TrendSplit, string> = {
  occupancy: "Split each job's runner-hours by occupancy (today's split)",
  test_ratio:
    "Split each job's runner-hours by its test files' share of the job's test time",
};

export const SPLIT_INFO = [
  "Occupancy: each moment of a job's runner time is divided among the test files running then (today's split).",
  "Test-time share: each job's runner time is divided among its test files by their share of the job's test time. It is not raw test time, and it does not depend on the order tests run in.",
  "Both add up to the same runner-hours per job and runner label.",
].join("\n");

export interface SplitKeysProps {
  split: TrendSplit;
  onSplit: (_split: TrendSplit) => void;
}

// How the replayed hours are split among each job's test files, a page
// choice: Hours split, Occupancy or Test-time share, and an (i) on the
// two. A switch asks for the trend again.
export default function SplitKeys({ split, onSplit }: SplitKeysProps) {
  return (
    <Box
      role="group"
      aria-label="Hours split"
      sx={{ display: "flex", alignItems: "center", gap: 0.75 }}
    >
      <Typography variant="body2" color="text.secondary" sx={{ mr: 0.25 }}>
        Hours split
      </Typography>
      {TREND_SPLITS.map((s) => (
        <KeyButton
          key={s}
          title={TITLES[s]}
          active={split === s}
          onClick={() => onSplit(s)}
        >
          {SPLIT_LABELS[s]}
        </KeyButton>
      ))}
      <InfoTip title={SPLIT_INFO} placement="bottom-end" />
    </Box>
  );
}
