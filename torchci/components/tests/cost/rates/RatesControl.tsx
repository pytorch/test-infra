import CloseRoundedIcon from "@mui/icons-material/CloseRounded";
import DownloadRoundedIcon from "@mui/icons-material/DownloadRounded";
import InsertDriveFileOutlinedIcon from "@mui/icons-material/InsertDriveFileOutlined";
import KeyboardArrowDownRoundedIcon from "@mui/icons-material/KeyboardArrowDownRounded";
import UploadFileOutlinedIcon from "@mui/icons-material/UploadFileOutlined";
import {
  Box,
  ButtonBase,
  Popover,
  Tooltip,
  Typography,
  useTheme,
} from "@mui/material";
import RatesFormatPeriods from "components/tests/cost/rates/RatesFormatPeriods";
import {
  HUB_KEY_GAP,
  HUB_KEY_ICON_SX,
  HUB_KEY_PADDING,
  HUB_KEY_VALUE_WEIGHT,
  HUB_SELECT_DISPLAY_MAX_WIDTH,
  HUB_SELECT_HEIGHT,
  HUB_SELECT_MENU_GAP,
  HUB_SELECT_PLACEMENT,
  hubKeyFrameSx,
} from "components/tests/HubSelect";
import type { RatesControlProps, RatesSet } from "lib/api/tests/cost/contracts";
import { daySpanLabel, ratesChip, ratesHeld } from "lib/tests/cost/ratePeriods";
import { RATES_FILE_URL } from "lib/tests/cost/rates";
import {
  accentTextColor,
  HEADER_KEY_RADIUS,
  headerKeyFocusRing,
} from "lib/tests/headerColors";
import { useRef, useState } from "react";

const PRIVACY = "This tab only · never sent · reload clears";

// The frame's corners inside its edge, for a part at one of its ends, so
// the part's wash under the pointer and its focus ring keep to the corners.
const INNER_RADIUS = `calc(${HEADER_KEY_RADIUS} - 1px)`;

// What the loaded set's tooltip adds to its words.
function chipLines(rates: RatesSet): string[] {
  const provisional = rates.periods.filter((p) => p.status === "provisional");
  return [
    ratesChip(rates),
    ...(rates.metaFile === null ? [] : [`With ${rates.metaFile}`]),
    ...(provisional.length === 0
      ? []
      : [
          `Provisional: ${provisional
            .map((p) => daySpanLabel(p.validFrom!, p.validThrough!))
            .join(", ")}`,
        ]),
    ...(rates.legacy && rates.periods[0].window !== null
      ? [
          `Averaged over ${daySpanLabel(
            rates.periods[0].window.start,
            rates.periods[0].window.end
          )}`,
        ]
      : []),
    ...(rates.basis === null ? [] : [rates.basis]),
    "In this tab only. Click to replace.",
  ];
}

