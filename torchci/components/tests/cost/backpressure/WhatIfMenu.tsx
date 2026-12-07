import KeyboardArrowDownRoundedIcon from "@mui/icons-material/KeyboardArrowDownRounded";
import {
  Box,
  ButtonBase,
  Divider,
  Popover,
  Tooltip,
  Typography,
  useTheme,
} from "@mui/material";
import KeyButton from "components/tests/cost/KeyButton";
import HeaderSelect from "components/tests/HeaderSelect";
import type { Day } from "lib/api/tests/cost/contracts";
import { weekdayLabel } from "lib/tests/cost/backpressure/card";
import {
  dayLabel,
  groupName,
  seriesName,
} from "lib/tests/cost/backpressure/format";
import type {
  Approval,
  Injection,
  InjectionKind,
  Prepared,
  RunResult,
  SeriesResult,
} from "lib/tests/cost/backpressure/types";
import type { BpQueryPatch } from "lib/tests/cost/backpressure/urlState";
import {
  approvalBlock,
  formApproval,
  formDay,
  formWhatIf,
  KIND_LABELS,
  scenarioPatch,
  SCENARIOS,
  WHAT_IF_DEFAULTS,
  whatIfDays,
  type WhatIfTarget,
} from "lib/tests/cost/backpressure/whatif";
import {
  headerBandColor,
  headerKeyColors,
  headerKeyFocusRing,
  headerKeySx,
} from "lib/tests/headerColors";
import { HEADER_FILTER_SIZE, HEADER_TITLE_STYLE } from "lib/tests/layout";
import { type MouseEvent, type ReactNode, useState } from "react";
import NumberField from "./NumberField";

export interface WhatIfMenuProps {
  prep: Prepared;
  R: RunResult;
  rec: SeriesResult;
  injections: readonly Injection[];
  approvals: readonly Approval[];
  onChange: (_patch: BpQueryPatch) => void;
}

const KINDS: readonly InjectionKind[] = ["step", "ramp", "spike"];

// "What-if ▾": a popover under its key, right-aligned, that adds one
// what-if to the series shown (a step, a ramp or a one-day spike, on its
// owner or every tracked owner in its group), approves its growth on a
// day, or picks a scenario (which replaces the what-ifs and shows its
// series). Adding, a scenario, a click outside or Escape closes it; the
// what-ifs in force stay as chips on the series' band.
export default function WhatIfMenu(props: WhatIfMenuProps) {
  const { injections, approvals } = props;
  const theme = useTheme();
  const [anchor, setAnchor] = useState<HTMLElement | null>(null);
  const open = anchor !== null;
  const count = injections.length + approvals.length;
  const key = headerKeyColors(theme, { active: count > 0, open });
  return (
    <>
      <Tooltip
        title="Add a what-if to this series, or pick a scenario"
        enterDelay={400}
      >
        <ButtonBase
          aria-haspopup="dialog"
          aria-expanded={open}
          onClick={(event: MouseEvent<HTMLElement>) =>
            setAnchor(event.currentTarget)
          }
          sx={{
            height: HEADER_FILTER_SIZE,
            pl: 1.25,
            pr: 0.5,
            gap: 0.25,
            typography: "body2",
            whiteSpace: "nowrap",
            ...headerKeySx(theme, key),
            "&.Mui-focusVisible": headerKeyFocusRing(theme),
          }}
        >
          What-if{count > 0 ? ` · ${count}` : ""}
          <KeyboardArrowDownRoundedIcon
            aria-hidden
            sx={{
              fontSize: 18,
              opacity: 0.7,
              transform: open ? "rotate(180deg)" : "none",
              transition: theme.transitions.create("transform", {
                duration: theme.transitions.duration.shorter,
              }),
            }}
          />
        </ButtonBase>
      </Tooltip>
      <Popover
        open={open}
        anchorEl={anchor}
        onClose={() => setAnchor(null)}
        anchorOrigin={{ vertical: "bottom", horizontal: "right" }}
        transformOrigin={{ vertical: "top", horizontal: "right" }}
        slotProps={{
          paper: {
            "aria-label": "What-if",
            sx: {
              mt: 0.5,
              p: 1.5,
              width: 460,
              maxWidth: "calc(100vw - 32px)",
              backgroundImage: "none",
              border: `1px solid ${theme.palette.divider}`,
            },
          },
        }}
      >
        {open && <WhatIfForm {...props} onDone={() => setAnchor(null)} />}
      </Popover>
    </>
  );
}

function Heading({ children }: { children: ReactNode }) {
  return (
    <Typography
      variant="caption"
      component="h3"
      sx={{
        ...HEADER_TITLE_STYLE,
        m: 0,
        color: "text.secondary",
        letterSpacing: "0.06em",
      }}
    >
      {children}
    </Typography>
  );
}

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <Box
      sx={{
        display: "grid",
        gridTemplateColumns: "72px minmax(0, 1fr)",
        alignItems: "center",
        columnGap: 1,
      }}
    >
      <Typography variant="body2" color="text.secondary">
        {label}
      </Typography>
      <Box
        sx={{
          display: "flex",
          flexWrap: "wrap",
          alignItems: "center",
          gap: 0.75,
          typography: "body2",
        }}
      >
        {children}
      </Box>
    </Box>
  );
}

