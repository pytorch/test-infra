import { Box, Typography, useTheme } from "@mui/material";
import { alpha } from "@mui/material/styles";
import CostFrame from "components/tests/cost/CostFrame";
import KeyButton from "components/tests/cost/KeyButton";
import HeaderSelect from "components/tests/HeaderSelect";
import LoadError from "components/tests/LoadError";
import TextButton from "components/tests/TextButton";
import type { Day } from "lib/api/tests/cost/contracts";
import {
  approvalText,
  asFlat,
  breakdownChoices,
  clusterMembers,
  effectiveBreakdown,
  eventRows,
  GRAIN_TITLES,
  groupSections,
  ownerSections,
  sentence,
  statusTags,
  surgeStatus,
  surgeTryDay,
  syntheticNote,
  TRY,
  tryDay,
  tryDays,
  tryNote,
  tryWhatIf,
  weekdayLabel,
  whatIfText,
} from "lib/tests/cost/backpressure/card";
import {
  breakdownParts,
  partValues,
  stackValues,
  viewport,
} from "lib/tests/cost/backpressure/chart";
import {
  bucketColor,
  provisionalBandColor,
  provisionalRuleColor,
  ruleColors,
} from "lib/tests/cost/backpressure/colors";
import {
  groupName,
  ownerName,
  seriesName,
  SPLIT_NAMES,
} from "lib/tests/cost/backpressure/format";
import {
  canPreview,
  type PreviewTab,
} from "lib/tests/cost/backpressure/preview";
import {
  type Approval,
  type FlatEvent,
  type Injection,
  isEligible,
  type Params,
  type Prepared,
  type RunResult,
  type SeriesOverride,
  type SeriesResult,
  type SimEvent,
} from "lib/tests/cost/backpressure/types";
import type {
  BpQueryPatch,
  Breakdown,
  Rule,
} from "lib/tests/cost/backpressure/urlState";
import { resolveSeries } from "lib/tests/cost/backpressure/view";
import { withoutWhatIf } from "lib/tests/cost/backpressure/whatif";
import { otherMachinesColor } from "lib/tests/cost/colors";
import { paintFill } from "lib/tests/cost/stacks";
import { type ReactNode, useMemo, useState } from "react";
import type { MachinesState } from "./BackpressureBody";
import { Mark, type Stack } from "./ChartFrame";
import EventsList from "./EventsList";
import IssueDrawer, { type WhatChangedContext } from "./IssueDrawer";
import NumberField from "./NumberField";
import OverrideChip from "./OverrideChip";
import SeriesPicker from "./SeriesPicker";
import SurgeChart, { surgeInks } from "./SurgeChart";
import SustainedChart from "./SustainedChart";
import WhatIfMenu from "./WhatIfMenu";

export interface SeriesCardProps {
  prep: Prepared;
  R: RunResult | null;
  rec: SeriesResult | null;
  rule: Rule;
  // The machines list is still loading for a machine grain.
  pending: boolean;
  whatIf: (_e: FlatEvent) => boolean;
  injections: readonly Injection[];
  approvals: readonly Approval[];
  overrides: readonly SeriesOverride[];
  // "Fires twice a week (…)" when the series does (the Noise view's days).
  repeatLine: string | null;
  onNoise: () => void;
  breakdown: Breakdown;
  machines: MachinesState;
  onSeries: (_key: string) => void;
  onBreakdown: (_breakdown: Breakdown) => void;
  // What-ifs, approvals and scenarios: their URL changes.
  onPatch: (_patch: BpQueryPatch) => void;
  // Renders the "What changed" section of the Issue preview (IssueDrawer).
  whatChanged?: (_ctx: WhatChangedContext) => ReactNode;
}

const BREAKDOWN_LABELS: Record<Breakdown, string> = {
  none: "None",
  machine: "Machine",
  runner: "Runner label",
};