// The hub row's rates control, a split button in a key's frame
// (hubKeyFrameSx), so it reads as the row's other controls do: a link to
// download the internal rates file, a rule, then "Add rates…", which opens
// the file picker; once rates are loaded that part names the rates.json, a
// step heavier, and what it holds, muted ("4 weekly periods"), to replace
// it, with ✕ to clear it. While files are dragged over the page (the page
// owns the drop) the frame is lit, as a key is while its menu is open, and
// the part says "Drop rates files to load". Beside it, Format opens the
// file format's help. What went wrong reading files is the page's alert
// under the row (RatesError). No edits; the rates never leave the page's
// memory.
export default function RatesControl({
  rates,
  dragging,
  exampleLabels,
  onFiles,
  onClear,
}: RatesControlProps) {
  const theme = useTheme();
  const picker = useRef<HTMLInputElement>(null);
  const [formatAnchor, setFormatAnchor] = useState<HTMLElement | null>(null);
  const formatOpen = formatAnchor !== null;
  const choose = () => picker.current?.click();
  const shift = theme.transitions.create("background-color", {
    duration: theme.transitions.duration.shortest,
  });
  // A part of the frame, its height; one that can be pressed takes a wash
  // under the pointer, so it is plain which part a click lands on, and the
  // keyboard's focus ring, drawn over its neighbour.
  const part = {
    display: "inline-flex",
    alignItems: "center",
    gap: HUB_KEY_GAP,
    minWidth: 0,
    font: "inherit",
  } as const;
  const pressable = {
    ...part,
    transition: shift,
    "@media (prefers-reduced-motion: reduce)": { transition: "none" },
    "&:hover": { backgroundColor: theme.palette.action.hover },
    "&.Mui-focusVisible": { ...headerKeyFocusRing(theme), zIndex: 1 },
  } as const;
  const start = { borderRadius: `${INNER_RADIUS} 0 0 ${INNER_RADIUS}` };
  const end = { borderRadius: `0 ${INNER_RADIUS} ${INNER_RADIUS} 0` };
  const words = { fontWeight: HUB_KEY_VALUE_WEIGHT };

  // A plain link: the browser downloads the file, which then comes in as
  // any other does. HUD never fetches it; it opens only for Meta employees.
  const download = (
    <Tooltip
      describeChild
      enterDelay={500}
      title="Needs access to the internal rates file. Opens in a new tab."
    >
      <ButtonBase
        href={RATES_FILE_URL}
        target="_blank"
        rel="noopener noreferrer"
        sx={{ ...pressable, ...start, flex: "none", px: HUB_KEY_PADDING }}
      >
        <DownloadRoundedIcon sx={HUB_KEY_ICON_SX} />
        <Box component="span" sx={words}>
          Download rates
        </Box>
      </ButtonBase>
    </Tooltip>
  );

  let main;
  if (dragging) {
    main = (
      <Box
        sx={{
          ...part,
          ...words,
          px: HUB_KEY_PADDING,
          color: accentTextColor(theme),
        }}
      >
        <UploadFileOutlinedIcon sx={{ fontSize: HUB_KEY_ICON_SX.fontSize }} />
        Drop rates files to load
      </Box>
    );
  } else if (rates === null) {
    main = (
      <Tooltip
        describeChild
        enterDelay={500}
        title={`Price runner-hours: rates.json + optional rates.meta.json · ${PRIVACY}`}
      >
        <ButtonBase
          onClick={choose}
          sx={{ ...pressable, ...end, px: HUB_KEY_PADDING }}
        >
          <UploadFileOutlinedIcon sx={HUB_KEY_ICON_SX} />
          <Box component="span" sx={words}>
            Add rates…
          </Box>
        </ButtonBase>
      </Tooltip>
    );
  } else {
    main = (
      <>
        <Tooltip
          describeChild
          enterDelay={500}
          title={chipLines(rates).join("\n")}
          slotProps={{
            tooltip: { sx: { whiteSpace: "pre-line", maxWidth: 460 } },
          }}
        >
          <ButtonBase
            onClick={choose}
            aria-label={`Replace ${rates.file}`}
            sx={{ ...pressable, pl: HUB_KEY_PADDING, pr: HUB_KEY_GAP }}
          >
            <InsertDriveFileOutlinedIcon sx={HUB_KEY_ICON_SX} />
            <Box
              component="span"
              sx={{
                ...words,
                maxWidth: HUB_SELECT_DISPLAY_MAX_WIDTH,
                overflow: "hidden",
                textOverflow: "ellipsis",
              }}
            >
              {rates.file}
            </Box>
            <Box component="span" sx={{ color: "text.secondary" }}>
              {ratesHeld(rates)}
            </Box>
          </ButtonBase>
        </Tooltip>
        <ButtonBase
          aria-label="Clear the rates"
          onClick={onClear}
          sx={{
            ...pressable,
            ...end,
            flex: "none",
            px: 0.5,
            color: "text.secondary",
            "&:hover": {
              ...pressable["&:hover"],
              color: "text.primary",
            },
          }}
        >
          <CloseRoundedIcon sx={{ fontSize: 16 }} />
        </ButtonBase>
      </>
    );
  }

  return (
    <Box sx={{ display: "flex", alignItems: "center", gap: 0.5, minWidth: 0 }}>
      <input
        ref={picker}
        type="file"
        accept="application/json,.json"
        multiple
        hidden
        onChange={(event) => {
          const files = Array.from(event.target.files ?? []);
          // Cleared, so the same files can be picked again.
          event.target.value = "";
          if (files.length > 0) onFiles(files);
        }}
      />
      <Box
        role="group"
        aria-label="Rates file"
        sx={{
          display: "inline-flex",
          alignItems: "stretch",
          boxSizing: "border-box",
          height: HUB_SELECT_HEIGHT,
          minWidth: 0,
          ...hubKeyFrameSx(theme, dragging),
        }}
      >
        {download}
        {/* The rule between the parts, in the frame's edge, which it
            follows under the pointer and while the frame is lit. */}
        <Box
          aria-hidden
          sx={{
            flex: "none",
            borderLeft: "1px solid",
            borderLeftColor: "inherit",
          }}
        />
        {main}
      </Box>
      <ButtonBase
        aria-haspopup="dialog"
        aria-expanded={formatOpen}
        aria-label="Rates file format"
        onClick={(event) =>
          setFormatAnchor(formatOpen ? null : event.currentTarget)
        }
        sx={{
          flex: "none",
          height: HUB_SELECT_HEIGHT,
          pl: 1,
          pr: 0.5,
          gap: 0.25,
          borderRadius: HEADER_KEY_RADIUS,
          fontFamily: theme.typography.fontFamily,
          fontSize: theme.typography.body2.fontSize,
          whiteSpace: "nowrap",
          color: formatOpen ? "text.primary" : "text.secondary",
          backgroundColor: formatOpen
            ? theme.palette.action.hover
            : "transparent",
          transition: shift,
          "@media (prefers-reduced-motion: reduce)": { transition: "none" },
          "&:hover": {
            color: "text.primary",
            backgroundColor: theme.palette.action.hover,
          },
          "&.Mui-focusVisible": headerKeyFocusRing(theme),
        }}
      >
        Format
        <KeyboardArrowDownRoundedIcon
          aria-hidden
          sx={{
            ...HUB_KEY_ICON_SX,
            color: "inherit",
            transform: formatOpen ? "rotate(180deg)" : "none",
            transition: theme.transitions.create("transform", {
              duration: theme.transitions.duration.shorter,
            }),
            "@media (prefers-reduced-motion: reduce)": { transition: "none" },
          }}
        />
      </ButtonBase>
      <Popover
        open={formatOpen}
        anchorEl={formatAnchor}
        onClose={() => setFormatAnchor(null)}
        {...HUB_SELECT_PLACEMENT}
        slotProps={{
          paper: {
            // A dialog by name, which MUI's popover does not make it: the
            // button that opens it says so (aria-haspopup), and the focus
            // moves into it.
            role: "dialog",
            "aria-label": "Rates file format",
            // Flat on the page's paper, so the examples' band grey reads
            // as it does on the page in either mode.
            sx: {
              mt: HUB_SELECT_MENU_GAP,
              p: 1.5,
              maxWidth: "min(960px, calc(100vw - 32px))",
              backgroundImage: "none",
              border: `1px solid ${theme.palette.divider}`,
            },
          },
        }}
      >
        <RatesFormatPeriods exampleLabels={exampleLabels} />
        <Typography
          variant="body2"
          sx={{ mt: 1.25, color: "text.secondary", maxWidth: "88ch" }}
        >
          Choose or drop both files · {PRIVACY} ·{" "}
          <Box
            component="a"
            href={RATES_FILE_URL}
            target="_blank"
            rel="noopener noreferrer"
            sx={{ color: "primary.main" }}
          >
            Download the internal rates file
          </Box>{" "}
          (Meta employees).
        </Typography>
      </Popover>
    </Box>
  );
}
