import { lfRollover, queueGrid, QueueGridRow } from "lib/ciMetrics/data";
import { bucketText, durationText, int, valueText } from "lib/ciMetrics/format";
import {
  METRICS,
  QUEUE_BAD_SECONDS,
  QUEUE_MIN_SECONDS,
  QUEUE_WARN_SECONDS,
} from "lib/ciMetrics/metrics";
import {
  hiddenTypesText,
  jobSource,
  jobSourceText,
  machineQueue,
  MachineQueue,
  MachineRow,
  QUEUE_CELL_HEAD,
  queueCellTable,
  QUEUED_JOBS_SCOPE,
  QueuedByLabelRow,
  QueuedJobRow,
  repoText,
  splitJobName,
  STUCK_TIP,
} from "lib/ciMetrics/queue";
import { MetricsRange } from "lib/ciMetrics/range";
import { scaleOf } from "lib/ciMetrics/scale";
import { memo, useCallback, useMemo, useRef, useState } from "react";
import { axisOf, FillZone, XAxis } from "../chart";
import s from "../ciMetrics.module.css";
import { Column, DataTable } from "../DataTable";
import {
  Block,
  Card,
  CloseIcon,
  cx,
  LegendKey,
  Part,
  rowsFit,
  Section,
  TABLE_CHROME,
  vars,
} from "../frame";
import { Tipped, useHoverHere, useHoverIndex, usePlotPointer } from "../hover";
import { Filling, fillingOf, LineChart, STILL_RUNNING } from "../MetricChart";
import { intervalCaption, MetricFigure, sampleNote } from "../MetricFigure";
import {
  bucketParams,
  Selection,
  seriesParams,
  useNowQuery,
  useRangeQuery,
} from "../useMetricsQuery";

const MACHINE_ROW = 44;
const JOB_ROW = 44;

const queueKeys = (
  <span className={s.blockKeys}>
    <LegendKey swatch={s.swWarn} label="1h or more" />
    <LegendKey swatch={s.swBad} label="4h or more" />
  </span>
);

/* ── Queued Jobs by Machine Type ── */

function MachinesPart({
  picked,
  onPick,
  onHover,
}: {
  picked: string | null;
  onPick: (_machineType: string | null) => void;
  onHover: (_machineType: string | null) => void;
}) {
  const [countStuck, setCountStuck] = useState(false);
  const query = useNowQuery<QueuedByLabelRow>(
    "queued_jobs_by_label",
    QUEUED_JOBS_SCOPE
  );
  const rows = query.loaded?.rows;
  const queue = useMemo((): MachineQueue | null => {
    if (!rows) return null;
    const read = machineQueue(rows, countStuck);
    return {
      ...read,
      rows: [...read.rows].sort((a, b) => b.queueSeconds - a.queueSeconds),
    };
  }, [rows, countStuck]);
  const columns: Column<MachineRow>[] = [
    {
      key: "machine",
      label: "Machine Type",
      text: true,
      sort: (row) => row.machineType,
      cellClassName: s.grow,
      cell: (row) => (
        // Row handles pointer clicks; button gives keyboard access.
        <button
          type="button"
          className={cx(s.btn, s.clip, s.mono)}
          title={row.machineType}
          aria-pressed={picked === row.machineType}
        >
          {row.machineType}
        </button>
      ),
    },
    {
      key: "count",
      label: "Count",
      right: true,
      sort: (row) => row.count,
      cellClassName: s.lead,
      cell: (row) => int(row.count),
    },
    {
      key: "wait",
      label: "Queue time",
      right: true,
      sort: (row) => row.queueSeconds,
      cell: (row) => (
        <span
          className={cx(
            s.hb,
            row.queueSeconds >= QUEUE_BAD_SECONDS
              ? s.hbBad
              : row.queueSeconds >= QUEUE_WARN_SECONDS && s.hbWarn
          )}
        >
          {durationText(row.queueSeconds)}
        </span>
      ),
    },
  ];
  const note = queue && queue.stuckJobs > 0 && (
    <div className={s.note}>
      <Tipped title="" words={STUCK_TIP}>
        {int(queue.stuckJobs)} job{queue.stuckJobs === 1 ? "" : "s"} look stuck
        (oldest {durationText(queue.oldestStuckSeconds)}),{" "}
        {queue.leftOut ? "left out" : "counted above"}
        {queue.leftOut && queue.hiddenTypes.length > 0
          ? `; ${hiddenTypesText(queue.hiddenTypes)} hidden`
          : ""}
        .
      </Tipped>
      <button
        type="button"
        className={cx(s.btn, s.noteBtn)}
        onClick={() => setCountStuck(!countStuck)}
      >
        {queue.leftOut ? "Show them" : "Leave them out"}
      </button>
    </div>
  );
  return (
    <Part cols={4} rows={2} narrower={[5, 12]}>
      <Block title="Queued Jobs by Machine Type" status={query}>
        {queue && (
          <DataTable
            columns={columns}
            rows={queue.rows}
            rowKey={(row) => row.machineType}
            fit={rowsFit(2, TABLE_CHROME, MACHINE_ROW)}
            noun="machine types"
            own={{ column: "wait", way: -1 }}
            rowHeight={MACHINE_ROW}
            rowProps={(row) => ({
              className: cx(s.pick, picked === row.machineType && s.picked),
              title:
                picked === row.machineType
                  ? "Show every machine type's jobs"
                  : "Show only the jobs waiting for this machine type",
              onClick: () =>
                onPick(picked === row.machineType ? null : row.machineType),
              onPointerEnter: () => onHover(row.machineType),
              onPointerLeave: () => onHover(null),
            })}
            legend={queueKeys}
            note={note}
            empty="No jobs are waiting for a machine."
          />
        )}
      </Block>
    </Part>
  );
}

