// Shared metric charts: ZonedCard, CountChart, LineChart, StackChart.

import { RateSeries, StatSeries } from "lib/ciMetrics/data";
import { counted, int, valueText, withStat } from "lib/ciMetrics/format";
import {
  metricBounds,
  MetricDef,
  MetricId,
  METRICS,
  MIN_BUCKET_EVENTS,
} from "lib/ciMetrics/metrics";
import { yOf } from "lib/ciMetrics/paths";
import { MetricsRange } from "lib/ciMetrics/range";
import {
  Level,
  levelAt,
  PlotScale,
  scaleOf,
  Series,
} from "lib/ciMetrics/scale";
import { trendOf } from "lib/ciMetrics/stats";
import { useMemo } from "react";
import {
  axisFromZero,
  AxisLine,
  axisOf,
  columnHeight,
  Columns,
  limitMark,
  LineMarks,
  nearMark,
  Plot,
  Stack,
  XY,
  ZonedMarks,
} from "./chart";
import s from "./ciMetrics.module.css";
import { Card, Keys, LegendKey, Part } from "./frame";
import { ReadoutContent, ReadoutRow } from "./hover";
import {
  CURRENT_CAPTION,
  intervalCaption,
  MetricFigure,
  sampleNote,
} from "./MetricFigure";
import {
  Activity,
  PartStatus,
  Selection,
  usePendingBuckets,
} from "./useMetricsQuery";

export const STILL_FILLING = "Still filling: jobs are queued or running.";
export const STILL_RUNNING = "Still filling: jobs are running.";
const STILL_OPEN = "Still filling: this bucket is in progress.";

// Event series have one unfinished interval while the clock is advancing.
// Job and merge series instead supply their actual pending buckets.
export function fillingOf(
  range: MetricsRange,
  isFilling = (i: number) => range.open > 0 && i === range.n - 1,
  words = STILL_OPEN
) {
  return {
    isFilling,
    latest: isFilling(range.n - 1) ? words : undefined,
    note: (i: number) => (isFilling(i) ? words : ""),
  };
}

export type Filling = ReturnType<typeof fillingOf>;

export function useActivity(range: MetricsRange, metric: Activity) {
  const pending = usePendingBuckets(range, metric);
  const note =
    metric === "merge"
      ? "Still filling: a merge is in progress."
      : metric === "load" || metric === "ttrs"
      ? STILL_RUNNING
      : STILL_FILLING;
  return fillingOf(range, (i) => pending.has(i), note);
}

const LEVEL_SWATCH: Record<Level, string> = {
  over: s.swOver,
  near: s.swNear,
  in: s.swIn,
  "": s.swLine,
};

// Hide sparse rate buckets from the line but include their events in
// the weighted trend. The trend itself needs the same minimum sample.
export function zonedLines(
  values: Series,
  counts: number[] | null,
  perBucket: boolean,
  trendSteps: number
): { thin: (_i: number) => boolean; series: Series; trend: Series | null } {
  const thin = (i: number) =>
    perBucket &&
    counts !== null &&
    counts[i] > 0 &&
    counts[i] < MIN_BUCKET_EVENTS;
  const series = values.map((value, i) => (thin(i) ? null : value));
  const all = trendOf(
    values,
    counts,
    trendSteps,
    perBucket && counts !== null ? MIN_BUCKET_EVENTS : 0
  );
  // A trend line needs at least two points.
  const trend = all.filter((value) => value !== null).length >= 2 ? all : null;
  return { thin, series, trend };
}

