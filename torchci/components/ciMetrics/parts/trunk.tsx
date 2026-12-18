import {
  commitFates,
  disabledTests,
  DisabledTests,
  DisabledTestsRow,
  disabledTestsStart,
  forceMerges,
  landingTime,
  LandingTimeRow,
  mainPushes,
  mergeRetry,
  newestDisabledCount,
  newestDisabledWindow,
  strictLag,
  StrictLagRow,
} from "lib/ciMetrics/data";
import {
  counted,
  durationFigure,
  durationText,
  int,
  momentText,
  valueText,
} from "lib/ciMetrics/format";
import {
  BLOCKING_WORKFLOWS,
  COMMIT_RATE_LIMIT,
  FRESHNESS,
  METRICS,
  MIN_BUCKET_EVENTS,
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
import { CommitChart } from "../CommitChart";
import { Card, Figure, Part, Section } from "../frame";
import { useStillPointer } from "../hover";
import {
  CountChart,
  fillingOf,
  LineChart,
  STILL_FILLING,
  Unit,
  useActivity,
  ZonedCard,
} from "../MetricChart";
import {
  CURRENT_CAPTION,
  intervalCaption,
  MetricFigure,
} from "../MetricFigure";
import {
  bucketParams,
  Selection,
  seriesParams,
  settled,
  useNowQuery,
  useRangeQuery,
} from "../useMetricsQuery";

const MAIN = { head: "refs/heads/main", owner: "pytorch", repo: "pytorch" };
const DOCS_JOBS = [
  "docs push / build-docs-python-true",
  "docs push / build-docs-cpp-true",
];

/* ── Commits on main ── */

function CommitFigures({
  range,
  view: { latest, total, series },
}: {
  range: MetricsRange;
  view: ReturnType<typeof commitFates>;
}) {
  const filling = series.pending[range.n - 1] ? STILL_FILLING : undefined;
  return (
    <div className={s.commitFigures}>
      <MetricFigure
        range={range}
        title={METRICS.commits_chart.title}
        unit="count"
        heading="Commits"
        definition={filling}
        latest={latest.all}
        total={total.all}
        latestNote={`${int(latest.finished)} finished`}
        totalNote={`${int(total.finished)} finished`}
      />
      {(["red", "flaky"] as const).map((key) => {
        const heading = key === "red" ? "Red" : "Flaky";
        const value =
          latest.finished >= MIN_BUCKET_EVENTS
            ? (100 * latest[key]) / latest.finished
            : null;
        const level = levelAt(value, COMMIT_RATE_LIMIT);
        return (
          <MetricFigure
            key={key}
            className={
              level === "over" ? s.over : level === "near" ? s.near : undefined
            }
            range={range}
            title={`${heading} commit rate`}
            unit="pct"
            heading={heading}
            definition={filling}
            latest={value}
            total={total.finished ? (100 * total[key]) / total.finished : null}
            latestNote={
              value === null
                ? `${int(
                    latest.finished
                  )} finished · ${MIN_BUCKET_EVENTS} needed`
                : { hits: latest[key], of: latest.finished }
            }
            totalNote={
              total.finished
                ? { hits: total[key], of: total.finished }
                : "No finished commits"
            }
          />
        );
      })}
    </div>
  );
}

function commitCaption(
  range: MetricsRange,
  { latest, series, pendingWithFailures }: ReturnType<typeof commitFates>
) {
  const summary = intervalCaption(
    range,
    latest.finished < MIN_BUCKET_EVENTS
      ? {
          sample: counted(latest.finished, "finished commits"),
          minimum: MIN_BUCKET_EVENTS,
        }
      : `${int(latest.red)} red and ${int(latest.flaky)} flaky out of ${int(
          latest.finished
        )} finished`
  );
  const last = range.n - 1;
  const pending = series.pending[last];
  if (!pending) return summary;
  const failed = pendingWithFailures[last];
  const status = `${summary} · ${int(pending)} pending`;
  if (!failed) return status;
  if (pending === 1) return `${status} with a failed attempt`;
  const affected = failed === pending ? "all" : int(failed);
  return `${status} (${affected} had failures)`;
}

function CommitsChartPart({ sel }: { sel: Selection }) {
  const [unit, setUnit] = useState<Unit>("count");
  const { shaped, ...status } = useRangeQuery(
    sel,
    "main_commit_status_historical",
    { ...seriesParams(sel.range), workflowNames: BLOCKING_WORKFLOWS },
    commitFates
  );
  const def = METRICS.commits_chart;
  return (
    <Part cols={8} rows={1} narrower={[8, 12]} className={s.commitPart}>
      <Card
        title={def.title}
        tip={def.tip}
        caption={shaped && commitCaption(shaped.range, shaped.view)}
        context="Based on workflows which block viable/strict upgrade"
        figure={
          shaped && <CommitFigures range={shaped.range} view={shaped.view} />
        }
        status={status}
      >
        {shaped && (
          <CommitChart
            range={shaped.range}
            series={shaped.view.series}
            pendingWithFailures={shaped.view.pendingWithFailures}
            unit={unit}
            onUnit={setUnit}
          />
        )}
      </Card>
    </Part>
  );
}

// Shared by Reverts and Last main push.
const useMainPushes = (sel: Selection) =>
  useRangeQuery(
    sel,
    "main_pushes_historical",
    seriesParams(sel.range),
    mainPushes
  );

function RevertsPart({ sel }: { sel: Selection }) {
  const { shaped, ...status } = useMainPushes(sel);
  const def = METRICS.reverts;
  return (
    <Part cols={4} rows={1} narrower={[4, 6]}>
      <Card
        title={def.title}
        tip={def.tip}
        caption={shaped && intervalCaption(shaped.range)}
        figure={
          shaped && (
            <MetricFigure
              range={shaped.range}
              title={def.title}
              unit="count"
              definition={fillingOf(shaped.range).latest}
              latest={shaped.view.reverts[shaped.range.n - 1]}
              total={shaped.view.totalReverts}
            />
          )
        }
        status={status}
      >
        {shaped && (
          <CountChart
            id="reverts"
            range={shaped.range}
            values={shaped.view.reverts}
          />
        )}
      </Card>
    </Part>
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
      cols={4}
      narrower={[4, 6]}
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
  const filling = useActivity(shaped?.range ?? sel.range, "merge");
  const rate = shaped?.view[id === "fm_fail" ? "failures" : "impatience"];
  return (
    <ZonedCard
      id={id}
      sel={sel}
      cols={4}
      narrower={[4, 6]}
      range={shaped?.range}
      series={rate}
      filling={filling}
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
      cols={4}
      narrower={[4, 6]}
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
  return (
    <ZonedCard
      id="lag"
      sel={sel}
      range={shaped?.range}
      series={lag}
      cols={4}
      narrower={[4, 12]}
      now={rows && rows.length ? Number(rows[0].strict_lag_sec) / 3600 : null}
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
    <Part cols={4} rows={1} narrower={[4, 6]}>
      <Card
        title={def.title}
        tip={def.tip}
        caption={CURRENT_CAPTION}
        figure={
          shaped && (
            <MetricFigure
              title={def.title}
              range={shaped.range}
              unit="count"
              latest={count}
              now
              total={`+${int(shaped.view.added)} new · −${int(
                shaped.view.removed
              )} removed`}
            />
          )
        }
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
      <LagPart sel={sel} />
      <RevertsPart sel={sel} />
      <RetryPart sel={sel} />
      <LandingPart sel={sel} />
      <DisabledPart sel={sel} />
      <ForceMergePart sel={sel} id="fm_fail" />
      <ForceMergePart sel={sel} id="fm_imp" />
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