// The series shown: the owner and group pickers with the series' status,
// the breakdown and the What-if menu, one sentence of its numbers for the
// rule shown (and the surge Issue's lifecycle, and a line when it fires
// repeatedly), the rule's legend, what its hours are and how they were
// split, its chart, the series' events, an Issue's opening with its
// preview, then a "Try it" what-if. Everything reads the series'
// effective settings (its series override on the global ones). Its
// override is one chip on the band; each what-if and approval in force is
// a chip with its × (many what-ifs, one).
export default function SeriesCard(props: SeriesCardProps) {
  const { R, rec, pending } = props;
  if (pending)
    return (
      <CostFrame title="Series" loading>
        <Typography variant="body2" color="text.secondary">
          Loading machines…
        </Typography>
      </CostFrame>
    );
  if (R === null || rec === null)
    return (
      <CostFrame title="Series">
        <Typography variant="body2" color="text.secondary">
          No series: pick at least one group to track.
        </Typography>
      </CostFrame>
    );
  return <Card {...props} R={R} rec={rec} />;
}

function Card({
  prep,
  R: Rg,
  rec,
  rule,
  whatIf,
  injections,
  approvals,
  overrides,
  repeatLine,
  onNoise,
  breakdown,
  machines,
  onSeries,
  onBreakdown,
  onPatch,
  whatChanged,
}: SeriesCardProps & { R: RunResult; rec: SeriesResult }) {
  const theme = useTheme();
  const colors = ruleColors(theme);
  // The replay as this series sees it: its effective settings in force.
  const R = useMemo<RunResult>(
    () => (rec.P === Rg.P ? Rg : { ...Rg, P: rec.P }),
    [Rg, rec.P]
  );
  const P = R.P;
  const vp = useMemo(() => viewport(R), [R]);
  const individual = !isEligible(rec.role);
  const isWhatIf = (e: SimEvent) => whatIf(asFlat(rec, e));

  // The breakdown: machines wait for the machines list.
  const choices = breakdownChoices(R.grain);
  const bd = effectiveBreakdown(R.grain, breakdown);
  const machinesReady = machines.status === "ready";
  const sub =
    bd === "runner" || (bd === "machine" && machinesReady) ? bd : null;
  const parts = useMemo(
    () => (sub !== null ? breakdownParts(prep, R, rec, sub, vp) : null),
    [sub, prep, R, rec, vp]
  );
  const values = useMemo(
    () => (parts ? partValues(R, rec, parts, rule) : null),
    [parts, R, rec, rule]
  );
  const stack: Stack | null =
    parts && values
      ? {
          parts,
          values,
          edges: stackValues(values),
          colors: parts.map((p) =>
            p.other
              ? otherMachinesColor(theme)
              : paintFill(theme, { kind: "machine", position: p.position })
                  .color
          ),
        }
      : null;

  const estimated = useMemo(
    () =>
      new Set(
        R.grain === "machine"
          ? prep.machines.filter((m) => m.estimated).map((m) => `m:${m.name}`)
          : []
      ),
    [R.grain, prep.machines]
  );
  const owners = useMemo(() => ownerSections(R), [R]);
  const groups = useMemo(
    () => groupSections(R, rec.name, estimated),
    [R, rec.name, estimated]
  );
  const members = useMemo(
    () => (rec.role === "clustered" ? clusterMembers(prep, R, rec.g) : 0),
    [prep, R, rec]
  );
  const tags = statusTags(rec, members);
  const lastObserved =
    R.nR < R.days.length || injections.length > 0 ? R.nR - 1 : null;
  const events = eventRows(R, rec, rule, whatIf);

  const ruleMark = (
    <Box
      component="span"
      sx={{
        fontWeight: 600,
        mr: 0.5,
        color: rule === "sustained" ? colors.sustainedText : colors.surgeText,
      }}
    >
      {rule === "sustained" ? "▬ Sustained" : "◆ Surge"}
    </Box>
  );

  const tag = (text: string) => (
    <Box
      key={text}
      component="span"
      sx={{
        px: 1,
        borderRadius: "11px",
        border: `1px dashed ${theme.palette.divider}`,
        typography: "caption",
        lineHeight: "20px",
        color: "text.secondary",
        whiteSpace: "nowrap",
      }}
    >
      {text}
    </Box>
  );

  // The Issue preview: the opening clicked, on this series only.
  const [preview, setPreview] = useState<{
    key: string;
    tab: PreviewTab;
    clicked: { type: string; day: Day };
  } | null>(null);
  const previewing = preview !== null && preview.key === rec.key;

  const undo = () =>
    onPatch({
      injections: [],
      approvals: [],
      params: P.hz > 0 ? { hz: 0 } : undefined,
    });
  const remove = (kind: "injection" | "approval", index: number) =>
    onPatch(
      withoutWhatIf({ injections, approvals, hz: P.hz }, { kind, index })
    );
  const chip = (key: string, text: string, onRemove: () => void) => (
    <Box
      key={key}
      component="span"
      sx={{
        ml: 1,
        display: "inline-flex",
        alignItems: "center",
        gap: 0.5,
        pl: 1,
        pr: 0.5,
        borderRadius: "11px",
        lineHeight: "22px",
        border: `1px solid ${alpha(theme.palette.primary.main, 0.6)}`,
        backgroundColor: alpha(
          theme.palette.primary.main,
          theme.palette.action.selectedOpacity
        ),
        color: "text.primary",
      }}
    >
      <span>{text}</span>
      <Box component="span" sx={{ color: "primary.main", fontWeight: 600 }}>
        <TextButton label={`Remove ${text}`} onClick={onRemove}>
          ×
        </TextButton>
      </Box>
    </Box>
  );
  // Many what-ifs (a scenario's steps) are one chip.
  const whatIfChips = [
    ...(injections.length > 3
      ? [
          chip(
            "wi",
            `What-if: ${injections.length} steps on ${
              injections.every((j) => j.owner === injections[0].owner)
                ? ownerName(injections[0].owner)
                : "several owners"
            }`,
            () =>
              onPatch({
                injections: [],
                params: P.hz > 0 ? { hz: 0 } : undefined,
              })
          ),
        ]
      : injections.map((j, k) =>
          chip(`wi${k}`, `What-if: ${whatIfText(j, prep, rec)}`, () =>
            remove("injection", k)
          )
        )),
    ...approvals.map((a, k) =>
      chip(`ok${k}`, `What-if: ${approvalText(a, prep, rec)}`, () =>
        remove("approval", k)
      )
    ),
  ];

  const surgeNote =
    "Repeated breaches add no new Issue while one is open; a sustained Issue can replace it.";
  const synthetic = syntheticNote(R);

  return (
    <CostFrame
      title="Series"
      note={
        <>
          {seriesName(rec)}
          <OverrideChip
            R={Rg}
            rec={rec}
            overrides={overrides}
            onChange={(next) => onPatch({ overrides: next })}
          />
          {whatIfChips}
        </>
      }
    >
      <Box sx={{ display: "flex", flexDirection: "column", gap: 1.25 }}>
        <Box
          sx={{
            display: "flex",
            flexWrap: "wrap",
            alignItems: "center",
            columnGap: 2,
            rowGap: 1,
          }}
        >
          <SeriesPicker
            label="Owner"
            display={ownerName(rec.name)}
            sections={owners}
            selectedId={rec.name}
            onPick={(owner) => {
              const next = resolveSeries(prep, R, `${owner}|${rec.g.id}`);
              if (next) onSeries(next.key);
            }}
          />
          <SeriesPicker
            label={GRAIN_TITLES[R.grain]}
            display={groupName(rec.g)}
            sections={groups}
            selectedId={rec.key}
            onPick={onSeries}
          />
          {tags.map(tag)}
          <Box sx={{ ml: "auto" }} />
          {choices.length > 1 && (
            <Box
              role="group"
              aria-label="Break down by"
              sx={{
                display: "flex",
                alignItems: "center",
                gap: 0.75,
              }}
            >
              <Typography
                variant="body2"
                color="text.secondary"
                sx={{ mr: 0.25 }}
              >
                Break down by
              </Typography>
              {choices.map((c) => (
                <KeyButton
                  key={c}
                  title={
                    c === "none"
                      ? "Show the series whole"
                      : `Stack the series by ${BREAKDOWN_LABELS[
                          c
                        ].toLowerCase()}`
                  }
                  active={bd === c}
                  onClick={() => onBreakdown(c)}
                >
                  {BREAKDOWN_LABELS[c]}
                </KeyButton>
              ))}
            </Box>
          )}
          <WhatIfMenu
            prep={prep}
            R={R}
            rec={rec}
            injections={injections}
            approvals={approvals}
            onChange={onPatch}
          />
        </Box>

        <Box>
          <Typography
            variant="body2"
            component="p"
            sx={{ m: 0, fontVariantNumeric: "tabular-nums" }}
          >
            {ruleMark}{" "}
            {sentence(R, rec, rule).map((tk, k) =>
              tk.value ? (
                <Box key={k} component="b" sx={{ fontWeight: 600 }}>
                  {tk.text}
                </Box>
              ) : (
                <span key={k}>{tk.text}</span>
              )
            )}
          </Typography>
          {rule === "surge" && (
            <Typography
              variant="body2"
              component="p"
              sx={{ m: 0, mt: 0.25, color: "text.secondary" }}
            >
              {surgeStatus(rec, individual)}
            </Typography>
          )}
          {repeatLine !== null && isEligible(rec.role) && (
            <Typography
              variant="body2"
              component="p"
              sx={{ m: 0, mt: 0.25, color: colors.surgeText }}
            >
              {repeatLine} ·{" "}
              <Box
                component="span"
                sx={{ color: "primary.main", fontWeight: 600 }}
              >
                <TextButton label="Open the Noise view" onClick={onNoise}>
                  Noise ›
                </TextButton>
              </Box>
            </Typography>
          )}
        </Box>

        <Legend rule={rule} rec={rec} P={P} stacked={stack !== null} />
        {stack && <PartsLegend stack={stack} rule={rule} win={P.win} />}
        {bd === "machine" && machines.status === "error" && (
          <LoadError
            what="the machines"
            error={machines.error}
            onRetry={machines.retry}
          />
        )}
        {bd === "machine" && !machinesReady && machines.status !== "error" && (
          <Typography variant="caption" color="text.secondary">
            Loading machines…
          </Typography>
        )}
        <Typography
          variant="caption"
          component="div"
          sx={{ color: "text.secondary", lineHeight: 1.4 }}
        >
          push:main runner-hours per commit · split by {SPLIT_NAMES[prep.split]}
        </Typography>

        {rule === "sustained" ? (
          <SustainedChart
            key={rec.key}
            R={R}
            rec={rec}
            vp={vp}
            provisionalFrom={prep.provisionalFrom}
            stack={stack}
            isWhatIf={isWhatIf}
            individual={individual}
            lastObserved={lastObserved}
          />
        ) : (
          <SurgeChart
            key={rec.key}
            R={R}
            rec={rec}
            vp={vp}
            provisionalFrom={prep.provisionalFrom}
            stack={stack}
            isWhatIf={isWhatIf}
            individual={individual}
            lastObserved={lastObserved}
          />
        )}
        {(rule === "surge" || synthetic) && (
          <Typography
            variant="caption"
            component="div"
            sx={{ color: "text.secondary", lineHeight: 1.5 }}
          >
            {rule === "surge" && <div>{surgeNote}</div>}
            {synthetic && <div>{synthetic}</div>}
          </Typography>
        )}

        <EventsList
          title={rule === "sustained" ? "Sustained events" : "Surge events"}
          rows={events}
          empty={
            rec.role === "unattributed"
              ? "None: unattributed owners are shown, never evaluated."
              : rule === "sustained"
              ? `None: the ${P.win}-day pooled value stays at or under the open line.`
              : "None: no checked rise above the margin."
          }
          onPreview={
            canPreview(rec)
              ? (row) =>
                  setPreview({
                    key: rec.key,
                    tab: row.type === "surge" ? "surge" : "sustained",
                    clicked: { type: row.type, day: row.day },
                  })
              : undefined
          }
        />

        <TryIt
          key={`${rule}|${rec.key}`}
          R={R}
          rec={rec}
          rule={rule}
          active={injections.length + approvals.length > 0}
          onApply={(patch) => onPatch(patch)}
          onUndo={undo}
        />
      </Box>
      <IssueDrawer
        prep={prep}
        R={R}
        rec={rec}
        clicked={previewing ? preview.clicked : null}
        tab={previewing ? preview.tab : "sustained"}
        onTab={(tab) => preview && setPreview({ ...preview, tab })}
        isWhatIf={isWhatIf}
        onClose={() => setPreview(null)}
        whatChanged={whatChanged}
        approvals={approvals}
        injections={injections}
        overrides={overrides}
      />
    </CostFrame>
  );
}

