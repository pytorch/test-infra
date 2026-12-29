import KeyboardArrowDownRoundedIcon from "@mui/icons-material/KeyboardArrowDownRounded";
import {
  Box,
  ButtonBase,
  ListItemText,
  Menu,
  MenuItem,
  Skeleton,
  useTheme,
} from "@mui/material";
import { alpha, type Theme } from "@mui/material/styles";
import CheckMenuItem from "components/tests/CheckMenuItem";
import {
  HEADER_KEY_RADIUS,
  headerKeyColors,
  headerKeyFocusRing,
  headerRuleColor,
} from "lib/tests/headerColors";
import { MouseEvent, type ReactNode, useId, useState } from "react";

// The control's height in pixels, which its placeholder keeps.
export const HUB_SELECT_HEIGHT = 32;
// The widest a display that can be long is drawn in its key, in pixels
// (displayMaxWidth): a set of workflows; the cost page's rates control cuts
// a rates file's name there too.
export const HUB_SELECT_DISPLAY_MAX_WIDTH = 240;
// The widest an option's detail is set in a menu, in pixels, so a long one
// wraps rather than widening the menu.
const HUB_SELECT_TEXT_MAX_WIDTH = 320;
// An option's wrapping detail: capped at that width, and broken anywhere, so
// a long unbroken name (a workflow) wraps instead of overflowing.
const HUB_SELECT_TEXT_SX = {
  maxWidth: HUB_SELECT_TEXT_MAX_WIDTH,
  whiteSpace: "normal",
  overflowWrap: "anywhere",
} as const;
// Where a key's menu hangs: from the key's right edge, a little below it.
// A popover a control in the row opens, the cost page's rates file format,
// hangs the same way.
export const HUB_SELECT_PLACEMENT = {
  anchorOrigin: { vertical: "bottom", horizontal: "right" },
  transformOrigin: { vertical: "top", horizontal: "right" },
} as const;
export const HUB_SELECT_MENU_GAP = 0.5;

// A key of the hub's row, shared by the choices here and by the cost page's
// rates control, a split button of two keys' parts in one frame
// (RatesControl), so the row's controls are one look: the room before a
// key's first words and between its words and icons, in theme spacing
// units; its icons, the chevron, at a line's size in the secondary ink; and
// the weight of what it holds now, a step heavier than its muted name.
export const HUB_KEY_PADDING = 1.5;
export const HUB_KEY_GAP = 0.75;
export const HUB_KEY_ICON_SX = { fontSize: 18, color: "text.secondary" };
export const HUB_KEY_VALUE_WEIGHT = 500;

// A key's frame as sx, all of its look but its padding and its focus ring,
// which each control marks on the element that takes the focus: the header
// keys' edge on the page's background (headerKeyColors) in either theme,
// lifted a little off the page at rest, and edged in the accent with a ring
// of its wash while its menu is open or it is otherwise lit (`ringed`); the
// body's text; the edge strengthens under the pointer.
export function hubKeyFrameSx(theme: Theme, ringed: boolean) {
  const key = headerKeyColors(theme, { open: ringed });
  const dark = theme.palette.mode === "dark";
  return {
    borderRadius: HEADER_KEY_RADIUS,
    border: `1px solid ${key.edge}`,
    backgroundColor: key.background,
    color: theme.palette.text.primary,
    boxShadow: ringed
      ? `0 0 0 3px ${alpha(
          theme.palette.primary.main,
          theme.palette.action.selectedOpacity
        )}`
      : dark
      ? "0 1px 2px rgba(0, 0, 0, 0.4)"
      : "0 1px 1.5px rgba(0, 0, 0, 0.05)",
    fontFamily: theme.typography.fontFamily,
    fontSize: theme.typography.body2.fontSize,
    whiteSpace: "nowrap",
    transition: theme.transitions.create(["border-color", "box-shadow"], {
      duration: theme.transitions.duration.shortest,
    }),
    "@media (prefers-reduced-motion: reduce)": { transition: "none" },
    "&:hover": { borderColor: key.hoverEdge },
  } as const;
}

