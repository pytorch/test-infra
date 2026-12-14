import ArrowDownwardRoundedIcon from "@mui/icons-material/ArrowDownwardRounded";
import CheckRoundedIcon from "@mui/icons-material/CheckRounded";
import CloseRoundedIcon from "@mui/icons-material/CloseRounded";
import { Box, ButtonBase, useTheme } from "@mui/material";
import { alpha } from "@mui/material/styles";
import FigureBand, {
  CELL_PADDING,
  FigureBandPlaceholder,
  FigureCaption,
  figureCellSx,
  FigureName,
  FigureTip,
  FigureValue,
  hairlines,
} from "components/tests/FigureBand";
import type { TestOptions, TestView } from "lib/api/tests/options/types";
import type { TestSummary } from "lib/api/tests/summary/types";
import { solidHueColor, STATUS_HUES } from "lib/tests/blockColors";
import { labelOf } from "lib/tests/facets";
import {
  figureCaption,
  figureOf,
  figureSentence,
  figureText,
} from "lib/tests/figures";
import {
  accentFillColor,
  headerBandColor,
  headerRuleColor,
} from "lib/tests/headerColors";
import { viewStatuses } from "lib/tests/views";
import { useState } from "react";

// The band above the tests table: the named views of GET /api/tests/options
// as a row of cells, each two lines, the view's name over the figure that
// says how its question stands (GET /api/tests/summary) with a caption
// beside the figure, and beside both lines a button that says what a click
// does. A cell is the whole button; "Show" is drawn inside it, so the
// figure, the words and the button are one target. The frame, the cell's
// grid, its name, figure and caption and the placeholders are the hub's
// figure band (FigureBand), which the cost page's facts share.
//
// The cell of the view the table is showing, and only while the table shows
// exactly that view (activeViewIds), is marked as a whole: a wash of the
// accent over the cell, at the strength the theme gives a selected menu
// item, an accent rule along its foot, its name in the accent, and its
// button filled, reading "Showing". Under the pointer or the keyboard's
// focus that button reads "Clear", which is what the next click does; not
// straight after the click that chose it, when it should still say what
// just happened. The first view is the list's defaults, so its cell is the
// one marked when the page opens; there is nothing to clear it to, so it
// keeps reading "Showing" and a click on it does nothing.

// How many cells the band's place is held for before the options arrive.
const PLACEHOLDER_CELLS = 6;
// The drawn button's height, in pixels.
const ACTION_HEIGHT = 24;

// The two faces of a chosen cell's button, stacked in one box so the cell
// does not move when one gives way to the other.
const SHOWING = "ViewBand-showing";
const CLEAR = "ViewBand-clear";
// On a chosen cell whose button gives "Showing" up for "Clear" under the
// pointer or the focus: every chosen cell but the one just chosen.
const SWAPS = "ViewBand-swaps";
const ACTION = "ViewBand-action";
// The button's word, which a narrow cell leaves out.
const WORD = "ViewBand-word";
// The narrowest cell, measured inside its padding, whose button keeps its
// word. Beside the button and its gap, 70px for "Show" with its arrow, a
// cell's second line holds the figure, a gap and the caption. At 250px
// that is 180px: a four-digit count (46px), the gap (8px) and the longest
// caption, "pull and trunk, 12 hours" (125px). In a narrower cell the
// button is its icon alone, a square, and the caption has 38px more. A
// caption that still does not fit ends in an ellipsis, as the slowest
// test's name does at any width. Six cells across are this wide from a
// window of about 1720px; a 1280px laptop's are 176px.
const WORDED_ACTION_MIN_WIDTH = 250;
const NARROW_CELL = `@container (max-width: ${WORDED_ACTION_MIN_WIDTH - 1}px)`;

