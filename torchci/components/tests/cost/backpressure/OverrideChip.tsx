import CloseRoundedIcon from "@mui/icons-material/CloseRounded";
import {
  Box,
  ButtonBase,
  IconButton,
  Popover,
  Typography,
  useTheme,
} from "@mui/material";
import { alpha } from "@mui/material/styles";
import KeyButton from "components/tests/cost/KeyButton";
import { overrideActive } from "lib/tests/cost/backpressure/engine";
import { ownerName } from "lib/tests/cost/backpressure/format";
import {
  overrideParts,
  overrideText,
  seriesOverride,
  withoutOverride,
} from "lib/tests/cost/backpressure/noise";
import type {
  RunResult,
  SeriesOverride,
  SeriesResult,
} from "lib/tests/cost/backpressure/types";
import { headerKeyFocusRing } from "lib/tests/headerColors";
import { HEADER_TITLE_STYLE } from "lib/tests/layout";
import { type MouseEvent, useState } from "react";

export interface OverrideChipProps {
  R: RunResult; // the replay, its settings the global ones
  rec: SeriesResult;
  overrides: readonly SeriesOverride[];
  onChange: (_next: SeriesOverride[]) => void;
}

const GRAIN_NAMES = {
  capacity: "capacity",
  machine: "machine",
  runner: "runner label",
} as const;

// The series' override as one compact chip on the series band ("Series
// override: closes after 2 days below"), opening under itself to its
// settings, each global → series with its ×, and Remove; and, greyed, one
// chip for the overrides the scope holds no series for (inactive).
export default function OverrideChip({
  R,
  rec,
  overrides,
  onChange,
}: OverrideChipProps) {
  const theme = useTheme();
  const [anchor, setAnchor] = useState<{
    el: HTMLElement;
    which: "mine" | "inactive";
  } | null>(null);
  const mine = seriesOverride(overrides, R.grain, rec.key);
  const inactive = overrides.filter((o) => !overrideActive(R, o));
  if (!mine && inactive.length === 0) return null;
  const P = R.P;

  const chip = (which: "mine" | "inactive", text: string, muted: boolean) => (
    <ButtonBase
      aria-haspopup="dialog"
      aria-expanded={anchor?.which === which}
      onClick={(e: MouseEvent<HTMLElement>) =>
        setAnchor({ el: e.currentTarget, which })
      }
      sx={{
        ml: 1,
        px: 1,
        borderRadius: "11px",
        lineHeight: "22px",
        typography: "body2",
        whiteSpace: "nowrap",
        border: muted
          ? `1px dashed ${theme.palette.divider}`
          : `1px solid ${alpha(theme.palette.primary.main, 0.6)}`,
        color: muted ? "text.disabled" : "text.primary",
        "&:hover": { borderColor: theme.palette.text.secondary },
        "&.Mui-focusVisible": headerKeyFocusRing(theme),
      }}
    >
      {text} ▾
    </ButtonBase>
  );

  const row = (label: string, value: string, onRemove: () => void) => (
    <Box
      key={label}
      component="li"
      sx={{
        display: "grid",
        gridTemplateColumns: "minmax(0, 1fr) auto auto",
        alignItems: "center",
        columnGap: 1,
        typography: "body2",
      }}
    >
      <span>{label}</span>
      <Box
        component="span"
        sx={{ fontVariantNumeric: "tabular-nums", whiteSpace: "nowrap" }}
      >
        {value}
      </Box>
      <IconButton
        size="small"
        aria-label={`Remove ${label}`}
        onClick={onRemove}
      >
        <CloseRoundedIcon sx={{ fontSize: 16 }} />
      </IconButton>
    </Box>
  );

  return (
    <>
      {mine &&
        chip(
          "mine",
          `Series override: ${overrideText(mine.params, P) || "no change"}`,
          false
        )}
      {inactive.length > 0 &&
        chip(
          "inactive",
          `${inactive.length} inactive override${
            inactive.length === 1 ? "" : "s"
          }`,
          true
        )}
      <Popover
        open={anchor !== null}
        anchorEl={anchor?.el ?? null}
        onClose={() => setAnchor(null)}
        anchorOrigin={{ vertical: "bottom", horizontal: "left" }}
        transformOrigin={{ vertical: "top", horizontal: "left" }}
        slotProps={{
          paper: {
            "aria-label": "Series override",
            sx: { p: 1.5, width: 340, maxWidth: "calc(100vw - 32px)" },
          },
        }}
      >
        <Typography
          variant="caption"
          component="h3"
          sx={{ ...HEADER_TITLE_STYLE, m: 0, mb: 1, color: "text.secondary" }}
        >
          {anchor?.which === "inactive"
            ? "Inactive: no such series in this scope"
            : "Series override · global → this series"}
        </Typography>
        <Box
          component="ul"
          sx={{ m: 0, p: 0, listStyle: "none", display: "grid", gap: 0.25 }}
        >
          {anchor?.which === "mine" && mine
            ? overrideParts(mine.params, P).map((part) =>
                row(part.label, `${part.from} → ${part.to}`, () => {
                  onChange(withoutOverride(overrides, mine, part.key));
                })
              )
            : inactive.map((o) =>
                row(
                  `${ownerName(o.owner)} · ${o.group.replace(/^[ml]:/, "")} (${
                    GRAIN_NAMES[o.grain]
                  })`,
                  overrideText(o.params, P),
                  () => {
                    const next = withoutOverride(overrides, o);
                    onChange(next);
                    if (next.every((x) => overrideActive(R, x)))
                      setAnchor(null);
                  }
                )
              )}
        </Box>
        {anchor?.which === "mine" && mine && (
          <Box sx={{ display: "flex", justifyContent: "flex-end", mt: 1 }}>
            <KeyButton
              title="Remove this series' override: back to the global settings"
              onClick={() => {
                onChange(withoutOverride(overrides, mine));
                setAnchor(null);
              }}
            >
              Remove override
            </KeyButton>
          </Box>
        )}
      </Popover>
    </>
  );
}
