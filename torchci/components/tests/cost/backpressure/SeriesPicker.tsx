import CheckRoundedIcon from "@mui/icons-material/CheckRounded";
import KeyboardArrowDownRoundedIcon from "@mui/icons-material/KeyboardArrowDownRounded";
import {
  Box,
  ButtonBase,
  InputBase,
  MenuItem,
  MenuList,
  Popover,
  Typography,
  useTheme,
} from "@mui/material";
import { Swatch } from "components/tests/cost/drill/ButterflyRow";
import type { PickItem, PickSection } from "lib/tests/cost/backpressure/card";
import { bucketColor, ruleColors } from "lib/tests/cost/backpressure/colors";
import {
  headerKeyColors,
  headerKeyFocusRing,
  headerKeySx,
} from "lib/tests/headerColors";
import { HEADER_FILTER_SIZE, HEADER_TITLE_STYLE } from "lib/tests/layout";
import { useMemo, useState } from "react";
import { Heading } from "./GroupChooser";

// Lists with more items than this get a filter box (as SiblingMenu's).
const FILTER_FROM = 15;
const MAX_HEIGHT = 420;

export interface SeriesPickerProps {
  label: string; // "Owner", "Capacity"
  display: string; // the choice, on the key
  sections: readonly PickSection[];
  selectedId: string;
  onPick: (_id: string) => void;
}

// One of the series card's pickers: its label small and uppercase, then a
// key with the choice that opens a list anchored under it, in sections,
// with a filter box when long. Each item has its bucket's swatch, its
// Issues per rule and a muted figure; the current one is checked. A click
// picks and closes.
export default function SeriesPicker({
  label,
  display,
  sections,
  selectedId,
  onPick,
}: SeriesPickerProps) {
  const theme = useTheme();
  const colors = ruleColors(theme);
  const [anchor, setAnchor] = useState<HTMLElement | null>(null);
  const [filter, setFilter] = useState("");
  const open = anchor !== null;
  const key = headerKeyColors(theme, { open });
  const total = sections.reduce((n, s) => n + s.items.length, 0);
  const shown = useMemo(() => {
    const f = filter.trim().toLowerCase();
    if (f === "") return sections;
    return sections
      .map((s) => ({
        ...s,
        items: s.items.filter((i) =>
          `${i.label} ${i.id}`.toLowerCase().includes(f)
        ),
      }))
      .filter((s) => s.items.length > 0);
  }, [sections, filter]);
  const close = () => {
    setAnchor(null);
    setFilter("");
  };
  const count = (n: number | undefined, mark: string, color: string) =>
    n ? (
      <Box component="span" sx={{ color, whiteSpace: "nowrap" }}>
        {mark} {n}
      </Box>
    ) : null;
  const row = (item: PickItem) => {
    const on = item.id === selectedId;
    return (
      <MenuItem
        key={item.id}
        role="menuitemradio"
        aria-checked={on}
        selected={on}
        dense
        onClick={() => {
          close();
          if (!on) onPick(item.id);
        }}
        sx={{
          display: "grid",
          gridTemplateColumns: "18px 10px minmax(0, 1fr) auto auto",
          columnGap: 1,
          alignItems: "center",
          typography: "body2",
          fontVariantNumeric: "tabular-nums",
        }}
      >
        <Box component="span" sx={{ display: "flex" }}>
          {on && <CheckRoundedIcon sx={{ fontSize: 16 }} />}
        </Box>
        {item.bucket ? (
          <Swatch fill={bucketColor(theme, item.bucket)} />
        ) : (
          <span />
        )}
        <Box
          component="span"
          title={item.label}
          sx={{
            overflow: "hidden",
            textOverflow: "ellipsis",
            whiteSpace: "nowrap",
          }}
        >
          {item.label}
          {item.tag && (
            <Box
              component="span"
              sx={{
                ml: 0.75,
                typography: "caption",
                color: "text.secondary",
                fontStyle: "italic",
              }}
            >
              {item.tag}
            </Box>
          )}
        </Box>
        <Box
          component="span"
          sx={{ display: "flex", gap: 0.75, typography: "caption" }}
        >
          {count(item.sustained, "▬", colors.sustainedText)}
          {count(item.surge, "◆", colors.surgeText)}
        </Box>
        <Box
          component="span"
          sx={{ typography: "caption", color: "text.secondary" }}
        >
          {item.detail}
        </Box>
      </MenuItem>
    );
  };
  return (
    <Box
      component="span"
      sx={{ display: "inline-flex", alignItems: "center", gap: 0.75 }}
    >
      <Typography
        component="span"
        variant="caption"
        sx={{ ...HEADER_TITLE_STYLE, color: "text.secondary" }}
      >
        {label}
      </Typography>
      <ButtonBase
        aria-label={`${label}: ${display}`}
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={(e) => setAnchor(e.currentTarget)}
        sx={{
          height: HEADER_FILTER_SIZE,
          pl: 1.25,
          pr: 0.5,
          gap: 0.25,
          maxWidth: 320,
          typography: "body2",
          fontWeight: 500,
          whiteSpace: "nowrap",
          ...headerKeySx(theme, key),
          "&.Mui-focusVisible": headerKeyFocusRing(theme),
        }}
      >
        <Box
          component="span"
          sx={{ overflow: "hidden", textOverflow: "ellipsis" }}
        >
          {display}
        </Box>
        <KeyboardArrowDownRoundedIcon
          aria-hidden
          sx={{ fontSize: 18, color: "text.secondary" }}
        />
      </ButtonBase>
      <Popover
        open={open}
        anchorEl={anchor}
        onClose={close}
        anchorOrigin={{ vertical: "bottom", horizontal: "left" }}
        transformOrigin={{ vertical: "top", horizontal: "left" }}
        slotProps={{
          paper: {
            sx: {
              width: 420,
              maxWidth: "calc(100vw - 32px)",
              maxHeight: MAX_HEIGHT,
              display: "flex",
              flexDirection: "column",
              backgroundImage: "none",
              border: `1px solid ${theme.palette.divider}`,
            },
          },
        }}
      >
        {total > FILTER_FROM && (
          <Box sx={{ px: 1.5, pt: 1, pb: 0.5 }}>
            <InputBase
              autoFocus
              placeholder="Filter"
              value={filter}
              onChange={(e) => setFilter(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "ArrowDown") {
                  e.preventDefault();
                  (
                    e.currentTarget.closest(
                      ".MuiPopover-paper"
                    ) as HTMLElement | null
                  )
                    ?.querySelector<HTMLElement>('[role="menuitemradio"]')
                    ?.focus();
                }
                e.stopPropagation();
              }}
              inputProps={{ "aria-label": `Filter ${label}` }}
              sx={{
                display: "flex",
                px: 1,
                py: 0.25,
                typography: "body2",
                border: `1px solid ${theme.palette.divider}`,
                borderRadius: 1,
              }}
            />
          </Box>
        )}
        <MenuList
          dense
          aria-label={label}
          autoFocusItem={total <= FILTER_FROM}
          sx={{ overflowY: "auto", py: 0.5 }}
        >
          {shown.flatMap((s, k) => [
            ...(s.heading !== null
              ? [<Heading key={`h${k}`} text={s.heading} />]
              : []),
            ...s.items.map(row),
          ])}
          {shown.length === 0 && (
            <MenuItem disabled sx={{ typography: "body2" }}>
              Nothing matches
            </MenuItem>
          )}
        </MenuList>
      </Popover>
    </Box>
  );
}
