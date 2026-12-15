import {
  commitFates,
  commitRed,
  disabledTests,
  DisabledTests,
  DisabledTestsRow,
  disabledTestsStart,
  FATES,
  forceMerges,
  landingTime,
  LandingTimeRow,
  mainPushes,
  mergeRetry,
  newestDisabledCount,
  newestDisabledWindow,
  RateSeries,
  strictLag,
  StrictLagRow,
} from "lib/ciMetrics/data";
import {
  durationFigure,
  durationText,
  figureParts,
  int,
  momentText,
  valueText,
} from "lib/ciMetrics/format";
import {
  FRESHNESS,
  metricBounds,
  MetricDef,
  METRICS,
} from "lib/ciMetrics/metrics";
import { DAY, MetricsRange, queryTime } from "lib/ciMetrics/range";
import {
  Level,
  levelAt,
  PlotScale,
  scaleOf,
  Series,
} from "lib/ciMetrics/scale";
import { useMemo, useState } from "react";
import { axisFromZero, axisOf } from "../chart";
import s from "../ciMetrics.module.css";
import { Card, Figure, Part, Section } from "../frame";
import { useStillPointer } from "../hover";
import {
  CountChart,
  LineChart,
  StackChart,
  Unit,
  ZonedCard,
} from "../MetricChart";
import {
  bucketParams,
  Selection,
  seriesParams,
  settled,
  useNowQuery,
  useRangeQuery,
} from "../useMetricsQuery";

// Workflows that block viable/strict (used by "% commits red").
const BLOCKING_WORKFLOWS = [
  "lint",
  "pull",
  "trunk",
  "linux-aarch64",
  "docs-build",
];
const MAIN = { head: "refs/heads/main", owner: "pytorch", repo: "pytorch" };
const DOCS_JOBS = [
  "docs push / build-docs-python-true",
  "docs push / build-docs-cpp-true",
];

/* ── Commits red on main ── */

const FATE_WORDS = {
  green: ["Green", "every job passed"],
  flaky: ["Flaky", "failed, then passed on a rerun"],
  red: ["Red", "failed every attempt"],
  pending: ["Pending", "still running"],
} as const;

function CommitsChartPart({ sel }: { sel: Selection }) {
  const [unit, setUnit] = useState<Unit>("count");
  const { shaped, ...status } = useRangeQuery(
    sel,
    "master_commit_red_historical",
    seriesParams(sel.range),
    commitFates
  );
  const def = METRICS.commits_chart;
  const range = shaped?.range ?? sel.range;
  const fates = shaped?.view;
  return (
    <Part cols={6} rows={1}>
      <Card
        title={`${def.title}, by ${range.word}`}
        tip={def.tip}
        caption="Based on workflows which block viable/strict upgrade"
        figure={
          fates && <Figure parts={figureParts(fates.total.all, "count")} />
        }
        status={status}
      >
        {fates && (
          <StackChart
            range={range}
            plotId="commits_chart"
            parts={FATES.map((fate) => ({
              swatch: s[fate],
              label: FATE_WORDS[fate][0],
              title: FATE_WORDS[fate][1],
              total: fates.total[fate],
              series: fates.series[fate],
              optional: fate === "pending",
            }))}
            what="Commits"
            unit={unit}
            onUnit={setUnit}
            fills
            shareChip={(i, total) =>
              `${((100 * fates.series.red[i]) / total).toFixed(0)}% red`
            }
          />
        )}
      </Card>
    </Part>
  );
}

/* ── # commits, # reverts ── */

// Shared by # commits, # reverts, and Last main push.
const useMainPushes = (sel: Selection) =>
  useRangeQuery(
    sel,
    "main_pushes_historical",
    seriesParams(sel.range),
    mainPushes
  );

