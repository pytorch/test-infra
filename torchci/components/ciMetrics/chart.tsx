// Low-level SVG/CSS time-series plot primitives.

import type { TtrsEvents } from "lib/ciMetrics/data";
import {
  axisLabels,
  bucketText,
  limitLabel,
  MetricUnit,
  nearLabel,
  RangeCalendar,
  rangeCalendar,
} from "lib/ciMetrics/format";
import { bandsOf, linePaths, yOf } from "lib/ciMetrics/paths";
import { MetricsRange } from "lib/ciMetrics/range";
import {
  gridFromZero,
  gridOf,
  Level,
  PlotScale,
  scaleAt,
  Series,
} from "lib/ciMetrics/scale";
import { ReactNode, useId, useRef } from "react";
import s from "./ciMetrics.module.css";
import { cx, vars } from "./frame";
import {
  ReadoutContent,
  useHoverHere,
  useHoverIndex,
  usePlotPointer,
} from "./hover";

const percent = (value: number, places = 2) => `${value.toFixed(places)}%`;

/* ── A range's calendar, worked out once a range ── */

const calendars = new WeakMap<MetricsRange, RangeCalendar>();

function calendarOf(range: MetricsRange): RangeCalendar {
  let calendar = calendars.get(range);
  if (!calendar) {
    calendar = rangeCalendar(range);
    calendars.set(range, calendar);
  }
  return calendar;
}

export function XAxis({ range }: { range: MetricsRange }) {
  return (
    <div className={s.xAxis} aria-hidden>
      {calendarOf(range)
        .ticks.filter((tick) => tick.at > 0.04 && tick.at < 0.96)
        .map((tick) => (
          <span
            key={tick.at}
            className={s.xTick}
            style={{ left: percent(tick.at * 100) }}
          >
            {tick.label}
          </span>
        ))}
    </div>
  );
}

// Background bands: weekends on full charts, day ticks on inline table plots.
function Under({
  range,
  kind,
}: {
  range: MetricsRange;
  kind: "weekends" | "days";
}) {
  const calendar = calendarOf(range);
  return (
    <div className={s.under} aria-hidden>
      {kind === "days"
        ? calendar.ticks.map((tick) => (
            <i
              key={tick.at}
              className={s.dayMark}
              style={{ left: percent(tick.at * 100) }}
            />
          ))
        : calendar.weekends.map(([from, to]) => (
            <i
              key={from}
              className={s.weekend}
              style={{
                left: percent(from * 100),
                width: percent((to - from) * 100),
              }}
            />
          ))}
    </div>
  );
}

/* ── The two axes ── */

export interface AxisLine {
  // Percent of plot height from floor.
  at: number;
  label: string;
  zero?: boolean;
}

function axisLines(
  lines: number[],
  unit: MetricUnit,
  at: (_value: number) => number
): AxisLine[] {
  const labels = axisLabels(lines, unit);
  return lines.map((value, i) => ({
    at: at(value),
    label: labels[i],
    zero: value === 0,
  }));
}

export const axisOf = (scale: PlotScale, unit: MetricUnit) =>
  axisLines(gridOf(scale, unit), unit, (value) => scaleAt(scale, value));

// Gridlines from 0 to `top` (fixed 25% steps for pct).
export const axisFromZero = (top: number, unit: MetricUnit, most = 4) =>
  axisLines(
    unit === "pct" ? [0, 25, 50, 75, 100] : gridFromZero(top, unit, most),
    unit,
    (value) => (value / top) * 100
  );

interface AxisMark {
  at: number;
  label: string;
}

// Minimum vertical gap between axis labels, in percent of plot height.
const LABEL_CLEAR = 13.5;

export function clearOf(at: number, other: number | null): number {
  if (other === null || Math.abs(at - other) >= LABEL_CLEAR) return at;
  const above = other + LABEL_CLEAR;
  const below = other - LABEL_CLEAR;
  if (at >= other) return above <= 100 ? above : below;
  return below >= 0 ? below : above;
}

