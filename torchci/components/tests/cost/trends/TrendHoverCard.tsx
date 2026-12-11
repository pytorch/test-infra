import { Paper, Popper, useTheme } from "@mui/material";
import type { ReactNode } from "react";

export default function TrendHoverCard({
  anchor,
  placement,
  children,
}: {
  anchor: { getBoundingClientRect: () => DOMRect };
  placement: "left-start" | "right-start";
  children: ReactNode;
}) {
  const theme = useTheme();
  return (
    <Popper
      open
      anchorEl={anchor}
      placement={placement}
      modifiers={[{ name: "offset", options: { offset: [0, 10] } }]}
      sx={{ pointerEvents: "none", zIndex: theme.zIndex.tooltip }}
    >
      <Paper
        elevation={4}
        sx={{
          px: 1.5,
          py: 1,
          minWidth: 250,
          maxWidth: 340,
          border: `1px solid ${theme.palette.divider}`,
        }}
      >
        {children}
      </Paper>
    </Popper>
  );
}
