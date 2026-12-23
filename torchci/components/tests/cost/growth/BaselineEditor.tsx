import {
  Box,
  Button,
  ButtonBase,
  InputAdornment,
  Popover,
  TextField,
  useTheme,
} from "@mui/material";
import { alpha } from "@mui/material/styles";
import { CAPACITY_BUCKET_NAMES } from "lib/tests/cost/capacity";
import {
  type BaselineShortcut,
  type BaselineShortcutKind,
  type BucketGrowth,
  openLine,
} from "lib/tests/cost/growth";
import { enteredBaselineValue } from "lib/tests/cost/growthUrl";
import {
  ownerName,
  pctOver,
  pctText,
  perCommitText,
  riseText,
} from "lib/tests/cost/growthView";
import { dayLabel, rangeText } from "lib/tests/cost/select";
import { useId, useState } from "react";

export interface BaselineEditorProps {
  // The readout's Baseline cell it hangs under.
  anchor: HTMLElement;
  owner: string;
  growth: BucketGrowth;
  // The values it offers to fill the field with (growth.ts
  // baselineShortcuts).
  shortcuts: readonly BaselineShortcut[];
  growthPct: number;
  // A value to keep for the bucket, typed or filled in.
  onApply: (_value: number) => void;
  onClose: () => void;
}

// A bucket's baseline typed in, under its cell in the readout: a number in
// h/commit, starting at the baseline in use, or filled from a value the
// owner's data gives (Year to date, the last 28 days, the selected range),
// with one line saying where the open line would be and the latest value
// against it. Apply (or Enter) keeps a value that was changed or filled;
// Cancel, Esc or a click away keeps none.
export default function BaselineEditor({
  anchor,
  owner,
  growth,
  shortcuts,
  growthPct,
  onApply,
  onClose,
}: BaselineEditorProps) {
  const theme = useTheme();
  const titleId = useId();
  const initial = perCommitText(growth.baseline);
  const [text, setText] = useState(initial === "—" ? "" : initial);
  const [picked, setPicked] = useState<BaselineShortcutKind | null>(null);
  const value = enteredBaselineValue(text);
  const name = CAPACITY_BUCKET_NAMES[growth.bucket];
  const now = growth.latest?.value ?? null;
  const apply = () => {
    if (value === null) return;
    if (text !== initial || picked !== null) onApply(value);
    else onClose();
  };
  let preview = "Enter a number of hours per commit above 0";
  if (value !== null) {
    const line = openLine(value, growthPct, growth.floor);
    preview = `Open line ${perCommitText(line.open)} (${riseText(line.rise)})`;
    if (now !== null) {
      preview += ` · now ${perCommitText(now)}, ${pctText(
        pctOver(now, value)
      )} vs this`;
    }
  }
  return (
    <Popover
      open
      anchorEl={anchor}
      onClose={onClose}
      anchorOrigin={{ vertical: "bottom", horizontal: "left" }}
      transformOrigin={{ vertical: "top", horizontal: "left" }}
      slotProps={{
        paper: {
          role: "dialog",
          "aria-labelledby": titleId,
          sx: { mt: 0.75, width: 380, p: 1.75, pb: 1.25 },
        },
      }}
    >
      <Box
        sx={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "baseline",
          mb: 1.25,
        }}
      >
        <Box id={titleId} component="b" sx={{ fontSize: 14, fontWeight: 600 }}>
          {name} baseline
        </Box>
        <Box component="span" sx={{ fontSize: 12, color: "text.secondary" }}>
          {ownerName(owner)}
        </Box>
      </Box>
      <TextField
        autoFocus
        fullWidth
        size="small"
        value={text}
        error={value === null}
        onChange={(e) => {
          setText(e.target.value);
          setPicked(null);
        }}
        onFocus={(e) => e.target.select()}
        onKeyDown={(e) => {
          if (e.key === "Enter") {
            e.preventDefault();
            apply();
          }
        }}
        slotProps={{
          htmlInput: {
            inputMode: "decimal",
            "aria-label": `${name} baseline, h/commit`,
            sx: { fontSize: 16, fontVariantNumeric: "tabular-nums" },
          },
          input: {
            endAdornment: (
              <InputAdornment position="end">
                <Box component="span" sx={{ fontSize: 13 }}>
                  h/commit
                </Box>
              </InputAdornment>
            ),
          },
        }}
        sx={{ "& .MuiInputBase-root": { backgroundColor: "transparent" } }}
      />
      <Box
        sx={{
          mt: 0.75,
          fontSize: 12,
          color: value === null ? "error.main" : "text.secondary",
        }}
      >
        {preview}
      </Box>
      <Box
        sx={{
          mt: 1.5,
          mb: 0.5,
          fontSize: 11,
          fontWeight: 600,
          letterSpacing: "0.06em",
          textTransform: "uppercase",
          color: "text.secondary",
        }}
      >
        Fill from
      </Box>
      {shortcuts.map((s) => {
        const ready = s.complete && s.value !== null;
        const detail =
          s.dataFrom === null
            ? rangeText(s.range)
            : `${rangeText(s.range)} · data from ${dayLabel(s.dataFrom)}`;
        return (
          <ButtonBase
            key={s.kind}
            aria-pressed={picked === s.kind}
            disabled={!ready}
            title={s.complete ? undefined : "Loading these days"}
            onClick={() => {
              if (s.value === null) return;
              setText(s.value.toFixed(2));
              setPicked(s.kind);
            }}
            sx={{
              display: "flex",
              width: "100%",
              justifyContent: "space-between",
              alignItems: "center",
              textAlign: "left",
              px: 0.75,
              py: 0.625,
              borderRadius: `${theme.shape.borderRadius}px`,
              backgroundColor:
                picked === s.kind
                  ? alpha(
                      theme.palette.primary.main,
                      theme.palette.mode === "dark" ? 0.24 : 0.12
                    )
                  : "transparent",
              "&:hover": { backgroundColor: theme.palette.action.hover },
            }}
          >
            <Box component="span">
              <Box
                component="span"
                sx={{ display: "block", fontSize: 13, fontWeight: 500 }}
              >
                {s.name}
              </Box>
              <Box
                component="span"
                sx={{ display: "block", fontSize: 12, color: "text.secondary" }}
              >
                {detail}
              </Box>
            </Box>
            <Box
              component="span"
              sx={{ fontSize: 13, fontVariantNumeric: "tabular-nums" }}
            >
              {s.complete ? perCommitText(s.value) : "…"}
              <Box
                component="span"
                sx={{ ml: 0.5, fontSize: 11.5, color: "text.secondary" }}
              >
                h/commit
              </Box>
            </Box>
          </ButtonBase>
        );
      })}
      <Box
        sx={{
          display: "flex",
          alignItems: "center",
          gap: 1,
          mt: 1.25,
          pt: 1.25,
          borderTop: `1px solid ${theme.palette.divider}`,
        }}
      >
        <Box
          component="span"
          sx={{ mr: "auto", fontSize: 11.5, color: "text.secondary" }}
        >
          Enter applies · Esc cancels
        </Box>
        <Button size="small" onClick={onClose} sx={{ textTransform: "none" }}>
          Cancel
        </Button>
        <Button
          size="small"
          variant="contained"
          disableElevation
          disabled={value === null}
          onClick={apply}
          sx={{ textTransform: "none" }}
        >
          Apply
        </Button>
      </Box>
    </Popover>
  );
}