// Places warning and stat labels relative to the fixed limit label. Warning
// never goes above limit; below limit, warning and stat keep their line order.
// If there is no room without dropping below 0, warning is omitted (null)
// while its dashed line stays.
export function placeMarks(
  limit: number | null,
  near: number | null,
  stat: number | null
): { near: number | null; stat: number | null } {
  const statAlone = stat === null ? null : clearOf(stat, limit);
  if (limit === null || near === null) return { near: null, stat: statAlone };
  let nearAt = Math.min(near, limit - LABEL_CLEAR);
  let statAt = statAlone;
  if (
    stat !== null &&
    statAt !== null &&
    Math.abs(statAt - nearAt) < LABEL_CLEAR
  ) {
    if (stat >= near) nearAt = Math.min(nearAt, statAt - LABEL_CLEAR);
    else statAt = nearAt - LABEL_CLEAR;
  }
  if (nearAt < 0 || (statAt !== null && statAt < 0)) {
    return { near: null, stat: statAlone };
  }
  return { near: nearAt, stat: statAt };
}

export function limitMark(scale: PlotScale, unit: MetricUnit): AxisMark | null {
  return scale.limit === null
    ? null
    : { at: scaleAt(scale, scale.limit), label: limitLabel(scale.limit, unit) };
}

export function nearMark(
  scale: PlotScale,
  near: number | null,
  unit: MetricUnit
): AxisMark | null {
  if (scale.limit === null || near === null) return null;
  if (near <= scale.floor || near >= scale.limit) return null;
  return { at: scaleAt(scale, near), label: nearLabel(near, unit) };
}

export function XY({
  range,
  lines,
  limit = null,
  near = null,
  stat = null,
  children,
}: {
  range: MetricsRange;
  lines: AxisLine[];
  limit?: AxisMark | null;
  near?: AxisMark | null;
  stat?: AxisMark | null;
  children: ReactNode;
}) {
  const placed = placeMarks(
    limit === null ? null : limit.at,
    near === null ? null : near.at,
    stat === null ? null : stat.at
  );
  const statAt = placed.stat;
  const nearAt = placed.near;
  // Skip gridlines that overlap a limit or warning dashed line.
  const dashed = (at: number) =>
    (limit !== null && Math.abs(at - limit.at) < 0.6) ||
    (near !== null && Math.abs(at - near.at) < 0.6);
  const touches = (at: number) =>
    (limit !== null && Math.abs(at - limit.at) < LABEL_CLEAR) ||
    (nearAt !== null && Math.abs(at - nearAt) < LABEL_CLEAR) ||
    (statAt !== null && Math.abs(at - statAt) < LABEL_CLEAR);
  return (
    <div className={s.xyWrap}>
      <div className={s.xy}>
        <div aria-hidden>
          {lines.map((line) =>
            dashed(line.at) ? null : (
              <i
                key={line.at}
                className={cx(s.gridLine, line.zero && s.gridZero)}
                style={{ bottom: percent(line.at) }}
              />
            )
          )}
        </div>
        <div aria-hidden>
          {lines.map((line) =>
            touches(line.at) ? null : (
              <span
                key={line.at}
                className={cx(s.yLabel, line.at < 1 && s.yLabelZero)}
                style={{ bottom: percent(line.at) }}
              >
                {line.label}
              </span>
            )
          )}
          {[
            { mark: limit, at: limit?.at, name: s.yLabelLimit, title: "Limit" },
            { mark: near, at: nearAt, name: s.yLabelNear, title: "Warning" },
            { mark: stat, at: statAt, name: s.yLabelStat },
          ].map(
            ({ mark, at, name, title }) =>
              mark !== null &&
              at !== null &&
              at !== undefined && (
                <span
                  key={name}
                  className={cx(s.yLabel, name)}
                  style={{ bottom: percent(at) }}
                  title={title}
                >
                  {mark.label}
                </span>
              )
          )}
        </div>
        {children}
      </div>
      <XAxis range={range} />
    </div>
  );
}

/* ── The plot, and the pointer's bucket in it ── */

interface HoverMark {
  chip: string;
  // Line y in percent from plot top.
  y?: number | null;
  level?: Level;
  // Internal edges of a stacked area, each in its band's colour.
  dots?: { y: number | null; color: string }[];
  // Column height in percent.
  col?: number | null;
}

const DOT_LEVEL: Record<Level, string | undefined> = {
  over: s.hdotOver,
  near: s.hdotNear,
  in: s.hdotIn,
  "": undefined,
};