function PushCountPart({
  sel,
  id,
}: {
  sel: Selection;
  id: "commits" | "reverts";
}) {
  const { shaped, ...status } = useMainPushes(sel);
  const def: MetricDef = METRICS[id];
  const pushes = shaped?.view;
  const total = pushes
    ? id === "commits"
      ? pushes.totalCommits
      : pushes.totalReverts
    : null;
  // Limit applies to the range total figure, not individual columns.
  const { limit, warn } = metricBounds(
    id,
    shaped?.range ?? sel.range,
    sel.stat
  );
  return (
    <Part cols={3} rows={1}>
      <Card
        title={def.title}
        tip={def.tip}
        caption={
          pushes &&
          (id === "commits"
            ? `in ${int(pushes.totalPushes)} pushes`
            : "on main · limit 10 a week")
        }
        figure={<Figure parts={figureParts(total, "count")} />}
        level={levelAt(total, limit, warn)}
        status={status}
      >
        {shaped && (
          <CountChart
            id={id}
            range={shaped.range}
            values={
              id === "commits" ? shaped.view.commits : shaped.view.reverts
            }
          />
        )}
      </Card>
    </Part>
  );
}

/* ── A rate or a time with a limit ── */

const shareOf = (rate: RateSeries | null | undefined, noun: string) =>
  rate && `${int(rate.hits)} of ${int(rate.of)} ${noun}`;

function CommitRedPart({ sel, id }: { sel: Selection; id: "red" | "flaky" }) {
  const { shaped, ...status } = useRangeQuery(
    sel,
    "master_commit_red_avg_historical",
    { ...seriesParams(sel.range), workflowNames: BLOCKING_WORKFLOWS },
    commitRed
  );
  const rate = shaped?.view[id];
  return (
    <ZonedCard
      id={id}
      sel={sel}
      range={shaped?.range}
      series={rate}
      caption={shareOf(rate, "commits")}
      status={status}
    />
  );
}

function LandingPart({ sel }: { sel: Selection }) {
  const { shaped, ...status } = useRangeQuery(
    sel,
    "pr_landing_time_historical",
    bucketParams(sel.range),
    (rows: LandingTimeRow[], range) => landingTime(rows, range, sel.stat),
    [sel.stat]
  );
  return (
    <ZonedCard
      id="landing"
      sel={sel}
      range={shaped?.range}
      series={shaped?.view}
      caption={shaped && `of ${int(shaped.view.of)} merges`}
      status={status}
    />
  );
}

function ForceMergePart({
  sel,
  id,
}: {
  sel: Selection;
  id: "fm_fail" | "fm_imp";
}) {
  const { shaped, ...status } = useRangeQuery(
    sel,
    "force_merge_stats_historical",
    seriesParams(sel.range),
    forceMerges
  );
  const rate = shaped?.view[id === "fm_fail" ? "failures" : "impatience"];
  return (
    <ZonedCard
      id={id}
      sel={sel}
      range={shaped?.range}
      series={rate}
      caption={shareOf(rate, "merges")}
      status={status}
    />
  );
}

function RetryPart({ sel }: { sel: Selection }) {
  const { shaped, ...status } = useRangeQuery(
    sel,
    "merge_retry_rate_historical",
    seriesParams(sel.range),
    mergeRetry
  );
  return (
    <ZonedCard
      id="retry"
      sel={sel}
      range={shaped?.range}
      series={shaped?.view}
      caption={shareOf(shaped?.view, "merges")}
      status={status}
    />
  );
}

/* ── viable/strict lag: the lag now, the Percentile of each bucket ── */

function LagPart({ sel }: { sel: Selection }) {
  const now = useNowQuery<{ strict_lag_sec: number }>("strict_lag_sec", MAIN);
  const { shaped, ...history } = useRangeQuery(
    sel,
    "strict_lag_sec_historical",
    { ...bucketParams(sel.range), ...MAIN },
    (rows: StrictLagRow[], range) => strictLag(rows, range, sel.stat),
    [sel.stat]
  );
  const rows = now.loaded?.rows;
  const lag = shaped?.view;
  const peak = lag && `peak ${valueText(lag.peak, "h")}`;
  return (
    <ZonedCard
      id="lag"
      sel={sel}
      range={shaped?.range}
      series={lag}
      now={rows && rows.length ? Number(rows[0].strict_lag_sec) / 3600 : null}
      caption={
        // The corner holds the lag now: the range's statistic is said here,
        // once where it is the peak itself.
        lag &&
        (sel.stat === "p100"
          ? peak
          : `${sel.stat} ${valueText(lag.figure, "h")} · ${peak}`)
      }
      status={settled(now, history)}
    />
  );
}

