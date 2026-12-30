import { Box, Skeleton, Stack, Typography } from "@mui/material";
import CostFrame from "components/tests/cost/CostFrame";
import BucketKeys from "components/tests/cost/growth/BucketKeys";
import GrowthChart from "components/tests/cost/growth/GrowthChart";
import GrowthControls from "components/tests/cost/growth/GrowthControls";
import GrowthDaily from "components/tests/cost/growth/GrowthDaily";
import GrowthReadout from "components/tests/cost/growth/GrowthReadout";
import {
  type Day,
  type DayRange,
  todayUtc,
} from "lib/api/tests/cost/contracts";
import type { CostTrend } from "lib/api/tests/cost/types";
import type { CapacityBucket } from "lib/tests/cost/capacity";
import {
  baselineBounds,
  boundRange,
  defaultBaseline,
  defaultOwner,
  growthCalendar,
  growthOwners,
  type GrowthRange,
  ownerChoices,
  ownerGrowth,
  ownerHours,
  resolveBaseline,
  resolveOwner,
  shownDays,
} from "lib/tests/cost/growth";
import {
  type GrowthDefaults,
  type GrowthQuery,
  type GrowthQueryPatch,
  sameGrowthQuery,
  toggleBucket,
} from "lib/tests/cost/growthUrl";
import { ownerName } from "lib/tests/cost/growthView";
import { useEffect, useMemo, useRef, useState } from "react";

// The HTML inert attribute: out of the tab order, taking no input. React 18
// knows no inert prop; a string passes through as the attribute.
const INERT = { inert: "" } as const;

const DESCRIPTION =
  "Hours per main-push commit by capacity bucket, averaged over the window, against a baseline. A bucket would open an Issue above its open line.";

// The panel's scope, on the band as Trends' "· all workflows" is, the
// trigger a step heavier.
const NOTE = (
  <>
    ·{" "}
    <Box component="span" sx={{ fontWeight: 500, color: "text.primary" }}>
      push:main
    </Box>{" "}
    runner-hours per commit
  </>
);

export interface GrowthPanelProps {
  // The trend (rollup=day, every workflow) the results are drawn from;
  // undefined until one arrives.
  answer: CostTrend | undefined;
  // The choices answer was asked for, when it is a kept one while the
  // request for the URL's settles or after it failed: unless they are the
  // URL's, the results are drawn with them, dimmed, never with the URL's
  // over days the answer may lack.
  answerQuery?: GrowthQuery;
  loading: boolean;
  query: GrowthQuery;
  onChange: (
    _patch: GrowthQueryPatch,
    _options: { defaults: GrowthDefaults; push?: boolean }
  ) => void;
  // The baseline editor opened or closed: its Year to date value needs the
  // days since January 1.
  onEditing?: (_open: boolean) => void;
}