/* ── Queue times historical: every machine type on one clock ── */

// A wait's level: 1 once it counts as a queue, 2 from an hour, 3 from four.
const cellLevel = (hours: number) =>
  hours >= QUEUE_BAD_SECONDS / 3600
    ? 3
    : hours >= QUEUE_WARN_SECONDS / 3600
    ? 2
    : hours >= QUEUE_MIN_SECONDS / 3600
    ? 1
    : 0;
const CELL_CLASS = [undefined, s.cellCalm, s.cellWarn, s.cellBad];
const CELL_SWATCH = [undefined, undefined, s.swWarn, s.swBad];

const HeatCells = memo(function HeatCells({ hours }: { hours: number[] }) {
  return (
    <div className={s.cells} aria-hidden>
      {hours.map((value, i) => (
        <i key={i} className={cx(s.cell, CELL_CLASS[cellLevel(value)])} />
      ))}
    </div>
  );
});

function HeatRow({
  row,
  range,
  live,
  lit,
}: {
  row: QueueGridRow;
  range: MetricsRange;
  live: boolean;
  lit: boolean;
}) {
  const n = range.n;
  // Closed buckets, including a plot held over the hour, record past waits.
  const queued = live && Number(row.cells[n - 1]?.queued ?? 0) > 0;
  const plotId = `queue:${row.name}`;
  // The longest wait, then the jobs behind it in a table.
  const pointer = usePlotPointer(plotId, n, (i) => {
    const level = cellLevel(row.hours[i]);
    return {
      time: bucketText(range, i),
      rows: [
        {
          swatch: CELL_SWATCH[level],
          label: row.name,
          value: level > 0 ? valueText(row.hours[i], "h") : "no queue",
        },
      ],
      table: { head: QUEUE_CELL_HEAD, rows: queueCellTable(row.cells[i]) },
      note: queued && i === n - 1 ? "Still filling: jobs are queued." : "",
    };
  });
  const index = useHoverIndex();
  const here = useHoverHere(plotId);
  const on = index !== null && index < n;
  // Keep last bucket index while the crosshair fades out.
  const last = useRef(0);
  if (on && index !== null) last.current = index;
  return (
    <>
      <span
        className={cx(s.hname, s.mono, here && s.hnameOn, lit && s.hnameLit)}
        title={row.name}
      >
        <span>{row.name}</span>
      </span>
      <div
        className={cx(s.plot, s.heat, here && s.heatHere, lit && s.heatLit)}
        style={vars({ "--n": n })}
        {...pointer}
      >
        <HeatCells hours={row.hours} />
        {queued && <FillZone kind="edge" count={1} n={n} />}
        {/* Cross-chart hover hand. */}
        <i
          className={cx(s.hand, s.handSlot, on && s.handOn)}
          style={{ left: `${((last.current + 0.5) / n) * 100}%` }}
        />
        {/* Active cell ring when hovered directly. */}
        {here && on && index !== null && (
          <i
            className={s.cellOn}
            style={{
              left: `calc(${(index / n) * 100}% + 0.5px)`,
              width: `calc(${100 / n}% - 1px)`,
            }}
          />
        )}
      </div>
    </>
  );
}

