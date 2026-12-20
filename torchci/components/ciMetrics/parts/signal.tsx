import {
  JobFigureRow,
  jobFigures,
  JobFigures,
  ttrsEvents,
  TtrsEvents,
  ttrsFigure,
  WorkflowDurationRow,
  workflowLoad,
  WorkflowLoad,
  WorkflowLoadRow,
  workflowTts,
} from "lib/ciMetrics/data";
import {
  counted,
  durationText,
  int,
  valueText,
  withStat,
} from "lib/ciMetrics/format";
import { metricBounds, METRICS } from "lib/ciMetrics/metrics";
import { splitJobName } from "lib/ciMetrics/queue";
import { MetricsRange, rangeParams } from "lib/ciMetrics/range";
import { dotsScale, levelAt, scaleAt } from "lib/ciMetrics/scale";
import { Stat, STAT_LEVEL } from "lib/ciMetrics/stats";
import { useMemo, useState } from "react";
import {
  axisOf,
  Dots,
  LimitLines,
  limitMark,
  nearMark,
  Plot,
  XY,
} from "../chart";
import s from "../ciMetrics.module.css";
import { Block, Card, cx, LegendKey, Part, rowsFit, Section } from "../frame";
import {
  Filling,
  StackChart,
  StackSeries,
  Unit,
  useActivity,
  ZonedCard,
} from "../MetricChart";
import { intervalCaption, MetricFigure, sampleNote } from "../MetricFigure";
import {
  bucketParams,
  Selection,
  settled,
  useMetricsQuery,
  useRangeQuery,
} from "../useMetricsQuery";

/* ── Time to Red Signal: a dot a failure, the Percentile's figure a line ── */

function TtrsChart({
  range,
  ttrs,
  stat,
  filling,
}: {
  range: MetricsRange;
  ttrs: TtrsEvents;
  filling: Filling;
  stat: Stat;
}) {
  const n = range.n;
  const figure = ttrs.figure(stat);
  const { limit, warn } = metricBounds("ttrs", stat);
  const { byBucket } = ttrs;
  const sorted = useMemo(
    () => ttrs.events.map((event) => event.minutes).sort((a, b) => a - b),
    [ttrs]
  );
  const scale = dotsScale(sorted, figure, limit);
  const said = (minutes: number) => valueText(minutes, "min");
  return (
    <XY
      range={range}
      lines={axisOf(scale, "min")}
      limit={limitMark(scale, "min")}
      near={nearMark(scale, warn, "min")}
      stat={
        figure === null ? null : { at: scaleAt(scale, figure), label: stat }
      }
    >
      <Plot
        range={range}
        plotId="ttrs"
        slot
        fill="edge"
        isFilling={filling.isFilling}
        mark={(i) => ({
          chip: byBucket[i].length
            ? counted(byBucket[i].length, METRICS.ttrs.of)
            : "",
        })}
        readout={(i) => {
          const list = byBucket[i];
          const duration = valueText(ttrsFigure(list, stat), "min");
          return {
            rows: [
              {
                label: withStat(METRICS.ttrs.title, stat),
                value: duration,
              },
              {
                swatch: s.swDot,
                label: "First failures",
                value: int(list.length),
              },
            ],
            facts:
              list.length === 1 && said(list[0]) !== duration
                ? [`took ${said(list[0])}`]
                : list.length > 1
                ? [
                    `fastest ${said(list[0])}`,
                    `slowest ${said(list[list.length - 1])}`,
                  ]
                : [],
            note: filling.note(i),
          };
        }}
      >
        <LimitLines scale={scale} near={warn} n={n} />
        <Dots
          events={ttrs.events}
          scale={scale}
          isFilling={filling.isFilling}
        />
        {figure !== null && (
          <div
            className={s.statLine}
            style={{ bottom: `${scaleAt(scale, figure).toFixed(2)}%` }}
          />
        )}
      </Plot>
    </XY>
  );
}

function TtrsPart({ sel }: { sel: Selection }) {
  const { shaped, ...status } = useRangeQuery(
    sel,
    "ttrs_first_failures",
    { ...rangeParams(sel.range), workflow: "pull" },
    ttrsEvents
  );
  const def = METRICS.ttrs;
  const failures = shaped?.view.byBucket[shaped.range.n - 1] ?? [];
  const latest = ttrsFigure(failures, sel.stat);
  const filling = useActivity(shaped?.range ?? sel.range, "ttrs");
  const latestNote = sampleNote(
    def.of,
    failures.length,
    undefined,
    filling.latest
  );
  const { limit, warn } = metricBounds("ttrs", sel.stat);
  return (
    <Part cols={3} rows={1} narrower={[4, 12]}>
      <Card
        title={def.title}
        tip={def.tip}
        badge={sel.stat}
        caption={shaped && intervalCaption(shaped.range, latestNote)}
        figure={
          shaped && (
            <MetricFigure
              range={shaped.range}
              title={def.title}
              unit={def.unit}
              latest={latest}
              total={shaped.view.figure(sel.stat)}
              stat={sel.stat}
              latestNote={latestNote}
              definition={filling.latest}
              totalNote={counted(shaped.view.count, def.of)}
            />
          )
        }
        level={levelAt(latest, limit, warn)}
        status={status}
      >
        {shaped && (
          <TtrsChart
            range={shaped.range}
            ttrs={shaped.view}
            stat={sel.stat}
            filling={filling}
          />
        )}
      </Card>
    </Part>
  );
}