function HoverMarks({
  plotId,
  n,
  slot,
  small,
  colKind,
  mark,
}: {
  plotId: string;
  n: number;
  slot: boolean;
  small: boolean;
  colKind?: "tight" | "wide" | "plain";
  mark: (_i: number) => HoverMark;
}) {
  const index = useHoverIndex();
  const here = useHoverHere(plotId);
  const on = index !== null && index < n;
  // Keep last position so marks fade out in place.
  const last = useRef<{ i: number; at: HoverMark }>({ i: 0, at: { chip: "" } });
  if (on && index !== null) last.current = { i: index, at: mark(index) };
  const { i, at } = last.current;
  const left = percent(((Math.min(i, n - 1) + 0.5) / n) * 100, 3);
  const flip = i > n * 0.55;
  const y = at.y === undefined ? null : at.y;
  const dotted = !slot && y !== null;
  return (
    <>
      <i
        className={cx(s.hand, slot && s.handSlot, on && s.handOn)}
        style={{ left }}
      />
      {at.dots?.map((dot) => (
        <i
          key={dot.color}
          className={cx(s.hdot, on && dot.y !== null && s.hdotOn)}
          style={{ left, top: percent(dot.y ?? 50), background: dot.color }}
        />
      ))}
      {!slot && !at.dots && (
        <i
          className={cx(
            s.hdot,
            DOT_LEVEL[at.level ?? ""],
            on && dotted && s.hdotOn
          )}
          style={{ left, top: percent(y ?? 50) }}
        />
      )}
      {colKind && (
        <i
          className={cx(
            s.hcol,
            colKind === "tight" && s.hcolTight,
            colKind === "wide" && s.hcolWide,
            on && !!at.col && s.hcolOn
          )}
          style={{ left, height: percent(at.col ?? 0, 1) }}
        />
      )}
      <span
        className={cx(
          s.chip,
          dotted && s.chipDot,
          small && s.chipSmall,
          flip && s.chipFlip,
          // The plot under the pointer says its bucket in the readout.
          on && !here && at.chip !== "" && s.chipOn
        )}
        style={{
          left,
          top: dotted
            ? `clamp(8px, ${percent(y ?? 50)}, calc(100% - 8px))`
            : undefined,
        }}
      >
        {at.chip}
      </span>
    </>
  );
}

// Keep charts in phase when they load or become visible at different times.
function syncFill(event: React.AnimationEvent<HTMLDivElement>) {
  event.currentTarget.style.setProperty(
    "--fill-delay",
    `-${event.timeStamp}ms`
  );
}

// Both styles mark the unfinished interval. The veil also dims line charts.
export function FillZone({
  kind,
  count,
  n,
  end = n,
}: {
  kind: "veil" | "edge";
  count: number;
  n: number;
  // Exclusive end of the interval.
  end?: number;
}) {
  if (count <= 0) return null;
  return (
    <div
      onAnimationStart={syncFill}
      className={cx(s.fill, kind === "edge" && s.fillEdge)}
      style={{
        right: percent(((n - end) / n) * 100),
        width: percent((Math.min(count, end) / n) * 100),
      }}
    />
  );
}

export function Plot({
  range,
  plotId,
  label,
  className,
  under = "weekends",
  fill,
  isFilling,
  slot = false,
  small = false,
  colKind,
  mark,
  readout,
  children,
}: {
  range: MetricsRange;
  plotId: string;
  label?: string;
  className?: string;
  under?: "weekends" | "days";
  fill: "veil" | "edge";
  isFilling: (_i: number) => boolean;
  // Highlight the bucket slot (columns, dots) instead of a line crosshair/dot.
  slot?: boolean;
  small?: boolean;
  colKind?: "tight" | "wide" | "plain";
  mark: (_i: number) => HoverMark;
  readout: (_i: number) => ReadoutContent;
  children: ReactNode;
}) {
  const n = range.n;
  const pointer = usePlotPointer(
    plotId,
    n,
    (i) => ({ time: bucketText(range, i), ...readout(i) }),
    label
  );
  // A slow run or retry can leave a finished bucket between pending ones.
  // Shade each uninterrupted group once, preserving the gaps.
  const zones = [];
  for (let i = 0; i < n; i++) {
    if (!isFilling(i)) continue;
    const start = i;
    while (i + 1 < n && isFilling(i + 1)) i++;
    zones.push(
      <FillZone
        key={start}
        kind={fill}
        n={n}
        end={i + 1}
        count={i + 1 - start}
      />
    );
  }
  return (
    <div
      className={cx(s.plot, className)}
      style={vars({ "--n": n })}
      {...pointer}
    >
      <Under range={range} kind={under} />
      {children}
      {zones}
      <HoverMarks
        plotId={plotId}
        n={n}
        slot={slot}
        small={small}
        colKind={colKind}
        mark={mark}
      />
    </div>
  );
}

