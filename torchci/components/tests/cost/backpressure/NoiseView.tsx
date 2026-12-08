import { Box, Typography, useTheme } from "@mui/material";
import { alpha } from "@mui/material/styles";
import CostFrame from "components/tests/cost/CostFrame";
import KeyButton from "components/tests/cost/KeyButton";
import TextButton from "components/tests/TextButton";
import type { Advice, Verdict } from "lib/tests/cost/backpressure/advisor";
import { agentBrief, type Finding } from "lib/tests/cost/backpressure/brief";
import { ruleColors } from "lib/tests/cost/backpressure/colors";
import { dow } from "lib/tests/cost/backpressure/engine";
import { whatChanged } from "lib/tests/cost/backpressure/evidence";
import {
  dayLabel,
  perCommit,
  rangeText,
  seriesName,
  SPLIT_NAMES,
} from "lib/tests/cost/backpressure/format";
import {
  breakerText,
  evidenceLine,
  type ExperimentCells,
  fleetCells,
  type NoiseRow,
  noiseRows,
  repeatName,
  validationText,
  VERDICT_LABELS,
  VERDICT_ORDER,
  withOverride,
} from "lib/tests/cost/backpressure/noise";
import type {
  Approval,
  Injection,
  Params,
  Prepared,
  RunResult,
  SeriesOverride,
} from "lib/tests/cost/backpressure/types";
import type {
  BpQueryPatch,
  NoiseScope,
  RepeatSettings,
} from "lib/tests/cost/backpressure/urlState";
import { weekendBandColor } from "lib/tests/gridColors";
import { MONOSPACE_FONT_FAMILY } from "lib/tests/header";
import { HEADER_TITLE_STYLE } from "lib/tests/layout";
import { type ReactNode, useMemo, useState } from "react";
import BriefKey from "./BriefKey";
import FindingDialog from "./FindingDialog";

export interface NoiseViewProps {
  prep: Prepared;
  advice: Advice | null; // null while the replay can't run yet
  loading: boolean;
  params: Params; // the global settings
  repeat: RepeatSettings;
  scope: NoiseScope;
  hasWhatIfs: boolean;
  overrides: readonly SeriesOverride[];
  approvals: readonly Approval[];
  injections: readonly Injection[];
  selectedKey: string | null;
  findings: ReadonlyMap<string, Finding>;
  onFinding: (_key: string, _finding: Finding) => void;
  onVerdict: (_key: string, _verdict: Verdict) => void;
  onShow: (_key: string) => void; // show the series on Alerts
  onChange: (_patch: BpQueryPatch) => void;
}

const FLEET_ROWS = 6;

// Repeat activity (beyond the sustained and surge rules): which series fire
// twice a week on the settled observed days, the fleet's options replayed as
// the default with the guards' adverse columns, the posting breaker's
// statistic, and per series its episodes, evidence and the action its
// verdict allows (unreviewed: brief an agent and paste its finding;
// nuisance: ranked experiments, the best suggested, applied as a series
// override; expected growth: an approval preview; regression: none).
// Every result is a replay fit, labelled so.
export default function NoiseView(props: NoiseViewProps) {
  const { advice, loading } = props;
  if (advice === null)
    return (
      <CostFrame title="Noise" note="repeat activity" loading={loading}>
        <Typography variant="body2" color="text.secondary">
          {loading
            ? "Loading…"
            : "No replay: pick at least one group to track."}
        </Typography>
      </CostFrame>
    );
  if (advice.R.insufficient !== null)
    return (
      <CostFrame title="Noise" note="repeat activity">
        <Typography variant="body2" color="text.secondary">
          Insufficient history: {advice.R.insufficient}
        </Typography>
      </CostFrame>
    );
  return <Noise {...props} advice={advice} />;
}

