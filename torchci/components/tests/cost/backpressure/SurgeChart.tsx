import { useTheme } from "@mui/material";
import { alpha, type Theme } from "@mui/material/styles";
import type { Day } from "lib/api/tests/cost/contracts";
import {
  markText,
  signed,
  weekdayLabel,
} from "lib/tests/cost/backpressure/card";
import {
  areaPath,
  gapConnectors,
  hoursText,
  laneRows,
  linePath,
  surgeGap,
  surgeReadout,
  surgeTicks,
  textWidth,
  type Viewport,
} from "lib/tests/cost/backpressure/chart";
import { ruleColors } from "lib/tests/cost/backpressure/colors";
import {
  dayLabel,
  decimalsApart,
  perCommit,
  perCommitTo,
  rangeText,
} from "lib/tests/cost/backpressure/format";
import type {
  RunResult,
  SeriesResult,
  SimEvent,
} from "lib/tests/cost/backpressure/types";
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

export interface SurgeChartProps {
  R: RunResult;
  rec: SeriesResult;
  vp: Viewport;
  provisionalFrom: Day;
  stack: Stack | null;
  isWhatIf: (_e: SimEvent) => boolean;
  individual: boolean;
  lastObserved: number | null;
}

// The surge rule's colors: the checked value a dark neutral, the
// reference a medium grey, the firing line the surge amber.
export function surgeInks(theme: Theme) {
  const dark = theme.palette.mode === "dark";
  return {
    checked: dark ? theme.palette.grey[300] : theme.palette.grey[800],
    reference: theme.palette.grey[500],
    fires: ruleColors(theme).surgeText,
    room: alpha(theme.palette.text.primary, dark ? 0.08 : 0.06),
    daily: alpha(theme.palette.text.secondary, 0.35),
  };
}