// The popover's body: the form for one what-if on the series shown, the
// approval, and the scenarios; onDone closes the popover.
export function WhatIfForm({
  prep,
  R,
  rec,
  injections,
  approvals,
  onChange,
  onDone,
}: WhatIfMenuProps & { onDone: () => void }) {
  const theme = useTheme();
  const days = whatIfDays(R);
  const [kind, setKind] = useState<InjectionKind>(WHAT_IF_DEFAULTS.kind);
  const [pct, setPct] = useState<number>(WHAT_IF_DEFAULTS.pct);
  const [rampDays, setRampDays] = useState<number>(WHAT_IF_DEFAULTS.rampDays);
  const [target, setTarget] = useState<WhatIfTarget>(WHAT_IF_DEFAULTS.target);
  const [day, setDay] = useState<Day>(
    formDay(days, R.nR - R.ev0, WHAT_IF_DEFAULTS.day)
  );
  const blocked = approvalBlock(R, rec, day);
  const group = groupName(rec.g);

  const add = () => {
    const { injection, hz } = formWhatIf(R, rec, {
      kind,
      pct,
      day,
      rampDays,
      target,
    });
    onChange({
      injections: [...injections, injection],
      ...(hz !== R.P.hz ? { params: { hz } } : {}),
    });
    onDone();
  };
  const approve = () => {
    const a = formApproval(rec, day);
    onChange({
      approvals: [
        ...approvals.filter((x) => x.owner !== a.owner || x.group !== a.group),
        a,
      ],
    });
    onDone();
  };

  return (
    <Box sx={{ display: "flex", flexDirection: "column", gap: 1 }}>
      <Heading>Add to {seriesName(rec)}</Heading>
      <Row label="Shape">
        {KINDS.map((k) => (
          <KeyButton
            key={k}
            title={
              k === "step"
                ? "Up by the change from the day on"
                : k === "ramp"
                ? "Up gradually, reaching the change after the ramp days"
                : "Up on that one day only"
            }
            active={kind === k}
            onClick={() => setKind(k)}
          >
            {KIND_LABELS[k]}
          </KeyButton>
        ))}
      </Row>
      <Row label="Change">
        <span>+</span>
        <NumberField
          label="Change"
          value={pct}
          onCommit={setPct}
          scale={100}
          step={10}
          min={-90}
          max={500}
          unit="%"
          width={60}
        />
        <span>{kind === "spike" ? "on" : "from"}</span>
        {days.length > 0 && (
          <HeaderSelect
            label={kind === "spike" ? "On" : "From"}
            display={weekdayLabel(day)}
            options={days.map((d) => ({
              value: d,
              label: `${weekdayLabel(d)}${
                R.days.indexOf(d) >= R.nR ? " · synthetic" : ""
              }`,
            }))}
            value={day}
            onChange={setDay}
          />
        )}
        {kind === "ramp" && (
          <>
            <span>over</span>
            <NumberField
              label="Ramp days"
              value={rampDays}
              onCommit={setRampDays}
              step={7}
              min={2}
              max={84}
              integer
              unit="days"
              width={52}
            />
          </>
        )}
      </Row>
      <Row label="Apply to">
        <KeyButton
          title={`Only ${seriesName(rec)}`}
          active={target === "series"}
          onClick={() => setTarget("series")}
        >
          This series
        </KeyButton>
        <KeyButton
          title={`Every tracked owner's hours on ${group}`}
          active={target === "tracked"}
          onClick={() => setTarget("tracked")}
        >
          Every tracked owner · {group}
        </KeyButton>
      </Row>
      <Box sx={{ display: "flex", flexWrap: "wrap", gap: 0.75, mt: 0.25 }}>
        <KeyButton
          title="Add this what-if and replay"
          active
          onClick={add}
          disabled={days.length === 0}
        >
          Add
        </KeyButton>
        <KeyButton
          title={
            blocked ??
            `B becomes the ${R.P.win}-day pooled value on ${dayLabel(
              day
            )} from the next day; an open sustained Issue closes as approved`
          }
          disabled={blocked !== null}
          onClick={approve}
        >
          Approve growth on {dayLabel(day)}
        </KeyButton>
      </Box>
      <Divider sx={{ my: 0.5 }} />
      <Heading>Scenarios · replace the what-ifs</Heading>
      <Box
        component="ul"
        sx={{ m: 0, p: 0, listStyle: "none", display: "grid", gap: 0.25 }}
      >
        {SCENARIOS.map((sc) => (
          <li key={sc.id}>
            <ButtonBase
              onClick={() => {
                onChange(scenarioPatch(prep, R, sc));
                onDone();
              }}
              sx={{
                width: "100%",
                justifyContent: "flex-start",
                textAlign: "left",
                gap: 1,
                px: 0.75,
                py: 0.5,
                borderRadius: "4px",
                typography: "body2",
                "&:hover": { backgroundColor: headerBandColor(theme) },
                "&.Mui-focusVisible": headerKeyFocusRing(theme),
              }}
            >
              <Box
                component="span"
                sx={{ fontWeight: 600, whiteSpace: "nowrap", minWidth: 128 }}
              >
                {sc.label}
              </Box>
              <Box component="span" sx={{ color: "text.secondary" }}>
                {sc.description}
              </Box>
            </ButtonBase>
          </li>
        ))}
      </Box>
    </Box>
  );
}