function Noise({
  prep,
  advice,
  params: P,
  repeat,
  scope,
  hasWhatIfs,
  overrides,
  approvals,
  injections,
  selectedKey,
  findings,
  onFinding,
  onVerdict,
  onShow,
  onChange,
}: NoiseViewProps & { advice: Advice }) {
  const theme = useTheme();
  const colors = ruleColors(theme);
  const R = advice.R;
  const rows = useMemo(() => noiseRows(advice), [advice]);
  const fleet = useMemo(() => fleetCells(advice), [advice]);
  const [allFleet, setAllFleet] = useState(false);
  // "Try as default": the settings it changed, to undo.
  const [tried, setTried] = useState<{
    label: string;
    prev: Partial<Params>;
  } | null>(null);
  const [pasting, setPasting] = useState<NoiseRow | null>(null);
  const name = repeatName(repeat);
  const flagged = advice.flagged.length;

  const chip = (text: ReactNode, tone: "alert" | "plain" | "muted") => (
    <Box
      component="span"
      sx={{
        px: 1,
        borderRadius: "11px",
        lineHeight: "24px",
        typography: "body2",
        whiteSpace: "nowrap",
        fontWeight: tone === "alert" ? 600 : 400,
        border: `1px ${tone === "muted" ? "dashed" : "solid"} ${
          tone === "alert" ? alpha(colors.surge, 0.8) : theme.palette.divider
        }`,
        backgroundColor:
          tone === "alert"
            ? alpha(colors.surge, theme.palette.mode === "dark" ? 0.18 : 0.12)
            : "transparent",
        color: tone === "alert" ? colors.surgeText : "text.secondary",
      }}
    >
      {text}
    </Box>
  );

  const scopeKeys = (
    <Box
      role="group"
      aria-label="Days replayed"
      sx={{
        display: "flex",
        flexWrap: "wrap",
        gap: 0.75,
        alignItems: "center",
      }}
    >
      <KeyButton
        title="Settled observed days only (the default)"
        active={!scope.provisional && !scope.whatIfs}
        onClick={() =>
          onChange({ noise: { provisional: false, whatIfs: false } })
        }
      >
        Settled observed days
      </KeyButton>
      <KeyButton
        title="Add the provisional days (they may still change)"
        active={scope.provisional}
        onClick={() => onChange({ noise: { provisional: !scope.provisional } })}
      >
        + provisional
      </KeyButton>
      <KeyButton
        title="Add the what-ifs and their synthetic weeks"
        active={scope.whatIfs}
        onClick={() => onChange({ noise: { whatIfs: !scope.whatIfs } })}
      >
        + what-ifs
      </KeyButton>
    </Box>
  );

  const shownFleet = allFleet ? fleet : fleet.slice(0, FLEET_ROWS + 1);
  const num = {
    textAlign: "right",
    fontVariantNumeric: "tabular-nums",
  } as const;
  const table = {
    width: "100%",
    borderCollapse: "collapse",
    typography: "body2",
    "& th": {
      ...num,
      fontWeight: 500,
      color: "text.secondary",
      px: 0.5,
      py: 0.5,
      whiteSpace: "nowrap",
      borderBottom: `1px solid ${theme.palette.divider}`,
    },
    "& td": {
      ...num,
      px: 0.5,
      py: 0.375,
      whiteSpace: "nowrap",
      borderBottom: `1px solid ${theme.palette.divider}`,
    },
    "& th:first-of-type, & td:first-of-type": {
      textAlign: "left",
      pl: 0,
      whiteSpace: "normal",
      minWidth: 180,
    },
    "& tr.invalid td": { color: "text.disabled" },
  } as const;

  return (
    <Box sx={{ display: "flex", flexDirection: "column", gap: 2 }}>
      <CostFrame
        title="Noise"
        note={`repeat activity · ${rangeText({
          from: R.days[R.ev0],
          to: R.days[R.ev1],
        })} · split by ${SPLIT_NAMES[prep.split]}`}
        keys={scopeKeys}
      >
        <Box sx={{ display: "flex", flexDirection: "column", gap: 1.5 }}>
          <Box sx={{ display: "flex", flexWrap: "wrap", gap: 0.75 }}>
            {chip(
              `${name}: ${flagged} series`,
              flagged > 0 ? "alert" : "plain"
            )}
            {chip(validationText(advice.validation), "muted")}
            {hasWhatIfs && !scope.whatIfs && chip("what-ifs left out", "muted")}
          </Box>

          <Box>
            <Typography
              variant="caption"
              component="h3"
              sx={{
                ...HEADER_TITLE_STYLE,
                m: 0,
                mb: 0.5,
                color: "text.secondary",
              }}
            >
              Fleet default · each option for every eligible series
            </Typography>
            <Box sx={{ overflowX: "auto" }}>
              <Box component="table" sx={table} aria-label="Fleet options">
                <thead>
                  <tr>
                    <th>Option</th>
                    <th>{name}</th>
                    <th>
                      Issues{" "}
                      <Box
                        component="span"
                        sx={{ color: colors.sustainedText }}
                      >
                        ▬
                      </Box>{" "}
                      ·{" "}
                      <Box component="span" sx={{ color: colors.surgeText }}>
                        ◆
                      </Box>
                    </th>
                    <th>Suppressed</th>
                    <th>Lost / new</th>
                    <th>Delay</th>
                    <th>Recovery</th>
                    <th>Open-days</th>
                    <th>Push skips</th>
                    <th />
                  </tr>
                </thead>
                <tbody>
                  {shownFleet.map((r) => (
                    <tr
                      key={r.id ?? "current"}
                      className={r.valid || r.id === null ? "" : "invalid"}
                    >
                      <Box
                        component="td"
                        sx={{ fontWeight: r.id === null ? 600 : 400 }}
                        title={r.violations || undefined}
                      >
                        {r.label}
                        {r.suggested && <Suggested />}
                        {!r.valid && r.id !== null && (
                          <Box
                            component="span"
                            sx={{ ml: 0.75, typography: "caption" }}
                          >
                            {r.violations}
                          </Box>
                        )}
                      </Box>
                      <td>
                        {r.flagged}
                        {r.quieted > 0 && (
                          <Box
                            component="span"
                            sx={{ color: "text.secondary" }}
                          >
                            {" "}
                            (−{r.quieted})
                          </Box>
                        )}
                      </td>
                      <td>
                        {r.issues.sustained} · {r.issues.surge}
                      </td>
                      <td>{r.suppressed}</td>
                      <td>
                        {r.lost} / {r.added}
                      </td>
                      <td>{r.delay}</td>
                      <td>{r.recovery}</td>
                      <td>{r.openDays}</td>
                      <td>{r.skips}</td>
                      <Box component="td" sx={{ textAlign: "right" }}>
                        {r.id === null ? (
                          tried && (
                            <KeyButton
                              title={`Undo: ${tried.label}`}
                              onClick={() => {
                                onChange({ params: tried.prev });
                                setTried(null);
                              }}
                            >
                              Undo
                            </KeyButton>
                          )
                        ) : (
                          <KeyButton
                            title="Make this the default for every series (the settings badge counts it)"
                            onClick={() => {
                              const prev = Object.fromEntries(
                                Object.keys(r.params ?? {}).map((k) => [
                                  k,
                                  P[k as keyof Params],
                                ])
                              ) as Partial<Params>;
                              setTried({
                                label: r.label,
                                prev: { ...prev, ...tried?.prev },
                              });
                              onChange({ params: r.params ?? {} });
                            }}
                          >
                            Try as default
                          </KeyButton>
                        )}
                      </Box>
                    </tr>
                  ))}
                </tbody>
              </Box>
            </Box>
            <Box
              sx={{
                display: "flex",
                flexWrap: "wrap",
                alignItems: "center",
                columnGap: 1.5,
                mt: 0.5,
              }}
            >
              {fleet.length > FLEET_ROWS + 1 && (
                <Typography variant="body2" sx={{ color: "primary.main" }}>
                  <TextButton
                    label={
                      allFleet ? "Show fewer options" : "Show every option"
                    }
                    onClick={() => setAllFleet(!allFleet)}
                  >
                    {allFleet ? "Show fewer" : `Show all ${fleet.length - 1}`}
                  </TextButton>
                </Typography>
              )}
              <Typography variant="caption" color="text.secondary">
                Detection ≤ 2 checks (surge 1) · recovery ≤ 2 days · a default
                is suggested only when it quiets half the series reviewed as
                nuisance.
              </Typography>
            </Box>
          </Box>

          <Typography variant="body2" component="p" sx={{ m: 0 }}>
            <Box component="span" sx={{ fontWeight: 600 }}>
              Breaker
            </Box>{" "}
            <Box component="span" sx={{ color: "text.secondary" }}>
              (statistic only, not applied to the replay) ·{" "}
              {breakerText(advice.breaker)}
            </Box>
          </Typography>
        </Box>
      </CostFrame>

      <CostFrame
        title="Series"
        note={`${flagged} ${name.toLowerCase()}${
          scope.all ? ` · every eligible (${rows.length})` : ""
        }`}
        keys={
          <KeyButton
            title={
              scope.all
                ? "List only the series with repeat activity"
                : "List every eligible series"
            }
            active={scope.all}
            onClick={() => onChange({ noise: { all: !scope.all } })}
          >
            Show all eligible
          </KeyButton>
        }
      >
        {rows.length === 0 ? (
          <Typography variant="body2" color="text.secondary">
            No series {name.toLowerCase()} on these days. Try the Flapping owner
            scenario (What-if ▾ on the series card), or show every eligible
            series.
          </Typography>
        ) : (
          <Box sx={{ display: "flex", flexDirection: "column" }}>
            {rows.map((row) => (
              <SeriesRow
                key={row.key}
                row={row}
                R={R}
                prep={prep}
                repeat={repeat}
                selected={row.key === selectedKey}
                finding={findings.get(row.key) ?? null}
                overrides={overrides}
                approvals={approvals}
                injections={injections}
                onVerdict={(v) => onVerdict(row.key, v)}
                onPaste={() => setPasting(row)}
                onShow={() => onShow(row.key)}
                onChange={onChange}
              />
            ))}
          </Box>
        )}
      </CostFrame>
      {pasting && (
        <FindingDialog
          open
          seriesKey={pasting.key}
          title={seriesTitle(R, pasting.key)}
          trigger={
            pasting.event
              ? {
                  rule: pasting.event.type === "surge" ? "surge" : "sustained",
                  day: pasting.event.day,
                }
              : null
          }
          onClose={() => setPasting(null)}
          onAttach={(f) => onFinding(pasting.key, f)}
        />
      )}
    </Box>
  );
}