// The surge rule on one series: the last weekdays pooled (the checked
// value, markers on the weekdays checked, gaps over weekends), the 7-day
// reference before them (dotted across weekends), the firing line above it
// and the room before it fires between them, the daily values faint. Color
// only where it fires: ◆ where an Issue opens (its weekdays shaded, a bar
// at their level, a dotted drop to the reference, one label), ◇ where it
// fires while an Issue is already open. The day under the pointer shows
// both input windows.
export default function SurgeChart({
  R,
  rec,
  vp,
  provisionalFrom,
  stack,
  isWhatIf,
  individual,
  lastObserved,
}: SurgeChartProps) {
  const theme = useTheme();
  const colors = ruleColors(theme);
  const ink = surgeInks(theme);
  const [hover, setHover] = useState<number | null>(null);
  const P = R.P;
  const { i0, i1 } = vp;
  const muted = theme.palette.text.secondary;
  const paper = theme.palette.background.paper;
  const ticks = surgeTicks(rec, vp, stack !== null);
  const fireLine = Float64Array.from(rec.sR, (v, i) => v + rec.sthr[i]);
  const checked = `${P.sk} ${P.swd ? "weekdays" : "days"}`;
  const firstSurge = rec.events.find(
    (e) => e.type === "surge" && e.i >= i0 && e.i <= i1
  );

  const diamond = (x: number, y: number, s: number) =>
    `M${x},${y - s}L${x + s},${y}L${x},${y + s}L${x - s},${y}Z`;

  const marks = (g: Geom): ReactNode => {
    const { left, cx, Y, top, bottom } = g;
    const out: ReactNode[] = [];
    out.push(
      <path
        key="room"
        d={areaPath(fireLine, rec.sR, i0, i1, cx, Y)}
        fill={ink.room}
      />
    );
    if (stack)
      stack.edges.forEach((edge, k) =>
        out.push(
          <path
            key={`part${k}`}
            d={areaPath(edge.upper, edge.lower, i0, i1, cx, Y)}
            fill={stack.colors[k]}
            fillOpacity={0.5}
            stroke={paper}
            strokeWidth={1}
          />
        )
      );
    if (!stack)
      for (let i = i0; i <= i1; i++)
        if (Number.isFinite(rec.daily[i]))
          out.push(
            <circle
              key={`d${i}`}
              cx={cx(i)}
              cy={Y(rec.daily[i])}
              r={2.3}
              fill={ink.daily}
            />
          );
    // The day under the pointer: its checked weekdays and reference days.
    const hw = hover !== null ? surgeReadout(R, rec, hover) : null;
    if (hw !== null) {
      const r0 = Math.max(i0, hw.ref[0]);
      out.push(
        <g key="hover" pointerEvents="none">
          {hw.checked.map((j) => (
            <rect
              key={j}
              x={left(j)}
              y={top}
              width={g.slot}
              height={bottom - top}
              fill={alpha(colors.surge, 0.12)}
            />
          ))}
          {hw.ref[1] >= i0 && (
            <g stroke={ink.reference} strokeWidth={1.5}>
              <line
                x1={left(r0)}
                x2={left(hw.ref[1] + 1)}
                y1={Y(hw.vR)}
                y2={Y(hw.vR)}
                strokeWidth={4}
                opacity={0.6}
              />
              <line
                x1={left(r0)}
                x2={left(r0)}
                y1={Y(hw.vR) - 5}
                y2={Y(hw.vR) + 5}
              />
              <line
                x1={left(hw.ref[1] + 1)}
                x2={left(hw.ref[1] + 1)}
                y1={Y(hw.vR) - 5}
                y2={Y(hw.vR) + 5}
              />
            </g>
          )}
        </g>
      );
    }
    out.push(
      <path
        key="refGap"
        d={gapConnectors(rec.sR, i0, i1, cx, Y)}
        fill="none"
        stroke={ink.reference}
        strokeWidth={1.5}
        strokeDasharray="1.5 3"
      />,
      <path
        key="ref"
        d={linePath(rec.sR, i0, i1, cx, Y)}
        fill="none"
        stroke={ink.reference}
        strokeWidth={2}
      />,
      <path
        key="fireGap"
        d={gapConnectors(fireLine, i0, i1, cx, Y)}
        fill="none"
        stroke={ink.fires}
        strokeWidth={1.2}
        strokeDasharray="1.5 3"
        opacity={0.7}
      />,
      <path
        key="fire"
        d={linePath(fireLine, i0, i1, cx, Y)}
        fill="none"
        stroke={ink.fires}
        strokeWidth={1.4}
        strokeDasharray="6 4"
      />,
      <path
        key="checked"
        d={linePath(rec.sW, i0, i1, cx, Y)}
        fill="none"
        stroke={ink.checked}
        strokeWidth={1.5}
      />
    );
    const marked = new Set(
      rec.events
        .filter(
          (e) =>
            e.type === "surge" ||
            e.type === "surge_update" ||
            e.type === "surge_covered"
        )
        .map((e) => e.i)
    );
    for (let i = i0; i <= i1; i++)
      if (Number.isFinite(rec.sW[i]) && !marked.has(i))
        out.push(
          <circle
            key={`c${i}`}
            cx={cx(i)}
            cy={Y(rec.sW[i])}
            r={2.5}
            fill={ink.checked}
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
    // The triggers: ◇ where a breach adds no Issue; where an Issue opens,
    // ◆ with its weekdays shaded, a bar at their level and a dotted drop
    // to the reference. Their labels sit in the lane above the plot (with
    // a replacement by the sustained Issue), a leader down to each ◆.
    const lane: { e: SimEvent; x: number; text: string; y?: number }[] = [];
    for (const e of rec.events) {
      if (e.i < i0 || e.i > i1) continue;
      if (e.type === "surge_close") {
        lane.push({
          e,
          x: cx(e.i),
          text: markText(e, P, individual, isWhatIf(e)),
        });
        continue;
      }
      if (e.vW === undefined || e.vR === undefined) continue;
      const x = cx(e.i);
      const y = Y(e.vW);
      if (e.type === "surge_update" || e.type === "surge_covered") {
        out.push(
          <path
            key={`b${e.i}`}
            d={diamond(x, y, 4.5)}
            fill={paper}
            stroke={colors.surgeEdge}
            strokeWidth={1.4}
          />
        );
        continue;
      }
      if (e.type !== "surge") continue;
      const w = surgeReadout(R, rec, e.i);
      const days = w?.checked ?? [e.i];
      const a = Math.max(i0, days[0]);
      lane.push({ e, x, y, text: markText(e, P, individual, isWhatIf(e)) });
      out.push(
        <g key={`s${e.i}`}>
          {days
            .filter((j) => j >= i0)
            .map((j) => (
              <rect
                key={j}
                x={left(j)}
                y={top}
                width={g.slot}
                height={bottom - top}
                fill={alpha(colors.surge, 0.14)}
              />
            ))}
          <line
            x1={left(a)}
            x2={left(days[days.length - 1] + 1)}
            y1={y}
            y2={y}
            stroke={colors.surgeText}
            strokeWidth={3}
            opacity={0.8}
          />
          <line
            x1={x}
            x2={x}
            y1={Y(e.vR)}
            y2={y}
            stroke={colors.surgeText}
            strokeWidth={1.4}
            strokeDasharray="2 2"
          />
          <path
            d={diamond(x, y, 7)}
            fill={individual ? paper : colors.surge}
            stroke={colors.surgeEdge}
            strokeWidth={1.4}
          />
        </g>
      );
    }
    const places = laneRows(
      lane.map((l) => ({ x: l.x, w: textWidth(l.text, 11) })),
      g.plotW + LABELS_W - 4
    );
    lane.forEach((l, k) => {
      const p = places[k];
      const ty = 11 + p.row * 13;
      const replaced = l.e.type === "surge_close";
      const ink = replaced ? colors.sustainedText : colors.surgeText;
      out.push(
        <g key={`lane${l.e.type}${l.e.i}`}>
          <line
            x1={l.x}
            x2={l.x}
            y1={ty + 3}
            y2={l.y !== undefined ? l.y - 8 : top}
            stroke={replaced ? colors.sustained : colors.surgeText}
            strokeWidth={1}
            strokeDasharray={l.y !== undefined ? "1.5 2.5" : undefined}
          />
          <text
            x={p.tx}
            y={ty}
            fontSize={11}
            fontWeight={replaced ? 400 : 600}
            textAnchor={p.anchor}
            fill={ink}
            stroke={paper}
            strokeWidth={3}
            paintOrder="stroke"
          >
            {l.text}
          </text>
        </g>
      );
    });
    return out;
  };

  const tooltip = (i: number): TipContent => {
    const day = R.days[i];
    const w = surgeReadout(R, rec, i);
    const rows: TipContent["rows"] = [];
    if (w === null)
      rows.push({
        mark: <Mark kind="line" color={ink.checked} />,
        label: `Last ${checked}, pooled`,
        value: surgeGap(R, i),
      });
    else
      rows.push(
        {
          mark: <Mark kind="line" color={ink.checked} />,
          label: `Last ${checked} · ${w.checked
            .map((j) => weekdayLabel(R.days[j]))
            .join(", ")}`,
          value: perCommit(w.vW),
          strong: true,
        },
        {
          label: "Σ hours ÷ Σ pushes",
          value: `${hoursText(w.hours)} ÷ ${w.pushes}`,
        },
        {
          mark: <Mark kind="line" color={ink.reference} />,
          label: `${P.sref}-day reference · ${rangeText({
            from: R.days[w.ref[0]],
            to: R.days[w.ref[1]],
          })}`,
          value: perCommit(w.vR),
        },
        { label: "Rise", value: signed(w.rise), strong: w.fires },
        {
          mark: <Mark kind="line" color={ink.fires} dash="4 2" />,
          label: "Fires above",
          value: `${perCommit(w.vR + w.T)} · ${signed(w.T)}`,
        }
      );
    rows.push({
      mark: stack ? undefined : <Mark kind="dot" color={ink.daily} />,
      label: "Daily",
      value:
        R.pushes[i] > 0
          ? `${perCommit(rec.daily[i])} · ${R.pushes[i]} pushes`
          : R.available[i]
          ? "no pushes"
          : "no daily totals",
    });
    if (stack && w !== null)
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
          : undefined,
      value: w ? signed(w.rise) : undefined,
      rows,
    };
  };

  // The input windows lie at and before the day: the tooltip goes after
  // it, in the plot's half the checked value isn't in.
  const tipPlacement = (i: number, g: Geom): TipPlacement => {
    const v = Number.isFinite(rec.sW[i]) ? rec.sW[i] : rec.daily[i];
    const high = Number.isFinite(v) && g.Y(v) < g.top + PLOT_H / 2;
    return high ? "right-end" : "right-start";
  };

  let li = i1;
  while (li > i0 && !Number.isFinite(rec.sW[li])) li--;
  // The checked value and the firing line to the decimals that tell them
  // apart.
  const dl = decimalsApart(rec.sW[li], fireLine[li]);
  const rightLabels = [
    {
      value: fireLine[li],
      text: `fires above ${perCommitTo(fireLine[li], dl)}`,
      color: ink.fires,
    },
    {
      value: rec.sR[li],
      text: `${P.sref}-day ref ${perCommit(rec.sR[li])}`,
      color: ink.reference,
    },
    {
      value: rec.sW[li],
      text: `${checked} ${perCommitTo(rec.sW[li], dl)}`,
      color: ink.checked,
    },
  ];

  return (
    <ChartFrame
      R={R}
      vp={vp}
      ticks={ticks}
      provisionalFrom={provisionalFrom}
      ariaLabel={`Surge rule chart: last ${checked} pooled against the ${P.sref}-day reference`}
      hover={hover}
      onHover={setHover}
      start={firstSurge?.i ?? i1}
      rightLabels={rightLabels}
      tooltip={tooltip}
      tipPlacement={tipPlacement}
    >
      {marks}
    </ChartFrame>
  );
}