function ZonedChart({
  id,
  range,
  stat,
  values,
  counts = null,
  filling,
}: {
  id: MetricId;
  range: MetricsRange;
  stat: Selection["stat"];
  values: Series;
  counts?: number[] | null;
  filling: Filling;
}) {
  const def: MetricDef = METRICS[id];
  const n = range.n;
  const { limit, warn } = metricBounds(id, stat);
  const drawn = useMemo(() => {
    const lines = zonedLines(values, counts, !!def.perBucket, range.trendSteps);
    const scale = scaleOf([...lines.series, ...(lines.trend ?? [])], {
      limit,
    });
    return { ...lines, scale };
  }, [def, values, counts, limit, range.trendSteps]);
  const { thin, series, trend, scale } = drawn;
  const levelOf = (i: number) => levelAt(values[i], limit, warn);

  const noteAt = (i: number): string => {
    const still = filling.note(i);
    if (still) return still;
    if (series[i] !== null && series[i] !== undefined) return "";
    if (!def.of) return "";
    const count = counts === null ? 0 : counts[i];
    return count
      ? `Only ${counted(count, def.of)} in this bucket: too few to draw.`
      : `No ${def.of} in this bucket.`;
  };
  // Event counts for the readout (omitted when noteAt already explains it).
  const behindAt = (i: number): string => {
    const count = counts === null ? null : counts[i];
    const value = values[i];
    if (!def.of || !count || thin(i) || value === null || value === undefined) {
      return "";
    }
    return def.unit === "pct"
      ? `${int((value * count) / 100)} of ${counted(count, def.of)}`
      : counted(count, def.of);
  };
  const readout = (i: number): ReadoutContent => {
    // A share read from too few is not said at all.
    const said = def.unit === "pct" && thin(i) ? null : values[i];
    return {
      rows: [
        {
          swatch: LEVEL_SWATCH[said === null ? "" : levelOf(i)],
          label: def.followsPercentile ? withStat(def.title, stat) : def.title,
          value: valueText(said, def.unit),
        },
        ...(trend
          ? [
              {
                swatch: s.swTrend,
                label: `${range.trendWords} trend`,
                value: valueText(trend[i], def.unit),
              },
            ]
          : []),
      ],
      facts: [behindAt(i)].filter(Boolean),
      note: noteAt(i),
    };
  };

  return (
    <XY
      range={range}
      lines={axisOf(scale, def.unit)}
      limit={limitMark(scale, def.unit)}
      near={nearMark(scale, warn, def.unit)}
    >
      <Plot
        range={range}
        plotId={id}
        className={s.zoned}
        fill="veil"
        isFilling={filling.isFilling}
        mark={(i) => {
          const value = series[i];
          return value === null || value === undefined
            ? { chip: "" }
            : {
                chip: valueText(value, def.unit),
                y: yOf(scale, value),
                level: levelOf(i),
              };
        }}
        readout={readout}
      >
        <ZonedMarks
          series={series}
          trend={trend}
          scale={scale}
          near={warn}
          n={n}
          hollow={
            def.of
              ? `Too few ${def.of} at a time to draw`
              : "Nothing to draw in this range"
          }
        />
      </Plot>
    </XY>
  );
}

export function ZonedCard({
  id,
  sel,
  range,
  series,
  now,
  status,
  filling = fillingOf(range ?? sel.range),
  cols = 3,
  narrower,
}: {
  id: MetricId;
  sel: Selection;
  range: MetricsRange | undefined;
  series: StatSeries | RateSeries | null | undefined;
  // Live reading shown as the card figure in place of series.figure.
  now?: number | null;
  status: PartStatus;
  filling?: Filling;
  cols?: number;
  narrower?: [number, number];
}) {
  const def: MetricDef = METRICS[id];
  const { limit, warn } = metricBounds(id, sel.stat);
  const stat = def.followsPercentile ? sel.stat : undefined;
  const last = (range ?? sel.range).n - 1;
  const count = series?.counts[last] ?? 0;
  const thin = def.perBucket && count < MIN_BUCKET_EVENTS;
  const bucket = thin ? null : series?.values[last] ?? null;
  const latest = now !== undefined ? now : bucket;
  const rate = series && "hitsByBucket" in series ? series : undefined;
  const latestFilling = now === undefined ? filling.latest : undefined;
  const note = (value: number | null, n: number, hits?: number) => {
    if (!def.of) return undefined;
    if (value === null && n > 0 && n < MIN_BUCKET_EVENTS)
      return { sample: counted(n, def.of), minimum: MIN_BUCKET_EVENTS };
    return sampleNote(def.of, n, hits, latestFilling);
  };
  const latestNote = note(latest, count, rate?.hitsByBucket[last]);
  return (
    <Part cols={cols} rows={1} narrower={narrower}>
      <Card
        title={def.title}
        tip={def.tip}
        caption={
          now !== undefined
            ? CURRENT_CAPTION
            : range && intervalCaption(range, latestNote)
        }
        badge={now === undefined ? stat : undefined}
        figure={
          series &&
          range && (
            <MetricFigure
              range={range}
              title={def.title}
              unit={def.unit}
              now={now !== undefined}
              definition={latestFilling}
              latest={latest}
              total={series.figure}
              latestNote={
                now !== undefined && limit !== null
                  ? `${limit}h limit`
                  : latestNote
              }
              totalNote={note(series.figure, series.of, rate?.hits)}
              stat={stat}
            />
          )
        }
        level={levelAt(latest, limit, warn)}
        status={status}
      >
        {series && range && (
          <ZonedChart
            id={id}
            range={range}
            stat={sel.stat}
            values={series.values}
            counts={series.counts}
            filling={filling}
          />
        )}
      </Card>
    </Part>
  );
}

