import {
  Autocomplete,
  Box,
  Button,
  InputBase,
  MenuItem,
  Slider,
  TextField,
  ToggleButton,
  ToggleButtonGroup,
  useTheme,
} from "@mui/material";
import { alpha } from "@mui/material/styles";
import ControlField from "components/tests/cost/growth/ControlField";
import { type Day, type DayRange, daysIn } from "lib/api/tests/cost/contracts";
import {
  BASELINE_DAYS,
  DEFAULT_GROWTH_RANGE,
  GROWTH_RANGES,
  GROWTH_WINDOWS,
  type GrowthOwner,
  type GrowthRange,
  type GrowthWindow,
  isGrowthRange,
  isGrowthWindow,
  MAX_GROWTH_PCT,
} from "lib/tests/cost/growth";
import {
  ownerGroup,
  ownerName,
  perCommitText,
  RANGE_NAMES,
} from "lib/tests/cost/growthView";
import { accentTextColor } from "lib/tests/headerColors";
import { useEffect, useState } from "react";

const DAY = /^\d{4}-\d{2}-\d{2}$/;
// The slider's reach; the number field takes up to MAX_GROWTH_PCT.
const SLIDER_MAX = 100;

export interface GrowthControlsProps {
  // The picker's owners (growth.ts ownerChoices), the one shown among them.
  owners: readonly GrowthOwner[];
  owner: string | null;
  onOwner: (_owner: string) => void;
  window: GrowthWindow;
  onWindow: (_window: GrowthWindow) => void;
  // The days the baseline may take (growth.ts baselineBounds).
  bounds: DayRange;
  baseline: DayRange | null;
  // The default baseline, and whether the URL sets the baseline's days:
  // Reset, back to the default, is pressed only then.
  defaultBaseline: DayRange | null;
  pinned: boolean;
  onBaseline: (_range: DayRange | null) => void;
  // A day typed for one end of the baseline.
  onBaselineDay: (_side: "from" | "to", _day: Day) => void;
  growthPct: number;
  // The slider as it moves (shown, not written), and a value to keep.
  onGrowthMove: (_pct: number) => void;
  onGrowth: (_pct: number) => void;
  range: GrowthRange;
  onRange: (_range: GrowthRange) => void;
}

// The Growth tab's choices in one row above the chart, ODS style: the owner
// (one at a time, typed to filter, pseudo-owners last and greyed), the days
// each value pools, the baseline's range with its length and a way back to
// the default, X, the growth allowed, as a slider and a number, and the
// days shown.
export default function GrowthControls(props: GrowthControlsProps) {
  return (
    <Box
      role="group"
      aria-label="Growth choices"
      sx={{
        display: "flex",
        flexWrap: "wrap",
        alignItems: "flex-end",
        gap: 1.5,
      }}
    >
      <OwnerPicker
        owners={props.owners}
        owner={props.owner}
        onOwner={props.onOwner}
      />
      <WindowField window={props.window} onWindow={props.onWindow} />
      <BaselineField {...props} />
      <GrowthField
        growthPct={props.growthPct}
        onGrowthMove={props.onGrowthMove}
        onGrowth={props.onGrowth}
      />
      <ShowField range={props.range} onRange={props.onRange} />
    </Box>
  );
}

