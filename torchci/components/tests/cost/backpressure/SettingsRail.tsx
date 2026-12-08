import { Box, ButtonBase, Divider, Typography, useTheme } from "@mui/material";
import KeyButton from "components/tests/cost/KeyButton";
import HeaderSelect from "components/tests/HeaderSelect";
import { type Day, daysIn } from "lib/api/tests/cost/contracts";
import { hueColors } from "lib/tests/blockColors";
import { dow } from "lib/tests/cost/backpressure/engine";
import { dayLabel, rangeText } from "lib/tests/cost/backpressure/format";
import type { Params } from "lib/tests/cost/backpressure/types";
import {
  DEFAULT_REPEAT,
  type RangeParams,
  type RepeatSettings,
} from "lib/tests/cost/backpressure/urlState";
import {
  changedSettings,
  isChanged,
  overlapsEvaluation,
  type RangePreset,
  type SettingId,
} from "lib/tests/cost/backpressure/view";
import {
  accentFillColor,
  headerBandColor,
  headerKeyFocusRing,
} from "lib/tests/headerColors";
import { HEADER_TITLE_STYLE, TABLE_BORDER } from "lib/tests/layout";
import type { ReactNode } from "react";
import { RuleLines } from "./DetectorSummary";
import NumberField from "./NumberField";

export const RAIL_WIDTH = 36;
export const PANEL_WIDTH = 300;

const WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
const LATEST = "latest";

export interface SettingsRailProps {
  open: boolean;
  onOpenChange: (_open: boolean) => void;
  params: Params;
  onParams: (_patch: Partial<Params>) => void;
  // The trend's whole days, for the date choices.
  days: readonly Day[];
  lastWhole: Day | null;
  // The baseline presets (default replay, latest 4-week baseline).
  presets: readonly RangePreset[] | null;
  onRange: (_range: RangeParams) => void;
  // Repeat activity: "fires twice a week" (the Noise view).
  repeat: RepeatSettings;
  onRepeat: (_patch: Partial<RepeatSettings>) => void;
}

// Settings changed from the defaults, repeat activity included.
export const changedCount = (P: Params, repeat: RepeatSettings): number =>
  changedSettings(P).length +
  (repeat.count !== DEFAULT_REPEAT.count || repeat.span !== DEFAULT_REPEAT.span
    ? 1
    : 0);

// The detector's settings at the page's left: folded, a slim rail with the
// count of settings changed from the defaults; open, a panel framed as the
// cost page's charts are: the rules as formula lines, then every setting
// in groups, those beyond the sustained and surge rules marked "optional".
// The panel lies over the page, so the plot keeps its width.
export default function SettingsRail(props: SettingsRailProps) {
  return props.open ? <Panel {...props} /> : <Rail {...props} />;
}

function Rail({ params, repeat, onOpenChange }: SettingsRailProps) {
  const theme = useTheme();
  const changed = changedCount(params, repeat);
  return (
    <ButtonBase
      aria-expanded={false}
      aria-label={`Show detector settings${
        changed ? `, ${changed} changed from the defaults` : ""
      }`}
      onClick={() => onOpenChange(true)}
      sx={{
        gridColumn: 1,
        gridRow: 1,
        position: "sticky",
        top: 8,
        width: RAIL_WIDTH,
        flexDirection: "column",
        justifyContent: "flex-start",
        gap: 1,
        py: 1.25,
        border: `${TABLE_BORDER}px solid var(--table-border-color)`,
        borderRadius: `${Number(theme.shape.borderRadius)}px`,
        backgroundColor: headerBandColor(theme),
        color: "text.secondary",
        "&:hover": { color: "text.primary" },
        "&.Mui-focusVisible": headerKeyFocusRing(theme),
      }}
    >
      <Box component="span" sx={{ color: "primary.main", lineHeight: 1 }}>
        ›
      </Box>
      <Box component="span" aria-hidden sx={{ lineHeight: 1 }}>
        ⚙
      </Box>
      <Box
        component="span"
        sx={{
          writingMode: "vertical-rl",
          transform: "rotate(180deg)",
          typography: "body2",
          fontWeight: 500,
          whiteSpace: "nowrap",
        }}
      >
        Detector settings
      </Box>
      {changed > 0 && (
        <Box
          component="span"
          sx={{
            minWidth: 18,
            height: 18,
            px: 0.5,
            borderRadius: "9px",
            backgroundColor: accentFillColor(theme),
            color: "#fff",
            typography: "caption",
            lineHeight: "18px",
            fontVariantNumeric: "tabular-nums",
          }}
        >
          {changed}
        </Box>
      )}
    </ButtonBase>
  );
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <Box sx={{ display: "flex", flexDirection: "column", gap: 1 }}>
      <Typography
        component="h3"
        variant="caption"
        sx={{ ...HEADER_TITLE_STYLE, color: "text.secondary" }}
      >
        {title}
      </Typography>
      {children}
    </Box>
  );
}

