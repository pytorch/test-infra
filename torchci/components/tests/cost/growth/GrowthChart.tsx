import { Box, ButtonBase, Paper, Tooltip, useTheme } from "@mui/material";
import { alpha } from "@mui/material/styles";
import GrowthTooltip from "components/tests/cost/growth/GrowthTooltip";
import { sideColor, sideText } from "components/tests/cost/trends/TrendBars";
import { addDays, type Day, type DayRange } from "lib/api/tests/cost/contracts";
import { CAPACITY_BUCKET_NAMES } from "lib/tests/cost/capacity";
import {
  baselinePlace,
  type BucketGrowth,
  type GrowthCalendar,
  type GrowthRange,
  rangeIncluding,
  type ShownDays,
} from "lib/tests/cost/growth";
import { bucketColor, chartInk, openColor } from "lib/tests/cost/growthColors";
import {
  axisTicks,
  baselineTabTexts,
  chartTicks,
  dayOffset,
  isWeekend,
  pctOver,
  pctText,
  perCommitText,
  placeLabels,
  RANGE_NAMES,
  tickText,
  weekdayLabel,
} from "lib/tests/cost/growthView";
import { dayLabel, DRAG_PX, rangeText } from "lib/tests/cost/select";
import { edgeZones } from "lib/tests/cost/trendLayout";
import { useIsomorphicLayoutEffect } from "lib/tests/useIsomorphicLayoutEffect";
import {
  type KeyboardEvent,
  type PointerEvent,
  type ReactNode,
  useEffect,
  useId,
  useRef,
  useState,
} from "react";

// The tab lane above the plot, as the Trends chart's, LANE px from the top.
const LANE = 4;
const TAB_H = 20;
// The plot's margins: the y-axis on the left, the direct labels and the
// strip's counts on the right, the tab lane on top.
const M = { l: 56, r: 172, t: LANE + TAB_H };
const PLOT_H = 300;
// Under the plot: the x ticks, then the strip's title and its rows.
const AXIS_H = 30;
const STRIP_TITLE_H = 26;
const ROW_H = 13;
const ROW_GAP = 5;
// Narrower than this the chart keeps its width and scrolls sideways.
const MIN_W = 760;
// A tab's and a pill's words at 11 px bold, px a character (TrendBars').
const CHAR_W = 6.4;
// Below the plot this far the pointer still takes gestures (the x ticks);
// the strip only hovers.
const AXIS_GESTURES = 16;

export interface GrowthChartProps {
  calendar: GrowthCalendar;
  shown: ShownDays;
  // The buckets drawn, in CAPACITY_BUCKETS order.
  growth: readonly BucketGrowth[];
  window: number;
  growthPct: number;
  baseline: DayRange | null;
  // A kept answer's chart, for other choices than the URL's: it takes no
  // gesture, and one under way is dropped.
  stale?: boolean;
  // A drag of the baseline: each range it reaches, then whether to keep
  // the last when the pointer lets go (Esc drops it).
  onBaselineDrag: (_range: DayRange) => void;
  onBaselineEnd: (_keep: boolean) => void;
  // A click: the baseline it places, kept at once.
  onBaseline: (_range: DayRange) => void;
  // The pill's click: Show wide enough to hold the baseline.
  onWiden: (_range: GrowthRange) => void;
}

// What the pointer is on: the band's tab (slides it), one of its edges
// (resizes it), anywhere else on the plot or the lane (a click places a
// band, a drag draws one), or the strip (only hovers).
type Role =
  | { kind: "draw" }
  | { kind: "tab" }
  | { kind: "edge"; edge: "from" | "to" }
  | { kind: "none" };

interface Hover {
  k: number;
  role: Role;
  touch: boolean;
}

interface Drag {
  role: Role;
  cx0: number;
  // The shown day pressed, and it kept to the days with data.
  kp: number;
  k0: number;
  // The baseline's days when pressed, as shown days.
  b0: number;
  b1: number;
  moved: boolean;
  last: string | null;
  pointerId: number;
}

