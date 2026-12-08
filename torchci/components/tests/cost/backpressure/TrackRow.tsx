import { Box, Typography, useTheme } from "@mui/material";
import KeyButton from "components/tests/cost/KeyButton";
import TextButton from "components/tests/TextButton";
import { bucketColor, ruleColors } from "lib/tests/cost/backpressure/colors";
import { defaultSelected } from "lib/tests/cost/backpressure/data";
import { BUCKET_NAMES } from "lib/tests/cost/backpressure/format";
import type {
  Grain,
  Prepared,
  RunResult,
} from "lib/tests/cost/backpressure/types";
import type { Rule } from "lib/tests/cost/backpressure/urlState";
import { sameSet } from "lib/tests/cost/backpressure/view";
import GroupChooser from "./GroupChooser";

const GRAIN_KEYS: readonly { grain: Grain; label: string }[] = [
  { grain: "capacity", label: "Capacity" },
  { grain: "machine", label: "Machine" },
  { grain: "runner", label: "Runner label" },
];

export interface TrackRowProps {
  prep: Prepared;
  grain: Grain;
  selected: ReadonlySet<string>;
  onGrain: (_grain: Grain) => void;
  // null: the grain's elastic groups.
  onGroups: (_ids: string[] | null) => void;
  rule: Rule;
  onRule: (_rule: Rule) => void;
  baselines: ReadonlyMap<string, number>;
  // The machines list is still loading for a machine view.
  machinesPending: boolean;
  R: RunResult | null;
}

// What the replay tracks and which rule the page shows: Track by a grain,
// its groups (the three buckets as keys; machines and runner labels in a
// chooser), Show sustained or surge. The counts are the alert history's;
// under the row, only why nothing is replayed yet.
export default function TrackRow({
  prep,
  grain,
  selected,
  onGrain,
  onGroups,
  rule,
  onRule,
  baselines,
  machinesPending,
  R,
}: TrackRowProps) {
  const theme = useTheme();
  const colors = ruleColors(theme);
  const groups = prep.grains[grain];
  const elastic = defaultSelected(prep, grain);
  const isElastic = sameSet(selected, elastic);
  const estimated = new Set(
    grain === "machine"
      ? prep.machines.filter((m) => m.estimated).map((m) => `m:${m.name}`)
      : []
  );
  const toggle = (id: string) => {
    const next = new Set(selected);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    onGroups(groups.filter((g) => next.has(g.id)).map((g) => g.id));
  };
  const quick = (
    <Typography
      component="span"
      variant="body2"
      sx={{ color: "primary.main", display: "inline-flex", gap: 0.75 }}
    >
      <TextButton
        label="Track the elastic groups"
        onClick={() => onGroups(null)}
      >
        elastic
      </TextButton>
      ·
      <TextButton
        label="Track every group"
        onClick={() => onGroups(groups.map((g) => g.id))}
      >
        all
      </TextButton>
      ·
      <TextButton label="Track no group" onClick={() => onGroups([])}>
        none
      </TextButton>
    </Typography>
  );
  return (
    <Box sx={{ display: "flex", flexDirection: "column", gap: 1 }}>
      <Box
        role="group"
        aria-label="Tracked series"
        sx={{
          display: "flex",
          flexWrap: "wrap",
          alignItems: "center",
          gap: 0.75,
        }}
      >
        <Typography variant="body2" color="text.secondary" sx={{ mr: 0.25 }}>
          Track by
        </Typography>
        {GRAIN_KEYS.map((k) => (
          <KeyButton
            key={k.grain}
            title={`Series by ${k.label.toLowerCase()}`}
            active={grain === k.grain}
            onClick={() => onGrain(k.grain)}
          >
            {k.label}
          </KeyButton>
        ))}
        <Box sx={{ width: 8 }} />
        {grain === "capacity" ? (
          groups.map((g) => (
            <KeyButton
              key={g.id}
              title={`${selected.has(g.id) ? "Stop tracking" : "Track"} ${
                BUCKET_NAMES[g.bucket]
              }`}
              active={selected.has(g.id)}
              onClick={() => toggle(g.id)}
            >
              <Box
                component="span"
                sx={{ display: "inline-flex", alignItems: "center", gap: 0.75 }}
              >
                <Box
                  component="span"
                  aria-hidden
                  sx={{
                    width: 10,
                    height: 10,
                    borderRadius: "2px",
                    background: bucketColor(theme, g.bucket),
                    // Ringed on the accent fill, where blue would vanish.
                    boxShadow: selected.has(g.id)
                      ? `0 0 0 1.5px ${theme.palette.primary.contrastText}`
                      : "none",
                  }}
                />
                {BUCKET_NAMES[g.bucket]}
              </Box>
            </KeyButton>
          ))
        ) : (
          <>
            <GroupChooser
              title={grain === "machine" ? "Machine" : "Runner label"}
              noun={grain === "machine" ? "machines" : "runner labels"}
              groups={groups}
              selected={selected}
              onChange={(ids) => onGroups(ids)}
              baselines={baselines}
              estimated={estimated}
              disabled={machinesPending}
            />
            {quick}
          </>
        )}
        {!isElastic && grain === "capacity" && quick}
        <Box
          sx={{ ml: "auto", display: "flex", gap: 0.75, alignItems: "center" }}
        >
          <Typography variant="body2" color="text.secondary" sx={{ mr: 0.25 }}>
            Show
          </Typography>
          <KeyButton
            title="Show the sustained rule"
            active={rule === "sustained"}
            onClick={() => onRule("sustained")}
          >
            <Box
              component="span"
              sx={{
                color: rule === "sustained" ? "inherit" : colors.sustainedText,
                mr: 0.5,
              }}
            >
              ▬
            </Box>
            Sustained
          </KeyButton>
          <KeyButton
            title="Show the surge rule"
            active={rule === "surge"}
            onClick={() => onRule("surge")}
          >
            <Box
              component="span"
              sx={{
                color: rule === "surge" ? "inherit" : colors.surgeText,
                mr: 0.5,
              }}
            >
              ◆
            </Box>
            Surge
          </KeyButton>
        </Box>
      </Box>
      {(machinesPending || (R !== null && R.insufficient !== null)) && (
        <Typography variant="body2" color="text.secondary">
          {machinesPending
            ? "Loading machines…"
            : `Insufficient history: ${R?.insufficient}`}
        </Typography>
      )}
    </Box>
  );
}
