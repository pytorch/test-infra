import { Box, LinearProgress, Stack, Typography } from "@mui/material";
import FactPill from "components/tests/FactPill";
import HubTabs from "components/tests/HubTabs";
import LoadError from "components/tests/LoadError";
import PageColumn from "components/tests/PageColumn";
import type { CostTrend } from "lib/api/tests/cost/types";
import type { TrendSplit } from "lib/api/tests/cost/windows";
import {
  advise,
  type ConfirmedEpisode,
  repeat as repeatOf,
} from "lib/tests/cost/backpressure/advisor";
import type { Finding } from "lib/tests/cost/backpressure/brief";
import {
  BOTH_PRIMARY,
  compareSplits,
} from "lib/tests/cost/backpressure/compare";
import {
  defaultSelected,
  prepare,
  withMachines,
} from "lib/tests/cost/backpressure/data";
import { DEFAULT_PARAMS, run } from "lib/tests/cost/backpressure/engine";
import { dayLabel, rangeText } from "lib/tests/cost/backpressure/format";
import type { MachinesInput } from "lib/tests/cost/backpressure/machines";
import {
  overrideKey,
  repeatLine,
  verdictsByKey,
  withVerdict,
} from "lib/tests/cost/backpressure/noise";
import {
  type Approval,
  type Grain,
  GRAINS,
  type Injection,
  type Params,
  type RunResult,
  type SeriesOverride,
} from "lib/tests/cost/backpressure/types";
import {
  type BpQuery,
  type BpQueryPatch,
  DEFAULT_REPEAT,
  type View,
} from "lib/tests/cost/backpressure/urlState";
import {
  changedSettings,
  grainResult,
  groupBaselines,
  historyRows,
  inLongTail,
  openingSplit,
  openPerDay,
  rangePresets,
  resolveSeries,
  sameSet,
  selectedGroups,
  whatIfOf,
} from "lib/tests/cost/backpressure/view";
import { type ReactNode, useEffect, useMemo, useState } from "react";
import AlertHistory from "./AlertHistory";
import BaselineView from "./BaselineView";
import BucketsView from "./BucketsView";
import CompareGrains, { type GrainCell } from "./CompareGrains";
import CompareSplits from "./CompareSplits";
import { RangeLine } from "./DetectorSummary";
import type { WhatChangedContext } from "./IssueDrawer";
import NoiseView from "./NoiseView";
import SeriesCard from "./SeriesCard";
import SettingsRail, { RAIL_WIDTH } from "./SettingsRail";
import SplitKeys from "./SplitKeys";
import TrackRow from "./TrackRow";
import ViewNav, { type ViewNavItem } from "./ViewNav";

// The machines list (GET /api/tests/cost?window=7d), fetched on the first
// machine view and kept for the session.
export interface MachinesState {
  status: "idle" | "loading" | "ready" | "error";
  input: MachinesInput | null;
  error?: unknown;
  retry: () => void;
}

// The other hours split's trend, asked for while the splits are compared.
export interface CompareTrendState {
  trend: CostTrend | undefined;
  loading: boolean;
  error: unknown;
  retry: () => void;
}

export const NO_COMPARE: CompareTrendState = {
  trend: undefined,
  loading: false,
  error: undefined,
  retry: () => {},
};

export interface BackpressureBodyProps {
  repo: string | undefined;
  trend: CostTrend | undefined;
  trendLoading: boolean;
  trendError: unknown;
  onRetryTrend: () => void;
  machines: MachinesState;
  compare: CompareTrendState;
  query: BpQuery;
  onChange: (_patch: BpQueryPatch) => void;
  // Renders the "What changed" section of the Issue preview, for the cause
  // evidence.
  whatChanged?: (_ctx: WhatChangedContext) => ReactNode;
}

const VIEW_ITEMS: readonly ViewNavItem<View>[] = [
  {
    id: "alerts",
    label: "Alerts",
    title: "The rules replayed: alert history and the series",
    hint: "the replay",
  },
  {
    id: "noise",
    label: "Noise",
    title: "Series that fire repeatedly, their evidence and replay experiments",
    hint: "repeat activity",
  },
  {
    id: "buckets",
    label: "Buckets",
    title: "What each capacity bucket holds, by machine, label and owner",
    hint: "what each capacity bucket holds",
  },
  {
    id: "baseline",
    label: "Baseline",
    title: "What freezing the baseline would store (read-only)",
    hint: "what a freeze would store",
  },
];

