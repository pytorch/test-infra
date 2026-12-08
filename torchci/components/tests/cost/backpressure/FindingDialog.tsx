import {
  Box,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  TextField,
  Typography,
} from "@mui/material";
import KeyButton from "components/tests/cost/KeyButton";
import type { Day } from "lib/api/tests/cost/contracts";
import { type Finding, parseFinding } from "lib/tests/cost/backpressure/brief";
import { VERDICT_LABELS } from "lib/tests/cost/backpressure/noise";
import { MONOSPACE_FONT_FAMILY } from "lib/tests/header";
import { useState } from "react";

export interface FindingDialogProps {
  open: boolean;
  seriesKey: string;
  title: string; // the series' name
  // The trigger an example finding is for.
  trigger: { rule: "sustained" | "surge"; day: Day } | null;
  onClose: () => void;
  onAttach: (_finding: Finding) => void;
}

// A finding written for the trigger, to try the dialog with.
export function exampleFinding(
  seriesKey: string,
  trigger: { rule: "sustained" | "surge"; day: Day }
): Finding {
  return {
    trigger: {
      series: seriesKey,
      rule: trigger.rule,
      opened: trigger.day,
      window: { from: trigger.day, to: trigger.day },
    },
    verdict: "nuisance",
    confidence: "low",
    summary:
      "Example: the level alternates around the open line with no lasting change.",
    facts: [{ claim: "Example fact.", source: "this snapshot" }],
    hypotheses: [
      { claim: "Example hypothesis.", support: "the shape", confidence: "low" },
    ],
    open_questions: [],
    next_evidence: [],
  };
}

const VERDICTS: Record<Finding["verdict"], string> = {
  nuisance: VERDICT_LABELS.nuisance,
  expected_growth: VERDICT_LABELS.expected_growth,
  regression: VERDICT_LABELS.regression,
  unknown: "Unknown (stays unreviewed)",
};

// "Paste finding": the agent's Finding JSON (bare or fenced), checked
// against the brief's schema and this series as it is typed; Attach puts
// its verdict on the series (in the URL) and its summary beside it (in
// memory). Nothing is sent anywhere.
export default function FindingDialog({
  open,
  seriesKey,
  title,
  trigger,
  onClose,
  onAttach,
}: FindingDialogProps) {
  const [text, setText] = useState("");
  const parsed = text.trim() ? parseFinding(text, { series: seriesKey }) : null;
  const close = () => {
    setText("");
    onClose();
  };
  return (
    <Dialog
      open={open}
      onClose={close}
      fullWidth
      maxWidth="sm"
      aria-labelledby="finding-title"
    >
      <DialogTitle id="finding-title" sx={{ pb: 0.5 }}>
        Paste finding · {title}
      </DialogTitle>
      <DialogContent>
        <Typography variant="body2" color="text.secondary" sx={{ mb: 1 }}>
          The agent&apos;s Finding JSON, as the brief asks for it.
        </Typography>
        <TextField
          autoFocus
          multiline
          minRows={8}
          maxRows={16}
          fullWidth
          value={text}
          onChange={(e) => setText(e.target.value)}
          placeholder='{"trigger": {"series": …}, "verdict": "nuisance", …}'
          slotProps={{
            htmlInput: {
              "aria-label": "Finding JSON",
              spellCheck: false,
              style: { fontFamily: MONOSPACE_FONT_FAMILY, fontSize: 12 },
            },
          }}
        />
        <Box sx={{ mt: 1, minHeight: 48, typography: "body2" }}>
          {parsed === null ? (
            <Typography variant="caption" color="text.secondary">
              Checked as you paste.
            </Typography>
          ) : parsed.ok ? (
            <>
              <div>
                <b>{VERDICTS[parsed.finding.verdict]}</b> ·{" "}
                {parsed.finding.confidence} confidence
              </div>
              <Box sx={{ color: "text.secondary" }}>
                {parsed.finding.summary}
              </Box>
            </>
          ) : (
            <Box
              component="ul"
              sx={{ m: 0, pl: 2.5, color: "error.main" }}
              aria-label="Problems"
            >
              {parsed.errors.slice(0, 5).map((e) => (
                <li key={e}>{e}</li>
              ))}
              {parsed.errors.length > 5 && (
                <li>+{parsed.errors.length - 5} more</li>
              )}
            </Box>
          )}
        </Box>
      </DialogContent>
      <DialogActions sx={{ px: 3, pb: 2 }}>
        {trigger && (
          <Box sx={{ mr: "auto" }}>
            <KeyButton
              title="Fill in an example finding for this trigger"
              onClick={() =>
                setText(
                  JSON.stringify(exampleFinding(seriesKey, trigger), null, 2)
                )
              }
            >
              Example
            </KeyButton>
          </Box>
        )}
        <KeyButton title="Close without attaching" onClick={close}>
          Cancel
        </KeyButton>
        <KeyButton
          title={
            parsed?.ok
              ? "Attach the verdict and summary to this series"
              : "Paste a valid Finding first"
          }
          active={!!parsed?.ok}
          disabled={!parsed?.ok}
          onClick={() => {
            if (!parsed?.ok) return;
            onAttach(parsed.finding);
            close();
          }}
        >
          Attach
        </KeyButton>
      </DialogActions>
    </Dialog>
  );
}