const seriesTitle = (R: RunResult, key: string) => {
  const rec = R.series.find((s) => s.key === key);
  return rec ? seriesName(rec) : key;
};

function Suggested() {
  const theme = useTheme();
  return (
    <Box
      component="span"
      sx={{
        ml: 0.75,
        px: 0.75,
        borderRadius: "9px",
        typography: "caption",
        lineHeight: "16px",
        fontWeight: 600,
        color: theme.palette.primary.contrastText,
        backgroundColor: theme.palette.primary.main,
        whiteSpace: "nowrap",
      }}
    >
      suggested
    </Box>
  );
}

function SeriesRow({
  row,
  R,
  prep,
  repeat,
  selected,
  finding,
  overrides,
  approvals,
  injections,
  onVerdict,
  onPaste,
  onShow,
  onChange,
}: {
  row: NoiseRow;
  R: RunResult;
  prep: Prepared;
  repeat: RepeatSettings;
  selected: boolean;
  finding: Finding | null;
  overrides: readonly SeriesOverride[];
  approvals: readonly Approval[];
  injections: readonly Injection[];
  onVerdict: (_v: Verdict) => void;
  onPaste: () => void;
  onShow: () => void;
  onChange: (_patch: BpQueryPatch) => void;
}) {
  const theme = useTheme();
  const colors = ruleColors(theme);
  const [experiments, setExperiments] = useState(false);
  const rec = R.series.find((s) => s.key === row.key);
  const evidence = useMemo(
    () =>
      row.event ? whatChanged(R, prep, row.key, row.event, { top: 3 }) : null,
    [R, prep, row.key, row.event]
  );
  const line = evidenceLine(evidence);
  if (!rec) return null;
  const brief = () =>
    row.event
      ? agentBrief({
          R,
          prep,
          seriesKey: row.key,
          event: row.event,
          approvals,
          injections,
          overrides,
        })?.markdown ?? null
      : null;
  const applyOverride = (c: ExperimentCells) =>
    onChange({
      overrides: withOverride(overrides, {
        grain: R.grain,
        group: rec.g.id,
        owner: rec.name,
        params: c.params,
      }),
    });

  let action: ReactNode = null;
  if (row.verdict === "unreviewed")
    action = (
      <>
        <BriefKey brief={brief} />
        <KeyButton
          title="Paste the agent's Finding JSON to attach its verdict and summary"
          onClick={onPaste}
        >
          Paste finding
        </KeyButton>
        {row.experiments.length > 0 && (
          <KeyButton
            title="Replay experiments for this series (not suggestions until it is reviewed as nuisance)"
            active={experiments}
            onClick={() => setExperiments(!experiments)}
          >
            Experiments · {row.experiments.length}
          </KeyButton>
        )}
      </>
    );
  else if (row.verdict === "regression")
    action = (
      <Typography variant="body2" color="text.secondary">
        Rule kept: no tuning for a regression.
      </Typography>
    );
  else if (row.verdict === "expected_growth") {
    const a = row.approval;
    action =
      a === null ? (
        <Typography variant="body2" color="text.secondary">
          No opening to approve.
        </Typography>
      ) : a.ok ? (
        <>
          <Typography
            variant="body2"
            sx={{ fontVariantNumeric: "tabular-nums" }}
          >
            Approve growth on <b>{dayLabel(a.day)}</b>: B {perCommit(a.oldB)} →{" "}
            <b>{perCommit(a.B)}</b> · A {perCommit(a.oldA)} →{" "}
            <b>{perCommit(a.A)}</b> h · from {dayLabel(a.effective)} · plateau{" "}
            {rangeText({ from: a.from, to: a.to })}
          </Typography>
          <KeyButton
            title="Add this approval (a what-if): B becomes the pooled value on that day"
            onClick={() =>
              onChange({
                approvals: [
                  ...approvals,
                  { owner: rec.name, group: rec.g.id, day: a.day },
                ],
              })
            }
          >
            Apply approval
          </KeyButton>
        </>
      ) : (
        <Typography variant="body2" color="text.secondary">
          Not yet: {a.reason}
          {a.earliest ? ` · a plateau can start ${dayLabel(a.earliest)}` : ""}
        </Typography>
      );
  }
  const showExperiments =
    row.verdict === "nuisance" || (row.verdict === "unreviewed" && experiments);

  return (
    <Box
      sx={{
        py: 1.25,
        borderTop: `1px solid ${theme.palette.divider}`,
        "&:first-of-type": { borderTop: "none", pt: 0 },
        ...(selected
          ? {
              boxShadow: `inset 3px 0 0 ${theme.palette.primary.main}`,
              pl: 1.25,
            }
          : {}),
        display: "flex",
        flexDirection: "column",
        gap: 0.75,
      }}
    >
      <Box
        sx={{
          display: "flex",
          flexWrap: "wrap",
          alignItems: "center",
          columnGap: 1.5,
          rowGap: 0.5,
        }}
      >
        <Typography variant="body2" sx={{ fontWeight: 600 }}>
          <TextButton label={`Show ${seriesName(rec)}`} onClick={onShow}>
            {seriesName(rec)}
          </TextButton>
        </Typography>
        {row.flagged && (
          <Box
            component="span"
            sx={{
              typography: "caption",
              fontWeight: 600,
              color: colors.surgeText,
            }}
          >
            {repeatName(repeat)}
          </Box>
        )}
        <Typography variant="body2" color="text.secondary">
          {row.summary}
        </Typography>
        <Box
          role="group"
          aria-label="Verdict"
          sx={{ ml: "auto", display: "flex", flexWrap: "wrap", gap: 0.5 }}
        >
          {VERDICT_ORDER.map((v) => (
            <KeyButton
              key={v}
              title={`Review this series as ${VERDICT_LABELS[v].toLowerCase()}`}
              active={row.verdict === v}
              onClick={() => onVerdict(v)}
            >
              {VERDICT_LABELS[v]}
            </KeyButton>
          ))}
        </Box>
      </Box>
      <Box
        sx={{
          display: "flex",
          flexWrap: "wrap",
          alignItems: "center",
          columnGap: 2,
          rowGap: 0.5,
        }}
      >
        <EpisodeStrip R={R} row={row} />
        {line && (
          <Typography
            variant="body2"
            component="div"
            sx={{ color: "text.secondary", fontVariantNumeric: "tabular-nums" }}
          >
            {row.event && <>{dayLabel(row.event.day)} · </>}
            {line.rates} ·{" "}
            {line.top.map((t, k) => (
              <Box key={t.id} component="span">
                {k > 0 && ", "}
                <Box
                  component="code"
                  sx={{
                    fontFamily: MONOSPACE_FONT_FAMILY,
                    fontSize: "0.75rem",
                  }}
                >
                  {t.id}
                </Box>{" "}
                {t.delta}
              </Box>
            ))}{" "}
            · {line.shape}
            {line.calendar && ` · ${line.calendar}`}
          </Typography>
        )}
      </Box>
      {finding && (
        <Typography variant="body2" component="p" sx={{ m: 0 }}>
          <Box component="span" sx={{ color: "text.secondary" }}>
            Finding ({finding.confidence}):{" "}
          </Box>
          {finding.summary}
        </Typography>
      )}
      {action && (
        <Box
          sx={{
            display: "flex",
            flexWrap: "wrap",
            alignItems: "center",
            gap: 0.75,
          }}
        >
          {action}
        </Box>
      )}
      {showExperiments && (
        <Experiments
          rows={row.experiments}
          span={repeat.span}
          canApply={row.verdict === "nuisance"}
          onApply={applyOverride}
        />
      )}
    </Box>
  );
}

