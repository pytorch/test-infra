import { Box, Paper, Popper, Typography, useTheme } from "@mui/material";
import { alpha } from "@mui/material/styles";
import type { Day } from "lib/api/tests/cost/contracts";
import {
  type Part,
  spreadLabels,
  tickText,
  type Viewport,
} from "lib/tests/cost/backpressure/chart";
import {
  provisionalBandColor,
  provisionalRuleColor,
} from "lib/tests/cost/backpressure/colors";
import { dow } from "lib/tests/cost/backpressure/engine";
import { dayLabel } from "lib/tests/cost/backpressure/format";
import type { RunResult } from "lib/tests/cost/backpressure/types";
import { GUTTER } from "lib/tests/cost/trendLayout";
import { weekendBandColor } from "lib/tests/gridColors";
import { useIsomorphicLayoutEffect } from "lib/tests/useIsomorphicLayoutEffect";
import {
  type KeyboardEvent,
  type PointerEvent,
  type ReactNode,
  useId,
  useRef,
  useState,
} from "react";

// The lane above the plot for the Issue marks, the plot, the day axis, and
// the room at the right for the lines' labels.
export const LANE_H = 30;
export const PLOT_H = 240;
const AXIS_H = 24;
export const LABELS_W = 116;

export interface Geom {
  id: string; // pattern ids: `${id}-hatch` (45° grey), `${id}-synthetic`
  i0: number;
  i1: number;
  slot: number;
  plotW: number; // the days' width, left of the labels
  left: (_i: number) => number; // a day's slot, left edge
  cx: (_i: number) => number; // its center
  Y: (_v: number) => number;
  top: number;
  bottom: number;
}

// A series split into its top parts: their colors, pooled values per day
// and stacked edges.
export interface Stack {
  parts: Part[];
  colors: string[];
  values: Float64Array[];
  edges: { lower: Float64Array; upper: Float64Array }[];
}

export interface RightLabel {
  value: number;
  text: string;
  color: string;
}

export interface TipRow {
  mark?: ReactNode;
  label: string;
  value: string;
  strong?: boolean;
}

export interface TipContent {
  title: string;
  tag?: string; // "provisional", "synthetic"
  value?: string;
  rows: TipRow[];
}

export type TipPlacement =
  | "left-start"
  | "right-start"
  | "left-end"
  | "right-end";

export interface ChartFrameProps {
  R: Pick<RunResult, "days" | "nR">;
  vp: Viewport;
  ticks: readonly number[];
  provisionalFrom: Day;
  ariaLabel: string;
  hover: number | null;
  onHover: (_i: number | null) => void;
  // Where the arrow keys start when nothing is hovered.
  start: number;
  rightLabels: readonly RightLabel[];
  tooltip: (_i: number) => TipContent | null;
  // Where the tooltip goes, to keep clear of a label the chart writes for
  // the day; by default the side away from the pointer, level with the
  // plot's top.
  tipPlacement?: (_i: number, _g: Geom) => TipPlacement;
  children: (_g: Geom) => ReactNode;
}

const WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
export const dayTitle = (day: Day): string =>
  `${WEEKDAYS[dow(day)]}, ${dayLabel(day)}`;

