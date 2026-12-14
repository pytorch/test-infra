import { Box, Tooltip, Typography } from "@mui/material";
import { PILL_HEIGHT } from "lib/tests/layout";
import type { ReactNode } from "react";

// A caption of the hub's pages and the line it sits on: the tests table's
// "Updated 6 mins ago" above the table (Updated), and the note under a band
// of figures (FigureBandNote). One look, set here once.

// A caption's line: PILL_HEIGHT tall, the caption at its right end on its
// bottom edge, so the line is as tall before the caption arrives as after.
// `mb` is the gap to what follows it, the table's.
export function CaptionLine({
  mb,
  children,
}: {
  mb?: number;
  children: ReactNode;
}) {
  return (
    <Box
      sx={{
        display: "flex",
        alignItems: "flex-end",
        justifyContent: "flex-end",
        minHeight: PILL_HEIGHT,
        mb,
      }}
    >
      {children}
    </Box>
  );
}

// A caption's words: body2 in the secondary color, its figures in tabular
// numerals, and what more there is to say on hover, under its right end.
// Kept on one line (`nowrap`), or, for a caption whose parts may wrap, set
// against the line's right end. `describeChild` makes the tooltip describe
// the words rather than name them.
export function CaptionText({
  title,
  describeChild,
  nowrap = false,
  children,
}: {
  title: string | undefined;
  describeChild?: boolean;
  nowrap?: boolean;
  children: ReactNode;
}) {
  return (
    <Tooltip
      title={title}
      enterDelay={600}
      placement="bottom-end"
      describeChild={describeChild}
      slotProps={{ tooltip: { sx: { whiteSpace: "pre-line" } } }}
    >
      <Typography
        variant="body2"
        component="p"
        sx={{
          color: "text.secondary",
          whiteSpace: nowrap ? "nowrap" : undefined,
          textAlign: nowrap ? undefined : "right",
          fontVariantNumeric: "tabular-nums",
        }}
      >
        {children}
      </Typography>
    </Tooltip>
  );
}
