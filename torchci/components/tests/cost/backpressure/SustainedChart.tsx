import { useTheme } from "@mui/material";
import { alpha } from "@mui/material/styles";
import { sideColor } from "components/tests/cost/trends/TrendBars";
import type { Day } from "lib/api/tests/cost/contracts";
import { markText } from "lib/tests/cost/backpressure/card";
import {
  areaPath,
  hoursText,
  laneRows,
  linePath,
  placeLabel,
  stepAreaPath,
  stepPath,
  sustainedReadout,
  sustainedTicks,
  textWidth,
  type Viewport,
} from "lib/tests/cost/backpressure/chart";
import { bucketColor, ruleColors } from "lib/tests/cost/backpressure/colors";
import {
  dayLabel,
  decimalsApart,
  perCommit,
  perCommitTo,
} from "lib/tests/cost/backpressure/format";
import type {
  RunResult,
  SeriesResult,
  SimEvent,
} from "lib/tests/cost/backpressure/types";
import { sustainedSpans } from "lib/tests/cost/backpressure/view";
import { type ReactNode, useState } from "react";
import ChartFrame, {
  dayTitle,
  type Geom,
  LABELS_W,
  Mark,
  PLOT_H,
  type Stack,
  type TipContent,
  type TipPlacement,
} from "./ChartFrame";

export interface SustainedChartProps {
  R: RunResult;
  rec: SeriesResult;
  vp: Viewport;
  provisionalFrom: Day;
  stack: Stack | null;
  isWhatIf: (_e: SimEvent) => boolean;
  individual: boolean;
  // The last observed day, marked when what-ifs or synthetic days are shown.
  lastObserved: number | null;
}

