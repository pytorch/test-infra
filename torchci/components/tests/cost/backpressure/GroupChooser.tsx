import KeyboardArrowDownRoundedIcon from "@mui/icons-material/KeyboardArrowDownRounded";
import {
  Box,
  ButtonBase,
  Checkbox,
  InputBase,
  MenuItem,
  MenuList,
  Popover,
  Typography,
  useTheme,
} from "@mui/material";
import { Swatch } from "components/tests/cost/drill/ButterflyRow";
import { bucketColor } from "lib/tests/cost/backpressure/colors";
import {
  BUCKET_NAMES,
  groupName,
  perCommit,
} from "lib/tests/cost/backpressure/format";
import { BUCKETS, type Group } from "lib/tests/cost/backpressure/types";
import {
  headerKeyColors,
  headerKeyFocusRing,
  headerKeySx,
} from "lib/tests/headerColors";
import { HEADER_FILTER_SIZE } from "lib/tests/layout";
import { useMemo, useState } from "react";

const MAX_HEIGHT = 420;

// A heading in the list, not an item: the list neither focuses it nor
// stops on it with the arrow keys.
export function Heading({ text }: { text: string }) {
  return (
    <Box
      component="li"
      role="presentation"
      sx={{
        px: 1.5,
        pt: 1,
        pb: 0.25,
        typography: "caption",
        fontWeight: 600,
        color: "text.secondary",
        textTransform: "uppercase",
        letterSpacing: "0.06em",
      }}
    >
      {text}
    </Box>
  );
}
Heading.muiSkipListHighlight = true;

export interface GroupChooserProps {
  // "Machine" or "Runner label": what the list holds.
  title: string;
  noun: string; // "machines"
  groups: readonly Group[];
  selected: ReadonlySet<string>;
  onChange: (_ids: string[]) => void;
  // h/commit over the baseline window, all owners.
  baselines: ReadonlyMap<string, number>;
  // Groups whose machine is estimated from the runner label's name.
  estimated?: ReadonlySet<string>;
  disabled?: boolean;
}

// The tracked groups of a grain with many: a key saying how many are
// tracked, opening a list anchored under it, by capacity bucket, with a
// filter box; each group is ticked on or off and the list stays open.
export default function GroupChooser({
  title,
  noun,
  groups,
  selected,
  onChange,
  baselines,
  estimated,
  disabled = false,
}: GroupChooserProps) {
  const theme = useTheme();
  const [anchor, setAnchor] = useState<HTMLElement | null>(null);
  const [filter, setFilter] = useState("");
  const open = anchor !== null;
  const key = headerKeyColors(theme, { open });
  const shown = useMemo(() => {
    const f = filter.trim().toLowerCase();
    return groups.filter(
      (g) =>
        f === "" ||
        `${g.name} ${groupName(g)} ${g.family}`.toLowerCase().includes(f)
    );
  }, [groups, filter]);
  const count = groups.filter((g) => selected.has(g.id)).length;
  const toggle = (id: string) => {
    const next = new Set(selected);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    onChange(groups.filter((g) => next.has(g.id)).map((g) => g.id));
  };
  const items = BUCKETS.flatMap((b) => {
    const inBucket = shown
      .filter((g) => g.bucket === b)
      .sort(
        (x, y) =>
          (baselines.get(y.id) || 0) - (baselines.get(x.id) || 0) ||
          x.name.localeCompare(y.name)
      );
    if (inBucket.length === 0) return [];
    return [
      <Heading key={`h:${b}`} text={BUCKET_NAMES[b]} />,
      ...inBucket.map((g) => {
        const on = selected.has(g.id);
        const h = baselines.get(g.id);
        return (
          <MenuItem
            key={g.id}
            role="menuitemcheckbox"
            aria-checked={on}
            dense
            onClick={() => toggle(g.id)}
            sx={{
              display: "grid",
              gridTemplateColumns: "24px 10px minmax(0, 1fr) auto",
              columnGap: 1,
              alignItems: "center",
              typography: "body2",
            }}
          >
            <Checkbox
              size="small"
              checked={on}
              tabIndex={-1}
              disableRipple
              sx={{ p: 0 }}
            />
            <Swatch fill={bucketColor(theme, g.bucket)} />
            <Box
              component="span"
              title={g.name}
              sx={{
                overflow: "hidden",
                textOverflow: "ellipsis",
                whiteSpace: "nowrap",
              }}
            >
              {groupName(g)}
              {estimated?.has(g.id) && (
                <Box
                  component="span"
                  sx={{
                    ml: 0.75,
                    typography: "caption",
                    color: "text.secondary",
                    fontStyle: "italic",
                  }}
                >
                  estimated
                </Box>
              )}
            </Box>
            <Box
              component="span"
              sx={{
                color: "text.secondary",
                fontVariantNumeric: "tabular-nums",
                typography: "caption",
              }}
            >
              {h !== undefined && Number.isFinite(h) && h > 0
                ? perCommit(h)
                : "–"}
            </Box>
          </MenuItem>
        );
      }),
    ];
  });
  return (
    <>
      <ButtonBase
        aria-label={`Tracked ${noun}: ${count} of ${groups.length}`}
        aria-haspopup="true"
        aria-expanded={open}
        aria-disabled={disabled || undefined}
        onClick={(e) => !disabled && setAnchor(e.currentTarget)}
        sx={{
          height: HEADER_FILTER_SIZE,
          pl: 1.25,
          pr: 0.5,
          gap: 0.25,
          typography: "body2",
          whiteSpace: "nowrap",
          ...headerKeySx(theme, key),
          "&.Mui-focusVisible": headerKeyFocusRing(theme),
          '&[aria-disabled="true"]': { opacity: 0.45, cursor: "default" },
        }}
      >
        {count} of {groups.length} {noun}
        <KeyboardArrowDownRoundedIcon
          sx={{ fontSize: 18, color: "text.secondary" }}
        />
      </ButtonBase>
      <Popover
        open={open}
        anchorEl={anchor}
        onClose={() => {
          setAnchor(null);
          setFilter("");
        }}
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
        <Box sx={{ px: 1.5, pt: 1, pb: 0.5 }}>
          <Box sx={{ display: "flex", alignItems: "baseline", gap: 1 }}>
            <Typography variant="caption" sx={{ color: "text.secondary" }}>
              {title}
            </Typography>
            <Typography
              variant="caption"
              sx={{ ml: "auto", color: "text.secondary" }}
            >
              h/commit at baseline
            </Typography>
          </Box>
          <InputBase
            autoFocus
            placeholder="Filter"
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
            onKeyDown={(e) => e.stopPropagation()}
            inputProps={{ "aria-label": `Filter ${title}` }}
            sx={{
              display: "flex",
              mt: 0.5,
              px: 1,
              py: 0.25,
              typography: "body2",
              border: `1px solid ${theme.palette.divider}`,
              borderRadius: 1,
            }}
          />
        </Box>
        <MenuList dense aria-label={title} sx={{ overflowY: "auto", py: 0.5 }}>
          {items}
          {shown.length === 0 && (
            <MenuItem disabled sx={{ typography: "body2" }}>
              Nothing matches
            </MenuItem>
          )}
        </MenuList>
      </Popover>
    </>
  );
}