export interface HubSelectOption<Value extends string> {
  value: Value;
  label: string;
  // A second line under the label in a menu of one choice, when the label
  // leaves something to say: a preset's workflows, "pull + trunk". A long
  // one wraps (HUB_SELECT_TEXT_MAX_WIDTH).
  detail?: string;
  // A few words in a small outlined pill after the label, in a menu of one
  // choice: "default on Growth".
  tag?: string;
  disabled?: boolean;
}

interface HubSelectCommonProps<Value extends string> {
  // What the control chooses, set before the choice: "Window".
  label: string;
  // The choice as the control says it: "12 hours".
  display: string;
  options: readonly HubSelectOption<Value>[];
  // A line at the top of the menu saying how its choices combine: "None
  // chosen means all".
  hint?: string;
  // The widest the choice is drawn in the key, for one that can be long
  // (HUB_SELECT_DISPLAY_MAX_WIDTH); none for choices that are short.
  displayMaxWidth?: number;
}

export type HubSelectProps<Value extends string> = HubSelectCommonProps<Value> &
  (
    | { multiple?: false; value: Value; onChange: (_value: Value) => void }
    | {
        multiple: true;
        value: readonly Value[];
        // The chosen values, in the menu's order.
        onChange: (_value: Value[]) => void;
        // The last one chosen stays chosen: its item cannot be unticked.
        required?: boolean;
      }
  );

// The hint is a line of the menu, not one of its items: the menu's list
// neither focuses it when the menu opens nor stops on it with the arrow
// keys (MUI's MenuList skips a child marked this way).
function HubSelectHint({
  id,
  children,
}: {
  // For the menu's aria-describedby.
  id: string;
  children: ReactNode;
}) {
  return (
    <Box
      component="li"
      id={id}
      role="presentation"
      sx={{
        px: 2,
        pt: 0.25,
        pb: 0.75,
        typography: "caption",
        color: "text.secondary",
      }}
    >
      {children}
    </Box>
  );
}
HubSelectHint.muiSkipListHighlight = true;

// An option's tag (HubSelectOption.tag): muted words in a pill edged as the
// keys are, beside the label.
function HubSelectTag({ children }: { children: ReactNode }) {
  return (
    <Box
      component="span"
      sx={(theme) => ({
        display: "inline-block",
        ml: 0.5,
        px: 0.75,
        border: `1px solid ${headerRuleColor(theme)}`,
        borderRadius: "10px",
        typography: "caption",
        lineHeight: "16px",
        fontWeight: HUB_KEY_VALUE_WEIGHT,
        color: "text.secondary",
        verticalAlign: "1px",
      })}
    >
      {children}
    </Box>
  );
}

interface HubSelectKeyProps {
  // What the control holds, muted: "Window".
  label: string;
  // What it holds now, a step heavier: "12 hours".
  display: string;
  // Whether its menu is open, and the menu's id.
  open: boolean;
  menuId: string;
  // The widest the display is drawn, in pixels; longer, it ends in an
  // ellipsis. None for a display that is never long.
  displayMaxWidth?: number;
  onOpen: (_anchor: HTMLElement) => void;
}

// The key of a choice in the hub's row: what it holds, muted, then what it
// holds now and a chevron, in a key's frame (hubKeyFrameSx) that opens a
// menu (HubSelectMenu) and is ringed while the menu is open.
function HubSelectKey({
  label,
  display,
  open,
  menuId,
  displayMaxWidth,
  onOpen,
}: HubSelectKeyProps) {
  const theme = useTheme();
  return (
    <ButtonBase
      aria-haspopup="menu"
      aria-controls={open ? menuId : undefined}
      aria-expanded={open}
      onClick={(event: MouseEvent<HTMLElement>) => onOpen(event.currentTarget)}
      sx={{
        flex: "none",
        height: HUB_SELECT_HEIGHT,
        pl: HUB_KEY_PADDING,
        pr: 0.75,
        gap: HUB_KEY_GAP,
        ...hubKeyFrameSx(theme, open),
        "&.Mui-focusVisible": headerKeyFocusRing(theme),
      }}
    >
      <Box component="span" sx={{ color: "text.secondary" }}>
        {label}
      </Box>
      {
        // Between the two for whoever reads the button's name out; the
        // row lays its items out with a gap and ignores it.
        " "
      }
      <Box
        component="span"
        sx={{
          fontWeight: HUB_KEY_VALUE_WEIGHT,
          ...(displayMaxWidth === undefined
            ? {}
            : {
                maxWidth: displayMaxWidth,
                overflow: "hidden",
                textOverflow: "ellipsis",
              }),
        }}
      >
        {display}
      </Box>
      <KeyboardArrowDownRoundedIcon aria-hidden sx={HUB_KEY_ICON_SX} />
    </ButtonBase>
  );
}

