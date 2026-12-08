import { Box, Typography, useTheme } from "@mui/material";
import { alpha } from "@mui/material/styles";
import KeyButton from "components/tests/cost/KeyButton";
import { hueColors } from "lib/tests/blockColors";
import {
  type EventRow,
  type EventTone,
  weekdayLabel,
} from "lib/tests/cost/backpressure/card";
import { headerBandColor } from "lib/tests/headerColors";

export interface EventsListProps {
  title: string; // "Sustained events"
  rows: readonly EventRow[];
  empty: string;
  // Given, an Issue's opening gets a "Preview Issue" key.
  onPreview?: (_row: EventRow) => void;
}

// The series' events of the rule shown, one line each: the day, the event
// as a chip in the rule's hue (an owner under the cutoff's hollow and
// neutral, outlined dashed), a short reason, its tags (what-if, synthetic,
// provisional) and, on an Issue's opening, "Preview Issue".
export default function EventsList({
  title,
  rows,
  empty,
  onPreview,
}: EventsListProps) {
  const theme = useTheme();
  const chip = (tone: EventTone) => {
    switch (tone) {
      case "sustained":
        return hueColors(theme, "red");
      case "recovery":
        return hueColors(theme, "green");
      case "surge":
        return hueColors(theme, "yellow");
      case "breach":
      case "would":
        return {
          background: "transparent",
          text: theme.palette.text.secondary,
        };
      case "plain":
        return {
          background: headerBandColor(theme),
          text: theme.palette.text.primary,
        };
    }
  };
  const tag = (text: string) => {
    const color =
      text === "what-if"
        ? theme.palette.primary.main
        : text === "provisional"
        ? hueColors(theme, "yellow").text
        : theme.palette.text.secondary;
    return (
      <Box
        key={text}
        component="span"
        sx={{
          px: 0.75,
          borderRadius: "9px",
          border: `1px solid ${alpha(color, 0.6)}`,
          color,
          typography: "caption",
          lineHeight: "16px",
          whiteSpace: "nowrap",
        }}
      >
        {text}
      </Box>
    );
  };
  return (
    <Box component="section" aria-label={title}>
      <Typography
        variant="caption"
        component="h3"
        sx={{
          m: 0,
          mb: 0.5,
          fontWeight: 600,
          letterSpacing: "0.06em",
          textTransform: "uppercase",
          color: "text.secondary",
        }}
      >
        {title}
      </Typography>
      {rows.length === 0 ? (
        <Typography variant="body2" color="text.secondary">
          {empty}
        </Typography>
      ) : (
        <Box
          sx={{
            display: "grid",
            gridTemplateColumns: onPreview
              ? "max-content max-content minmax(0, max-content) auto auto"
              : "max-content max-content minmax(0, max-content) auto",
            columnGap: 2,
            rowGap: 0.5,
            alignItems: "center",
            typography: "body2",
            fontVariantNumeric: "tabular-nums",
          }}
        >
          {rows.map((r) => {
            const c = chip(r.tone);
            return (
              <Box key={`${r.type}${r.i}`} sx={{ display: "contents" }}>
                <Box sx={{ color: "text.secondary", whiteSpace: "nowrap" }}>
                  {weekdayLabel(r.day)}
                </Box>
                <Box
                  component="span"
                  sx={{
                    justifySelf: "start",
                    px: 1,
                    borderRadius: "11px",
                    lineHeight: "22px",
                    whiteSpace: "nowrap",
                    backgroundColor: c.background,
                    color: c.text,
                    fontWeight:
                      r.tone === "breach" || r.tone === "would" ? 400 : 500,
                    border:
                      r.tone === "would"
                        ? `1px dashed ${theme.palette.text.secondary}`
                        : r.tone === "breach"
                        ? `1px dashed ${theme.palette.divider}`
                        : "1px solid transparent",
                  }}
                >
                  {r.chip}
                </Box>
                <Box sx={{ color: "text.secondary" }}>{r.reason}</Box>
                <Box sx={{ display: "flex", gap: 0.5 }}>{r.tags.map(tag)}</Box>
                {onPreview && (
                  <Box>
                    {(r.type === "open" || r.type === "surge") &&
                      r.tone !== "would" && (
                        <KeyButton
                          title="Preview the Issue this would open (simulation)"
                          onClick={() => onPreview(r)}
                        >
                          Preview Issue
                        </KeyButton>
                      )}
                  </Box>
                )}
              </Box>
            );
          })}
        </Box>
      )}
    </Box>
  );
}