/* ── Marks ── */

export const svgBox = (n: number) => ({
  viewBox: `0 0 ${n} 100`,
  preserveAspectRatio: "none" as const,
  "aria-hidden": true,
});

const AREA_CLASS = { in: s.aIn, near: s.aNear, over: s.aOver };
const LINE_CLASS = { in: s.lIn, near: s.lNear, over: s.lOver };

export function ZonedMarks({
  series,
  trend,
  scale,
  near,
  n,
  hollow,
}: {
  series: Series;
  trend: Series | null;
  scale: PlotScale;
  near: number | null;
  n: number;
  hollow: string;
}) {
  const id = useId().replace(/[^a-zA-Z0-9]/g, "");
  const paths = linePaths(series, scale, { bridge: true });
  const any = series.some((value) => value !== null && value !== undefined);
  const split = scale.limit === null ? null : yOf(scale, scale.limit);
  const nearAt = split === null || near === null ? null : yOf(scale, near);
  // A limit too far over the series to draw: all of it is within.
  const bands =
    split === null
      ? [{ level: "in" as const, top: -40, bottom: 140 }]
      : bandsOf(split, nearAt);
  const clips = (suffix: string) => (
    <defs>
      {bands.map((band) => (
        <clipPath key={band.level} id={`${id}${suffix}${band.level}`}>
          <rect
            x={0}
            y={band.top.toFixed(2)}
            width={n}
            height={(band.bottom - band.top).toFixed(2)}
          />
        </clipPath>
      ))}
    </defs>
  );
  const over = trend ? linePaths(trend, scale, { bridge: true }) : null;
  return (
    <>
      {any && paths.area && (
        <svg className={s.pv} {...svgBox(n)}>
          {clips("a")}
          {bands.map((band) => (
            <path
              key={band.level}
              className={AREA_CLASS[band.level]}
              d={paths.area}
              clipPath={`url(#${id}a${band.level})`}
            />
          ))}
        </svg>
      )}
      <svg className={cx(s.pv, s.zoned)} {...svgBox(n)}>
        {clips("l")}
        <LimitPaths scale={scale} near={near} n={n} />
        {any &&
          paths.line &&
          bands.map((band) => (
            <path
              key={band.level}
              className={cx(s.l, LINE_CLASS[band.level])}
              d={paths.line}
              clipPath={`url(#${id}l${band.level})`}
            />
          ))}
        {any && paths.points && (
          <>
            <path className={s.ptRing} d={paths.points} />
            {bands.map((band) => (
              <path
                key={band.level}
                className={cx(s.pt, LINE_CLASS[band.level])}
                d={paths.points}
                clipPath={`url(#${id}l${band.level})`}
              />
            ))}
          </>
        )}
      </svg>
      {!any && <span className={s.hollow}>{hollow}</span>}
      {over?.line && (
        <svg className={s.pv} {...svgBox(n)}>
          <path className={s.trend} d={over.line} />
        </svg>
      )}
    </>
  );
}

function LimitPaths({
  scale,
  near,
  n,
}: {
  scale: PlotScale;
  near: number | null;
  n: number;
}) {
  if (scale.limit === null) return null;
  const split = yOf(scale, scale.limit);
  const nearAt = near === null ? null : yOf(scale, near);
  return (
    <>
      <path className={s.limitLine} d={`M0 ${split.toFixed(2)}H${n}`} />
      {nearAt !== null && nearAt > split && nearAt < 100 && (
        <path className={s.nearLine} d={`M0 ${nearAt.toFixed(2)}H${n}`} />
      )}
    </>
  );
}

export function LimitLines(props: Parameters<typeof LimitPaths>[0]) {
  if (props.scale.limit === null) return null;
  return (
    <svg className={s.pv} {...svgBox(props.n)}>
      <LimitPaths {...props} />
    </svg>
  );
}