// "▶ Try it": one what-if on the series shown. Surge, a jump from a day;
// sustained, a ramp over some days from a day, with the synthetic weeks
// it needs to play out.
function TryIt({
  R,
  rec,
  rule,
  active,
  onApply,
  onUndo,
}: {
  R: RunResult;
  rec: SeriesResult;
  rule: Rule;
  active: boolean;
  onApply: (_patch: BpQueryPatch) => void;
  onUndo: () => void;
}) {
  const days = tryDays(R);
  const [pct, setPct] = useState<number>(TRY[rule].pct);
  const [rampDays, setRampDays] = useState<number>(TRY.sustained.rampDays);
  const [day, setDay] = useState<Day>(() => {
    const wanted = tryDay(days, TRY[rule].day, TRY[rule].back);
    return rule === "surge" ? surgeTryDay(R, rec, days, wanted) : wanted;
  });
  if (days.length === 0) return null;
  const note = tryNote(R, rec, rule, day);
  const apply = () => {
    const { injections, hz } = tryWhatIf(R, rec, rule, {
      pct,
      day,
      rampDays,
    });
    onApply({ injections, params: { hz } });
  };
  return (
    <Box
      role="group"
      aria-label="Try a what-if"
      sx={{
        display: "flex",
        flexWrap: "wrap",
        alignItems: "center",
        gap: 0.75,
        typography: "body2",
      }}
    >
      <Box component="span" sx={{ fontWeight: 600, color: "primary.main" }}>
        ▶ Try it
      </Box>
      <span>+</span>
      <NumberField
        label={rule === "surge" ? "Jump" : "Ramp"}
        value={pct}
        onCommit={setPct}
        scale={100}
        step={5}
        min={1}
        max={500}
        unit="%"
        width={56}
      />
      {rule === "surge" ? (
        <span>jump from</span>
      ) : (
        <>
          <span>ramp over</span>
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
          <span>from</span>
        </>
      )}
      <HeaderSelect
        label="From"
        display={weekdayLabel(day)}
        options={days.map((d) => ({ value: d, label: weekdayLabel(d) }))}
        value={day}
        onChange={setDay}
      />
      <KeyButton
        title={
          rule === "surge"
            ? "Add the jump to this series and replay"
            : "Add the ramp to this series, with synthetic weeks, and replay"
        }
        onClick={apply}
      >
        Apply
      </KeyButton>
      {active && (
        <KeyButton title="Remove every what-if" onClick={onUndo}>
          Undo
        </KeyButton>
      )}
      {note !== null && (
        <Typography variant="caption" color="text.secondary">
          {note}
        </Typography>
      )}
    </Box>
  );
}