// The Growth tab's one panel, its scope on the band (NOTE), from one trend
// answer and the URL's choices: the controls, the legend (the bucket chips
// and the marks' key), the chart with its "exceeds projected growth" strip
// over the days shown, the readout with its typed baselines and the daily
// table. growth.ts does the math; the owner and the baseline default from
// the answer and the days shown. A drag of the baseline on the chart and
// the X slider are shown as they move and written to the URL when let go,
// which then holds them; the daily table keeps the committed ones. The
// controls follow the URL; while a kept answer is drawn for older choices
// (answerQuery), the results below them are that answer's, dimmed and
// inert: an open editor closes, a drag is dropped and none of their
// callbacks writes.
export default function GrowthPanel({
  answer,
  answerQuery,
  loading,
  query,
  onChange,
  onEditing,
}: GrowthPanelProps) {
  // The choices the results are drawn with.
  const drawnWith = answerQuery ?? query;
  const stale =
    answerQuery !== undefined && !sameGrowthQuery(answerQuery, query);
  const calendar = useMemo(
    () => (answer === undefined ? null : growthCalendar(answer)),
    [answer]
  );
  const owners = useMemo(
    () =>
      answer === undefined || calendar === null
        ? []
        : growthOwners(answer, calendar),
    [answer, calendar]
  );
  const picked = resolveOwner(query.owner, owners);
  const choices = useMemo(() => ownerChoices(owners, picked), [owners, picked]);
  const owner = resolveOwner(drawnWith.owner, owners);
  // The URL's owner without hours in these days: nothing is computed.
  const missing = owner !== null && !owners.some((o) => o.owner === owner);
  const shown = useMemo(
    () => (calendar === null ? null : shownDays(calendar, drawnWith.range)),
    [calendar, drawnWith.range]
  );
  // The default baseline of the URL's Show, which the controls and every
  // write follow (none while a kept answer lacks its days: a day typed
  // then would pair with a default the URL's answer may not keep), and of
  // the days a kept answer is drawn over; and the days a baseline may
  // take, today's before an answer is in.
  const fallback = useMemo(() => {
    if (calendar === null) return null;
    const want = shownDays(calendar, query.range).range;
    return stale && calendar.start > want.from
      ? null
      : defaultBaseline(calendar, want);
  }, [calendar, query.range, stale]);
  const keptFallback = useMemo(
    () =>
      calendar === null || shown === null
        ? null
        : defaultBaseline(calendar, shown.range),
    [calendar, shown]
  );
  const bounds = useMemo(
    () => baselineBounds(calendar?.end ?? todayUtc()),
    [calendar]
  );
  const defaults: GrowthDefaults = useMemo(
    () => ({ owner: defaultOwner(owners), baseline: fallback, bounds }),
    [owners, fallback, bounds]
  );
  const asked = useMemo(
    () => resolveBaseline({ from: query.from, to: query.to }, fallback, bounds),
    [query.from, query.to, fallback, bounds]
  );
  const askedKey = asked === null ? "" : `${asked.from}..${asked.to}`;

  // What a gesture shows before the URL holds it; a new URL value ends it.
  // The drag's range is in a ref too: its release reads the last move even
  // when both come in one batch (TrendsPanel's liveRef).
  const [liveBaseline, setLiveBaseline] = useState<DayRange | null>(null);
  const liveRef = useRef<DayRange | null>(null);
  useEffect(() => setLiveBaseline(null), [askedKey]);
  useEffect(() => {
    if (!stale) return;
    liveRef.current = null;
    setLiveBaseline(null);
  }, [stale]);
  const [liveGrowth, setLiveGrowth] = useState<number | null>(null);
  useEffect(() => setLiveGrowth(null), [query.growth]);
  const baseline = liveBaseline ?? asked;
  const growthPct = liveGrowth ?? query.growth;
  // The committed baseline and X (the URL's, or the kept answer's), and
  // what is drawn: a gesture's while one moves.
  const kept = useMemo(
    () =>
      resolveBaseline(
        { from: drawnWith.from, to: drawnWith.to },
        keptFallback,
        bounds
      ),
    [drawnWith.from, drawnWith.to, keptFallback, bounds]
  );
  const settledBaseline = stale ? kept : asked;
  const settledPct = stale ? drawnWith.growth : query.growth;
  const drawnBaseline = stale ? settledBaseline : baseline;
  const drawnPct = stale ? settledPct : growthPct;

  const hours = useMemo(
    () =>
      answer === undefined || calendar === null || owner === null || missing
        ? null
        : ownerHours(answer, calendar, owner),
    [answer, calendar, owner, missing]
  );
  const settled = useMemo(
    () =>
      hours === null || shown === null
        ? null
        : ownerGrowth(hours, {
            window: drawnWith.window,
            baseline: settledBaseline,
            growthPct: settledPct,
            shown: shown.range,
            entered: drawnWith.baselines,
          }),
    [
      hours,
      settledBaseline,
      drawnWith.window,
      settledPct,
      shown,
      drawnWith.baselines,
    ]
  );
  const moving = drawnBaseline !== settledBaseline || drawnPct !== settledPct;
  const growth = useMemo(
    () =>
      !moving || hours === null || shown === null
        ? settled
        : ownerGrowth(hours, {
            window: drawnWith.window,
            baseline: drawnBaseline,
            growthPct: drawnPct,
            shown: shown.range,
            entered: drawnWith.baselines,
          }),
    [
      moving,
      settled,
      hours,
      drawnBaseline,
      drawnWith.window,
      drawnPct,
      shown,
      drawnWith.baselines,
    ]
  );
  const drawn = useMemo(
    () => growth?.filter((g) => drawnWith.buckets.includes(g.bucket)) ?? [],
    [growth, drawnWith.buckets]
  );
  const settledDrawn = useMemo(
    () => settled?.filter((g) => drawnWith.buckets.includes(g.bucket)) ?? [],
    [settled, drawnWith.buckets]
  );

  const write = (patch: GrowthQueryPatch, push = false) =>
    onChange(patch, { defaults, push });
  const setBaseline = (range: DayRange | null) =>
    write(
      range === null
        ? { from: null, to: null }
        : range.from <= range.to
        ? { from: range.from, to: range.to }
        : { from: range.to, to: range.from }
    );
  // A day typed for one end: that end alone is written, so the writer
  // lays it over a write still in flight, and growthUrlParams orders and
  // bounds the two. Nothing is written when the range would stay as it is:
  // a day put back, or one bounded to the day there.
  const setBaselineDay = (side: "from" | "to", day: Day) => {
    if (asked === null) return;
    const next = boundRange({ ...asked, [side]: day }, bounds);
    if (next === null || `${next.from}..${next.to}` === askedKey) return;
    write({ [side]: day });
  };
  const moveBaseline = (range: DayRange) => {
    liveRef.current = range;
    setLiveBaseline(range);
  };
  const endBaselineDrag = (keep: boolean) => {
    const range = liveRef.current;
    liveRef.current = null;
    if (!keep || range === null || `${range.from}..${range.to}` === askedKey) {
      setLiveBaseline(null);
      return;
    }
    setBaseline(range);
  };
  const keepGrowth = (pct: number) => {
    if (pct === query.growth) setLiveGrowth(null);
    else write({ growth: pct });
  };
  // The results' callbacks: none acts on a kept answer's (stale) results.
  const current =
    <A extends unknown[]>(act: (..._args: A) => void) =>
    (...args: A) => {
      if (!stale) act(...args);
    };

  return (
    <CostFrame
      title="Growth"
      description={DESCRIPTION}
      note={NOTE}
      loading={loading}
    >
      <Stack spacing={1.75}>
        <GrowthControls
          owners={choices}
          owner={picked}
          onOwner={(next) => write({ owner: next }, true)}
          window={query.window}
          onWindow={(next) => write({ window: next })}
          bounds={bounds}
          baseline={baseline}
          defaultBaseline={fallback}
          pinned={query.from !== null || query.to !== null}
          onBaseline={setBaseline}
          onBaselineDay={setBaselineDay}
          growthPct={growthPct}
          onGrowthMove={setLiveGrowth}
          onGrowth={keepGrowth}
          range={query.range}
          onRange={(next) => write({ range: next })}
        />
        <BucketKeys
          buckets={query.buckets}
          onToggle={(b) => {
            const next = toggleBucket(query.buckets, b);
            if (next.join() !== query.buckets.join()) write({ buckets: next });
          }}
          hours={hours}
          window={drawnWith.window}
        />
        {calendar === null ||
        shown === null ||
        hours === null ||
        growth === null ? (
          answer === undefined ? (
            <Skeleton variant="rectangular" height={420} />
          ) : (
            <Typography variant="body2" color="text.secondary" sx={{ py: 4 }}>
              {missing
                ? `No push:main hours for ${ownerName(owner)} in these days.`
                : "No push:main runner-hours in this answer."}
            </Typography>
          )
        ) : (
          <Box
            aria-busy={stale}
            {...(stale ? INERT : undefined)}
            sx={{
              opacity: stale ? 0.5 : 1,
              pointerEvents: stale ? "none" : undefined,
            }}
          >
            <GrowthChart
              calendar={calendar}
              shown={shown}
              growth={drawn}
              window={drawnWith.window}
              growthPct={drawnPct}
              baseline={drawnBaseline}
              stale={stale}
              onBaselineDrag={current(moveBaseline)}
              onBaselineEnd={current(endBaselineDrag)}
              onBaseline={current(setBaseline)}
              onWiden={current((range: GrowthRange) => write({ range }))}
            />
            <GrowthReadout
              // An open editor closes, its draft dropped, with a new owner
              // or split, though Back or Forward finds its answer cached.
              key={`${hours.owner}:${query.attribution}`}
              days={calendar.days}
              growth={growth}
              buckets={drawnWith.buckets}
              window={drawnWith.window}
              growthPct={drawnPct}
              baseline={drawnBaseline}
              hours={hours}
              stale={stale}
              onEnter={current((bucket: CapacityBucket, v: number) =>
                write({ baselines: { ...query.baselines, [bucket]: v } })
              )}
              onReset={current((bucket: CapacityBucket) => {
                const rest = { ...query.baselines };
                delete rest[bucket];
                write({ baselines: rest });
              })}
              onEditing={onEditing}
            />
            <Box sx={{ mt: 1.5 }}>
              <GrowthDaily
                calendar={calendar}
                growth={settledDrawn}
                first={shown.offset}
                window={drawnWith.window}
                growthPct={settledPct}
                baseline={settledBaseline}
              />
            </Box>
          </Box>
        )}
      </Stack>
    </CostFrame>
  );
}
