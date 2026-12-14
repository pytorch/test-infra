import { Box } from "@mui/material";
import KeyButton from "components/tests/cost/KeyButton";
import type { WorkflowPreset } from "lib/api/tests/cost/types";
import { isScope } from "lib/tests/cost/runnerHours";

// The workflows card's scope keys: every workflow and each preset, the one
// in force filled. A custom scope, the workflows ticked in the card, fills
// none; the hub's row says it (WorkflowsSelect).
export default function ScopeKeys({
  presets,
  scope,
  onScopeChange,
}: {
  presets: WorkflowPreset[];
  scope: readonly string[];
  onScopeChange: (_workflows: string[]) => void;
}) {
  const preset = presets.find((p) => isScope(scope, p.workflows));
  return (
    <Box sx={{ display: "flex", flexWrap: "wrap", gap: 0.75 }}>
      <KeyButton
        title="Every workflow"
        active={scope.length === 0}
        onClick={() => onScopeChange([])}
      >
        All workflows
      </KeyButton>
      {presets.map((p) => (
        <KeyButton
          key={p.value}
          title={`${p.workflows.join(" + ")}: ${p.description}`}
          active={preset?.value === p.value}
          onClick={() => onScopeChange([...p.workflows])}
        >
          {p.label}
        </KeyButton>
      ))}
    </Box>
  );
}
