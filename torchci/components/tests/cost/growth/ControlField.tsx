import { Box, useTheme } from "@mui/material";
import type { ReactNode } from "react";

// The height of a field, its legend included: the legend sits on the top
// edge, so the edged box is 40 px, as a small outlined TextField's is, and
// the row's fields line up with the owner picker.
export const FIELD_HEIGHT = 46;

// A group of controls in the look of MUI's outlined fields: a ruled box
// with its name on the top edge, ringed in the accent while a control in it
// has the focus. A fieldset, so the name is the group's for assistive
// technology too.
export default function ControlField({
  label,
  children,
}: {
  label: string;
  children: ReactNode;
}) {
  const theme = useTheme();
  const edge =
    theme.palette.mode === "dark"
      ? "rgba(255, 255, 255, 0.23)"
      : "rgba(0, 0, 0, 0.23)";
  return (
    <Box
      component="fieldset"
      sx={{
        m: 0,
        px: 1.25,
        pt: 0,
        pb: "3px",
        minWidth: 0,
        height: FIELD_HEIGHT,
        display: "flex",
        alignItems: "center",
        gap: 0.75,
        border: `1px solid ${edge}`,
        borderRadius: `${theme.shape.borderRadius}px`,
        "&:hover": { borderColor: theme.palette.text.primary },
        "&:focus-within": {
          borderColor: theme.palette.primary.main,
          boxShadow: `inset 0 0 0 1px ${theme.palette.primary.main}`,
        },
        "&:focus-within > legend": { color: theme.palette.primary.main },
      }}
    >
      <Box
        component="legend"
        sx={{
          fontSize: 12,
          lineHeight: 1,
          px: 0.5,
          ml: -0.5,
          color: "text.secondary",
        }}
      >
        {label}
      </Box>
      {children}
    </Box>
  );
}