function OwnerPicker({
  owners,
  owner,
  onOwner,
}: Pick<GrowthControlsProps, "owners" | "owner" | "onOwner">) {
  const theme = useTheme();
  const value = owners.find((o) => o.owner === owner) ?? null;
  return (
    <Autocomplete
      size="small"
      options={owners}
      value={value}
      onChange={(_, next) => {
        if (next !== null) onOwner(next.owner);
      }}
      disableClearable={value !== null}
      autoHighlight
      groupBy={ownerGroup}
      getOptionLabel={(o) => ownerName(o.owner)}
      isOptionEqualToValue={(a, b) => a.owner === b.owner}
      noOptionsText="No owner matches"
      renderOption={(optionProps, o) => {
        const { key, ...rest } = optionProps as typeof optionProps & {
          key: string;
        };
        return (
          <Box
            component="li"
            key={key}
            {...rest}
            sx={{ display: "flex", gap: 1.25, alignItems: "baseline" }}
          >
            <Box
              component="span"
              sx={{
                flex: 1,
                minWidth: 0,
                overflow: "hidden",
                textOverflow: "ellipsis",
                whiteSpace: "nowrap",
                color: o.pseudo ? "text.secondary" : undefined,
                fontStyle: o.pseudo ? "italic" : undefined,
              }}
            >
              {ownerName(o.owner)}
            </Box>
            <Box
              component="span"
              sx={{
                fontSize: 12,
                color: "text.secondary",
                fontVariantNumeric: "tabular-nums",
                whiteSpace: "nowrap",
              }}
            >
              {o.hours > 0
                ? `${perCommitText(o.perCommit)} h/commit`
                : "no hours"}
            </Box>
          </Box>
        );
      }}
      renderInput={(params) => (
        <TextField {...params} label="Owner" placeholder="Type to filter" />
      )}
      slotProps={{
        popper: { sx: { minWidth: 340 }, placement: "bottom-start" },
        listbox: {
          sx: {
            maxHeight: 360,
            "& .MuiAutocomplete-groupLabel": {
              fontSize: 11.5,
              fontWeight: 600,
              letterSpacing: "0.06em",
              textTransform: "uppercase",
              color: "text.secondary",
              lineHeight: "28px",
              backgroundColor: theme.palette.background.paper,
            },
          },
        },
      }}
      sx={{
        width: 270,
        // HUD's theme greys every input in dark mode; the row's fields are
        // all on the panel's own background.
        "& .MuiInputBase-root": { backgroundColor: "transparent" },
      }}
    />
  );
}

function WindowField({
  window,
  onWindow,
}: Pick<GrowthControlsProps, "window" | "onWindow">) {
  const theme = useTheme();
  const accentText = accentTextColor(theme);
  return (
    <ControlField label="Window">
      <ToggleButtonGroup
        exclusive
        size="small"
        value={window}
        aria-label="Days each value pools"
        onChange={(_, next) => {
          if (isGrowthWindow(next)) onWindow(next);
        }}
        sx={{
          gap: "2px",
          "& .MuiToggleButton-root": {
            border: 0,
            borderRadius: "4px !important",
            height: 28,
            minWidth: 38,
            px: 1,
            py: 0,
            textTransform: "none",
            fontSize: 13.5,
            fontWeight: 500,
            color: "text.secondary",
            "&.Mui-selected, &.Mui-selected:hover": {
              color: accentText,
              backgroundColor: alpha(
                theme.palette.primary.main,
                theme.palette.mode === "dark" ? 0.24 : 0.14
              ),
            },
          },
        }}
      >
        {GROWTH_WINDOWS.map((n) => (
          <ToggleButton key={n} value={n} aria-label={`${n} days`}>
            {n}d
          </ToggleButton>
        ))}
      </ToggleButtonGroup>
    </ControlField>
  );
}

function BaselineField({
  bounds,
  baseline,
  defaultBaseline,
  pinned,
  onBaseline,
  onBaselineDay,
}: GrowthControlsProps) {
  const theme = useTheme();
  return (
    <ControlField label="Baseline range">
      <DateField
        label="Baseline from"
        value={baseline?.from ?? null}
        disabled={baseline === null}
        bounds={bounds}
        onDay={(day) => onBaselineDay("from", day)}
      />
      <Box component="span" sx={{ color: "text.secondary" }}>
        –
      </Box>
      <DateField
        label="Baseline to"
        value={baseline?.to ?? null}
        disabled={baseline === null}
        bounds={bounds}
        onDay={(day) => onBaselineDay("to", day)}
      />
      <Box
        component="span"
        sx={{
          fontSize: 12.5,
          color: "text.secondary",
          whiteSpace: "nowrap",
          fontVariantNumeric: "tabular-nums",
        }}
      >
        {baseline === null ? "" : `${daysIn(baseline)} d`}
      </Box>
      <Button
        size="small"
        disabled={!pinned}
        onClick={() => onBaseline(null)}
        title={
          defaultBaseline === null
            ? undefined
            : `Back to the first ${BASELINE_DAYS} days with data shown`
        }
        sx={{
          minWidth: 0,
          px: 0.75,
          py: 0.25,
          fontSize: 12.5,
          textTransform: "none",
          color: accentTextColor(theme),
        }}
      >
        Reset
      </Button>
    </ControlField>
  );
}

