// Shared metric charts: ZonedCard, CountChart, LineChart, StackChart.

import { StatSeries } from "lib/ciMetrics/data";
import { counted, figureParts, int, valueText } from "lib/ciMetrics/format";
import {
  metricBounds,
  MetricDef,
  MetricId,
  METRICS,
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
import { ReactNode, useMemo } from "react";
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
import { Card, Figure, Keys, LegendKey, Part } from "./frame";
import { ReadoutContent, ReadoutRow } from "./hover";
import { PartStatus, Selection } from "./useMetricsQuery";

// Minimum events per bucket for perBucket metrics.
const FEW = 3;

const STILL_FILLING = "Still filling: jobs from these hours are running.";
// For a chart with no jobs to wait for: only its last bucket, not yet over.
const STILL_OPEN = "Still filling: this bucket is in progress.";

// The trailing buckets a chart draws as still filling: those whose jobs may
// be running (`jobs`), else only the one that is not over.
export function fillingOf(range: MetricsRange, jobs: boolean) {
  const count = jobs ? range.fill : range.open;
  const from = range.n - count;
  const words = jobs ? STILL_FILLING : STILL_OPEN;
  return { count, from, note: (i: number) => (i >= from ? words : "") };
}

const LEVEL_SWATCH: Record<Level, string> = {
  over: s.swOver,
  near: s.swNear,
  in: s.swIn,
  "": s.swLine,
};

// Computes drawn series and rolling trend for a zoned chart. For `perBucket`
// metrics, buckets with < FEW events are hidden from the line but still
// included weighted in the trend; trend points with < FEW total events are
// hidden too.
export function zonedLines(
  values: Series,
  counts: number[] | null,
  perBucket: boolean,
  trendSteps: number
): { thin: (_i: number) => boolean; series: Series; trend: Series | null } {
  const thin = (i: number) =>
    perBucket && counts !== null && counts[i] > 0 && counts[i] < FEW;
  const series = values.map((value, i) => (thin(i) ? null : value));
  const all = trendOf(
    values,
    counts,
    trendSteps,
    perBucket && counts !== null ? FEW : 0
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
}: {
  id: MetricId;
  range: MetricsRange;
  stat: Selection["stat"];
  values: Series;
  counts?: number[] | null;
}) {
  const def: MetricDef = METRICS[id];
  const n = range.n;
  const { limit, warn } = metricBounds(id, range, stat);
  const drawn = useMemo(() => {
    const lines = zonedLines(values, counts, !!def.perBucket, range.trendSteps);
    const scale = scaleOf([...lines.series, ...(lines.trend ?? [])], {
      limit,
    });
    return { ...lines, scale };
  }, [def, values, counts, limit, range.trendSteps]);
  const { thin, series, trend, scale } = drawn;
  const filling = fillingOf(range, !!def.fills);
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
          label: def.title,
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
        filling={filling.count}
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
  caption,
  status,
  cols = 3,
  narrower,
}: {
  id: MetricId;
  sel: Selection;
  range: MetricsRange | undefined;
  series:
    | (Pick<StatSeries, "values" | "counts"> & { figure?: number | null })
    | null
    | undefined;
  // Live reading shown as the card figure in place of series.figure.
  now?: number | null;
  caption: ReactNode;
  status: PartStatus;
  cols?: number;
  narrower?: [number, number];
}) {
  const def: MetricDef = METRICS[id];
  const { limit, warn } = metricBounds(id, range ?? sel.range, sel.stat);
  const figure = now !== undefined ? now : series?.figure;
  return (
    <Part cols={cols} rows={1} narrower={narrower}>
      <Card
        title={def.title}
        tip={def.tip}
        badge={def.followsPercentile ? sel.stat : undefined}
        caption={caption}
        figure={
          (now !== undefined || series) && (
            <Figure
              parts={figureParts(figure, def.unit)}
              word={now !== undefined ? "now" : undefined}
            />
          )
        }
        level={figure === undefined ? "" : levelAt(figure, limit, warn)}
        status={status}
      >
        {series && range && (
          <ZonedChart
            id={id}
            range={range}
            stat={sel.stat}
            values={series.values}
            counts={series.counts}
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
}: {
  id: MetricId;
  range: MetricsRange;
  values: number[];
  wide?: boolean;
}) {
  const def: MetricDef = METRICS[id];
  const n = range.n;
  const scale = scaleOf(values);
  const filling = fillingOf(range, !!def.fills);
  const kind = n > 40 ? "tight" : wide ? "wide" : "plain";
  return (
    <XY range={range} lines={axisOf(scale, "count")}>
      <Plot
        range={range}
        plotId={id}
        slot
        colKind={kind}
        fill="edge"
        filling={filling.count}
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
          fillFrom={filling.from}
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
  fills = false,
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
  // Newest buckets wait for jobs to finish (as MetricDef.fills).
  fills?: boolean;
  step?: boolean;
  area?: "wash" | "flat";
}) {
  const filling = fillingOf(range, fills);
  return (
    <XY range={range} lines={lines}>
      <Plot
        range={range}
        plotId={plotId}
        fill="veil"
        filling={filling.count}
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
  title?: string;
  total: number;
  series: number[];
  // Omit from readout when the bucket count is 0.
  optional?: boolean;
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
  fills = false,
  flow = false,
  shareChip,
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
  fills?: boolean;
  flow?: boolean;
  // Override hover chip in % mode.
  shareChip?: (_i: number, _total: number) => string;
}) {
  const n = range.n;
  const filling = fillingOf(range, fills);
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
          filling={filling.count}
          mark={(i) => ({
            chip: !totals[i]
              ? ""
              : share && shareChip
              ? shareChip(i, totals[i])
              : amount(totals[i]),
          })}
          readout={(i) => ({
            // Total first, then parts top-down to match the stack.
            rows: [
              { label: what, value: amount(totals[i]) },
              ...[...parts]
                .reverse()
                .filter((part) => !part.optional || part.series[i] > 0)
                .map(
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
            fillFrom={filling.from}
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
            title={part.title}
          />
        ))}
        {filling.count > 0 && (
          <LegendKey swatch={s.swFill} label="still filling" />
        )}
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
