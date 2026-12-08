import { Box, InputBase, useTheme } from "@mui/material";
import { alpha } from "@mui/material/styles";
import { accentTextColor } from "lib/tests/headerColors";
import { useEffect, useRef, useState } from "react";

export interface NumberFieldProps {
  // What it sets, for assistive technology: "Threshold".
  label: string;
  value: number;
  onCommit: (_value: number) => void;
  // Shown as value × scale: 100 for a percent.
  scale?: number;
  step?: number;
  // In shown units.
  min?: number;
  max?: number;
  integer?: boolean;
  unit?: string;
  // Changed from the default: the figure in the accent.
  changed?: boolean;
  width?: number;
}

const shownOf = (value: number, scale: number) =>
  String(Number((value * scale).toPrecision(10)));

// A figure typed in a small box on the page's background, as the cost
// page's filter boxes are, with its unit after it. A valid figure is set
// once typing pauses, or on Enter or leaving the box; an invalid one goes
// back to the value in force.
export default function NumberField({
  label,
  value,
  onCommit,
  scale = 1,
  step = 1,
  min = 0,
  max = Number.MAX_SAFE_INTEGER,
  integer = false,
  unit,
  changed = false,
  width = 64,
}: NumberFieldProps) {
  const theme = useTheme();
  const [text, setText] = useState(shownOf(value, scale));
  const focused = useRef(false);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(() => {
    if (!focused.current) setText(shownOf(value, scale));
  }, [value, scale]);
  useEffect(
    () => () => {
      if (timer.current !== null) clearTimeout(timer.current);
    },
    []
  );
  const parse = (s: string): number | null => {
    if (s.trim() === "") return null;
    const n = Number(s);
    if (!Number.isFinite(n) || n < min || n > max) return null;
    if (integer && !Number.isInteger(n)) return null;
    return n / scale;
  };
  const commit = (s: string) => {
    if (timer.current !== null) clearTimeout(timer.current);
    timer.current = null;
    const n = parse(s);
    if (n === null) {
      setText(shownOf(value, scale));
      return;
    }
    if (Math.abs(n - value) > 1e-12) onCommit(n);
  };
  const ink = changed ? accentTextColor(theme) : theme.palette.text.primary;
  return (
    <Box
      component="span"
      sx={{ display: "inline-flex", alignItems: "center", gap: 0.5 }}
    >
      <InputBase
        value={text}
        onFocus={() => {
          focused.current = true;
        }}
        onChange={(e) => {
          const s = e.target.value;
          setText(s);
          if (timer.current !== null) clearTimeout(timer.current);
          if (parse(s) !== null)
            timer.current = setTimeout(() => commit(s), 500);
        }}
        onBlur={(e) => {
          focused.current = false;
          commit(e.target.value);
        }}
        onKeyDown={(e) => {
          if (e.key === "Enter") commit((e.target as HTMLInputElement).value);
        }}
        inputProps={{
          "aria-label": label,
          type: "number",
          inputMode: integer ? "numeric" : "decimal",
          step,
          min,
          max: max === Number.MAX_SAFE_INTEGER ? undefined : max,
        }}
        sx={{
          width,
          px: 0.75,
          typography: "body2",
          fontVariantNumeric: "tabular-nums",
          fontWeight: changed ? 600 : 400,
          color: ink,
          border: `1px solid ${
            changed
              ? alpha(theme.palette.primary.main, 0.6)
              : theme.palette.divider
          }`,
          borderRadius: 1,
          "& input": { py: 0.25, textAlign: "right" },
          "& input::-webkit-inner-spin-button": { opacity: 0.6 },
        }}
      />
      {unit !== undefined && (
        <Box
          component="span"
          sx={{ typography: "caption", color: "text.secondary" }}
        >
          {unit}
        </Box>
      )}
    </Box>
  );
}