// One end of the baseline. A browser's date field reports a whole date at
// nearly every key typed (the parts not yet retyped keep their old values)
// and loses its place in what is typed when its value is replaced, so what
// is typed is a draft, shown as it is and written once, a day other than
// the value, when the field is left; Enter leaves it, Esc drops the draft.
// Without a baseline (its default not yet known), there is none to edit.
function DateField({
  label,
  value,
  disabled,
  bounds,
  onDay,
}: {
  label: string;
  value: Day | null;
  disabled: boolean;
  bounds: DayRange;
  onDay: (_day: Day) => void;
}) {
  const theme = useTheme();
  const [draft, setDraft] = useState<string | null>(null);
  const commit = () => {
    if (draft === null) return;
    setDraft(null);
    if (DAY.test(draft) && draft !== value) onDay(draft);
  };
  return (
    <InputBase
      type="date"
      disabled={disabled}
      value={draft ?? value ?? ""}
      onChange={(e) => setDraft(e.target.value)}
      onBlur={commit}
      onKeyDown={(e) => {
        if (e.key === "Enter") (e.target as HTMLInputElement).blur();
        else if (e.key === "Escape") setDraft(null);
      }}
      inputProps={{ min: bounds.from, max: bounds.to, "aria-label": label }}
      sx={{
        fontSize: 14,
        backgroundColor: "transparent",
        width: 128,
        fontVariantNumeric: "tabular-nums",
        "& input": { colorScheme: theme.palette.mode, py: 0.5 },
      }}
    />
  );
}

function GrowthField({
  growthPct,
  onGrowthMove,
  onGrowth,
}: Pick<GrowthControlsProps, "growthPct" | "onGrowthMove" | "onGrowth">) {
  // The number as typed, so the field can be emptied on the way to a new
  // value; it follows the value whenever that changes.
  const [text, setText] = useState(String(growthPct));
  useEffect(() => setText(String(growthPct)), [growthPct]);
  return (
    <ControlField label="Projected growth X">
      <Slider
        size="small"
        min={0}
        max={SLIDER_MAX}
        step={1}
        value={Math.min(SLIDER_MAX, growthPct)}
        onChange={(_, v) => onGrowthMove(v as number)}
        onChangeCommitted={(_, v) => onGrowth(v as number)}
        aria-label="Projected growth, percent"
        sx={{ width: 110, mx: 0.75 }}
      />
      <InputBase
        type="number"
        value={text}
        onChange={(e) => {
          setText(e.target.value);
          const v = Number(e.target.value);
          if (
            e.target.value !== "" &&
            Number.isInteger(v) &&
            v >= 0 &&
            v <= MAX_GROWTH_PCT
          ) {
            onGrowth(v);
          }
        }}
        onBlur={() => setText(String(growthPct))}
        inputProps={{
          min: 0,
          max: MAX_GROWTH_PCT,
          step: 1,
          "aria-label": "Projected growth, percent",
        }}
        sx={{
          width: 48,
          fontSize: 14,
          backgroundColor: "transparent",
          "& input": { textAlign: "right", fontVariantNumeric: "tabular-nums" },
        }}
      />
      <Box component="span" sx={{ color: "text.secondary" }}>
        %
      </Box>
    </ControlField>
  );
}

function ShowField({
  range,
  onRange,
}: Pick<GrowthControlsProps, "range" | "onRange">) {
  return (
    <TextField
      select
      size="small"
      label="Show"
      value={range}
      onChange={(e) => {
        const next = Number(e.target.value);
        if (isGrowthRange(next)) onRange(next);
      }}
      slotProps={{
        select: { renderValue: (v) => RANGE_NAMES[v as GrowthRange] },
      }}
      sx={{
        width: 168,
        "& .MuiInputBase-root": { backgroundColor: "transparent" },
      }}
    >
      {GROWTH_RANGES.map((r) => (
        <MenuItem key={r} value={r}>
          {RANGE_NAMES[r]}
          {r === DEFAULT_GROWTH_RANGE && (
            <Box
              component="span"
              sx={{ ml: 0.75, fontSize: 12, color: "text.secondary" }}
            >
              default
            </Box>
          )}
        </MenuItem>
      ))}
    </TextField>
  );
}
