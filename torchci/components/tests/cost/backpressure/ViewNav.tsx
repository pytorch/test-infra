import { Box, Typography, useTheme } from "@mui/material";
import KeyButton from "components/tests/cost/KeyButton";
import { accentFillColor } from "lib/tests/headerColors";
import type { ReactNode } from "react";

export interface ViewNavItem<V extends string> {
  id: V;
  label: string;
  title: string; // what it shows, for the tooltip
  hint: string; // a few words beside the row while it is shown
  badge?: number; // a count after the label, hidden at 0
}

export interface ViewNavProps<V extends string> {
  items: readonly ViewNavItem<V>[];
  value: V;
  onChange: (_view: V) => void;
  // At the row's right end (the detector's dates); the hint gives way.
  end?: ReactNode;
}

// The page's views as a row of keys, ruled under, above the content they
// switch: one pressed, a count on a view that has one, and at the right
// end what every view shares (else the shown view's few words).
export default function ViewNav<V extends string>({
  items,
  value,
  onChange,
  end,
}: ViewNavProps<V>) {
  const theme = useTheme();
  const current = items.find((it) => it.id === value);
  return (
    <Box
      component="nav"
      aria-label="Simulator views"
      sx={{
        display: "flex",
        flexWrap: "wrap",
        alignItems: "center",
        columnGap: 0.75,
        rowGap: 0.5,
        pb: 0.75,
        borderBottom: `1px solid ${theme.palette.divider}`,
      }}
    >
      {items.map((it) => (
        <KeyButton
          key={it.id}
          title={it.title}
          active={it.id === value}
          onClick={() => onChange(it.id)}
        >
          {it.label}
          {it.badge ? (
            <Box
              component="span"
              aria-label={`${it.badge}`}
              sx={{
                ml: 0.75,
                minWidth: 18,
                height: 18,
                px: 0.5,
                borderRadius: "9px",
                display: "inline-flex",
                alignItems: "center",
                justifyContent: "center",
                typography: "caption",
                lineHeight: 1,
                fontWeight: 600,
                fontVariantNumeric: "tabular-nums",
                backgroundColor:
                  it.id === value
                    ? theme.palette.primary.contrastText
                    : accentFillColor(theme),
                color:
                  it.id === value
                    ? accentFillColor(theme)
                    : theme.palette.primary.contrastText,
              }}
            >
              {it.badge}
            </Box>
          ) : null}
        </KeyButton>
      ))}
      {end !== undefined ? (
        <Box
          sx={{
            ml: "auto",
            display: "flex",
            flexWrap: "wrap",
            alignItems: "center",
            columnGap: 1,
            rowGap: 0.5,
          }}
        >
          {end}
        </Box>
      ) : (
        current && (
          <Typography variant="caption" color="text.secondary" sx={{ ml: 1 }}>
            {current.hint}
          </Typography>
        )
      )}
    </Box>
  );
}