// A map per hours split, each empty.
const perSplit = <V,>(): Record<TrendSplit, ReadonlyMap<string, V>> => ({
  occupancy: new Map(),
  test_ratio: new Map(),
});

// Out of sight and still read out: the page's own heading under the hub's.
const VISUALLY_HIDDEN = {
  position: "absolute",
  width: "1px",
  height: "1px",
  margin: "-1px",
  padding: 0,
  border: 0,
  overflow: "hidden",
  clip: "rect(0 0 0 0)",
  whiteSpace: "nowrap",
} as const;

// The backpressure simulator: the hub's row with Cost lit and the page as
// its experimental child, one line of facts beside the hours' split (a
// switch asks for the trend again), then the detector settings
// (folded to a rail at the left, opening over the page) beside the
// detector's summary and the views: Alerts (what is tracked, the alert
// history, the splits compared, the series shown and the detector results
// by grain), Buckets and Baseline. Everything is replayed here, in the
// browser, on the trend's push:main runner-hours; nothing is posted.
export default function BackpressureBody({
  repo,
  trend,
  trendLoading,
  trendError,
  onRetryTrend,
  machines,
  compare,
  query,
  onChange,
  whatChanged,
}: BackpressureBodyProps) {
  // The settings, groups and what-ifs by value, so a new URL object with
  // the same choices (a fold opened) replays nothing.
  const pKey = JSON.stringify(query.params);
  const P = useMemo<Params>(() => JSON.parse(pKey), [pKey]);
  const gKey = JSON.stringify(query.groups);
  const wiKey = JSON.stringify(query.injections);
  const injections = useMemo<Injection[]>(() => JSON.parse(wiKey), [wiKey]);
  const okKey = JSON.stringify(query.approvals);
  const approvals = useMemo<Approval[]>(() => JSON.parse(okKey), [okKey]);
  const ovKey = JSON.stringify(query.overrides);
  const overrides = useMemo<SeriesOverride[]>(() => JSON.parse(ovKey), [ovKey]);
  const vdKey = JSON.stringify(query.verdicts);
  const verdicts = useMemo(() => verdictsByKey(JSON.parse(vdKey)), [vdKey]);
  const grain = query.grain;
  const view = query.tab;
  const { count, span } = query.repeat;
  const { provisional, whatIfs, all } = query.noise;

  const base = useMemo(() => (trend ? prepare(trend) : null), [trend]);
  const prep = useMemo(
    () => (base && machines.input ? withMachines(base, machines.input) : base),
    [base, machines.input]
  );
  const machinesReady = machines.status === "ready" && machines.input !== null;
  const machinesPending = grain === "machine" && !machinesReady;
  const selected = useMemo(
    () => (prep ? selectedGroups(prep, grain, JSON.parse(gKey)) : null),
    [prep, grain, gKey]
  );
  const R = useMemo(
    () =>
      prep && selected && !machinesPending
        ? run(prep, P, {
            grain,
            selected,
            injections,
            actions: approvals,
            overrides,
          })
        : null,
    [
      prep,
      P,
      grain,
      selected,
      injections,
      approvals,
      overrides,
      machinesPending,
    ]
  );
  // The replay without the what-ifs and approvals, to tell their events
  // apart (series overrides are settings: kept).
  const observed = useMemo(
    () =>
      prep && selected && R && injections.length + approvals.length > 0
        ? run(prep, P, { grain, selected, overrides })
        : null,
    [prep, P, grain, selected, R, injections, approvals, overrides]
  );
  // The splits compared: the same replay on the other split's trend, while
  // the comparison is open.
  const cmpBase = useMemo(() => {
    if (!query.compare || compare.trend === undefined || base === null)
      return null;
    const other = prepare(compare.trend);
    return other.split !== base.split ? other : null;
  }, [query.compare, compare.trend, base]);
  const cmpPrep = useMemo(
    () =>
      cmpBase && machines.input
        ? withMachines(cmpBase, machines.input)
        : cmpBase,
    [cmpBase, machines.input]
  );
  const cmpR = useMemo(
    () =>
      cmpPrep && !machinesPending
        ? run(cmpPrep, P, {
            grain,
            selected: selectedGroups(cmpPrep, grain, JSON.parse(gKey)),
            injections,
            actions: approvals,
            overrides,
          })
        : null,
    [cmpPrep, machinesPending, P, grain, gKey, injections, approvals, overrides]
  );
  // Both must agree: occupancy's replay, opening only where the test-time
  // share qualifies too, with the same settings, groups, what-ifs and
  // approvals (whichever split is shown).
  const bothR = useMemo(() => {
    if (!prep || !cmpPrep || machinesPending) return null;
    const [primary, pair] =
      prep.split === BOTH_PRIMARY ? [prep, cmpPrep] : [cmpPrep, prep];
    return run(primary, P, {
      grain,
      selected: selectedGroups(primary, grain, JSON.parse(gKey)),
      injections,
      actions: approvals,
      overrides,
      pair,
    });
  }, [
    prep,
    cmpPrep,
    machinesPending,
    P,
    grain,
    gKey,
    injections,
    approvals,
    overrides,
  ]);
  const comparison = useMemo(
    () =>
      prep &&
      cmpPrep &&
      R &&
      cmpR &&
      R.insufficient === null &&
      cmpR.insufficient === null
        ? compareSplits(
            {
              [prep.split]: R,
              [cmpPrep.split]: cmpR,
            } as Record<TrendSplit, RunResult>,
            bothR?.insufficient === null ? bothR : null
          )
        : null,
    [prep, cmpPrep, R, cmpR, bothR]
  );
  // Repeat activity on the Noise view's days (settled observed by
  // default): which series fire twice a week, for the views' badge and
  // the series' line. Cheap: one replay, no candidates.
  const scopeOpts = useMemo(
    () => ({
      grain,
      selected: selected ?? undefined,
      overrides,
      actions: approvals,
      injections,
      whatIfs,
      synthetic: whatIfs,
      provisional,
      count,
      span,
    }),
    [
      grain,
      selected,
      overrides,
      approvals,
      injections,
      whatIfs,
      provisional,
      count,
      span,
    ]
  );
  const light = useMemo(
    () =>
      prep && selected && !machinesPending
        ? advise(prep, P, { ...scopeOpts, fleet: false, candidates: false })
        : null,
    [prep, P, selected, machinesPending, scopeOpts]
  );
  // Findings pasted (in memory) and the episodes a regression or expected
  // growth verdict confirmed when it was given (kept as reference
  // episodes whatever the settings do next), per hours split: neither
  // carries into the other split's replay.
  const split = prep?.split ?? query.split;
  const [findingsBy, setFindingsBy] = useState(() => perSplit<Finding>());
  const [confirmedBy, setConfirmedBy] = useState(() =>
    perSplit<ConfirmedEpisode[]>()
  );
  const findings = findingsBy[split];
  const confirmed = confirmedBy[split];
  const setFindings = (next: ReadonlyMap<string, Finding>) =>
    setFindingsBy((by) => ({ ...by, [split]: next }));
  const setConfirmed = (next: ReadonlyMap<string, ConfirmedEpisode[]>) =>
    setConfirmedBy((by) => ({ ...by, [split]: next }));
  const confirmFrom = (key: string): ConfirmedEpisode[] => {
    const s = light?.R.series.find((x) => x.key === key);
    return s
      ? repeatOf(s, { provisional, synthetic: whatIfs }).episodes.map((e) => ({
          key,
          rule: e.rule,
          day: e.day0,
        }))
      : [];
  };
  // A verdict read from the URL confirms the episodes of the replay then.
  useEffect(() => {
    if (!light) return;
    const missing = [...verdicts].filter(
      ([key, v]) =>
        (v === "regression" || v === "expected_growth") && !confirmed.has(key)
    );
    if (missing.length === 0) return;
    const next = new Map(confirmed);
    for (const [key] of missing) next.set(key, confirmFrom(key));
    setConfirmed(next);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [light, verdicts]);
  const confirmedList = useMemo(
    () =>
      [...confirmed]
        .filter(([key]) => {
          const v = verdicts.get(key);
          return v === "regression" || v === "expected_growth";
        })
        .flatMap(([, list]) => list),
    [confirmed, verdicts]
  );
  const whatIf = useMemo(() => whatIfOf(observed), [observed]);
  const splits = useMemo(
    () =>
      R
        ? {
            sustained: openingSplit(R, "sustained", whatIf),
            surge: openingSplit(R, "surge", whatIf),
          }
        : null,
    [R, whatIf]
  );
  const history = useMemo(
    () =>
      R
        ? historyRows(R, query.rule, {
            tail: query.tail,
            individuals: query.individuals,
          })
        : null,
    [R, query.rule, query.tail, query.individuals]
  );
  // The band's chips and the strip's daily counts follow the long-tail
  // filter (visibility only).
  const eligible = useMemo(
    () =>
      R
        ? historyRows(R, query.rule, {
            tail: query.tail,
            individuals: false,
          }).rows
        : [],
    [R, query.rule, query.tail]
  );
  const perDay = useMemo(
    () =>
      R
        ? openPerDay(R, query.rule, (rec) => query.tail || !inLongTail(R, rec))
        : [],
    [R, query.rule, query.tail]
  );
  const baselines = useMemo(
    () => (prep ? groupBaselines(prep, P) : new Map<string, number>()),
    [prep, P]
  );
  const grainRows = useMemo(() => {
    if (!query.grains || !prep) return null;
    const out = {} as Record<Grain, GrainCell>;
    for (const g of GRAINS)
      out[g] =
        g === "machine" && !machinesReady
          ? machines.status === "error"
            ? "error"
            : "loading"
          : grainResult(
              run(prep, P, {
                grain: g,
                selected: defaultSelected(prep, g),
                injections,
                overrides,
              })
            );
    return out;
  }, [
    query.grains,
    prep,
    P,
    injections,
    overrides,
    machinesReady,
    machines.status,
  ]);
  const rec = prep && R ? resolveSeries(prep, R, query.series) : null;
  // The Noise view's advice: experiments for the series that fire
  // repeatedly, those reviewed or overridden, and the one shown.
  const recKey = rec?.key ?? null;
  const keep = useMemo(() => {
    const k = new Set<string>(verdicts.keys());
    for (const o of overrides) if (o.grain === grain) k.add(overrideKey(o));
    if (recKey) k.add(recKey);
    return k;
  }, [verdicts, overrides, grain, recKey]);
  const advice = useMemo(
    () =>
      view === "noise" && prep && selected && !machinesPending && light
        ? advise(prep, P, {
            ...scopeOpts,
            verdicts,
            confirmed: confirmedList,
            keep,
            all,
            candidates: all ? new Set([...light.flagged, ...keep]) : true,
          })
        : null,
    [
      view,
      prep,
      P,
      selected,
      machinesPending,
      light,
      scopeOpts,
      verdicts,
      confirmedList,
      keep,
      all,
    ]
  );
  const flagged = light?.flagged.length ?? 0;
  const seriesRepeat =
    rec && light
      ? repeatLine(
          repeatOf(rec, { provisional, synthetic: whatIfs, count, span })
        )
      : null;
  const onVerdict = (
    key: string,
    verdict: Parameters<typeof withVerdict>[3]
  ) => {
    const s = R?.series.find((x) => x.key === key);
    if (!s) return;
    if (
      (verdict === "regression" || verdict === "expected_growth") &&
      !confirmed.has(key)
    )
      setConfirmed(new Map(confirmed).set(key, confirmFrom(key)));
    onChange({
      verdicts: withVerdict(query.verdicts, s.name, s.g.id, verdict),
    });
  };
  // Windows outside the data replay nothing: the track row says why.
  const insufficient = R !== null && R.insufficient !== null;

  const groupsChanged =
    grain !== "capacity" ||
    (prep !== null &&
      selected !== null &&
      !sameSet(selected, defaultSelected(prep, grain)));
  const changed =
    changedSettings(P).length > 0 ||
    groupsChanged ||
    injections.length + approvals.length + overrides.length > 0 ||
    count !== DEFAULT_REPEAT.count ||
    span !== DEFAULT_REPEAT.span;
  const lastWhole = prep?.lastWhole ?? null;
  const evaluate =
    prep && lastWhole ? { from: P.ev0, to: P.ev1 ?? lastWhole } : null;

  const facts = prep
    ? [
        prep.firstDay && prep.lastWhole
          ? `Data ${rangeText({ from: prep.firstDay, to: prep.lastWhole })}`
          : "No whole days yet",
        ...prep.filling.map((d) => `${dayLabel(d)} filling, excluded`),
        prep.lastWhole !== null && prep.provisionalFrom <= prep.lastWhole
          ? `provisional from ${dayLabel(prep.provisionalFrom)}`
          : "every day settled",
      ]
    : [];
  const caption = (parts: string[]) => (
    <Typography
      variant="caption"
      component="p"
      sx={{ m: 0, color: "text.secondary", lineHeight: 1.4 }}
    >
      {parts.map((p, i) => (
        <Box component="span" key={p} sx={{ whiteSpace: "nowrap" }}>
          {i > 0 && " · "}
          {p}
        </Box>
      ))}
    </Typography>
  );

  return (
    <PageColumn>
      <HubTabs repo={repo} current="cost">
        <FactPill
          tone="caution"
          label="Backpressure"
          title="A simulation of the backpressure rules: nothing is posted"
        >
          Experimental · simulation
        </FactPill>
      </HubTabs>
      <Box
        sx={{
          display: "flex",
          flexWrap: "wrap",
          alignItems: "center",
          columnGap: 2,
          rowGap: 0.5,
        }}
      >
        <Box component="h2" sx={VISUALLY_HIDDEN}>
          Backpressure simulator
        </Box>
        {caption([...facts, "Simulation: nothing is posted."])}
        <Box sx={{ ml: "auto" }}>
          <SplitKeys
            split={query.split}
            onSplit={(split) => onChange({ split })}
          />
        </Box>
      </Box>
      {trendError !== undefined && (
        <LoadError what="the trend" error={trendError} onRetry={onRetryTrend} />
      )}
      {machines.status === "error" &&
        grain === "machine" &&
        view === "alerts" && (
          <LoadError
            what="the machines"
            error={machines.error}
            onRetry={machines.retry}
          />
        )}
      <Box
        sx={{
          position: "relative",
          display: "grid",
          // The open panel lies over the page, never narrowing the plot.
          gridTemplateColumns: `${RAIL_WIDTH}px minmax(0, 1fr)`,
          columnGap: 2,
          alignItems: "start",
        }}
      >
        <SettingsRail
          open={query.settings}
          onOpenChange={(settings) => onChange({ settings })}
          params={P}
          onParams={(params) => onChange({ params })}
          days={prep?.days ?? []}
          lastWhole={lastWhole}
          presets={prep ? rangePresets(prep, P) : null}
          onRange={(range) => onChange({ params: range })}
          repeat={query.repeat}
          onRepeat={(repeat) => onChange({ repeat })}
        />
        <Stack spacing={2} sx={{ gridColumn: 2, gridRow: 1, minWidth: 0 }}>
          <ViewNav
            items={VIEW_ITEMS.map((it) =>
              it.id === "noise" ? { ...it, badge: flagged } : it
            )}
            value={view}
            onChange={(tab) => onChange({ tab })}
            end={
              <RangeLine
                params={P}
                evaluate={evaluate}
                changed={changed}
                onReset={() =>
                  onChange({
                    params: { ...DEFAULT_PARAMS },
                    grain: "capacity",
                    groups: null,
                    injections: [],
                    approvals: [],
                    overrides: [],
                    repeat: DEFAULT_REPEAT,
                  })
                }
              />
            }
          />
          {prep === null ? (
            trendError === undefined && (
              <Box>
                <LinearProgress sx={{ height: 2 }} />
                <Typography
                  variant="body2"
                  color="text.secondary"
                  sx={{ mt: 1 }}
                >
                  Loading the cost trend…
                </Typography>
              </Box>
            )
          ) : view === "buckets" ? (
            <BucketsView
              prep={prep}
              params={P}
              tree={query.tree}
              treeWindow={query.treeWindow}
              machines={machines}
              onChange={onChange}
            />
          ) : view === "baseline" ? (
            <BaselineView prep={prep} params={P} overrides={overrides} />
          ) : view === "noise" ? (
            <NoiseView
              prep={prep}
              advice={advice}
              loading={trendLoading || machinesPending}
              params={P}
              repeat={query.repeat}
              scope={query.noise}
              hasWhatIfs={injections.length + approvals.length > 0}
              overrides={overrides}
              approvals={approvals}
              injections={injections}
              selectedKey={recKey}
              findings={findings}
              onFinding={(key, finding) => {
                setFindings(new Map(findings).set(key, finding));
                if (finding.verdict !== "unknown")
                  onVerdict(key, finding.verdict);
              }}
              onVerdict={onVerdict}
              onShow={(series) => onChange({ series, tab: "alerts" })}
              onChange={onChange}
            />
          ) : (
            <>
              <TrackRow
                prep={prep}
                grain={grain}
                selected={selected ?? new Set()}
                onGrain={(g) =>
                  onChange({ grain: g, groups: null, breakdown: "none" })
                }
                onGroups={(ids) =>
                  onChange({
                    groups:
                      ids === null ||
                      sameSet(new Set(ids), defaultSelected(prep, grain))
                        ? null
                        : ids,
                  })
                }
                rule={query.rule}
                onRule={(rule) => onChange({ rule })}
                baselines={baselines}
                machinesPending={machinesPending && machines.status !== "error"}
                R={R}
              />
              {!insufficient && (
                <AlertHistory
                  open={query.history}
                  onOpenChange={(history) => onChange({ history })}
                  R={R}
                  loading={trendLoading || machinesPending}
                  rule={query.rule}
                  history={history}
                  eligible={eligible}
                  splits={splits}
                  perDay={perDay}
                  selectedKey={rec?.key ?? null}
                  onSelect={(series) => onChange({ series })}
                  tail={query.tail}
                  onTail={(tail) => onChange({ tail })}
                  individuals={query.individuals}
                  onIndividuals={(individuals) => onChange({ individuals })}
                  cutoff={P.cut}
                  baseline={{ from: P.bw0, to: P.bw1 }}
                  provisionalFrom={prep.provisionalFrom}
                  whatIf={whatIf}
                />
              )}
              {!insufficient && (
                <CompareSplits
                  open={query.compare}
                  onOpenChange={(open) => onChange({ compare: open })}
                  shown={split}
                  comparison={comparison}
                  loading={
                    compare.loading ||
                    trendLoading ||
                    machinesPending ||
                    (R !== null && cmpR === null)
                  }
                  error={compare.error}
                  onRetry={compare.retry}
                  insufficient={cmpR?.insufficient ?? null}
                  range={R ? { from: R.days[R.ev0], to: R.days[R.ev1] } : null}
                  selectedKey={rec?.key ?? null}
                  onSelect={(series) => onChange({ series })}
                />
              )}
              {!insufficient && (
                <SeriesCard
                  prep={prep}
                  R={R}
                  rec={rec}
                  rule={query.rule}
                  pending={machinesPending && machines.status !== "error"}
                  whatIf={whatIf}
                  injections={injections}
                  approvals={approvals}
                  overrides={overrides}
                  repeatLine={seriesRepeat}
                  onNoise={() => onChange({ tab: "noise" })}
                  breakdown={query.breakdown}
                  machines={machines}
                  onSeries={(series) => onChange({ series })}
                  onBreakdown={(breakdown) => onChange({ breakdown })}
                  onPatch={onChange}
                  whatChanged={whatChanged}
                />
              )}
              <CompareGrains
                open={query.grains}
                onOpenChange={(grains) => onChange({ grains })}
                rows={grainRows}
                current={grain}
                onRetryMachines={machines.retry}
              />
            </>
          )}
        </Stack>
      </Box>
    </PageColumn>
  );
}