/* ── The two TTS charts ── */

const TTS_WORKFLOW = { tts_pull: "pull", tts_trunk: "trunk" } as const;

function TtsPart({
  sel,
  id,
}: {
  sel: Selection;
  id: keyof typeof TTS_WORKFLOW;
}) {
  // Shared query returning all statistics for both workflows.
  const { shaped, ...status } = useRangeQuery(
    sel,
    "workflow_duration_historical",
    { ...bucketParams(sel.range), workflowNames: Object.values(TTS_WORKFLOW) },
    (rows: WorkflowDurationRow[], range) =>
      workflowTts(rows, range, TTS_WORKFLOW[id], sel.stat),
    [id, sel.stat]
  );
  const filling = useActivity(shaped?.range ?? sel.range, id);
  return (
    <ZonedCard
      id={id}
      sel={sel}
      range={shaped?.range}
      series={shaped?.view}
      status={status}
      filling={filling}
      cols={4.5}
      narrower={[4, 6]}
    />
  );
}

/* ── Workflow load ── */

// A workflow with at least this share of the range's job hours is named.
const FLOW_SHARE = 0.05;
// Colors in stack order, checked for color-blind separation between
// neighbors; a workflow past the last one folds into "other" too.
const FLOW_SLOTS = ["wf1", "wf2", "wf3", "wf4", "wf5"] as const;
// Stable colors across ranges for pull/inductor/trunk; any other named
// workflow takes the first free slot.
const FLOW_KEY: Record<string, (typeof FLOW_SLOTS)[number]> = {
  pull: "wf1",
  inductor: "wf2",
  trunk: "wf3",
};

// Named workflows plus an "other" bucket, ordered bottom-to-top.
function flowParts(load: WorkflowLoad, n: number): StackSeries[] {
  const first = load.workflows
    .filter((flow) => flow.total / load.total >= FLOW_SHARE)
    .slice(0, FLOW_SLOTS.length);
  const rest = load.workflows.slice(first.length);
  const free = FLOW_SLOTS.filter(
    (key) => !first.some((flow) => FLOW_KEY[flow.name] === key)
  );
  const named = first
    .map((flow) => ({
      key: FLOW_KEY[flow.name] ?? free.shift()!,
      label: flow.name,
      total: flow.total,
      series: flow.series,
    }))
    .sort((a, b) => (a.key < b.key ? -1 : 1))
    .map(({ key, ...part }) => ({ ...part, swatch: s[key] }));
  if (!rest.length) return named;
  return [
    ...named,
    {
      swatch: s.wf0,
      label: "other workflows",
      total: rest.reduce((sum, flow) => sum + flow.total, 0),
      series: Array.from({ length: n }, (_, i) =>
        rest.reduce((sum, flow) => sum + flow.series[i], 0)
      ),
    },
  ];
}

function LoadPart({ sel }: { sel: Selection }) {
  const [unit, setUnit] = useState<Unit>("pct");
  const { shaped, ...status } = useRangeQuery(
    sel,
    "workflow_job_hours_historical",
    { ...bucketParams(sel.range), repo: "pytorch/pytorch" },
    (rows: WorkflowLoadRow[], range) => {
      const load = workflowLoad(rows, range);
      return { load, parts: flowParts(load, range.n) };
    }
  );
  const view = shaped?.view;
  const def = METRICS.load;
  const range = shaped?.range ?? sel.range;
  const filling = useActivity(range, "load");
  return (
    <Part cols={12} rows={1} className={s.loadPart}>
      <Card
        title={def.title}
        tip={def.tip}
        caption={intervalCaption(range)}
        figure={
          view && (
            <MetricFigure
              range={range}
              title={def.title}
              unit={def.unit}
              latest={view.parts.reduce(
                (sum, part) => sum + part.series[range.n - 1],
                0
              )}
              total={view.load.total}
              word="job hours"
              definition={filling.latest}
            />
          )
        }
        status={status}
      >
        {view && (
          <StackChart
            range={range}
            plotId="load"
            parts={view.parts}
            what="Job hours"
            countLabel="Hours"
            countSuffix="h"
            unit={unit}
            onUnit={setUnit}
            filling={filling}
            flow
          />
        )}
      </Card>
    </Part>
  );
}

/* ── Job time-to-signal and Job duration ── */

const JOB_CHARTS = {
  tts: {
    title: "Job time-to-signal",
    word: "time-to-signal",
    tip: "Time from workflow creation to job completion for successful pytorch/pytorch jobs on first-attempt push runs. Paired bars compare the selected statistic across all branches and pushes to main, ranked by all-branch time-to-signal × runs.",
    percentile: "tts_percentile",
    avg: "tts_avg",
    field: "tts_sec",
  },
  duration: {
    title: "Job duration",
    word: "duration",
    tip: "Time from job start to completion for pytorch/pytorch jobs on first-attempt push runs (successful jobs for percentiles; all jobs for avg). Paired bars compare the selected statistic across all branches and pushes to main, ranked by all-branch duration × runs.",
    percentile: "job_duration_percentile",
    avg: "job_duration_avg",
    field: "duration_sec",
  },
} as const;