function Row({
  label,
  optional = false,
  children,
}: {
  label: string;
  optional?: boolean;
  children: ReactNode;
}) {
  return (
    <Box
      sx={{
        display: "flex",
        flexWrap: "wrap",
        alignItems: "center",
        justifyContent: "space-between",
        columnGap: 1,
        rowGap: 0.5,
      }}
    >
      <Typography variant="body2" component="span">
        {label}
        {optional && (
          <Box
            component="span"
            sx={{
              ml: 0.75,
              typography: "caption",
              color: "text.secondary",
              fontStyle: "italic",
            }}
          >
            optional
          </Box>
        )}
      </Typography>
      <Box
        component="span"
        sx={{ display: "inline-flex", alignItems: "center", gap: 0.5 }}
      >
        {children}
      </Box>
    </Box>
  );
}

function Panel({
  params: P,
  onParams,
  onOpenChange,
  days,
  lastWhole,
  presets,
  onRange,
  repeat,
  onRepeat,
}: SettingsRailProps) {
  const theme = useTheme();
  const ch = (id: SettingId) => isChanged(P, id);
  const dayOptions = days.map((d) => ({
    value: d,
    label: `${WEEKDAYS[dow(d)]} ${dayLabel(d)}`,
  }));
  const dayChoice = (
    label: string,
    value: Day,
    onChange: (_d: Day) => void,
    active: boolean
  ) => (
    <HeaderSelect
      label={label}
      display={dayLabel(value)}
      options={
        days.includes(value)
          ? dayOptions
          : [{ value, label: dayLabel(value) }, ...dayOptions]
      }
      value={value}
      onChange={onChange}
      active={active}
    />
  );
  const span = (from: Day, to: Day) =>
    to >= from ? `${daysIn({ from, to })} d` : "";
  const evEnd = P.ev1 ?? LATEST;
  const sref = [7, 14, 21, 28].includes(P.sref)
    ? [7, 14, 21, 28]
    : [P.sref, 7, 14, 21, 28];
  return (
    <Box
      component="aside"
      aria-label="Detector settings"
      sx={{
        gridColumn: 1,
        gridRow: 1,
        // Sticky in the rail's column and wider than it: the panel lies
        // over the page beside it rather than narrowing the plot.
        position: "sticky",
        top: 8,
        zIndex: theme.zIndex.appBar - 1,
        width: PANEL_WIDTH,
        maxWidth: "calc(100vw - 32px)",
        maxHeight: "calc(100vh - 16px)",
        overflowY: "auto",
        border: `${TABLE_BORDER}px solid var(--table-border-color)`,
        borderRadius: `${Number(theme.shape.borderRadius)}px`,
        backgroundColor: "background.paper",
        backgroundImage: "none",
        boxShadow: theme.shadows[8],
      }}
    >
      <Box
        sx={{
          position: "sticky",
          top: 0,
          zIndex: 1,
          display: "flex",
          alignItems: "center",
          gap: 1,
          px: 1.5,
          py: 0.75,
          backgroundColor: headerBandColor(theme),
        }}
      >
        <Typography
          component="h2"
          sx={{
            ...HEADER_TITLE_STYLE,
            fontSize: "0.875rem",
            color: "text.secondary",
            mr: "auto",
          }}
        >
          Detector settings
        </Typography>
        <KeyButton
          title="Hide the detector settings"
          onClick={() => onOpenChange(false)}
        >
          ‹ Hide
        </KeyButton>
      </Box>
      <Box sx={{ display: "flex", flexDirection: "column", gap: 2, p: 1.5 }}>
        <Section title="Rules">
          <RuleLines params={P} />
        </Section>
        <Divider />
        <Section title="Baseline">
          {presets && presets.length > 0 && (
            <Box sx={{ display: "flex", flexWrap: "wrap", gap: 0.75 }}>
              {presets.map((p) => (
                <KeyButton
                  key={p.id}
                  title={
                    p.range === null
                      ? `Available ${dayLabel(p.availableOn ?? "")}`
                      : `Baseline ${rangeText({
                          from: p.range.bw0,
                          to: p.range.bw1,
                        })} · evaluate from ${dayLabel(p.range.ev0)}`
                  }
                  active={p.active}
                  disabled={p.range === null}
                  onClick={() => p.range && onRange(p.range)}
                >
                  {p.label}
                  {p.range === null && p.availableOn
                    ? ` · ${dayLabel(p.availableOn)}`
                    : ""}
                </KeyButton>
              ))}
            </Box>
          )}
          <Row label={`Baseline window ${span(P.bw0, P.bw1)}`}>
            {dayChoice(
              "Baseline from",
              P.bw0,
              (bw0) => onParams({ bw0 }),
              ch("baseline")
            )}
            →
            {dayChoice(
              "Baseline to",
              P.bw1,
              (bw1) => onParams({ bw1 }),
              ch("baseline")
            )}
          </Row>
          <Row label="Evaluate">
            {dayChoice(
              "Evaluate from",
              P.ev0,
              (ev0) => onParams({ ev0 }),
              ch("evaluate")
            )}
            →
            <HeaderSelect
              label="Evaluate to"
              display={
                P.ev1 === null
                  ? `Latest${lastWhole ? ` (${dayLabel(lastWhole)})` : ""}`
                  : dayLabel(P.ev1)
              }
              options={[{ value: LATEST, label: "Latest" }, ...dayOptions]}
              value={evEnd}
              onChange={(v) => onParams({ ev1: v === LATEST ? null : v })}
              active={ch("evaluate")}
            />
          </Row>
          {overlapsEvaluation(P) && (
            <Typography
              variant="caption"
              sx={{ color: hueColors(theme, "yellow").text }}
            >
              Retrospective: the baseline overlaps the evaluation.
            </Typography>
          )}
        </Section>
        <Divider />
        <Section title="Sustained">
          <Row label="Threshold">
            <NumberField
              label="Sustained threshold, percent of B"
              value={P.pct}
              scale={100}
              max={1000}
              step={5}
              unit="% of B"
              changed={ch("pct")}
              onCommit={(pct) => onParams({ pct })}
            />
          </Row>
          <Row label="CPU floor">
            <NumberField
              label="CPU floor, h/commit"
              value={P.fc}
              step={0.05}
              max={50}
              unit="h"
              changed={ch("fc")}
              onCommit={(fc) => onParams({ fc })}
            />
          </Row>
          <Row label="GPU floor">
            <NumberField
              label="GPU floor, h/commit"
              value={P.fg}
              step={0.05}
              max={50}
              unit="h"
              changed={ch("fg")}
              onCommit={(fg) => onParams({ fg })}
            />
          </Row>
          <Row label="Window">
            <NumberField
              label="Sustained window, days"
              value={P.win}
              integer
              min={1}
              max={56}
              unit="days"
              changed={ch("win")}
              onCommit={(win) => onParams({ win })}
            />
          </Row>
          <Row label="Recovery">
            <NumberField
              label="Recovery line, percent of the rise"
              value={P.close}
              scale={100}
              max={100}
              step={5}
              unit="% of rise"
              changed={ch("close")}
              onCommit={(close) => onParams({ close })}
            />
          </Row>
          <Row label="Minimum opens">
            <NumberField
              label="Minimum opens: breaches"
              value={P.k}
              integer
              min={1}
              max={28}
              width={48}
              changed={ch("opens")}
              onCommit={(k) => onParams({ k, n: Math.max(k, P.n) })}
            />
            <Typography variant="caption" color="text.secondary">
              of
            </Typography>
            <NumberField
              label="Minimum opens: checks"
              value={P.n}
              integer
              min={1}
              max={28}
              width={48}
              changed={ch("opens")}
              onCommit={(n) => onParams({ n, k: Math.min(P.k, n) })}
            />
            <KeyButton
              title="Open on 2 breaches of the last 3 checks"
              active={P.k === 2 && P.n === 3}
              onClick={() =>
                P.k === 2 && P.n === 3
                  ? onParams({ k: 1, n: 1 })
                  : onParams({ k: 2, n: 3 })
              }
            >
              2 of 3
            </KeyButton>
          </Row>
          <Row label="Close after" optional>
            <NumberField
              label="Close after days below the line"
              value={P.ck}
              integer
              min={1}
              max={28}
              unit="days"
              changed={ch("ck")}
              onCommit={(ck) => onParams({ ck })}
            />
          </Row>
        </Section>
        <Divider />
        <Section title="Surge">
          <Row label="Window">
            <NumberField
              label="Surge window"
              value={P.sk}
              integer
              min={1}
              max={10}
              unit={P.swd ? "weekdays" : "days"}
              changed={ch("sk")}
              onCommit={(sk) => onParams({ sk })}
            />
          </Row>
          <Row label="Weekdays only">
            <KeyButton
              title={P.swd ? "Check every day" : "Check weekdays only"}
              active={P.swd}
              onClick={() => onParams({ swd: !P.swd })}
            >
              {P.swd ? "On" : "Off"}
            </KeyButton>
          </Row>
          <Row label="Reference">
            <HeaderSelect
              label="Surge reference days"
              display={`${P.sref} days`}
              options={sref.map((d) => ({
                value: String(d),
                label: `${d} days`,
              }))}
              value={String(P.sref)}
              onChange={(v) => onParams({ sref: Number(v) })}
              active={ch("sref")}
            />
          </Row>
          <Row label="Threshold">
            <NumberField
              label="Surge threshold, percent of the rise"
              value={P.sfrac}
              scale={100}
              max={1000}
              step={5}
              unit="% of rise"
              changed={ch("sfrac")}
              onCommit={(sfrac) => onParams({ sfrac })}
            />
          </Row>
          <Row label="Minimum pushes" optional>
            <NumberField
              label="Surge minimum pushes"
              value={P.smin}
              integer
              max={100000}
              step={10}
              changed={ch("smin")}
              onCommit={(smin) => onParams({ smin })}
            />
          </Row>
        </Section>
        <Divider />
        <Section title="Tracking">
          <Row label="Cutoff">
            <NumberField
              label="Tracking cutoff, h/commit"
              value={P.cut}
              step={0.1}
              max={100}
              unit="h"
              changed={ch("cut")}
              onCommit={(cut) => onParams({ cut })}
            />
          </Row>
          <Row label="Long tail">
            <KeyButton
              title="Evaluate the clustered long tail"
              active={P.clu === "evaluate"}
              onClick={() => onParams({ clu: "evaluate" })}
            >
              Evaluate
            </KeyButton>
            <KeyButton
              title="Show the clustered long tail without evaluating it"
              active={P.clu === "display"}
              onClick={() => onParams({ clu: "display" })}
            >
              Display
            </KeyButton>
          </Row>
          <Row label="Synthetic horizon" optional>
            <NumberField
              label="Synthetic horizon, weeks"
              value={P.hz}
              integer
              max={26}
              unit="weeks"
              changed={ch("hz")}
              onCommit={(hz) => onParams({ hz })}
            />
          </Row>
        </Section>
        <Divider />
        <Section title="Repeat activity">
          <Row label="Issues" optional>
            <NumberField
              label="Repeat activity: Issues opened"
              value={repeat.count}
              integer
              min={1}
              max={10}
              width={48}
              changed={repeat.count !== DEFAULT_REPEAT.count}
              onCommit={(count) => onRepeat({ count })}
            />
          </Row>
          <Row label="within" optional>
            <NumberField
              label="Repeat activity: within days"
              value={repeat.span}
              integer
              min={1}
              max={28}
              unit="days"
              changed={repeat.span !== DEFAULT_REPEAT.span}
              onCommit={(span) => onRepeat({ span })}
            />
          </Row>
          <Typography variant="caption" color="text.secondary">
            Flags a series in the Noise view (default: twice a week).
          </Typography>
        </Section>
      </Box>
    </Box>
  );
}