function Experiments({
  rows,
  span,
  canApply,
  onApply,
}: {
  rows: readonly ExperimentCells[];
  span: number;
  canApply: boolean;
  onApply: (_c: ExperimentCells) => void;
}) {
  const theme = useTheme();
  if (rows.length === 0)
    return (
      <Typography variant="body2" color="text.secondary">
        No experiment: the settings have nothing stricter to try.
      </Typography>
    );
  const none = canApply && !rows.some((r) => r.suggested);
  return (
    <Box>
      <Box
        component="table"
        aria-label="Experiments"
        sx={{
          borderCollapse: "collapse",
          typography: "body2",
          fontVariantNumeric: "tabular-nums",
          "& th": {
            textAlign: "right",
            fontWeight: 500,
            color: "text.secondary",
            px: 0.75,
            py: 0.375,
            whiteSpace: "nowrap",
            borderBottom: `1px solid ${theme.palette.divider}`,
          },
          "& td": {
            textAlign: "right",
            px: 0.75,
            py: 0.25,
            whiteSpace: "nowrap",
          },
          "& th:first-of-type, & td:first-of-type": {
            textAlign: "left",
            pl: 0,
          },
          "& tr.invalid td": { color: "text.disabled" },
        }}
      >
        <thead>
          <tr>
            <th>Experiment · as a series override</th>
            <th>Issues</th>
            <th>Most in {span} days</th>
            <th>Detection delay</th>
            <th>Guards</th>
            {canApply && <th />}
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.id} className={r.valid ? "" : "invalid"}>
              <td>
                {r.label}
                {r.suggested && <Suggested />}
              </td>
              <td>
                {r.issues[0]} → {r.issues[1]}
              </td>
              <td>
                {r.busiest[0]} → {r.busiest[1]}
              </td>
              <td>{r.delay}</td>
              <td>{r.valid ? "ok" : r.violations}</td>
              {canApply && (
                <Box component="td" sx={{ py: "2px !important" }}>
                  <KeyButton
                    title="Apply as this series' override"
                    active={r.suggested}
                    onClick={() => onApply(r)}
                  >
                    Apply series override
                  </KeyButton>
                </Box>
              )}
            </tr>
          ))}
        </tbody>
      </Box>
      {none && (
        <Typography variant="caption" color="text.secondary">
          No experiment keeps detection and quiets it; if the level shifted and
          stayed, review it as expected growth instead.
        </Typography>
      )}
    </Box>
  );
}