/* ── # disabled tests: the count, held from each day to the next ── */

function DisabledChart({
  range,
  disabled,
}: {
  range: MetricsRange;
  disabled: DisabledTests;
}) {
  const { values, addedAt } = disabled;
  const scale = scaleOf(values, { float: true });
  return (
    <LineChart
      range={range}
      plotId="disabled"
      values={values}
      scale={scale}
      lines={axisOf(scale, "count")}
      label={METRICS.disabled.title}
      said={(value) => valueText(value, "count")}
      more={(i) => {
        const added = addedAt[i];
        return added === null
          ? {}
          : {
              rows: [
                {
                  label: range.step > DAY ? "New that week" : "New that day",
                  value: added ? `+${int(added)}` : "0",
                },
              ],
            };
      }}
      step
    />
  );
}

function DisabledPart({ sel }: { sel: Selection }) {
  const filters = { label: "", platform: "", triaged: "" };
  const history = {
    startTime: queryTime(disabledTestsStart(sel.range)),
    stopTime: queryTime(sel.range.stop),
    ...filters,
  };
  const { shaped, ...query } = useRangeQuery(
    sel,
    "disabled_test_historical",
    history,
    disabledTests
  );
  // Card figure is always the latest count: reuse `history` when the range
  // reaches today, otherwise fetch the recent lookback window too.
  const recent = newestDisabledWindow(sel.now);
  const newest = useNowQuery<DisabledTestsRow>(
    "disabled_test_historical",
    sel.range.stop >= recent.stop
      ? history
      : {
          startTime: queryTime(recent.start),
          stopTime: queryTime(recent.stop),
          ...filters,
        }
  );
  const newestRows = newest.loaded?.rows;
  const count = useMemo(
    () => (newestRows ? newestDisabledCount(newestRows) : null),
    [newestRows]
  );
  const def = METRICS.disabled;
  return (
    <Part cols={3} rows={1}>
      <Card
        title={def.title}
        tip={def.tip}
        caption={
          shaped &&
          `+${int(shaped.view.added)} new, −${int(shaped.view.removed)} removed`
        }
        figure={<Figure parts={figureParts(count, "count")} word="now" />}
        status={settled(query, newest)}
      >
        {shaped && (
          <DisabledChart range={shaped.range} disabled={shaped.view} />
        )}
      </Card>
    </Part>
  );
}

/* ── The time since each push ── */

function AgeFigure({ seconds }: { seconds: number | null }) {
  return <Figure parts={durationFigure(seconds)} word="ago" />;
}

// Longest gap without a push per bucket (no limit unlike the other three).
function WaitChart({
  range,
  longest,
}: {
  range: MetricsRange;
  longest: Series;
}) {
  const drawn = longest.filter((value): value is number => value !== null);
  const scale: PlotScale = {
    floor: 0,
    top: Math.max(1, ...drawn) * 1.12,
    limit: null,
  };
  return (
    <LineChart
      range={range}
      plotId="main_wait"
      values={longest}
      scale={scale}
      lines={axisFromZero(scale.top, "s", 2)}
      label="Longest without a push"
      said={durationText}
      area="flat"
    />
  );
}

function MainPushPart({ sel }: { sel: Selection }) {
  const now = useNowQuery<{ push_seconds_ago: number }>("last_branch_push", {
    branch: "refs/heads/main",
  });
  const { shaped, ...query } = useMainPushes(sel);
  const def = FRESHNESS.main;
  const reading = now.loaded;
  const age =
    reading && reading.rows.length
      ? Number(reading.rows[0].push_seconds_ago)
      : null;
  const still = useStillPointer("since:main", () => ({
    time:
      reading && age !== null
        ? `Landed ${momentText(reading.at - age)}`
        : "No push found",
    rows: [],
  }));
  return (
    <Part cols={3} rows={0.5}>
      <Card
        since
        title={def.title}
        tip={def.tip}
        figure={<AgeFigure seconds={age} />}
        status={settled(now, query)}
        {...still}
      >
        {shaped && (
          <WaitChart range={shaped.range} longest={shaped.view.longestWait} />
        )}
      </Card>
    </Part>
  );
}

