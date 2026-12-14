import { Box, Skeleton, Tooltip, useTheme } from "@mui/material";
import type { Theme } from "@mui/material/styles";
import { CaptionLine, CaptionText } from "components/tests/Caption";
import type { FigureText } from "lib/tests/figures";
import { MONOSPACE_FONT_FAMILY } from "lib/tests/header";
import { accentTextColor } from "lib/tests/headerColors";
import type { ReactElement, ReactNode } from "react";

// A band of figures under a hub page's row: cells side by side in one frame,
// each two lines, a muted name over a figure with a small caption beside it
// on the figure's baseline. The tests page's band (ViewBand) makes each cell
// a button that chooses a view; the cost page's facts (PageFacts) are cells
// to read (FigureCell). This module is how a band looks, and only that: the
// frame, the cell's grid, its name, figure and caption, the placeholders that
// hold their places, the cell's tooltip, and the note a band may have under
// it.

// The two lines of a cell, in pixels, so a band is as tall before its
// figures arrive as after: the name, and the figure. The caption is set on
// the figure's baseline, in a line of its own height that fits inside the
// figure's.
const LABEL_LINE = 18;
const FIGURE_LINE = 26;
const CAPTION_LINE = 16;

export const CELL_PADDING = "9px 12px 8px 14px";

// The band's frame: cells side by side at full width, three and then two to
// a row as the window narrows, hairlines between them and the table's own
// border around them. The hairlines are each cell's shadow, cast into the
// one pixel between cells, so a last row with fewer cells needs no filler,
// and the frame clips those at its right and bottom edges.
function bandSx(cells: number) {
  return {
    display: "grid",
    gridTemplateColumns: {
      xs: "repeat(2, minmax(0, 1fr))",
      sm: "repeat(3, minmax(0, 1fr))",
      lg: `repeat(${cells}, minmax(0, 1fr))`,
    },
    gap: "1px",
    border: "1px solid var(--table-border-color)",
    borderRadius: "4px",
    overflow: "hidden",
    mb: 1.5,
  } as const;
}

// A cell's hairlines, its shadow cast into the gaps on its right and below.
export function hairlines(theme: Theme): string {
  const line = theme.palette.divider;
  return `1px 0 0 0 ${line}, 0 1px 0 0 ${line}, 1px 1px 0 0 ${line}`;
}

// A cell's grid and type: the name over the figure and its caption, which
// share a baseline; with `action`, a third column beside both lines for what
// a click on the cell does (ViewBand's button). A cell adds its padding,
// CELL_PADDING, and its hairlines.
export function figureCellSx(theme: Theme, action = false) {
  return {
    ...theme.typography.body2,
    display: "grid",
    gridTemplateColumns: action
      ? "auto minmax(0, 1fr) auto"
      : "auto minmax(0, 1fr)",
    gridTemplateRows: `${LABEL_LINE}px ${FIGURE_LINE}px`,
    alignContent: "start",
    alignItems: "baseline",
    justifyContent: "stretch",
    columnGap: "8px",
    minWidth: 0,
  } as const;
}

// The frame around a band's cells, as a group named for assistive
// technology; `cells` is how many it sets side by side at full width.
export default function FigureBand({
  label,
  cells,
  children,
}: {
  label: string;
  cells: number;
  children: ReactNode;
}) {
  return (
    <Box role="group" aria-label={label} sx={bandSx(cells)}>
      {children}
    </Box>
  );
}

// A cell's place until it is known: the places of its name, its figure and
// its caption.
export function FigureCellPlaceholder() {
  const theme = useTheme();
  return (
    <Box sx={{ p: CELL_PADDING, boxShadow: hairlines(theme) }}>
      <Skeleton
        variant="text"
        sx={{
          width: "9ch",
          fontSize: 12.5,
          lineHeight: `${LABEL_LINE}px`,
        }}
      />
      <Box
        sx={{
          display: "flex",
          alignItems: "center",
          gap: "8px",
          height: FIGURE_LINE,
        }}
      >
        <Skeleton
          variant="text"
          sx={{
            width: "3ch",
            fontSize: 19,
            lineHeight: `${FIGURE_LINE}px`,
          }}
        />
        <Skeleton
          variant="text"
          sx={{
            width: "12ch",
            fontSize: 12,
            lineHeight: `${CAPTION_LINE}px`,
          }}
        />
      </Box>
    </Box>
  );
}

// A band's place until its cells are known, with nothing to read out.
export function FigureBandPlaceholder({ cells }: { cells: number }) {
  return (
    <Box aria-hidden sx={bandSx(cells)}>
      {Array.from({ length: cells }, (_, index) => (
        <FigureCellPlaceholder key={index} />
      ))}
    </Box>
  );
}

// A cell's first line: its name, muted, or in the accent as text while the
// cell is the one chosen (`active`), after a mark when it has one (the
// tests page's status dots); a name too long for the cell ends in an
// ellipsis.
export function FigureName({
  active = false,
  mark,
  children,
}: {
  active?: boolean;
  mark?: ReactNode;
  children: ReactNode;
}) {
  const theme = useTheme();
  return (
    <Box
      component="span"
      sx={{
        gridColumn: "1 / 3",
        gridRow: 1,
        display: "flex",
        alignItems: "center",
        gap: "7px",
        minWidth: 0,
        fontSize: 12.5,
        fontWeight: 500,
        lineHeight: `${LABEL_LINE}px`,
        letterSpacing: 0,
        color: active ? accentTextColor(theme) : theme.palette.text.secondary,
        transition: theme.transitions.create("color", {
          duration: theme.transitions.duration.shortest,
        }),
      }}
    >
      {mark}
      <Box
        component="span"
        sx={{
          minWidth: 0,
          overflow: "hidden",
          textOverflow: "ellipsis",
          whiteSpace: "nowrap",
        }}
      >
        {children}
      </Box>
    </Box>
  );
}