// Title (44) + footer (44) px; each job row is 50 px.
const JOB_ROW = 50;
const JOB_CHROME = 88;

const jobHref = (branch: string, name: string) =>
  `/tts/pytorch/pytorch/${encodeURIComponent(
    branch
  )}?jobName=${encodeURIComponent(name)}`;

function JobBar({
  kind,
  value,
  runs,
  top,
  href,
}: {
  kind: "all" | "main";
  value: number | null;
  runs: number;
  top: number;
  href: string;
}) {
  if (value === null) {
    return (
      <div className={s.jbar}>
        <span className={s.jn}>no runs on pushes to main</span>
      </div>
    );
  }
  return (
    <div className={s.jbar}>
      <i
        className={cx(s.jb, kind === "all" ? s.jbAll : s.jbMain)}
        // Leave room in the bar's track for its figure and run count.
        style={{ width: `calc((100% - 150px) * ${(value / top).toFixed(4)})` }}
      />
      <a className={cx(s.link, s.jv, s.name)} href={href}>
        {durationText(value)}
      </a>
      <span className={s.jn}>{counted(runs, "runs")}</span>
    </div>
  );
}

function JobRows({ jobs }: { jobs: JobFigures[] }) {
  const top = Math.max(1, ...jobs.flatMap((job) => [job.all, job.main ?? 0]));
  return (
    <div className={s.jrows}>
      {jobs.map((job) => {
        const { workflow, job: name } = splitJobName(job.name);
        return (
          <div key={job.name} className={s.jrow}>
            <div className={s.jname}>
              <a
                className={cx(s.link, s.clip, s.name)}
                href={jobHref("%", job.name)}
                title={job.name}
              >
                {name}
              </a>
              <span className={s.jwf}>{workflow}</span>
            </div>
            <JobBar
              kind="all"
              value={job.all}
              runs={job.allRuns}
              top={top}
              href={jobHref("%", job.name)}
            />
            <JobBar
              kind="main"
              value={job.main}
              runs={job.mainRuns}
              top={top}
              href={jobHref("main", job.name)}
            />
          </div>
        );
      })}
    </div>
  );
}

function JobChartPart({
  sel,
  measure,
}: {
  sel: Selection;
  measure: keyof typeof JOB_CHARTS;
}) {
  const spec = JOB_CHARTS[measure];
  const stat = sel.stat;
  const queryName = stat === "avg" ? spec.avg : spec.percentile;
  const params = (branch: string) => ({
    ...rangeParams(sel.range),
    branch,
    ...(stat === "avg" ? {} : { percentile: STAT_LEVEL[stat] }),
  });
  // Include `stat` so another percentile's rows are never shown while loading.
  const choice = `${sel.choice}|${stat}`;
  const all = useMetricsQuery<JobFigureRow, null>(
    queryName,
    params("%"),
    null,
    choice
  );
  const main = useMetricsQuery<JobFigureRow, null>(
    queryName,
    params("main"),
    null,
    choice
  );
  const allRows = all.loaded?.rows;
  const mainRows = main.loaded?.rows;
  const jobs = useMemo(
    () =>
      allRows && mainRows ? jobFigures(allRows, mainRows, spec.field) : null,
    [allRows, mainRows, spec.field]
  );
  const shown = jobs ? jobs.slice(0, rowsFit(2, JOB_CHROME, JOB_ROW)) : [];
  return (
    <Part cols={6} rows={2}>
      <Block
        title={spec.title}
        tip={spec.tip}
        badge={stat}
        status={settled(all, main)}
      >
        {jobs && (
          <>
            {shown.length > 0 ? (
              <JobRows jobs={shown} />
            ) : (
              <div className={s.emptyRows}>No jobs ran in this range.</div>
            )}
            <div className={s.foot}>
              <span className={s.blockKeys}>
                <LegendKey swatch={s.swAll} label="All branches" />
                <LegendKey swatch={s.swMain} label="Push to main only" />
              </span>
              <span className={s.footNote}>
                {shown.length === 1
                  ? `The job with the most ${spec.word} × runs`
                  : `The ${shown.length} jobs with the most ${spec.word} × runs`}{" "}
                on all branches, of {int(jobs.length)}.
              </span>
            </div>
          </>
        )}
      </Block>
    </Part>
  );
}

export function SignalSection({ sel }: { sel: Selection }) {
  return (
    <Section id="signal">
      <TtrsPart sel={sel} />
      <TtsPart sel={sel} id="tts_pull" />
      <TtsPart sel={sel} id="tts_trunk" />
      <LoadPart sel={sel} />
      <JobChartPart sel={sel} measure="tts" />
      <JobChartPart sel={sel} measure="duration" />
    </Section>
  );
}