// Position of the limit tick on a meter track (0..1); times past the limit
// fill the remaining track up to a ninth past the limit.
const LIMIT_AT = 0.9;

function MeterPart({
  id,
  query,
  params,
  field,
  window,
}: {
  id: "nightly" | "docker" | "docs";
  query: string;
  params: object;
  field: string;
  // Query lookback in words, shown when no row is found (null if none).
  window: string | null;
}) {
  const result = useNowQuery<Record<string, number>>(query, params);
  const def = FRESHNESS[id];
  const limit = def.limitSeconds;
  const reading = result.loaded;
  const age =
    reading && reading.rows.length ? Number(reading.rows[0][field]) : null;
  // No row within the lookback window counts as late; bars turn red at the
  // limit, not only past it.
  const late = age === null ? window !== null : age >= limit;
  const level: Level = late ? "over" : levelAt(age, limit);
  const share =
    late && age === null ? 1 : Math.min(1, ((age ?? 0) / limit) * LIMIT_AT);
  const none = `No ${def.what} found${window ? ` in the last ${window}` : ""}`;
  const still = useStillPointer(`since:${id}`, () => ({
    time:
      reading && age !== null ? `Landed ${momentText(reading.at - age)}` : none,
    rows:
      age === null
        ? []
        : [
            age >= limit
              ? { label: "Late by", value: durationText(age - limit) }
              : { label: "Late in", value: durationText(limit - age) },
          ],
  }));
  const words =
    age === null
      ? none
      : `${durationText(age)} since the last ${def.what}${
          late ? ": at or past" : ", of"
        } a limit of ${def.limitWords}`;
  return (
    <Part cols={3} rows={0.5}>
      <Card
        since
        title={def.title}
        tip={def.tip}
        figure={
          age === null && window !== null ? (
            <Figure parts={{ digits: `>${window}` }} word="ago" />
          ) : (
            <AgeFigure seconds={age} />
          )
        }
        level={level}
        status={result}
        {...still}
      >
        <div className={s.meter}>
          <div className={s.meterTrack} role="img" aria-label={words}>
            <i
              className={s.meterFill}
              style={{ width: `${(share * 100).toFixed(2)}%` }}
            />
          </div>
          <span className={s.meterLimit}>limit {def.limitWords}</span>
        </div>
      </Card>
    </Part>
  );
}

export function TrunkSection({ sel }: { sel: Selection }) {
  return (
    <Section id="trunk">
      <CommitsChartPart sel={sel} />
      <PushCountPart sel={sel} id="commits" />
      <PushCountPart sel={sel} id="reverts" />
      <CommitRedPart sel={sel} id="red" />
      <CommitRedPart sel={sel} id="flaky" />
      <LagPart sel={sel} />
      <LandingPart sel={sel} />
      <ForceMergePart sel={sel} id="fm_fail" />
      <ForceMergePart sel={sel} id="fm_imp" />
      <RetryPart sel={sel} />
      <DisabledPart sel={sel} />
      <MainPushPart sel={sel} />
      <MeterPart
        id="nightly"
        query="last_branch_push"
        params={{ branch: "refs/heads/nightly" }}
        field="push_seconds_ago"
        window={null}
      />
      <MeterPart
        id="docker"
        query="last_successful_workflow"
        params={{ workflowName: "docker-builds" }}
        field="last_success_seconds_ago"
        window="15d"
      />
      <MeterPart
        id="docs"
        query="last_successful_jobs"
        params={{ jobNames: DOCS_JOBS }}
        field="last_success_seconds_ago"
        window="60d"
      />
    </Section>
  );
}