export interface ViewBandProps {
  // The views the options offer, in order; undefined until the options
  // arrive, when the band holds its place.
  views: readonly TestView[] | undefined;
  // The views the table is showing exactly, usually one or none.
  activeIds: readonly string[];
  // Of those, the views a click on their marked cell clears: every one but
  // the view that is the list's defaults, which clearing would lead back to.
  clearableIds: readonly string[];
  // The figures; undefined until they arrive, or after they fail.
  summary: TestSummary | undefined;
  // The figures are on their way: their places are held.
  figuresLoading: boolean;
  // The options, for the label of a figure's window, "12 hours".
  options: TestOptions | undefined;
  onChoose: (_view: TestView) => void;
  // The marked cell was clicked again.
  onClear: (_view: TestView) => void;
}

export default function ViewBand({
  views,
  activeIds,
  clearableIds,
  summary,
  figuresLoading,
  options,
  onChoose,
  onClear,
}: ViewBandProps) {
  const theme = useTheme();
  // The view chosen by the last click, until the pointer or the focus
  // leaves its cell: its button keeps reading "Showing" meanwhile.
  const [fresh, setFresh] = useState<string | null>(null);
  if (views === undefined) {
    return <FigureBandPlaceholder cells={PLACEHOLDER_CELLS} />;
  }
  if (views.length === 0) {
    return null;
  }
  const accent = theme.palette.primary.main;
  const { selectedOpacity, hoverOpacity } = theme.palette.action;
  const wash = alpha(accent, selectedOpacity);
  const washHover = alpha(accent, selectedOpacity + hoverOpacity);
  const rule = headerRuleColor(theme);
  return (
    <FigureBand label="Starter queries" cells={views.length}>
      {views.map((view) => {
        const active = activeIds.includes(view.id);
        const figure = figureOf(summary, view);
        const text = figure === undefined ? null : figureText(figure);
        const caption = figureCaption(view, figure);
        const sentence =
          figure === undefined || options === undefined
            ? null
            : figureSentence(
                figure,
                labelOf(figure.window, options.window.values)
              );
        // A dot for each status the cell is about that has a color.
        const hues = viewStatuses(view).flatMap((status) =>
          status in STATUS_HUES
            ? [STATUS_HUES[status as keyof typeof STATUS_HUES]]
            : []
        );
        // Nothing to count takes the color out of the dots and the figure.
        const none = text?.none === true;
        // A marked view the next click leaves; the defaults' cell is marked
        // and stays, whatever is clicked on it.
        const clearable = active && clearableIds.includes(view.id);
        const settled = active && !clearable;
        // "Showing" gives way to "Clear" under the pointer or the focus,
        // once the click that chose the view is behind it.
        const swaps = clearable && fresh !== view.id;
        const wornWash = settled ? wash : washHover;
        return (
          <FigureTip
            key={view.id}
            title={
              sentence === null
                ? view.description
                : `${view.description}\n${sentence}`
            }
          >
            <ButtonBase
              disableRipple
              aria-pressed={active}
              data-view={view.id}
              className={swaps ? SWAPS : undefined}
              onClick={() => {
                if (!active) {
                  setFresh(view.id);
                  onChoose(view);
                } else if (clearable) {
                  onClear(view);
                }
              }}
              onMouseLeave={() => setFresh(null)}
              onBlur={() => setFresh(null)}
              sx={{
                // The name over the figure and its caption; the button
                // beside both lines.
                ...figureCellSx(theme, true),
                // The cell is what its button sizes itself by (NARROW_CELL).
                containerType: "inline-size",
                p: CELL_PADDING,
                textAlign: "left",
                // A click on the settled cell does nothing, and it says so.
                cursor: settled ? "default" : "pointer",
                color: "text.primary",
                backgroundColor: active ? wash : "transparent",
                boxShadow: active
                  ? `${hairlines(theme)}, inset 0 -2px 0 ${accent}`
                  : hairlines(theme),
                transition: theme.transitions.create(
                  ["background-color", "box-shadow"],
                  { duration: theme.transitions.duration.shortest }
                ),
                "@media (prefers-reduced-motion: reduce)": {
                  transition: "none",
                },
                "&:active": {
                  backgroundColor: active ? wornWash : headerBandColor(theme),
                },
                "&.Mui-focusVisible": {
                  outline: `2px solid ${accent}`,
                  outlineOffset: -2,
                },
                [`& .${CLEAR}`]: { visibility: "hidden" },
                [`&.${SWAPS}.Mui-focusVisible .${SHOWING}`]: {
                  visibility: "hidden",
                },
                [`&.${SWAPS}.Mui-focusVisible .${CLEAR}`]: {
                  visibility: "visible",
                },
                // Only where a pointer can rest on the cell: a touch leaves
                // its hover behind until the next one.
                "@media (hover: hover)": {
                  "&:hover": {
                    backgroundColor: active
                      ? wornWash
                      : theme.palette.action.hover,
                  },
                  // The button's edge answers the pointer on the cell,
                  // since the cell is what is pressed.
                  [`&:hover .${ACTION}`]: active
                    ? {}
                    : { borderColor: theme.palette.text.secondary },
                  [`&.${SWAPS}:hover .${SHOWING}`]: { visibility: "hidden" },
                  [`&.${SWAPS}:hover .${CLEAR}`]: { visibility: "visible" },
                },
              }}
            >
              <FigureName
                active={active}
                mark={
                  hues.length > 0 && (
                    <Box
                      component="span"
                      aria-hidden
                      sx={{ flex: "none", display: "flex", gap: "3px" }}
                    >
                      {hues.map((hue) => (
                        <Box
                          key={hue}
                          component="span"
                          sx={{
                            width: 8,
                            height: 8,
                            borderRadius: "50%",
                            backgroundColor: none
                              ? theme.palette.text.disabled
                              : solidHueColor(theme, hue),
                          }}
                        />
                      ))}
                    </Box>
                  )
                }
              >
                {view.label}
              </FigureName>
              <FigureValue text={text} loading={figuresLoading} />
              <FigureCaption mono={caption.name !== undefined}>
                {caption.text}
              </FigureCaption>
              <Box
                component="span"
                aria-hidden
                className={ACTION}
                sx={{
                  gridColumn: 3,
                  gridRow: "1 / 3",
                  alignSelf: "center",
                  display: "inline-grid",
                  alignItems: "center",
                  height: ACTION_HEIGHT,
                  boxSizing: "border-box",
                  padding: active ? "0 8px 0 5px" : "0 5px 0 8px",
                  borderRadius: "6px",
                  border: `1px solid ${active ? accent : rule}`,
                  backgroundColor: active
                    ? accentFillColor(theme)
                    : theme.palette.background.default,
                  color: active
                    ? theme.palette.common.white
                    : theme.palette.text.primary,
                  fontSize: 12,
                  fontWeight: 500,
                  lineHeight: 1,
                  letterSpacing: 0,
                  whiteSpace: "nowrap",
                  transition: theme.transitions.create(
                    ["background-color", "border-color", "color"],
                    { duration: theme.transitions.duration.shortest }
                  ),
                  "& > span": {
                    gridArea: "1 / 1",
                    display: "inline-flex",
                    alignItems: "center",
                    justifyContent: "center",
                    gap: "3px",
                  },
                  "& svg": { fontSize: 14 },
                  [NARROW_CELL]: {
                    width: ACTION_HEIGHT,
                    padding: 0,
                    justifyItems: "center",
                    [`& .${WORD}`]: { display: "none" },
                  },
                }}
              >
                {active ? (
                  <>
                    <span className={SHOWING}>
                      <CheckRoundedIcon />
                      <span className={WORD}>Showing</span>
                    </span>
                    {clearable && (
                      <span className={CLEAR}>
                        <CloseRoundedIcon />
                        <span className={WORD}>Clear</span>
                      </span>
                    )}
                  </>
                ) : (
                  <span>
                    <span className={WORD}>Show</span>
                    <ArrowDownwardRoundedIcon />
                  </span>
                )}
              </Box>
            </ButtonBase>
          </FigureTip>
        );
      })}
    </FigureBand>
  );
}