function QueueGridPart({
  sel,
  hovered,
}: {
  sel: Selection;
  hovered: string | null;
}) {
  // Waits come from job records, the present included: a job that is still
  // waiting is in the bucket in progress for as long as it has waited.
  const { shaped, ...history } = useRangeQuery(
    sel,
    "queue_waits_historical",
    { ...bucketParams(sel.range), ...QUEUED_JOBS_SCOPE },
    queueGrid
  );
  const grid = shaped ? { range: shaped.range, ...shaped.view } : null;
  // Highlight the footer note when hovering a type absent from the grid.
  const footLit =
    hovered !== null &&
    grid !== null &&
    !grid.rows.some((row) => row.name === hovered);
  return (
    <Part cols={8} rows={2} narrower={[7, 12]}>
      <Block title="Queue times historical" status={history}>
        {grid && (
          <>
            <div
              className={s.hgrid}
              style={vars({ "--rows": grid.rows.length })}
            >
              {grid.rows.map((row) => (
                <HeatRow
                  key={row.name}
                  row={row}
                  range={grid.range}
                  live={grid.range.stop > sel.now}
                  lit={hovered === row.name}
                />
              ))}
              <span className={s.hfoot} />
              <XAxis range={grid.range} />
            </div>
            <div className={cx(s.foot, footLit && s.footLit)}>
              {queueKeys}
              <span className={s.footNote}>
                {grid.rows.length
                  ? "Queueing an hour or more now first, longest at the top; then by the latest such queue. "
                  : "No machine type queued an hour in this range. "}
                {grid.calm > 0 &&
                  `${int(grid.calm)} more machine type${
                    grid.calm === 1 ? "" : "s"
                  } queued, never for an hour.`}
              </span>
            </div>
          </>
        )}
      </Block>
    </Part>
  );
}

/* ── Jobs in Queue ── */

function WaitingPart({
  picked,
  onClear,
}: {
  picked: string | null;
  onClear: () => void;
}) {
  const query = useNowQuery<QueuedJobRow>("queued_jobs", QUEUED_JOBS_SCOPE);
  const all = query.loaded?.rows;
  const rows = useMemo(
    () =>
      all === undefined
        ? undefined
        : picked === null
        ? all
        : all.filter((row) => row.machine_type === picked),
    [all, picked]
  );
  const columns: Column<QueuedJobRow>[] = [
    {
      key: "job",
      label: "Job Name",
      text: true,
      sort: (row) => splitJobName(row.name).job,
      cellClassName: cx(s.grow, s.two),
      cell: (row) => {
        const { workflow, job } = splitJobName(row.name);
        return (
          <>
            <a
              className={cx(s.link, s.clip, s.name)}
              href={row.html_url}
              title={row.name}
            >
              {job}
            </a>
            <span className={cx(s.sub, s.clip)}>
              {workflow}
              <span className={s.onlyM}>
                {" "}
                · {repoText(row.repo)} · {row.machine_type}
              </span>
            </span>
          </>
        );
      },
    },
    {
      key: "machine",
      label: "Machine Type",
      text: true,
      sort: (row) => row.machine_type,
      className: s.hideM,
      cellClassName: s.hideM,
      cell: (row) => (
        <span className={s.mono} title={row.machine_type}>
          {row.machine_type}
        </span>
      ),
    },
    {
      key: "repo",
      label: "Repo",
      text: true,
      sort: (row) => repoText(row.repo),
      className: s.hideM,
      cellClassName: s.hideM,
      cell: (row) => repoText(row.repo),
    },
    {
      key: "source",
      label: "Source",
      text: true,
      sort: jobSourceText,
      className: s.hideX,
      cellClassName: s.hideX,
      cell: (row) => {
        const source = jobSource(row);
        return (
          <span className={s.src}>
            {source.words && `${source.words} `}
            <a
              className={s.link}
              href={source.href}
              target="_blank"
              rel="noopener noreferrer"
            >
              {source.text}
            </a>
          </span>
        );
      },
    },
    {
      // Right-aligned last column, matching Queue time in MachinesPart.
      key: "wait",
      label: "Time in Queue",
      right: true,
      sort: (row) => Number(row.queue_s),
      cellClassName: s.lead,
      cell: (row) => (
        <>
          {durationText(Number(row.queue_s))}
          {Number(row.is_stale) ? (
            <span className={s.sub}>(suspected stuck)</span>
          ) : null}
        </>
      ),
    },
  ];
  return (
    <Part cols={9} rows={1} narrower={[8, 12]}>
      <Block
        title="Jobs in Queue"
        status={query}
        head={
          picked !== null && (
            <button
              type="button"
              className={cx(s.btn, s.pickx)}
              title="Show every machine type's jobs"
              onClick={onClear}
            >
              <span className={cx(s.clip, s.mono)}>{picked}</span>
              <CloseIcon />
            </button>
          )
        }
      >
        {rows && (
          <DataTable
            // Reset scroll and sort state when switching machine-type filter.
            key={picked ?? ""}
            columns={columns}
            rows={rows}
            rowKey={(row, i) => `${row.html_url}:${i}`}
            fit={rowsFit(1, TABLE_CHROME, JOB_ROW)}
            noun="jobs"
            own={{ column: "wait", way: -1 }}
            rowHeight={JOB_ROW}
            empty={
              picked === null
                ? "No jobs are waiting for a machine."
                : "No jobs are waiting for this machine type."
            }
          />
        )}
      </Block>
    </Part>
  );
}