export function LineMarks({
  series,
  scale,
  n,
  step = false,
  area = "none",
}: {
  series: Series;
  scale: PlotScale;
  n: number;
  step?: boolean;
  area?: "wash" | "flat" | "none";
}) {
  const paths = linePaths(series, scale, { step });
  // Omit area when the series has gaps so breaks do not form cliffs.
  const whole = !series.some((value) => value === null || value === undefined);
  return (
    <>
      {area !== "none" && whole && paths.area && (
        <svg className={cx(s.pv, area === "wash" && s.wash)} {...svgBox(n)}>
          <path className={s.a} d={paths.area} />
        </svg>
      )}
      <svg className={s.pv} {...svgBox(n)}>
        {paths.line && <path className={s.l} d={paths.line} />}
        {paths.points && (
          <>
            <path className={s.ptRing} d={paths.points} />
            <path className={s.pt} d={paths.points} />
          </>
        )}
      </svg>
    </>
  );
}

// Column height in percent; non-zero values get a 3% minimum stub.
export function columnHeight(
  value: number | null | undefined,
  top: number
): number {
  return value ? Math.max(3, Math.min(100, (value / top) * 100)) : 0;
}

export function Columns({
  values,
  top,
  isFilling,
  kind = "plain",
}: {
  values: (number | null)[];
  top: number;
  isFilling: (_i: number) => boolean;
  kind?: "tight" | "wide" | "plain";
}) {
  return (
    <div
      className={cx(
        s.cols,
        kind === "tight" && s.colsTight,
        kind === "wide" && s.colsWide
      )}
      aria-hidden
    >
      {values.map((value, i) => (
        <i
          key={i}
          className={cx(
            s.col,
            !value && s.colNone,
            isFilling(i) && s.colFilling
          )}
          style={{ height: percent(columnHeight(value, top), 1) }}
        />
      ))}
    </div>
  );
}

interface StackPart {
  swatch: string;
  series: number[];
}

export function Stack({
  parts,
  share,
  top,
  n,
  flow = false,
  isFilling,
}: {
  parts: StackPart[];
  share: boolean;
  top: number;
  n: number;
  flow?: boolean;
  isFilling: (_i: number) => boolean;
}) {
  return (
    <div
      className={cx(s.stack, n > 40 && s.stackDense, flow && s.stackFlow)}
      aria-hidden
    >
      {Array.from({ length: n }, (_, i) => {
        const total = parts.reduce((sum, part) => sum + part.series[i], 0);
        if (!total) return <i key={i} />;
        const base = share ? total : top;
        return (
          <i key={i} className={cx(s.stackCol, isFilling(i) && s.colFilling)}>
            {parts.map((part, k) =>
              part.series[i] ? (
                <b
                  key={k}
                  className={cx(s.stackPart, part.swatch)}
                  style={{ height: percent((part.series[i] / base) * 100) }}
                />
              ) : null
            )}
          </i>
        );
      })}
    </div>
  );
}

// Dots are split round-robin across SVG path layers so overlapping dots
// darken each other while keeping element count bounded (even at 10k dots).
const DOT_LAYERS = 6;

// Single-event dots; values past scale.top sit hollow on the top edge.
export function Dots({
  events,
  scale,
  isFilling,
}: {
  events: TtrsEvents["events"];
  scale: PlotScale;
  isFilling: (_i: number) => boolean;
}) {
  // First DOT_LAYERS hold settled dots; the second half hold filling dots.
  const layers: string[] = Array.from({ length: 2 * DOT_LAYERS }, () => "");
  const off: number[] = [];
  events.forEach(({ x, bucket, minutes }, i) => {
    if (minutes > scale.top) {
      off.push(x);
      return;
    }
    const layer = (i % DOT_LAYERS) + (isFilling(bucket) ? DOT_LAYERS : 0);
    layers[layer] += `M${(x * 100).toFixed(2)} ${yOf(scale, minutes).toFixed(
      2
    )}h0`;
  });
  return (
    <div className={cx(s.dots, events.length > 300 && s.dotsMany)} aria-hidden>
      <svg className={s.pv} viewBox="0 0 100 100" preserveAspectRatio="none">
        {layers.map((d, k) =>
          d ? (
            <path
              key={k}
              className={cx(s.dotLayer, k >= DOT_LAYERS && s.dotFilling)}
              d={d}
            />
          ) : null
        )}
      </svg>
      {off.map((x, i) => (
        <i key={i} className={s.dotOff} style={{ left: percent(x * 100) }} />
      ))}
    </div>
  );
}