// A cell's figure, 19px and bold, a unit set small beside it: "21.6 min".
// A figure of none is muted. With no figure, a skeleton holds its place
// while it is on its way (`loading`), and a dash stands for it after.
export function FigureValue({
  text,
  loading,
}: {
  text: FigureText | null;
  loading: boolean;
}) {
  const theme = useTheme();
  const none = text?.none === true;
  return (
    <Box
      component="span"
      sx={{
        gridColumn: 1,
        gridRow: 2,
        // The line's height is fixed: a unit set smaller beside the number
        // would otherwise make its line taller than a bare count's, and the
        // cells would not be as tall.
        height: FIGURE_LINE,
        fontSize: 19,
        fontWeight: 700,
        lineHeight: `${FIGURE_LINE}px`,
        letterSpacing: "-0.01em",
        whiteSpace: "nowrap",
        fontVariantNumeric: "tabular-nums",
        color: text === null || none ? theme.palette.text.disabled : "inherit",
      }}
    >
      {text !== null ? (
        <>
          {text.value}
          {text.unit !== undefined && (
            // The space is the unit's own, at its smaller size, so the two
            // sit close and still read as two words.
            <Box
              component="span"
              sx={{
                fontSize: 12,
                fontWeight: 400,
                lineHeight: 1,
                letterSpacing: 0,
                whiteSpace: "pre",
                color: none ? "inherit" : theme.palette.text.secondary,
              }}
            >
              {` ${text.unit}`}
            </Box>
          )}
        </>
      ) : loading ? (
        <Skeleton
          variant="text"
          sx={{ display: "inline-block", width: "2.4ch" }}
        />
      ) : (
        <span aria-hidden>—</span>
      )}
    </Box>
  );
}

// A cell's caption, beside the figure on its baseline, in what the figure
// leaves of the line, ending in an ellipsis when that is too little; a name
// from the code, a test's, is set monospace (`mono`).
export function FigureCaption({
  mono = false,
  children,
}: {
  mono?: boolean;
  children: ReactNode;
}) {
  const theme = useTheme();
  return (
    <Box
      component="span"
      sx={{
        gridColumn: 2,
        gridRow: 2,
        minWidth: 0,
        fontSize: mono ? 11 : 12,
        fontFamily: mono ? MONOSPACE_FONT_FAMILY : "inherit",
        lineHeight: `${CAPTION_LINE}px`,
        letterSpacing: 0,
        color: theme.palette.text.secondary,
        overflow: "hidden",
        textOverflow: "ellipsis",
        whiteSpace: "nowrap",
      }}
    >
      {children}
    </Box>
  );
}

// What a cell is about, on hover: a tooltip under the cell's left end, its
// lines kept. It describes the cell, so a cell that is a button keeps its
// own words as its name. No title, no tooltip.
export function FigureTip({
  title,
  children,
}: {
  title: string | undefined;
  children: ReactElement;
}) {
  return (
    <Tooltip
      title={title}
      enterDelay={600}
      placement="bottom-start"
      describeChild
      slotProps={{
        tooltip: { sx: { whiteSpace: "pre-line", maxWidth: 380 } },
      }}
    >
      {children}
    </Tooltip>
  );
}

export interface FigureCellProps {
  name: string;
  // The figure; null while it is on its way (`loading`), or when there is
  // none, when a dash stands for it.
  figure: FigureText | null;
  loading: boolean;
  caption: string;
  // How the figure is counted, on hover; none for a cell with nothing more
  // to say.
  title?: string;
}

// A cell to read, not to press: the name, the figure and its caption, and
// how the figure is counted on hover.
export function FigureCell({
  name,
  figure,
  loading,
  caption,
  title,
}: FigureCellProps) {
  const theme = useTheme();
  return (
    <FigureTip title={title}>
      <Box
        sx={{
          ...figureCellSx(theme),
          p: CELL_PADDING,
          color: "text.primary",
          boxShadow: hairlines(theme),
        }}
      >
        <FigureName>{name}</FigureName>
        <FigureValue text={figure} loading={loading} />
        <FigureCaption>{caption}</FigureCaption>
      </Box>
    </FigureTip>
  );
}

// A note under a band, at its right end: what the band's figures are over.
// It is a caption of the hub's (CaptionLine, CaptionText), as the tests
// table's "Updated" is, its parts kept whole (`nowrap` spans) wrapping
// between them, and its tooltip describing it. A note on its way is a
// skeleton as wide as the note, which the caller knows.
export function FigureBandNote({
  title,
  children,
}: {
  title?: string;
  children: ReactNode;
}) {
  return (
    <CaptionLine>
      <CaptionText title={title} describeChild>
        {children}
      </CaptionText>
    </CaptionLine>
  );
}