// The sustained rule on one series: the daily per-commit dots, the
// pooled line (dashed context before the evaluation start, solid after,
// drawn from the first day whose whole window is shown), the baseline B,
// the open and recovery lines, the floor band over B, the days an Issue is
// open, and ▲ opened / ▼ closed above the plot. The day under the pointer
// (by default the day an Issue opens) has its pooled days shaded and its
// sum written out.
export default function SustainedChart({
  R,
  rec,
  vp,
  provisionalFrom,
  stack,
  isWhatIf,
  individual,
  lastObserved,
}: SustainedChartProps) {
  const theme = useTheme();
  const colors = ruleColors(theme);
  const [hover, setHover] = useState<number | null>(null);
  const P = R.P;
  const { i0, i1, firstFull } = vp;
  const e0 = Math.max(i0, R.ev0);
  const hue = bucketColor(theme, rec.g.bucket);
  const lineColor = stack ? theme.palette.text.primary : hue;
  const grey = sideColor(theme, "a");
  const muted = theme.palette.text.secondary;
  const paper = theme.palette.background.paper;
  const ticks = sustainedTicks(R, rec, vp, stack !== null);
  const firstOpen = rec.events.find(
    (e) => e.type === "open" && e.i >= i0 && e.i <= i1
  );
  const shown = hover ?? firstOpen?.i ?? null;
  const win = `${P.win}-day pooled`;

  const marks = (g: Geom): ReactNode => {
    const { left, cx, Y, top, bottom } = g;
    const out: ReactNode[] = [];
    // The baseline window, and the evaluation start.
    if (R.bw1 >= i0 && R.bw0 <= i1) {
      const a = Math.max(i0, R.bw0);
      const b = Math.min(i1, R.bw1);
      out.push(
        <g key="bw" aria-hidden>
          <rect
            x={left(a)}
            y={top}
            width={left(b + 1) - left(a)}
            height={bottom - top}
            fill={alpha(theme.palette.primary.main, 0.05)}
          />
          <text
            x={left(a) + 4}
            y={top + 12}
            fontSize={10}
            fill={theme.palette.primary.main}
          >
            baseline window
          </text>
        </g>
      );
    }
    for (const span of sustainedSpans(rec)) {
      const a = Math.max(i0, span.open.i);
      const b = span.close ? span.close.i : i1 + 1;
      if (b <= i0 || a > i1) continue;
      out.push(
        <rect
          key={`span${span.open.i}`}
          x={left(a)}
          y={top}
          width={left(Math.min(b, i1 + 1)) - left(a)}
          height={bottom - top}
          fill={alpha(
            colors.sustained,
            theme.palette.mode === "dark" ? 0.16 : 0.1
          )}
        />
      );
    }
    // The floor band: B to B + floor, from the evaluation start.
    const floorTop = Float64Array.from(rec.baseL, (v) => v + rec.floor);
    out.push(
      <path
        key="floor"
        d={stepAreaPath(floorTop, rec.baseL, e0, i1, left, Y)}
        fill={`url(#${g.id}-hatch)`}
      />
    );
    if (stack)
      stack.edges.forEach((edge, k) =>
        out.push(
          <path
            key={`part${k}`}
            d={areaPath(edge.upper, edge.lower, firstFull, i1, cx, Y)}
            fill={stack.colors[k]}
            fillOpacity={0.55}
            stroke={paper}
            strokeWidth={1}
          />
        )
      );
    out.push(
      <path
        key="base"
        d={stepPath(rec.baseL, i0, i1, left, Y)}
        fill="none"
        stroke={grey}
        strokeWidth={1.5}
      />,
      <path
        key="close"
        d={stepPath(rec.closeL, e0, i1, left, Y)}
        fill="none"
        stroke={colors.recovery}
        strokeWidth={1.3}
        strokeDasharray="5 4"
      />,
      <path
        key="open"
        d={stepPath(rec.openL, e0, i1, left, Y)}
        fill="none"
        stroke={colors.sustained}
        strokeWidth={1.8}
        strokeDasharray="7 4"
      />
    );
    if (!stack)
      for (let i = i0; i <= i1; i++) {
        if (!Number.isFinite(rec.daily[i])) continue;
        const synthetic = i >= R.nR;
        out.push(
          <circle
            key={`d${i}`}
            cx={cx(i)}
            cy={Y(rec.daily[i])}
            r={2.75}
            fill={synthetic ? paper : hue}
            stroke={hue}
            strokeWidth={synthetic ? 1 : 0}
            opacity={0.5}
          />
        );
      }
    const evAt = Math.max(firstFull, e0);
    out.push(
      <path
        key="ctx"
        d={linePath(rec.roll, firstFull, Math.min(evAt, i1), cx, Y)}
        fill="none"
        stroke={lineColor}
        strokeWidth={2}
        strokeDasharray="4 3"
        opacity={0.55}
      />,
      <path
        key="roll"
        d={linePath(rec.roll, evAt, i1, cx, Y)}
        fill="none"
        stroke={lineColor}
        strokeWidth={2.4}
      />
    );
    if (R.ev0 > i0 && R.ev0 <= i1) {
      const x = left(R.ev0);
      out.push(
        <g key="ev0" aria-hidden>
          <line
            x1={x}
            x2={x}
            y1={top}
            y2={bottom}
            stroke={muted}
            strokeDasharray="2 3"
          />
          <text x={x + 4} y={bottom - 6} fontSize={10} fill={muted}>
            evaluated from {dayLabel(R.days[R.ev0])}
          </text>
        </g>
      );
    }
    if (lastObserved !== null && lastObserved >= i0 && lastObserved < i1) {
      const x = left(lastObserved + 1);
      out.push(
        <g key="obs" aria-hidden>
          <line
            x1={x}
            x2={x}
            y1={top - 4}
            y2={bottom}
            stroke={theme.palette.text.primary}
            strokeWidth={1}
          />
          <text
            x={x - 4}
            y={bottom - 6}
            fontSize={10}
            textAnchor="end"
            fill={theme.palette.text.primary}
          >
            last observed {dayLabel(R.days[lastObserved])}
          </text>
        </g>
      );
    }
    // The pooled days of the day shown and their sum.
    const lab = shown !== null ? pooledLabel(shown, g) : null;
    if (lab !== null && shown !== null) {
      const { a, y, text, spot } = lab;
      // A neutral wash and a bracket at the value, whatever the bucket's
      // hue, so it never reads as the baseline window or an open Issue.
      const ink = theme.palette.text.primary;
      out.push(
        <g key="win" pointerEvents="none">
          <rect
            x={left(a)}
            y={top}
            width={left(shown + 1) - left(a)}
            height={bottom - top}
            fill={alpha(ink, theme.palette.mode === "dark" ? 0.08 : 0.06)}
          />
          <path
            d={`M${left(a)},${y - 4}V${y}H${left(shown + 1)}V${y - 4}`}
            fill="none"
            stroke={ink}
            strokeWidth={1.5}
            opacity={0.75}
          />
          <text
            x={spot.x}
            y={y - 8}
            fontSize={11.5}
            fontWeight={600}
            textAnchor={spot.anchor}
            fill={theme.palette.text.primary}
            stroke={paper}
            strokeWidth={3}
            paintOrder="stroke"
          >
            {text}
          </text>
        </g>
      );
    }
    // ▲ opened and ▼ closed, above the plot.
    const lane = rec.events.filter(
      (e) => (e.type === "open" || e.type === "close") && e.i >= i0 && e.i <= i1
    );
    const places = laneRows(
      lane.map((e) => ({
        x: cx(e.i),
        w: textWidth(markText(e, P, individual, isWhatIf(e))),
      })),
      g.plotW + LABELS_W - 4
    );
    for (const [k, e] of lane.entries()) {
      const x = cx(e.i);
      const text = markText(e, P, individual, isWhatIf(e));
      const place = places[k];
      const y = 11 + place.row * 13;
      const up = e.type === "open";
      const color = up ? colors.sustained : colors.recovery;
      out.push(
        <g key={`m${e.type}${e.i}`}>
          <path
            d={
              up ? `M${x},${y - 8} l5,8 l-10,0 Z` : `M${x},${y} l5,-8 l-10,0 Z`
            }
            fill={individual ? paper : color}
            stroke={color}
            strokeWidth={individual ? 1.2 : 0}
          />
          <text
            x={place.tx}
            y={y}
            fontSize={11}
            textAnchor={place.anchor}
            fontWeight={up ? 600 : 400}
            fill={up ? colors.sustainedText : colors.recovery}
          >
            {text}
          </text>
        </g>
      );
    }
    return out;
  };

  // The day's pooled sum, written beside its window: before it when there
  // is room, never across the evaluation start or the last observed day;
  // its value to the decimals that tell it from the open line.
  const pooledLabel = (i: number, g: Geom) => {
    const w = sustainedReadout(R, rec, i);
    if (w === null || !Number.isFinite(w.value)) return null;
    const a = Math.max(i0, w.from);
    const d = i >= R.ev0 ? decimalsApart(w.value, rec.openL[i]) : 2;
    const text = `${win} on ${dayLabel(R.days[i])}: ${hoursText(w.hours)} ÷ ${
      w.pushes
    } pushes = ${perCommitTo(w.value, d)}`;
    const avoid = [
      ...(R.ev0 > i0 && R.ev0 <= i1 ? [g.left(R.ev0)] : []),
      ...(lastObserved !== null && lastObserved >= i0 && lastObserved < i1
        ? [g.left(lastObserved + 1)]
        : []),
    ];
    const spot = placeLabel(
      [
        { x: g.left(a) - 6, anchor: "end" },
        { x: g.left(i + 1) + 6, anchor: "start" },
        { x: g.left(i + 1), anchor: "end" },
        { x: g.left(a), anchor: "start" },
      ],
      textWidth(text, 11.5),
      avoid,
      0,
      g.plotW
    );
    const before = spot.anchor === "end" && spot.x < g.left(a);
    return { a, y: g.Y(w.value), text, spot, before };
  };
  // The tooltip on the other side of the day from that label, and level
  // with the plot's half the label isn't in.
  const tipPlacement = (i: number, g: Geom): TipPlacement => {
    const lab = pooledLabel(i, g);
    const side = lab === null || lab.before ? "right" : "left";
    const high = lab !== null && lab.y < g.top + PLOT_H / 2;
    return `${side}-${high ? "end" : "start"}`;
  };

  const tooltip = (i: number): TipContent => {
    const day = R.days[i];
    const w = sustainedReadout(R, rec, i);
    const known = w !== null && Number.isFinite(w.value);
    const rows: TipContent["rows"] = [
      {
        mark: <Mark kind="line" color={lineColor} />,
        label:
          w !== null
            ? `${win} · ${dayLabel(R.days[w.from])} – ${dayLabel(day)}`
            : win,
        value: known ? perCommit(w.value) : "insufficient history",
        strong: true,
      },
    ];
    if (known)
      rows.push({
        label: "Σ hours ÷ Σ pushes",
        value: `${hoursText(w.hours)} ÷ ${w.pushes}`,
      });
    rows.push({
      mark: stack ? undefined : <Mark kind="dot" color={alpha(hue, 0.6)} />,
      label: "Daily",
      value:
        R.pushes[i] > 0
          ? `${perCommit(rec.daily[i])} · ${R.pushes[i]} pushes`
          : R.available[i]
          ? "no pushes"
          : "no daily totals",
    });
    rows.push({
      mark: <Mark kind="line" color={grey} />,
      label: "Baseline B",
      value: perCommit(rec.baseL[i]),
    });
    if (i >= R.ev0)
      rows.push(
        {
          mark: <Mark kind="line" color={colors.sustained} dash="4 2" />,
          label: "Opens above",
          value: perCommit(rec.openL[i]),
        },
        {
          mark: <Mark kind="line" color={colors.recovery} dash="3 2" />,
          label: "Closes below",
          value: perCommit(rec.closeL[i]),
        }
      );
    if (stack)
      stack.parts.forEach((p, k) =>
        rows.push({
          mark: <Mark kind="box" color={stack.colors[k]} />,
          label: p.name,
          value: perCommit(stack.values[k][i]),
        })
      );
    return {
      title: dayTitle(day),
      tag:
        i >= R.nR
          ? "synthetic"
          : day >= provisionalFrom
          ? "provisional"
          : i < R.ev0
          ? "context"
          : undefined,
      value: known ? perCommit(w.value) : undefined,
      rows,
    };
  };

  // The pooled value and the lines it is read against to the decimals that
  // tell them apart.
  const dOpen = decimalsApart(rec.roll[i1], rec.openL[i1]);
  const dClose = decimalsApart(rec.roll[i1], rec.closeL[i1]);
  const rightLabels = [
    {
      value: rec.openL[i1],
      text: `opens ${perCommitTo(rec.openL[i1], dOpen)}`,
    },
    {
      value: rec.closeL[i1],
      text: `closes ${perCommitTo(rec.closeL[i1], dClose)}`,
    },
    {
      value: rec.baseL[i1] + rec.floor,
      text: `floor ${perCommit(rec.baseL[i1] + rec.floor)}`,
    },
    { value: rec.baseL[i1], text: `baseline ${perCommit(rec.baseL[i1])}` },
    {
      value: rec.roll[i1],
      text: `${P.win}-day ${perCommitTo(
        rec.roll[i1],
        Math.max(dOpen, dClose)
      )}`,
    },
  ];
  const labelColors = [
    colors.sustainedText,
    colors.recovery,
    muted,
    grey,
    stack ? theme.palette.text.primary : hue,
  ];

  return (
    <ChartFrame
      R={R}
      vp={vp}
      ticks={ticks}
      provisionalFrom={provisionalFrom}
      ariaLabel={`Sustained rule chart: ${win} h/commit per day`}
      hover={hover}
      onHover={setHover}
      start={firstOpen?.i ?? i1}
      rightLabels={rightLabels.map((l, k) => ({
        ...l,
        color: labelColors[k],
      }))}
      tooltip={tooltip}
      tipPlacement={tipPlacement}
    >
      {marks}
    </ChartFrame>
  );
}