/* ── Linux Foundation rollover ── */

function LfPart({ sel }: { sel: Selection }) {
  const { shaped, ...status } = useRangeQuery(
    sel,
    "lf_rollover_historical",
    seriesParams(sel.range),
    lfRollover
  );
  const def = METRICS.lf;
  const range = shaped?.range ?? sel.range;
  const last = range.n - 1;
  const latest = shaped?.view.values[last] ?? null;
  const filling = fillingOf(
    range,
    (i) => !!shaped?.view.pending[i],
    STILL_RUNNING
  );
  const latestNote =
    shaped &&
    sampleNote(
      "jobs",
      shaped.view.counts[last],
      shaped.view.hitsByBucket[last],
      filling.latest
    );
  return (
    <Part cols={3} rows={1} narrower={[4, 12]}>
      <Card
        title={def.title}
        tip={def.tip}
        caption={shaped && intervalCaption(shaped.range, latestNote)}
        figure={
          shaped && (
            <MetricFigure
              range={shaped.range}
              title={def.title}
              unit={def.unit}
              latest={latest}
              total={shaped.view.figure}
              latestNote={latestNote}
              totalNote={sampleNote(
                "jobs",
                shaped.view.of,
                shaped.view.hits,
                filling.latest
              )}
              definition={filling.latest}
            />
          )
        }
        status={status}
      >
        {shaped && (
          <LfChart range={shaped.range} rate={shaped.view} filling={filling} />
        )}
      </Card>
    </Part>
  );
}

function LfChart({
  range,
  rate,
  filling,
}: {
  range: MetricsRange;
  rate: ReturnType<typeof lfRollover>;
  filling: Filling;
}) {
  const { values, counts } = rate;
  const scale = scaleOf(values);
  return (
    <LineChart
      range={range}
      plotId="lf"
      values={values}
      scale={scale}
      lines={axisOf(scale, "pct")}
      label={METRICS.lf.title}
      said={(value) => valueText(value, "pct")}
      more={(i) => {
        const value = values[i];
        return {
          facts:
            value === null
              ? []
              : [`${int((value * counts[i]) / 100)} of ${int(counts[i])} jobs`],
          note: value === null ? "No jobs in this bucket." : "",
        };
      }}
      filling={filling}
      area="wash"
    />
  );
}

// Memoized so table row hover re-renders only QueueGrid.
const Machines = memo(MachinesPart);
const QueueGrid = memo(QueueGridPart);
const Waiting = memo(WaitingPart);
const Lf = memo(LfPart);

export function QueueSection({ sel }: { sel: Selection }) {
  const [picked, setPicked] = useState<string | null>(null);
  const [hovered, setHovered] = useState<string | null>(null);
  const clearPicked = useCallback(() => setPicked(null), []);
  return (
    <Section id="queue">
      <Machines picked={picked} onPick={setPicked} onHover={setHovered} />
      <QueueGrid sel={sel} hovered={hovered} />
      <Waiting picked={picked} onClear={clearPicked} />
      <Lf sel={sel} />
    </Section>
  );
}