// The menu a key opens, of one list, hanging from the key's right edge: the
// row's controls are set against the row's right end, so that edge stays
// where it is while a choice makes the key wider or narrower under an open
// menu. `describedBy` is the id of the hint that describes it.
function HubSelectMenu({
  id,
  anchor,
  onClose,
  describedBy,
  children,
}: {
  id: string;
  // The key, while the menu is open; null while it is closed.
  anchor: HTMLElement | null;
  onClose: () => void;
  describedBy?: string;
  children: ReactNode;
}) {
  return (
    <Menu
      id={id}
      anchorEl={anchor}
      open={anchor !== null}
      onClose={onClose}
      {...HUB_SELECT_PLACEMENT}
      slotProps={{
        paper: { sx: { mt: HUB_SELECT_MENU_GAP, minWidth: 180 } },
        list: { "aria-describedby": describedBy },
      }}
    >
      {children}
    </Menu>
  );
}

// One of a page's choices, set at the right end of the tabs' row (HubTabs):
// what it chooses and the choice, "Window 12 hours", in a key with a ruled
// edge and a chevron (HubSelectKey), that opens a menu of one list
// (HubSelectMenu). The name is muted and the choice is not, so a row of
// them reads as its choices. A single choice closes the menu; several, set
// as the headers' menus set theirs (CheckMenuItem), keep it open until the
// reader is done.
export default function HubSelect<Value extends string>(
  props: HubSelectProps<Value>
) {
  const { label, display, options, hint, displayMaxWidth } = props;
  const menuId = useId();
  const hintId = useId();
  const [anchor, setAnchor] = useState<HTMLElement | null>(null);
  const open = anchor !== null;

  const isChosen = (value: Value) =>
    props.multiple ? props.value.includes(value) : props.value === value;
  const choose = (value: Value) => {
    if (props.multiple) {
      props.onChange(
        options
          .map((option) => option.value)
          .filter((each) => (each === value ? !isChosen(each) : isChosen(each)))
      );
    } else {
      props.onChange(value);
      setAnchor(null);
    }
  };

  return (
    <>
      <HubSelectKey
        label={label}
        display={display}
        open={open}
        menuId={menuId}
        displayMaxWidth={displayMaxWidth}
        onOpen={setAnchor}
      />
      <HubSelectMenu
        id={menuId}
        anchor={anchor}
        onClose={() => setAnchor(null)}
        describedBy={hint === undefined ? undefined : hintId}
      >
        {hint !== undefined && (
          <HubSelectHint id={hintId}>{hint}</HubSelectHint>
        )}
        {options.map((option) =>
          props.multiple ? (
            <CheckMenuItem
              key={option.value}
              checked={isChosen(option.value)}
              label={option.label}
              disabled={
                option.disabled ||
                (props.required === true &&
                  props.value.length === 1 &&
                  isChosen(option.value))
              }
              onClick={() => choose(option.value)}
            />
          ) : (
            <MenuItem
              key={option.value}
              role="menuitemradio"
              aria-checked={isChosen(option.value)}
              selected={isChosen(option.value)}
              disabled={option.disabled}
              onClick={() => choose(option.value)}
            >
              <ListItemText
                primary={
                  option.tag === undefined ? (
                    option.label
                  ) : (
                    <>
                      {option.label} <HubSelectTag>{option.tag}</HubSelectTag>
                    </>
                  )
                }
                secondary={option.detail}
                slotProps={{
                  secondary: { sx: HUB_SELECT_TEXT_SX },
                }}
              />
            </MenuItem>
          )
        )}
      </HubSelectMenu>
    </>
  );
}

// A control's place until its choices arrive, at the width given.
export function HubSelectSkeleton({ width }: { width: number | string }) {
  return (
    <Skeleton
      variant="rounded"
      width={width}
      height={HUB_SELECT_HEIGHT}
      sx={{ flex: "none", borderRadius: HEADER_KEY_RADIUS }}
    />
  );
}