const STRIP_W = 260;
const STRIP_H = 30;

// The series' episodes over the replayed days: ▲ a sustained opening, ◆ a
// surge one (▲ again where a sustained Issue replaced it), the bar while
// it stays open, ◇ a surge breach run that opened nothing.
function EpisodeStrip({ R, row }: { R: RunResult; row: NoiseRow }) {
  const theme = useTheme();
  const colors = ruleColors(theme);
  const i0 = R.ev0;
  const i1 = R.ev1;
  const n = Math.max(1, i1 - i0 + 1);
  const cw = STRIP_W / n;
  const x = (i: number) => (i - i0) * cw;
  const tri = (cx: number, cy: number, s: number) =>
    `M${cx},${cy - s} L${cx + s},${cy + s * 0.8} L${cx - s},${cy + s * 0.8} Z`;
  const dia = (cx: number, cy: number, s: number) =>
    `M${cx},${cy - s} L${cx + s},${cy} L${cx},${cy + s} L${cx - s},${cy} Z`;
  const mid = 11;
  return (
    <Box sx={{ flex: "0 0 auto" }}>
      <svg
        width={STRIP_W}
        height={STRIP_H}
        role="img"
        aria-label={`Episodes ${dayLabel(R.days[i0])} to ${dayLabel(
          R.days[i1]
        )}`}
        style={{ display: "block", overflow: "visible" }}
      >
        {Array.from({ length: n }, (_, k) => {
          const d = dow(R.days[i0 + k]);
          return d === 0 || d === 6 ? (
            <rect
              key={k}
              x={k * cw}
              y={0}
              width={cw}
              height={STRIP_H - 8}
              fill={weekendBandColor(theme)}
            />
          ) : null;
        })}
        <line
          x1={0}
          x2={STRIP_W}
          y1={mid}
          y2={mid}
          stroke={theme.palette.divider}
        />
        {row.episodes.map((e) => {
          const xa = x(e.i) + cw / 2;
          const xb = x(e.end ?? i1 + 1);
          const ink = e.rule === "sustained" ? colors.sustained : colors.surge;
          return (
            <g key={e.i}>
              <title>
                {`${e.rule === "sustained" ? "▲" : "◆"} ${dayLabel(
                  R.days[e.i]
                )}${
                  e.end !== null ? ` → ${dayLabel(R.days[e.end])}` : " → open"
                }`}
              </title>
              <rect
                x={xa}
                y={mid - 2}
                width={Math.max(2, xb - xa)}
                height={4}
                fill={alpha(colors.sustained, 0.35)}
              />
              <path
                d={e.rule === "sustained" ? tri(xa, mid, 5) : dia(xa, mid, 5)}
                fill={ink}
                stroke={theme.palette.background.paper}
                strokeWidth={1}
              />
              {e.handoff !== null && (
                <path
                  d={tri(x(e.handoff) + cw / 2, mid, 3.5)}
                  fill={colors.sustained}
                />
              )}
            </g>
          );
        })}
        {row.runs.map((r) => (
          <g key={`r${r.i0}`}>
            <title>{`◇ ${rangeText({
              from: R.days[r.i0],
              to: R.days[r.i1],
            })}`}</title>
            <path
              d={dia(x(r.i0) + cw / 2, mid + 8, 3)}
              fill="none"
              stroke={colors.surgeEdge}
            />
          </g>
        ))}
      </svg>
      <Box
        sx={{
          width: STRIP_W,
          display: "flex",
          justifyContent: "space-between",
          typography: "caption",
          color: "text.secondary",
          lineHeight: 1.2,
        }}
      >
        <span>{dayLabel(R.days[i0])}</span>
        <span>{dayLabel(R.days[i1])}</span>
      </Box>
    </Box>
  );
}