export function CountChart({
  id,
  range,
  values,
  wide = false,
  filling = fillingOf(range),
}: {
  id: MetricId;
  range: MetricsRange;
  values: number[];
  wide?: boolean;
  filling?: Filling;
}) {
  const def: MetricDef = METRICS[id];
  const n = range.n;
  const scale = scaleOf(values);
  const kind = n > 40 ? "tight" : wide ? "wide" : "plain";
  return (
    <XY range={range} lines={axisOf(scale, "count")}>
      <Plot
        range={range}
        plotId={id}
        slot
        colKind={kind}
        fill="edge"
        isFilling={filling.isFilling}
        mark={(i) => ({
          chip: int(values[i]),
          col: columnHeight(values[i], scale.top),
        })}
        readout={(i) => ({
          rows: [{ swatch: s.swBar, label: def.title, value: int(values[i]) }],
          note: filling.note(i),
        })}
      >
        <Columns
          values={values}
          top={scale.top}
          kind={kind}
          isFilling={filling.isFilling}
        />
      </Plot>
    </XY>
  );
}

export function LineChart({
  range,
  plotId,
  values,
  scale,
  lines,
  label,
  said,
  more,
  filling = fillingOf(range),
  step,
  area,
}: {
  range: MetricsRange;
  plotId: string;
  values: Series;
  scale: PlotScale;
  lines: AxisLine[];
  label: string;
  said: (_value: number | null) => string;
  // Extra readout rows, facts, or note per bucket.
  more?: (_i: number) => Partial<ReadoutContent>;
  filling?: Filling;
  step?: boolean;
  area?: "wash" | "flat";
}) {
  return (
    <XY range={range} lines={lines}>
      <Plot
        range={range}
        plotId={plotId}
        fill="veil"
        isFilling={filling.isFilling}
        mark={(i) => {
          const value = values[i];
          return value === null
            ? { chip: "" }
            : { chip: said(value), y: yOf(scale, value) };
        }}
        readout={(i) => {
          const extra = more?.(i);
          return {
            ...extra,
            rows: [
              { swatch: s.swLine, label, value: said(values[i]) },
              ...(extra?.rows ?? []),
            ],
            note: filling.note(i) || extra?.note,
          };
        }}
      >
        <LineMarks
          series={values}
          scale={scale}
          n={range.n}
          step={step}
          area={area}
        />
      </Plot>
    </XY>
  );
}

export type Unit = "count" | "pct";

export interface StackSeries {
  swatch: string;
  label: string;
  total: number;
  series: number[];
}

export function StackChart({
  range,
  plotId,
  parts,
  what,
  countLabel = "Count",
  countSuffix = "",
  unit,
  onUnit,
  filling = fillingOf(range),
  flow = false,
}: {
  range: MetricsRange;
  plotId: string;
  // Ordered bottom-to-top.
  parts: StackSeries[];
  what: string;
  // What the absolute scale is called, and its unit after a value ("h").
  countLabel?: string;
  countSuffix?: string;
  unit: Unit;
  onUnit: (_unit: Unit) => void;
  filling?: Filling;
  flow?: boolean;
}) {
  const n = range.n;
  const totals = Array.from({ length: n }, (_, i) =>
    parts.reduce((sum, part) => sum + part.series[i], 0)
  );
  const share = unit === "pct";
  const top = share ? 100 : Math.max(1, ...totals) * 1.08;
  const amount = (count: number) => `${int(count)}${countSuffix}`;
  const said = (count: number, total: number) =>
    share && total ? `${((100 * count) / total).toFixed(1)}%` : amount(count);
  return (
    <>
      <XY range={range} lines={axisFromZero(top, unit)}>
        <Plot
          range={range}
          plotId={plotId}
          slot
          fill="edge"
          isFilling={filling.isFilling}
          mark={(i) => ({
            chip: totals[i] ? amount(totals[i]) : "",
          })}
          readout={(i) => ({
            // Total first, then parts top-down to match the stack.
            rows: [
              { label: what, value: amount(totals[i]) },
              ...[...parts].reverse().map(
                (part): ReadoutRow => ({
                  swatch: part.swatch,
                  label: part.label,
                  value: said(part.series[i], totals[i]),
                })
              ),
            ],
            note: filling.note(i),
          })}
        >
          <Stack
            parts={parts}
            share={share}
            top={top}
            n={n}
            flow={flow}
            isFilling={filling.isFilling}
          />
        </Plot>
      </XY>
      <div className={s.legend}>
        {parts.map((part) => (
          <LegendKey
            key={part.label}
            swatch={part.swatch}
            label={part.label}
            value={amount(part.total)}
          />
        ))}
        <span className={s.legendKeys}>
          <Keys
            label={`${what} as`}
            options={[
              { value: "count", label: countLabel },
              { value: "pct", label: "%" },
            ]}
            value={unit}
            onChange={onUnit}
          />
        </span>
      </div>
    </>
  );
}