// One chart, one y-axis in h/commit, ODS style, over the days shown: each
// bucket's N-day pooled value as a line over its faint daily ratios
// (lighter on weekends, whose few pushes make them noisy), its baseline,
// its open line dashed in the bucket's color and red markers where the
// value is above it. Direct labels name the lines at their ends, and with
// one bucket drawn its open line and baseline too. Days before the owner's
// first day with data are hatched. Under the plot the "exceeds projected
// growth" strip, one row per bucket, an alert history sharing the plot's
// days.
//
// The baseline range is a band as the Trends chart draws its A and B
// (TrendBars): tinted behind the lines, its tab in a lane above the plot,
// edge knobs while the pointer is over the chart; dragging the tab slides
// it, an edge resizes it, a drag elsewhere draws a new one, and a click
// places one of the same length starting at that day, its ghost shown under
// the pointer. Drags are shown as they move and kept when let go; Esc drops
// one. A band starting before the days shown is drawn cut off; one wholly
// before them is a "◂ Baseline" pill at the lane's left that widens Show.
// The band marks only the buckets whose baseline is computed from it: one
// typed in is drawn across the plot. The pointer (or the arrow keys) shows
// a crosshair through the plot and the strip and a tooltip of the day.
export default function GrowthChart({
  calendar,
  shown,
  growth,
  window,
  growthPct,
  baseline,
  stale = false,
  onBaselineDrag,
  onBaselineEnd,
  onBaseline,
  onWiden,
}: GrowthChartProps) {
  const theme = useTheme();
  const dark = theme.palette.mode === "dark";
  const ink = chartInk(theme);
  const red = openColor(theme);
  const base = sideColor(theme, "a");
  const baseText = sideText(theme, "a");
  const hatchId = `hatch${useId().replace(/:/g, "")}`;
  const wrapRef = useRef<HTMLDivElement>(null);
  const svgRef = useRef<SVGSVGElement>(null);
  // The column's width; the chart's is at least MIN_W.
  const [room, setRoom] = useState(1200);
  const [hover, setHover] = useState<Hover | null>(null);
  const drag = useRef<Drag | null>(null);
  const [dragging, setDragging] = useState<Role | null>(null);

  useIsomorphicLayoutEffect(() => {
    const el = wrapRef.current;
    if (el === null) return;
    const measure = () => {
      if (el.clientWidth > 0) setRoom(el.clientWidth);
    };
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  // The tab's plain tooltip, after the pointer rests on it 600 ms.
  const [tabTip, setTabTip] = useState(false);
  const onTab = hover?.role.kind === "tab" && dragging === null;
  useEffect(() => {
    if (!onTab) {
      setTabTip(false);
      return;
    }
    const timer = setTimeout(() => setTabTip(true), 600);
    return () => clearTimeout(timer);
  }, [onTab]);

  // Gone stale: a drag under way is dropped (the panel drops what it
  // showed) and the crosshair cleared.
  useEffect(() => {
    if (!stale) return;
    const d = drag.current;
    drag.current = null;
    setDragging(null);
    setHover(null);
    try {
      if (d !== null) svgRef.current?.releasePointerCapture?.(d.pointerId);
    } catch {
      // Released already.
    }
  }, [stale]);

  // Shown day k is calendar day k + offset; kData is the first with data.
  const ns = shown.days.length;
  const offset = shown.offset;
  const kData = Math.max(0, -offset);
  const W = Math.max(MIN_W, room);
  const scrolls = room < MIN_W;
  const pw = W - M.l - M.r;
  const step = ns > 0 ? pw / ns : pw;
  const x0 = (k: number) => M.l + k * step;
  const xc = (k: number) => M.l + (k + 0.5) * step;
  const plotR = M.l + pw;
  const plotB = M.t + PLOT_H;
  const stripTop = plotB + AXIS_H + STRIP_TITLE_H;
  const H = stripTop + growth.length * (ROW_H + ROW_GAP) + 2;
  const lx = plotR + 10;
  const dayAt = (k: number): Day => addDays(shown.range.from, k);

  const ticks = chartTicks(growth, Math.max(0, offset));
  const yTop = ticks[ticks.length - 1];
  const y = (v: number) => M.t + PLOT_H - (v / yTop) * PLOT_H;

  // ── The band: drawn while a bucket drawn takes its baseline from it ──
  const bandOn = baseline !== null && growth.some((g) => !g.entered);
  const before =
    bandOn &&
    baseline !== null &&
    baselinePlace(baseline, shown.range) === "before";
  const b0 = baseline === null ? 0 : dayOffset(shown.range.from, baseline.from);
  const b1 = baseline === null ? 0 : dayOffset(shown.range.from, baseline.to);
  const span =
    bandOn && !before
      ? {
          x0: x0(Math.max(0, b0)),
          x1: x0(Math.min(ns - 1, b1) + 1),
          clipped: b0 < 0,
        }
      : null;
  const pill =
    before && baseline !== null
      ? {
          text: `◂ Baseline · ${rangeText(baseline)}`,
          to: rangeIncluding(baseline, calendar.end),
        }
      : null;
  let tab: { text: string; x: number; w: number } | null = null;
  if (span !== null && baseline !== null) {
    for (const text of baselineTabTexts(baseline)) {
      const w = text.length * CHAR_W + 14;
      if (w <= pw || text === "Baseline") {
        tab = { text, w, x: Math.max(M.l, Math.min(span.x0, plotR - w)) };
        break;
      }
    }
  }

  // ── Gestures, in shown days: they reach the days with data shown ──
  // The svg is drawn at its own px (as the Trends chart's, no viewBox): a
  // pointer's offset in its box is the chart's x and y at any width.
  const local = (e: { clientX: number; clientY: number }) => {
    const box = svgRef.current?.getBoundingClientRect();
    if (!box) return { x: 0, y: 0 };
    return { x: e.clientX - box.left, y: e.clientY - box.top };
  };
  const kAt = (x: number) => Math.floor((x - M.l) / step);
  // The day boundary nearest x, as the day after it.
  const edgeAt = (x: number) => Math.round((x - M.l) / step);
  const clampK = (k: number) => Math.max(kData, Math.min(ns - 1, k));
  // A band of len days starting at day s, kept inside the days with data.
  const bandAt = (s: number, len: number): [number, number] => {
    const start = Math.max(kData, Math.min(ns - len, s));
    return [start, Math.min(ns - 1, start + len - 1)];
  };
  // What a click at day k places (its ghost), or null where it would
  // change nothing.
  const placeAt = (k: number): [number, number] | null => {
    if (k < kData || k > ns - 1 || baseline === null) return null;
    const r = bandAt(k, b1 - b0 + 1);
    return r[0] === b0 && r[1] === b1 ? null : r;
  };
  const roleAt = (x: number, yy: number, touch: boolean): Role => {
    if (!bandOn || yy > plotB + AXIS_GESTURES) return { kind: "none" };
    if (yy < M.t) {
      if (tab !== null && x >= tab.x && x <= tab.x + tab.w) {
        return { kind: "tab" };
      }
      return { kind: "draw" };
    }
    if (span !== null) {
      const { inside, outside } = edgeZones(step, touch);
      if (!span.clipped && x >= span.x0 - outside && x <= span.x0 + inside) {
        return { kind: "edge", edge: "from" };
      }
      if (x >= span.x1 - inside && x <= span.x1 + outside) {
        return { kind: "edge", edge: "to" };
      }
    }
    return { kind: "draw" };
  };

  const onPointerDown = (e: PointerEvent<SVGSVGElement>) => {
    if (stale || e.button !== 0 || ns === 0) return;
    const p = local(e);
    const role = roleAt(p.x, p.y, e.pointerType === "touch");
    const k = kAt(p.x);
    if (role.kind === "none") return;
    if (role.kind === "draw" && (k < kData || k > ns - 1)) return;
    drag.current = {
      role,
      cx0: e.clientX,
      kp: k,
      k0: clampK(k),
      b0,
      b1,
      moved: false,
      last: null,
      pointerId: e.pointerId,
    };
    try {
      e.currentTarget.setPointerCapture(e.pointerId);
    } catch {
      // A synthetic event has no pointer to capture.
    }
    // Focused for Esc, without the keyboard's ring.
    e.currentTarget.setAttribute?.("data-pointer-focus", "");
    e.currentTarget.focus?.({ preventScroll: true });
    e.preventDefault();
  };
  const onPointerMove = (e: PointerEvent<SVGSVGElement>) => {
    if (ns === 0) return;
    const p = local(e);
    const d = drag.current;
    if (d !== null) {
      if (!d.moved) {
        if (Math.abs(e.clientX - d.cx0) < DRAG_PX) return;
        d.moved = true;
        setDragging(d.role);
        setHover(null);
      }
      let r: [number, number];
      if (d.role.kind === "edge" && d.role.edge === "from") {
        const k = clampK(edgeAt(p.x));
        r = [Math.min(k, d.b1), d.b1];
      } else if (d.role.kind === "edge") {
        const k = clampK(edgeAt(p.x) - 1);
        r = [d.b0, Math.max(k, d.b0)];
      } else if (d.role.kind === "tab") {
        r = bandAt(d.b0 + (kAt(p.x) - d.kp), d.b1 - d.b0 + 1);
      } else {
        const k = clampK(kAt(p.x));
        r = [Math.min(d.k0, k), Math.max(d.k0, k)];
      }
      const key = `${r[0]}..${r[1]}`;
      if (key !== d.last) {
        d.last = key;
        onBaselineDrag({ from: dayAt(r[0]), to: dayAt(r[1]) });
      }
      return;
    }
    const k = kAt(p.x);
    if (k < 0 || k > ns - 1 || p.y < 0 || p.y > H) {
      setHover(null);
      return;
    }
    const touch = e.pointerType === "touch";
    const role = roleAt(p.x, p.y, touch);
    setHover((h) =>
      h !== null &&
      h.k === k &&
      h.touch === touch &&
      JSON.stringify(h.role) === JSON.stringify(role)
        ? h
        : { k, role, touch }
    );
  };
  const endDrag = (e: PointerEvent<SVGSVGElement> | null, keep: boolean) => {
    const d = drag.current;
    if (d === null) return;
    drag.current = null;
    setDragging(null);
    try {
      svgRef.current?.releasePointerCapture?.(d.pointerId);
    } catch {
      // Released already.
    }
    if (d.moved) {
      onBaselineEnd(keep);
    } else if (keep && d.role.kind === "draw") {
      // A click places what its ghost showed.
      const r = placeAt(d.k0);
      if (r !== null) onBaseline({ from: dayAt(r[0]), to: dayAt(r[1]) });
    }
    if (e !== null) {
      const p = local(e);
      const k = kAt(p.x);
      setHover(
        k >= 0 && k < ns
          ? {
              k,
              role: roleAt(p.x, p.y, e.pointerType === "touch"),
              touch: false,
            }
          : null
      );
    }
  };
  const onKeyDown = (e: KeyboardEvent<SVGSVGElement>) => {
    e.currentTarget.removeAttribute("data-pointer-focus");
    if (ns === 0) return;
    if (e.key === "Escape") {
      if (drag.current !== null) {
        endDrag(null, false);
        e.preventDefault();
        e.stopPropagation();
      } else setHover(null);
    } else if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
      // The arrows step the crosshair, never the baseline.
      const by = e.key === "ArrowLeft" ? -1 : 1;
      setHover((h) => ({
        k: Math.max(0, Math.min(ns - 1, h === null ? ns - 1 : h.k + by)),
        role: { kind: "none" },
        touch: false,
      }));
      e.preventDefault();
    }
  };

  // ── The marks ──
  const o: ReactNode[] = [];
  const hatchW = x0(kData) - M.l;
  o.push(
    <defs key="defs">
      <pattern
        id={hatchId}
        width={7}
        height={7}
        patternUnits="userSpaceOnUse"
        patternTransform="rotate(45)"
      >
        <line x1={0} y1={0} x2={0} y2={7} stroke={ink.hatch} strokeWidth={2} />
      </pattern>
    </defs>
  );
  if (span !== null) {
    o.push(
      <rect
        key="band"
        x={span.x0}
        y={LANE}
        width={span.x1 - span.x0}
        height={plotB - LANE}
        fill={alpha(base, dark ? 0.14 : 0.08)}
      />
    );
  }
  // Days before the owner's first day with data, in the plot and the strip.
  if (hatchW > 0) {
    o.push(
      <rect
        key="hatch"
        x={M.l}
        y={M.t}
        width={hatchW}
        height={PLOT_H}
        fill={`url(#${hatchId})`}
      />
    );
    if (growth.length > 0) {
      o.push(
        <rect
          key="hatchstrip"
          x={M.l}
          y={stripTop}
          width={Math.max(0, hatchW - 1)}
          height={growth.length * (ROW_H + ROW_GAP) - ROW_GAP}
          fill={`url(#${hatchId})`}
        />
      );
    }
  }

  const tickStep = ticks.length > 1 ? ticks[1] - ticks[0] : 1;
  ticks.forEach((v) => {
    const yy = y(v);
    o.push(
      <line
        key={`g${v}`}
        x1={M.l}
        x2={plotR}
        y1={yy}
        y2={yy}
        stroke={v === 0 ? ink.axis : ink.grid}
      />,
      <text
        key={`t${v}`}
        x={M.l - 8}
        y={yy + 4}
        textAnchor="end"
        fontSize={11}
        fill={ink.text2}
      >
        {tickText(v, tickStep)}
      </text>
    );
  });
  o.push(
    <text key="unit" x={2} y={M.t - 8} fontSize={11} fill={ink.text2}>
      h/commit
    </text>
  );
  if (span !== null) {
    o.push(
      <rect
        key="bandtop"
        x={span.x0}
        y={M.t}
        width={span.x1 - span.x0}
        height={2}
        fill={base}
      />
    );
  }

  // The x ticks.
  for (const t of axisTicks(shown.days, step)) {
    o.push(
      <line
        key={`w${t.index}`}
        x1={x0(t.index)}
        x2={x0(t.index)}
        y1={M.t}
        y2={plotB}
        stroke={ink.grid}
      />
    );
    if (t.label !== null) {
      o.push(
        <text
          key={`wt${t.index}`}
          x={t.month ? x0(t.index) + 3 : xc(t.index)}
          y={plotB + 20}
          fontSize={11}
          textAnchor={t.month ? "start" : "middle"}
          fill={ink.text2}
        >
          {t.label}
        </text>
      );
    }
  }

  // Each bucket drawn: its daily dots, baseline, open line and value line.
  const dotR = Math.max(1.6, Math.min(4, step * 0.36));
  const enteredLabels: { g: BucketGrowth; y: number }[] = [];
  for (const g of growth) {
    const color = bucketColor(theme, g.bucket);
    for (let k = kData; k < ns; k++) {
      const v = g.daily[k + offset];
      if (v === null) continue;
      const weekend = isWeekend(shown.days[k]);
      const filling = calendar.filling[k + offset];
      o.push(
        <circle
          key={`d${g.bucket}${k}`}
          cx={xc(k)}
          cy={y(v)}
          r={weekend ? dotR * 0.8 : dotR}
          fill={color}
          fillOpacity={(weekend ? 0.13 : 0.26) * (filling ? 0.5 : 1)}
        />
      );
    }
    if (g.baseline !== null) {
      const yb = y(g.baseline);
      const guide = (a: number, b: number, key: string) =>
        b - a > 0.5 && (
          <line
            key={key}
            x1={a}
            x2={b}
            y1={yb}
            y2={yb}
            stroke={color}
            strokeOpacity={0.5}
            strokeDasharray="1.5 3"
          />
        );
      const thick = (a: number, b: number) => (
        <line
          key={`b${g.bucket}`}
          x1={a}
          x2={b}
          y1={yb}
          y2={yb}
          stroke={color}
          strokeOpacity={0.45}
          strokeWidth={4}
        />
      );
      if (g.entered) {
        o.push(thick(M.l, plotR));
        enteredLabels.push({ g, y: yb });
      } else if (span !== null) {
        o.push(
          guide(M.l, span.x0, `bl${g.bucket}`),
          guide(span.x1, plotR, `br${g.bucket}`),
          thick(span.x0, span.x1)
        );
      } else {
        o.push(guide(M.l, plotR, `bl${g.bucket}`));
      }
    }
    if (g.open !== null) {
      o.push(
        <line
          key={`o${g.bucket}`}
          x1={M.l}
          x2={plotR}
          y1={y(g.open)}
          y2={y(g.open)}
          stroke={color}
          strokeWidth={1.75}
          strokeDasharray="7 5"
        />
      );
    }
    let d = "";
    let pen = false;
    for (let k = kData; k < ns; k++) {
      const v = g.value[k + offset];
      if (v === null) {
        pen = false;
        continue;
      }
      d += `${pen ? "L" : "M"}${xc(k).toFixed(1)} ${y(v).toFixed(1)}`;
      pen = true;
    }
    o.push(
      <path
        key={`v${g.bucket}`}
        d={d}
        fill="none"
        stroke={color}
        strokeWidth={2}
        strokeLinejoin="round"
        strokeLinecap="round"
      />
    );
  }
  if (shown.dataFrom !== null && calendar.start < shown.dataFrom) {
    const words = `no owner data before ${dayLabel(shown.dataFrom)}`;
    const w = words.length * 5.9 + 16;
    const cx = M.l + hatchW / 2;
    if (hatchW > w + 8) {
      o.push(
        <rect
          key="nodata"
          x={cx - w / 2}
          y={plotB - 30}
          width={w}
          height={20}
          rx={10}
          fill={ink.surface}
          fillOpacity={0.92}
        />,
        <text
          key="nodatat"
          x={cx}
          y={plotB - 16}
          fontSize={11.5}
          textAnchor="middle"
          fill={ink.text2}
        >
          {words}
        </text>
      );
    }
  }
  for (const e of enteredLabels) {
    const words = `entered · ${perCommitText(e.g.baseline)}`;
    o.push(
      <rect
        key={`el${e.g.bucket}`}
        x={M.l + 4}
        y={e.y - 19}
        width={words.length * 5.6 + 10}
        height={15}
        rx={3}
        fill={ink.surface}
        fillOpacity={0.9}
      />,
      <text
        key={`elt${e.g.bucket}`}
        x={M.l + 9}
        y={e.y - 8}
        fontSize={11}
        fontWeight={500}
        fill={ink.text2}
      >
        {words}
      </text>
    );
  }
  // The days above the open line, over every line.
  for (const g of growth) {
    for (let k = kData; k < ns; k++) {
      const v = g.value[k + offset];
      if (!g.above[k + offset] || v === null) continue;
      o.push(
        <circle
          key={`a${g.bucket}${k}`}
          cx={xc(k)}
          cy={y(v)}
          r={4.75}
          fill={red}
          stroke={ink.surface}
          strokeWidth={2}
        />
      );
    }
  }

  // Direct labels at the lines' ends, pushed apart; with one bucket drawn,
  // its open line and baseline too.
  const one = growth.length === 1;
  const labels: {
    kind: "value" | "open" | "base";
    g: BucketGrowth;
    y: number;
    from: { x: number; y: number };
    above: number;
    below: number;
  }[] = [];
  for (const g of growth) {
    const k = g.latest === null ? -1 : g.latest.index - offset;
    if (g.latest !== null && k >= 0) {
      labels.push({
        kind: "value",
        g,
        y: y(g.latest.value),
        from: { x: xc(k) + 4, y: y(g.latest.value) },
        above: 8,
        below: 21,
      });
    }
    if (one && g.open !== null && g.baseline !== null) {
      const end = { x: plotR - step / 2 + 4 };
      labels.push({
        kind: "open",
        g,
        y: y(g.open),
        from: { ...end, y: y(g.open) },
        above: 7,
        below: 6,
      });
      labels.push({
        kind: "base",
        g,
        y: y(g.baseline),
        from: { ...end, y: y(g.baseline) },
        above: 7,
        below: 6,
      });
    }
  }
  const placed = placeLabels(labels, M.t + 2, plotB - 2);
  labels.forEach((l, k) => {
    const yy = placed[k];
    const color = bucketColor(theme, l.g.bucket);
    const key = `${l.kind}${l.g.bucket}`;
    // A leader from the line's end when the label moved off it, or when
    // the last value is not on the last day (that day still filling).
    const early =
      l.kind === "value" && (l.g.latest?.index ?? 0) - offset < ns - 1;
    if (Math.abs(yy - l.y) > 2 || early) {
      o.push(
        <path
          key={`lead${key}`}
          d={`M${l.from.x} ${l.from.y} L${lx - 2} ${yy}`}
          stroke={ink.text3}
          fill="none"
        />
      );
    }
    if (l.kind === "value" && l.g.latest !== null) {
      o.push(
        <line
          key={`sw${key}`}
          x1={lx}
          x2={lx + 14}
          y1={yy}
          y2={yy}
          stroke={color}
          strokeWidth={2.5}
          strokeLinecap="round"
        />,
        <text
          key={`n${key}`}
          x={lx + 20}
          y={yy + 4}
          fontSize={12}
          fontWeight={500}
          fill={ink.text}
        >
          {CAPACITY_BUCKET_NAMES[l.g.bucket]}
        </text>,
        <text
          key={`s${key}`}
          x={lx + 20}
          y={yy + 18}
          fontSize={11.5}
          fill={ink.text2}
        >
          {perCommitText(l.g.latest.value)} h/commit ·{" "}
          {pctText(pctOver(l.g.latest.value, l.g.baseline))}
        </text>
      );
    } else if (l.kind === "open") {
      o.push(
        <line
          key={`sw${key}`}
          x1={lx}
          x2={lx + 14}
          y1={yy}
          y2={yy}
          stroke={color}
          strokeWidth={1.75}
          strokeDasharray="4 3"
        />,
        <text
          key={`n${key}`}
          x={lx + 20}
          y={yy + 4}
          fontSize={11.5}
          fill={ink.text2}
        >
          open {perCommitText(l.g.open)} (
          {l.g.floorBinds ? "floor" : `+${growthPct}%`})
        </text>
      );
    } else {
      o.push(
        <line
          key={`sw${key}`}
          x1={lx}
          x2={lx + 14}
          y1={yy}
          y2={yy}
          stroke={color}
          strokeOpacity={0.5}
          strokeWidth={4}
        />,
        <text
          key={`n${key}`}
          x={lx + 20}
          y={yy + 4}
          fontSize={11.5}
          fill={ink.text2}
        >
          baseline {perCommitText(l.g.baseline)}
          {l.g.entered ? " · entered" : ""}
        </text>
      );
    }
  });

  // The band's tab, in the lane above the plot, gripped while under the
  // pointer or sliding.
  const tabHot =
    dragging?.kind === "tab" || (hover?.role.kind === "tab" && !dragging);
  if (tab !== null && baseline !== null) {
    o.push(
      <Tooltip
        key="tab"
        open={tabTip}
        title={`Baseline · ${rangeText(baseline, false)} · ${
          b1 - b0 + 1
        } days · drag to slide it`}
        placement="top"
        disableInteractive
        disableHoverListener
        disableFocusListener
        disableTouchListener
      >
        <g
          data-tab
          style={{ cursor: dragging?.kind === "tab" ? "grabbing" : "grab" }}
        >
          <rect
            x={tab.x}
            y={LANE + 2}
            width={tab.w}
            height={TAB_H - 4}
            rx={3}
            fill={base}
          />
          <text
            x={tab.x + 7}
            y={LANE + TAB_H - 6}
            fontSize={11}
            fontWeight={700}
            fill={baseText}
          >
            {tab.text}
          </text>
          {tabHot && (
            <text
              x={tab.x + tab.w - 9}
              y={LANE + TAB_H - 6}
              fontSize={10}
              fill={baseText}
              opacity={0.8}
            >
              ⋮
            </text>
          )}
        </g>
      </Tooltip>
    );
  }

  // The strip: one row per bucket drawn, a cell per day shown. Its title
  // and subtitle are one line of text, so the subtitle follows the title
  // wherever the font ends it.
  o.push(
    <text key="stitle" x={M.l} y={stripTop - 9} fontSize={11}>
      <tspan fontWeight={600} letterSpacing="0.06em" fill={ink.text2}>
        EXCEEDS PROJECTED GROWTH
      </tspan>
      <tspan dx={12} fill={ink.text3}>
        {window}d value above its open line · shown range
      </tspan>
    </text>
  );
  const gap = step >= 6 ? 2 : step >= 3 ? 1 : 0.4;
  growth.forEach((g, row) => {
    const ry = stripTop + row * (ROW_H + ROW_GAP);
    const cells: ReactNode[] = [];
    const w = Math.max(0.6, step - gap);
    for (let k = kData; k < ns; k++) {
      const cx = x0(k) + gap / 2;
      const v = g.value[k + offset];
      // Without a baseline nothing is closed: no day is drawn as one.
      cells.push(
        v === null || g.open === null ? (
          <line
            key={k}
            x1={cx}
            x2={x0(k) + step - gap / 2}
            y1={ry + ROW_H / 2}
            y2={ry + ROW_H / 2}
            stroke={ink.cell}
          />
        ) : (
          <rect
            key={k}
            x={cx}
            y={ry}
            width={w}
            height={ROW_H}
            rx={Math.min(2, step / 4)}
            fill={g.above[k + offset] ? red : ink.cell}
          />
        )
      );
    }
    o.push(
      <g key={`row${g.bucket}`}>
        {cells}
        <line
          x1={lx}
          x2={lx + 14}
          y1={ry + ROW_H / 2}
          y2={ry + ROW_H / 2}
          stroke={bucketColor(theme, g.bucket)}
          strokeWidth={2.5}
          strokeLinecap="round"
        />
        <text x={lx + 20} y={ry + ROW_H - 2} fontSize={11.5} fill={ink.text}>
          {CAPACITY_BUCKET_NAMES[g.bucket]}
        </text>
        <text
          x={W - 2}
          y={ry + ROW_H - 2}
          fontSize={11.5}
          textAnchor="end"
          fill={g.daysAbove > 0 ? ink.text : ink.text2}
          fontWeight={g.daysAbove > 0 ? 600 : 400}
        >
          {g.open === null ? "—" : `${g.daysAbove} d`}
        </text>
      </g>
    );
  });

  // The ghost of what a click places, under the pointer.
  const ghost =
    dragging === null &&
    hover !== null &&
    hover.role.kind === "draw" &&
    !hover.touch
      ? placeAt(hover.k)
      : null;
  if (ghost !== null) {
    const gx0 = x0(ghost[0]);
    const gx1 = x0(ghost[1] + 1);
    const words = rangeText({ from: dayAt(ghost[0]), to: dayAt(ghost[1]) });
    o.push(
      <g key="ghost" pointerEvents="none">
        <rect
          x={gx0 + 1}
          y={M.t + 1}
          width={Math.max(1, gx1 - gx0 - 2)}
          height={PLOT_H - 2}
          fill="none"
          stroke={base}
          strokeWidth={1.5}
          strokeDasharray="4 3"
        />
        <rect
          x={gx0 + 1}
          y={M.t + 1}
          width={words.length * 5.9 + 9}
          height={15}
          rx={2}
          fill={base}
          opacity={0.85}
        />
        <text
          x={gx0 + 5.5}
          y={M.t + 12}
          fontSize={10}
          fontWeight={700}
          fill={baseText}
        >
          {words}
        </text>
      </g>
    );
  }

  // Edge knobs: hidden at rest, shown while the pointer is over the chart.
  if (span !== null && (hover !== null || dragging !== null)) {
    const mid = M.t + PLOT_H / 2;
    const role = dragging ?? hover?.role ?? null;
    for (const edge of ["from", "to"] as const) {
      if (edge === "from" && span.clipped) continue;
      const hot = role?.kind === "edge" && role.edge === edge;
      const ex = edge === "from" ? span.x0 : span.x1;
      const w = hot ? 6 : 4;
      const h = hot ? 36 : 24;
      o.push(
        <g key={`knob${edge}`} pointerEvents="none">
          {hot && (
            <rect x={ex - 1} y={M.t} width={2} height={PLOT_H} fill={base} />
          )}
          <rect
            x={edge === "from" ? ex + 1 : ex - w - 1}
            y={mid - h / 2}
            width={w}
            height={h}
            rx={2}
            fill={base}
            opacity={hot ? 1 : 0.8}
          />
        </g>
      );
    }
  }

  // The hover layer: the crosshair through the plot and the strip, and a
  // dot on each value; none over the tab or an edge, which have their own
  // gestures.
  const hovered =
    dragging === null &&
    hover !== null &&
    hover.role.kind !== "tab" &&
    hover.role.kind !== "edge" &&
    hover.k < ns
      ? hover.k
      : null;
  const hoveredIndex = hovered === null ? -1 : hovered + offset;
  if (hovered !== null) {
    const x = xc(hovered);
    o.push(
      <line
        key="cross"
        x1={x}
        x2={x}
        y1={M.t}
        y2={plotB}
        stroke={ink.cross}
        pointerEvents="none"
      />
    );
    if (hoveredIndex >= 0 && growth.length > 0) {
      o.push(
        <rect
          key="crossstrip"
          x={x0(hovered) - 0.5}
          y={stripTop - 3}
          width={step + 1}
          height={growth.length * (ROW_H + ROW_GAP) + 1}
          rx={3}
          fill="none"
          stroke={ink.cross}
          pointerEvents="none"
        />
      );
    }
    for (const g of growth) {
      const v = hoveredIndex < 0 ? null : g.value[hoveredIndex];
      if (v === null) continue;
      o.push(
        <circle
          key={`hd${g.bucket}`}
          cx={x}
          cy={y(v)}
          r={5}
          fill={g.above[hoveredIndex] ? red : bucketColor(theme, g.bucket)}
          stroke={ink.surface}
          strokeWidth={2}
          pointerEvents="none"
        />
      );
    }
  }

  const role = dragging ?? hover?.role ?? null;
  const cursor =
    role?.kind === "tab"
      ? dragging !== null
        ? "grabbing"
        : "grab"
      : role?.kind === "edge"
      ? "ew-resize"
      : role?.kind === "draw" && (hover === null || hover.k >= kData)
      ? "crosshair"
      : "default";
  const tipSide =
    hovered === null
      ? null
      : xc(hovered) < W / 2
      ? { left: xc(hovered) + 16 }
      : { right: W - xc(hovered) + 16 };

  // A plain element, measured the same everywhere (as TrendBars' scroller).
  return (
    <div
      ref={wrapRef}
      style={
        scrolls
          ? {
              overflowX: "auto",
              overflowY: "hidden",
              overscrollBehaviorX: "contain",
            }
          : undefined
      }
    >
      <Box
        sx={{
          position: "relative",
          width: scrolls ? W : "100%",
          "& svg[data-pointer-focus]": { outline: "none" },
        }}
      >
        <svg
          ref={svgRef}
          width={scrolls ? W : "100%"}
          height={H}
          role="img"
          tabIndex={0}
          aria-label={`Hours per commit by bucket, ${window}-day pooled, with each bucket's baseline and open line`}
          onPointerDown={onPointerDown}
          onPointerMove={onPointerMove}
          onPointerUp={(e) => endDrag(e, true)}
          onPointerCancel={() => endDrag(null, false)}
          onLostPointerCapture={(e) => {
            if (drag.current?.pointerId === e.pointerId) endDrag(null, false);
          }}
          onPointerLeave={() => {
            if (drag.current === null) setHover(null);
          }}
          onKeyDown={onKeyDown}
          onBlur={(e) => {
            e.currentTarget.removeAttribute("data-pointer-focus");
            if (drag.current === null) setHover(null);
          }}
          style={{
            display: "block",
            userSelect: "none",
            // Scrolling sideways, a touch pans it; a tap still places a band.
            touchAction: scrolls ? "pan-x pan-y" : "pan-y",
            cursor,
            fontFamily: theme.typography.fontFamily,
            outlineOffset: 0,
          }}
        >
          {o}
        </svg>
        {pill !== null && (
          <Tooltip
            title={`${pill.text.slice(
              2
            )} is off the chart · widens Show to ${RANGE_NAMES[
              pill.to
            ].toLowerCase()}`}
            enterDelay={400}
          >
            <ButtonBase
              onClick={() => onWiden(pill.to)}
              sx={{
                position: "absolute",
                left: M.l + 2,
                top: LANE + 1,
                px: 0.75,
                height: TAB_H - 2,
                borderRadius: "9px",
                fontSize: 11,
                fontWeight: 600,
                whiteSpace: "nowrap",
                color: baseText,
                backgroundColor: base,
                opacity: 0.9,
                outline: `1px dashed ${base}`,
                outlineOffset: "1px",
              }}
            >
              {pill.text}
            </ButtonBase>
          </Tooltip>
        )}
        {hovered !== null &&
          tipSide !== null &&
          (hoveredIndex >= 0 ? (
            <GrowthTooltip
              calendar={calendar}
              growth={growth}
              index={hoveredIndex}
              window={window}
              baseline={bandOn ? baseline : null}
              {...tipSide}
              top={M.t + 8}
            />
          ) : (
            <Paper
              elevation={8}
              sx={{
                position: "absolute",
                zIndex: 2,
                pointerEvents: "none",
                ...tipSide,
                top: M.t + 8,
                px: 1.25,
                py: 1,
                fontSize: 12.5,
                border: `1px solid ${theme.palette.divider}`,
                borderRadius: "6px",
              }}
            >
              <Box component="b" sx={{ fontWeight: 600 }}>
                {weekdayLabel(shown.days[hovered])}
              </Box>
              <Box sx={{ color: "text.secondary", mt: 0.25 }}>
                No owner data before {dayLabel(shown.dataFrom ?? dayAt(kData))}
              </Box>
            </Paper>
          ))}
      </Box>
    </div>
  );
}