// A day chart drawn as the cost page's trend chart is: the y-axis in its
// own gutter, the plot's width measured, gridlines at nice ticks, weekend,
// provisional (a grey wash under a dashed rule) and synthetic (135°
// stripes) days shaded
// behind, Mondays labeled bold. The pointer (or the arrow keys) picks a
// day: a crosshair and a numbers-only tooltip. The marks are the
// children's, drawn on the frame's geometry.
export default function ChartFrame({
  R,
  vp,
  ticks,
  provisionalFrom,
  ariaLabel,
  hover,
  onHover,
  start,
  rightLabels,
  tooltip,
  tipPlacement,
  children,
}: ChartFrameProps) {
  const theme = useTheme();
  const id = useId().replace(/:/g, "");
  const boxRef = useRef<HTMLDivElement | null>(null);
  const svgRef = useRef<SVGSVGElement | null>(null);
  const [width, setWidth] = useState(960);
  useIsomorphicLayoutEffect(() => {
    const el = boxRef.current;
    if (el === null) return;
    const measure = () => {
      if (el.clientWidth > 0) setWidth(el.clientWidth);
    };
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  const { i0, i1 } = vp;
  const n = i1 - i0 + 1;
  const plotW = Math.max(120, width - LABELS_W);
  const slot = plotW / n;
  const top = LANE_H;
  const bottom = LANE_H + PLOT_H;
  const lo = ticks[0];
  const hi = ticks[ticks.length - 1];
  const g: Geom = {
    id,
    i0,
    i1,
    slot,
    plotW,
    left: (i) => (i - i0) * slot,
    cx: (i) => (i - i0 + 0.5) * slot,
    Y: (v) => bottom - ((v - lo) / (hi - lo || 1)) * PLOT_H,
    top,
    bottom,
  };
  const muted = theme.palette.text.secondary;
  const H = bottom + AXIS_H;

  const columns: ReactNode[] = [];
  const labels: ReactNode[] = [];
  const everyDay = slot >= 46;
  for (let i = i0; i <= i1; i++) {
    const day = R.days[i];
    const w = dow(day);
    const fill =
      i >= R.nR
        ? `url(#${id}-synthetic)`
        : day >= provisionalFrom
        ? provisionalBandColor(theme)
        : w === 0 || w === 6
        ? weekendBandColor(theme)
        : null;
    if (fill)
      columns.push(
        <rect
          key={day}
          x={g.left(i)}
          y={top}
          width={slot}
          height={PLOT_H}
          fill={fill}
        />
      );
    if (w === 1 || everyDay)
      labels.push(
        <text
          key={day}
          x={g.cx(i)}
          y={bottom + 15}
          fontSize={11}
          textAnchor="middle"
          fontWeight={w === 1 ? 600 : 400}
          fill={w === 1 ? theme.palette.text.primary : muted}
        >
          {dayLabel(day)}
        </text>
      );
  }

  // The provisional days' dashed rule along the plot's top, as the cost
  // page outlines a partial bar.
  let p0 = -1;
  for (let i = i0; i <= Math.min(i1, R.nR - 1); i++)
    if (R.days[i] >= provisionalFrom) {
      p0 = i;
      break;
    }
  if (p0 >= 0)
    columns.push(
      <line
        key="provisional"
        x1={g.left(p0)}
        x2={g.left(Math.min(i1, R.nR - 1) + 1)}
        y1={top + 0.5}
        y2={top + 0.5}
        stroke={provisionalRuleColor(theme)}
        strokeWidth={1.5}
        strokeDasharray="3 2"
      />
    );

  const placed = rightLabels.filter((l) => Number.isFinite(l.value));
  const rows = spreadLabels(
    placed.map((l) => g.Y(l.value)),
    13,
    top + 4,
    bottom
  );

  const at = (clientX: number): number | null => {
    const svg = svgRef.current;
    if (svg === null) return null;
    const x = clientX - svg.getBoundingClientRect().left;
    if (x < 0 || x > plotW + LABELS_W) return null;
    return i0 + Math.max(0, Math.min(n - 1, Math.floor(x / slot)));
  };
  const onPointerMove = (event: PointerEvent<SVGSVGElement>) => {
    const i = at(event.clientX);
    if (i !== hover) onHover(i);
  };
  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    const from = hover ?? start;
    if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
      event.preventDefault();
      const step = event.key === "ArrowLeft" ? -1 : 1;
      onHover(Math.max(i0, Math.min(i1, from + step)));
    } else if (event.key === "Escape") onHover(null);
  };

  const tip = hover !== null ? tooltip(hover) : null;
  const anchor =
    hover !== null && svgRef.current !== null
      ? {
          getBoundingClientRect: () => {
            const r = svgRef.current!.getBoundingClientRect();
            return new DOMRect(r.left + g.cx(hover), r.top + top, 0, PLOT_H);
          },
        }
      : null;

  return (
    <Box
      role="group"
      tabIndex={0}
      aria-label={ariaLabel}
      onKeyDown={onKeyDown}
      onBlur={() => onHover(null)}
      sx={{
        outline: "none",
        borderRadius: "4px",
        "&:focus-visible": {
          boxShadow: `0 0 0 2px ${alpha(theme.palette.primary.main, 0.5)}`,
        },
      }}
    >
      <Box sx={{ display: "flex", alignItems: "flex-start" }}>
        <Box sx={{ flex: "none", width: GUTTER }}>
          <svg
            width={GUTTER}
            height={H}
            aria-hidden
            style={{ display: "block" }}
          >
            <text
              x={GUTTER - 6}
              y={12}
              fontSize={10}
              textAnchor="end"
              fill={muted}
            >
              h/commit
            </text>
            {ticks.map((tk) => (
              <text
                key={tk}
                x={GUTTER - 6}
                y={g.Y(tk) + 4}
                fontSize={11}
                textAnchor="end"
                fill={muted}
              >
                {tickText(tk, ticks)}
              </text>
            ))}
          </svg>
        </Box>
        <Box ref={boxRef} sx={{ flex: "1 1 auto", minWidth: 0 }}>
          <svg
            ref={svgRef}
            width="100%"
            height={H}
            style={{
              display: "block",
              overflow: "visible",
              userSelect: "none",
              touchAction: "pan-y",
            }}
            onPointerMove={onPointerMove}
            onPointerLeave={() => onHover(null)}
          >
            <defs>
              <pattern
                id={`${id}-hatch`}
                patternUnits="userSpaceOnUse"
                width={5}
                height={5}
                patternTransform="rotate(45)"
              >
                <rect
                  width={1.4}
                  height={5}
                  fill={alpha(theme.palette.grey[500], 0.55)}
                />
              </pattern>
              <pattern
                id={`${id}-synthetic`}
                patternUnits="userSpaceOnUse"
                width={6}
                height={6}
                patternTransform="rotate(135)"
              >
                <rect width={1.2} height={6} fill={alpha(muted, 0.16)} />
              </pattern>
            </defs>
            <g aria-hidden>{columns}</g>
            <g aria-hidden>
              {ticks.map((tk) => (
                <line
                  key={tk}
                  x1={0}
                  x2={plotW}
                  y1={g.Y(tk)}
                  y2={g.Y(tk)}
                  stroke={theme.palette.divider}
                  strokeWidth={1}
                />
              ))}
            </g>
            {children(g)}
            {hover !== null && (
              <line
                x1={g.cx(hover)}
                x2={g.cx(hover)}
                y1={top}
                y2={bottom}
                stroke={alpha(theme.palette.text.primary, 0.45)}
                strokeWidth={1}
                pointerEvents="none"
              />
            )}
            <g aria-hidden>
              {placed.map((l, k) => (
                <text
                  key={l.text}
                  x={plotW + 6}
                  y={rows[k] + 4}
                  fontSize={11}
                  fill={l.color}
                  style={{ fontVariantNumeric: "tabular-nums" }}
                >
                  {l.text}
                </text>
              ))}
              {labels}
            </g>
          </svg>
        </Box>
      </Box>
      {tip !== null && anchor !== null && (
        <Popper
          open
          anchorEl={anchor}
          placement={
            hover === null
              ? "right-start"
              : tipPlacement
              ? tipPlacement(hover, g)
              : g.cx(hover) > plotW * 0.55
              ? "left-start"
              : "right-start"
          }
          modifiers={[{ name: "offset", options: { offset: [0, 10] } }]}
          sx={{ pointerEvents: "none", zIndex: theme.zIndex.tooltip }}
        >
          <Paper
            elevation={4}
            sx={{
              px: 1.5,
              py: 1,
              minWidth: 240,
              maxWidth: 360,
              border: `1px solid ${theme.palette.divider}`,
            }}
          >
            <Box
              sx={{ display: "flex", alignItems: "baseline", gap: 1, mb: 0.5 }}
            >
              <Typography variant="body2" sx={{ fontWeight: 600 }}>
                {tip.title}
              </Typography>
              {tip.tag && (
                <Typography variant="caption" color="text.secondary">
                  {tip.tag}
                </Typography>
              )}
              <Box sx={{ ml: "auto" }} />
              {tip.value && (
                <Typography
                  variant="body2"
                  sx={{ fontWeight: 600, fontVariantNumeric: "tabular-nums" }}
                >
                  {tip.value}
                </Typography>
              )}
            </Box>
            {tip.rows.map((r) => (
              <Box
                key={r.label}
                sx={{
                  display: "grid",
                  gridTemplateColumns: "12px 1fr auto",
                  alignItems: "center",
                  columnGap: 1,
                  typography: "caption",
                  lineHeight: "18px",
                  fontVariantNumeric: "tabular-nums",
                }}
              >
                <Box component="span" sx={{ display: "flex" }}>
                  {r.mark}
                </Box>
                <Box
                  component="span"
                  sx={{
                    color: "text.secondary",
                    overflow: "hidden",
                    textOverflow: "ellipsis",
                    whiteSpace: "nowrap",
                  }}
                >
                  {r.label}
                </Box>
                <Box
                  component="span"
                  sx={{
                    textAlign: "right",
                    fontWeight: r.strong ? 600 : 400,
                  }}
                >
                  {r.value}
                </Box>
              </Box>
            ))}
          </Paper>
        </Popper>
      )}
    </Box>
  );
}

// A small legend or tooltip mark: a line (solid or dashed), a dot, a box.
export function Mark({
  kind,
  color,
  dash,
  fill,
}: {
  kind: "line" | "dot" | "box";
  color: string;
  dash?: string;
  fill?: string;
}) {
  return (
    <svg width={16} height={10} aria-hidden style={{ flex: "none" }}>
      {kind === "line" && (
        <line
          x1={1}
          x2={15}
          y1={5}
          y2={5}
          stroke={color}
          strokeWidth={2}
          strokeDasharray={dash}
        />
      )}
      {kind === "dot" && <circle cx={8} cy={5} r={3} fill={color} />}
      {kind === "box" && (
        <rect
          x={2}
          y={1}
          width={12}
          height={8}
          rx={1.5}
          fill={fill ?? color}
          stroke={fill ? color : "none"}
          strokeWidth={0.5}
        />
      )}
    </svg>
  );
}