function LegendItem({ mark, text }: { mark: ReactNode; text: ReactNode }) {
  return (
    <Box
      component="li"
      sx={{ display: "inline-flex", alignItems: "center", gap: 0.5 }}
    >
      {mark}
      <Typography variant="caption" color="text.secondary">
        {text}
      </Typography>
    </Box>
  );
}

// A legend swatch; `dashed`, its top edge dashed in that color.
function Swatch({
  background,
  dashed,
}: {
  background: string;
  dashed?: string;
}) {
  const theme = useTheme();
  return (
    <Box
      component="span"
      aria-hidden
      sx={{
        width: 14,
        height: 10,
        borderRadius: "2px",
        background,
        border: `1px solid ${theme.palette.divider}`,
        ...(dashed ? { borderTop: `1.5px dashed ${dashed}` } : {}),
      }}
    />
  );
}

// The rule's chart legend, short.
function Legend({
  rule,
  rec,
  P,
  stacked,
}: {
  rule: Rule;
  rec: SeriesResult;
  P: Params;
  stacked: boolean;
}) {
  const theme = useTheme();
  const colors = ruleColors(theme);
  const hue = bucketColor(theme, rec.g.bucket);
  const grey =
    theme.palette.mode === "dark"
      ? theme.palette.grey[400]
      : theme.palette.grey[700];
  const ink = surgeInks(theme);
  const glyph = (text: string, color: string) => (
    <Box component="span" aria-hidden sx={{ color, fontSize: 12 }}>
      {text}
    </Box>
  );
  const items: { mark: ReactNode; text: ReactNode }[] =
    rule === "sustained"
      ? [
          {
            mark: (
              <Mark
                kind="line"
                color={stacked ? theme.palette.text.primary : hue}
              />
            ),
            text: `${P.win}-day pooled h/commit`,
          },
          ...(stacked
            ? []
            : [
                {
                  mark: <Mark kind="dot" color={alpha(hue, 0.55)} />,
                  text: "daily",
                },
              ]),
          { mark: <Mark kind="line" color={grey} />, text: "baseline B" },
          {
            mark: <Mark kind="line" color={colors.sustained} dash="5 3" />,
            text: "open line",
          },
          {
            mark: <Mark kind="line" color={colors.recovery} dash="4 3" />,
            text: "recovery line",
          },
          {
            mark: (
              <Swatch
                background={`repeating-linear-gradient(45deg, ${alpha(
                  theme.palette.grey[500],
                  0.6
                )} 0 1.5px, transparent 1.5px 4px)`}
              />
            ),
            text: "floor band",
          },
          {
            mark: (
              <Swatch
                background={alpha(
                  colors.sustained,
                  theme.palette.mode === "dark" ? 0.16 : 0.1
                )}
              />
            ),
            text: "Issue open",
          },
          {
            mark: glyph("▲▼", colors.sustained),
            text: "opened / closed",
          },
        ]
      : [
          {
            mark: <Mark kind="line" color={ink.checked} />,
            text: `Last ${P.sk} ${P.swd ? "UTC weekdays" : "days"}, pooled`,
          },
          {
            mark: <Mark kind="line" color={ink.reference} />,
            text: `${P.sref}-day reference`,
          },
          {
            mark: <Mark kind="line" color={ink.fires} dash="5 3" />,
            text: "fires above",
          },
          {
            mark: <Swatch background={ink.room} />,
            text: "room before it fires",
          },
          ...(stacked
            ? []
            : [{ mark: <Mark kind="dot" color={ink.daily} />, text: "daily" }]),
          { mark: glyph("◆", colors.surge), text: "Issue opened" },
          {
            mark: glyph("◇", colors.surgeEdge),
            text: "breach while an Issue is already open (no new Issue)",
          },
        ];
  items.push({
    mark: (
      <Swatch
        background={provisionalBandColor(theme)}
        dashed={provisionalRuleColor(theme)}
      />
    ),
    text: "provisional",
  });
  return (
    <Box
      component="ul"
      aria-label="Chart legend"
      sx={{
        m: 0,
        p: 0,
        listStyle: "none",
        display: "flex",
        flexWrap: "wrap",
        columnGap: 1.75,
        rowGap: 0.25,
      }}
    >
      {items.map((it, k) => (
        <LegendItem key={k} mark={it.mark} text={it.text} />
      ))}
    </Box>
  );
}

// The breakdown's parts, in their stacking order.
function PartsLegend({
  stack,
  rule,
  win,
}: {
  stack: Stack;
  rule: Rule;
  win: number;
}) {
  return (
    <Box
      component="ul"
      aria-label="Breakdown"
      sx={{
        m: 0,
        p: 0,
        listStyle: "none",
        display: "flex",
        flexWrap: "wrap",
        columnGap: 1.75,
        rowGap: 0.25,
      }}
    >
      {stack.parts.map((p, k) => (
        <LegendItem
          key={p.id}
          mark={<Swatch background={alpha(stack.colors[k], 0.75)} />}
          text={
            <>
              {p.name}
              {p.estimated && (
                <Box component="span" sx={{ fontStyle: "italic" }}>
                  {" "}
                  · estimated
                </Box>
              )}
            </>
          }
        />
      ))}
      <LegendItem
        mark={null}
        text={`Parts share the same push denominator, so they add up to the ${
          rule === "sustained" ? `${win}-day pooled` : "checked"
        } line.`}
      />
    </Box>
  );
}
