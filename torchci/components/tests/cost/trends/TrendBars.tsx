import { Box, ButtonBase, Tooltip, useTheme } from "@mui/material";
import { alpha, type Theme } from "@mui/material/styles";
import TrendTooltip from "components/tests/cost/trends/TrendTooltip";
import {
  costUnit,
  type Day,
  type DayRange,
  type Pricer,
} from "lib/api/tests/cost/contracts";
import type { Folded } from "lib/tests/cost/fold";
import { daysNote, isPartialBar } from "lib/tests/cost/fold";
import { amountLabel } from "lib/tests/cost/query";
import {
  dayLabel,
  DRAG_PX,
  ghostFor,
  type PickAction,
  type PickEnv,
  type Picker,
  rangeText,
  type Side,
} from "lib/tests/cost/select";
import { paintFill, type Stacks } from "lib/tests/cost/stacks";
import { niceTicks } from "lib/tests/cost/ticks";
import {
  autoStep,
  clampScroll,
  edgeZones,
  GUTTER,
  hotEdge,
  inView,
  labelCut,
  layoutFor,
  MIN_SLOT,
  NEAR,
  offView,
  RIGHT,
  scrollToShow,
  scrollToX,
  trackMark,
  visibleBars,
} from "lib/tests/cost/trendLayout";
import { useIsomorphicLayoutEffect } from "lib/tests/useIsomorphicLayoutEffect";
import {
  type FocusEvent,
  Fragment,
  type KeyboardEvent,
  type PointerEvent,
  type ReactNode,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
} from "react";

// The stacked bars with the A/B picker on them: an SVG holding the A/B
// bands and their tabs, the ghost of what a click places, the stacked bars,
// each band's average line and its edge knobs; the rate strip (when given) sits
// between the plot and the axis. Every gesture is a PickAction the panel
// reduces; a drag reports each frame from its origin and commits on release.
// The y-axis stands in its own gutter; the plot, the rate strip and the axis
// scroll together beside it when the bars outnumber the room
// (lib/tests/cost/trendLayout.ts), their own scrollbar hidden and a thin one
// under the axis standing for it, with A and B marked on its track, as the
// tests page's run grid does (components/tests/RunGrid.tsx); a band scrolled
// wholly out of view gets a pill in the tab lane at that edge that scrolls it
// back. Scrolling is the chart's own: it never reaches the URL, the
// reducer's window (env) or a request.

const TAB_H = 20;
const PLOT_H = 220;
const AXIS_H = 34;
// The footer scrollbar's row, as RunGrid's (GRID_SIZES.scrollbarRowHeight),
// and the A and B marks on its track.
const SCROLLBAR_H = 10;
const MARK_H = 3;

export function sideColor(theme: Theme, side: Side): string {
  if (side === "b") return theme.palette.primary.main;
  return theme.palette.mode === "dark"
    ? theme.palette.grey[400]
    : theme.palette.grey[700];
}
export function sideText(theme: Theme, side: Side): string {
  if (side === "b") return theme.palette.primary.contrastText;
  return theme.palette.mode === "dark" ? theme.palette.grey[900] : "#fff";
}

export interface BandTab {
  label: string; // "B · 307.3K h a week"
  short?: string; // "B · 307.3K": what a crowded tab reads before its letter
  title?: string; // the tab's plain tooltip
  value: number | null; // the band's figure per bar, for its average line
}

export interface TrendBarsProps {
  folded: Folded;
  stacks: Stacks;
  picker: Picker; // live during a drag
  env: PickEnv;
  tabs: Record<Side, BandTab>;
  focus: number | null; // the key drawn at the baseline, the rest faded
  dimmed: boolean;
  preview: boolean;
  hoverSpan: DayRange | null;
  strip: ReactNode;
  pricer?: Pricer | null; // $ mode: the tooltip's provisional lines
  ariaLabel: string;
  minSlot?: number | null; // the page's debug minslot; null = MIN_SLOT

  onAction(_action: PickAction): void;
  onDragStart(): void;
  onDrag(_action: PickAction): void;
  onDragEnd(_commit: boolean): void;
  onKey(_event: KeyboardEvent<HTMLElement>): boolean; // true when handled
  onWiden(_side: Side): boolean; // true when it widened Show
}

type Role =
  | { kind: "draw" }
  | { kind: "tab"; side: Side }
  | { kind: "edge"; side: Side; edge: "from" | "to" };

interface Drag {
  role: Role;
  side: Side;
  x0: number;
  lastX: number; // the pointer's last clientX: an auto-scroll frame re-reads it
  been: { min: number; max: number }; // the view x's it has run between
  bar0: number;
  lastBar: number; // the bar last reported, so a still pointer reports once
  moved: boolean;
  pointerId: number;
}

interface Hover {
  bar: number;
  role: Role;
  shift: boolean;
  touch: boolean;
}

// What the view does when the selection next changes. The chart's own
// gestures say: a click brings the band it placed into view, keys follow the
// edge they moved, a drag leaves the view where its auto-scroll took it.
// Anything else (presets, Swap, the rollup, the URL) brings B into view.
type Follow =
  | { kind: "none" }
  | { kind: "band"; side: Side }
  | { kind: "edge"; side: Side; before: DayRange; by: number };

// A scroll event at `at` is the echo of the offset `set` written here.
const isEcho = (at: number, set: number | null) =>
  set !== null && Math.abs(at - set) < 1;

// One off-view or off-chart pill in the tab lane, `at` px in from its edge.
interface Pill {
  side: Side;
  kind: "widen" | "scroll";
  text: string;
  at: number;
}

// Whether a bar's days fall in a range.
const inRange = (r: DayRange, start: Day, last: Day) =>
  r.from <= last && r.to >= start;

// An animation frame, or a 16 ms timer where there are none (no DOM).
type Frame = number | ReturnType<typeof setTimeout>;
const hasFrames = () =>
  typeof requestAnimationFrame === "function" &&
  typeof cancelAnimationFrame === "function";
const nextFrame = (cb: () => void): Frame =>
  hasFrames() ? requestAnimationFrame(cb) : setTimeout(cb, 16);
const cancelFrame = (frame: Frame) => {
  if (typeof frame === "number" && hasFrames()) cancelAnimationFrame(frame);
  else clearTimeout(frame as ReturnType<typeof setTimeout>);
};

const MONTHS = [
  "Jan",
  "Feb",
  "Mar",
  "Apr",
  "May",
  "Jun",
  "Jul",
  "Aug",
  "Sep",
  "Oct",
  "Nov",
  "Dec",
];

export default function TrendBars(props: TrendBarsProps) {
  const {
    folded,
    stacks,
    picker,
    env,
    tabs,
    focus,
    dimmed,
    preview,
    hoverSpan,
    strip,
    pricer = null,
    ariaLabel,
    minSlot = null,
  } = props;
  const theme = useTheme();
  const dark = theme.palette.mode === "dark";
  const id = useId().replace(/:/g, "");
  const boxRef = useRef<HTMLDivElement>(null);
  const scrollerRef = useRef<HTMLDivElement>(null);
  const footerRef = useRef<HTMLDivElement>(null); // the footer scrollbar's
  const svgRef = useRef<SVGSVGElement>(null);
  // The chart's measured width; null until the first measure (960 meanwhile).
  const [width, setWidth] = useState<number | null>(null);
  // The plot's scroll offset: what the tabs, pills and axis labels are laid
  // out for.
  const [view, setView] = useState(0);
  const [hover, setHover] = useState<Hover | null>(null);
  const [keyTip, setKeyTip] = useState(false);
  const drag = useRef<Drag | null>(null);
  const [dragging, setDragging] = useState<Role | null>(null);
  const frame = useRef<Frame | null>(null);
  const tick = useRef<() => void>(() => {});
  // The view sits at the newest bars (true until the reader scrolls away).
  const pinned = useRef(true);
  const offset = useRef(0); // the scroll offset last seen, for a relayout
  const ownScroll = useRef<number | null>(null); // set here, until its event
  // The offset the footer scrollbar's move gave the plot, and the plot's
  // gave the footer, each until that scroller's next scroll event: its echo.
  const plotFollow = useRef<number | null>(null);
  const footerFollow = useRef<number | null>(null);
  const follow = useRef<Follow | null>(null);
  const reveal = useRef<Side | null>(null); // a side its pill widened Show for
  const seen = useRef<{
    windowKey: string;
    sizeKey: string;
    selKey: string;
    bars: Folded["bars"];
    slot: number;
    overflow: boolean;
    measured: boolean;
  } | null>(null);
  // A tab's plain tooltip, after the pointer rests on it 600 ms.
  const [tabTip, setTabTip] = useState<Side | null>(null);
  const restingTab =
    hover !== null && hover.role.kind === "tab" && dragging === null
      ? hover.role.side
      : null;
  useEffect(() => {
    if (restingTab === null) {
      setTabTip(null);
      return;
    }
    const timer = setTimeout(() => setTabTip(restingTab), 600);
    return () => clearTimeout(timer);
  }, [restingTab]);

  // The chart's width, from the plot's room beside the y-axis (the
  // scroller's), measured before the first paint, so a scrolling plot never
  // paints at the 960 px it renders with on the server, nor scrolled to its
  // oldest bars.
  useIsomorphicLayoutEffect(() => {
    const el = scrollerRef.current;
    if (el === null) return;
    const measure = () => {
      if (el.clientWidth > 0) setWidth(el.clientWidth + GUTTER + RIGHT);
    };
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);
  useEffect(
    () => () => {
      if (frame.current !== null) cancelFrame(frame.current);
    },
    []
  );

  const { bars } = folded;
  const n = bars.length;
  const layout = layoutFor(width ?? 960, n, minSlot ?? MIN_SLOT);
  const { plotW, slot, barW, contentW, overflow, maxScroll } = layout;
  const left = clampScroll(view, layout);
  const X = (i: number) => i * slot;
  const plotTop = TAB_H;
  const plotBottom = TAB_H + PLOT_H;

  const barIndex = (day: Day, among: Folded["bars"] = bars): number => {
    let lo = 0;
    let hi = among.length - 1;
    while (lo < hi) {
      const mid = (lo + hi + 1) >> 1;
      if (among[mid].start <= day) lo = mid;
      else hi = mid - 1;
    }
    return lo;
  };
  // A range's drawn bars, or null when it lies wholly before them.
  const spanOf = (r: DayRange) => {
    if (n === 0 || r.to < bars[0].start) return null;
    const clipped = r.from < bars[0].start;
    const s = clipped ? 0 : barIndex(r.from);
    const e = barIndex(r.to);
    return { s, e, clipped, x0: X(s), x1: X(e + 1) };
  };
  const spans = { a: spanOf(picker.sel.a), b: spanOf(picker.sel.b) };
  // A band's average line is drawn only over two bars or more.
  const avgOf = (s: Side): number | null => {
    const span = spans[s];
    const v = tabs[s].value;
    return span === null || v === null || v <= 0 || span.e <= span.s ? null : v;
  };

  // The y-scale: the bars and the average lines drawn, over the whole
  // window, so scrolling never rescales. A one-bar band draws no line: its
  // figure is its bar's.
  const values = Array.from(stacks.total);
  for (const s of ["a", "b"] as const) {
    const v = avgOf(s);
    if (v !== null) values.push(v);
  }
  const ticks = niceTicks(Math.max(0, ...values), 4);
  const yMax = ticks[ticks.length - 1] || 1;
  const Y = (v: number) => plotBottom - (v / yMax) * PLOT_H;
  const ghostSide =
    hover !== null && hover.role.kind === "draw" && !hover.touch
      ? hover.shift
        ? "a"
        : picker.armed
      : null;
  const ghost =
    ghostSide !== null && dragging === null && hover !== null
      ? ghostFor(picker, ghostSide, bars[hover.bar].start, env)
      : null;
  const ghostSpan = ghost === null ? null : spanOf(ghost);

  // ── pills in the tab lane: at the view's left edge a side before the
  // drawn bars ("◂ A · Oct 20 – 26", which widens Show), then a band
  // scrolled out of view to the left; at its right edge one scrolled out to
  // the right ("B · Nov 23 – 29 ▸"). Band tabs sit between them ──
  const charW = 6.4;
  const pillWidth = (text: string) => text.length * charW + 12 + 4;
  const offEdge = {
    a: spans.a === null ? null : offView(spans.a.x0, spans.a.x1, left, layout),
    b: spans.b === null ? null : offView(spans.b.x0, spans.b.x1, left, layout),
  };
  const leftPills: Pill[] = [];
  const rightPills: Pill[] = [];
  let laneStart = 0; // px from the view's left edge
  let laneEnd = 0; // px from its right edge
  for (const s of ["a", "b"] as const) {
    if (n === 0 || picker.sel[s].to >= bars[0].start) continue;
    const text = `◂ ${s.toUpperCase()} · ${rangeText(picker.sel[s])}`;
    leftPills.push({ side: s, kind: "widen", text, at: laneStart });
    laneStart += pillWidth(text);
  }
  // The band farther out sits nearer its edge.
  const offSides = (["a", "b"] as const)
    .filter((s) => offEdge[s] !== null)
    .sort((p, q) => spans[p]!.x0 - spans[q]!.x0);
  for (const s of offSides.filter((x) => offEdge[x] === "left")) {
    const text = `◂ ${s.toUpperCase()} · ${rangeText(picker.sel[s])}`;
    leftPills.push({ side: s, kind: "scroll", text, at: laneStart });
    laneStart += pillWidth(text);
  }
  for (const s of offSides.filter((x) => offEdge[x] === "right").reverse()) {
    const text = `${s.toUpperCase()} · ${rangeText(picker.sel[s])} ▸`;
    rightPills.push({ side: s, kind: "scroll", text, at: laneEnd });
    laneEnd += pillWidth(text);
  }
  const laneLo = left + laneStart;
  const laneHi = left + plotW - laneEnd;

  // ── tabs: "B · 307.3K h a week", kept on the band's part in view (a band
  // scrolled wholly out of view has its pill instead). Crowded tabs shorten
  // together ("A · 61.3K", "B · 63.2K"), then A's, then both, drop to their
  // letters; the left tab steps left of the right one rather than covering
  // it ──
  const tabWidth = (text: string) => text.length * charW + 14;
  const tabBox = (s: Side, text: string) => {
    const span = spans[s];
    if (span === null || offEdge[s] !== null) return null;
    const w = tabWidth(text);
    const x = Math.min(Math.max(span.x0, laneLo), laneHi - w);
    return { x, w };
  };
  const overlap = (
    p: { x: number; w: number } | null,
    q: { x: number; w: number } | null
  ) => p !== null && q !== null && p.x < q.x + q.w + 2 && q.x < p.x + p.w + 2;
  const layTabs = (ta: string, tb: string) => {
    const boxes = { a: tabBox("a", ta), b: tabBox("b", tb) };
    if (!overlap(boxes.a, boxes.b)) return boxes;
    // A on the left unless B starts first.
    const [l, r]: [Side, Side] =
      spans.a !== null && spans.b !== null && spans.b.x0 < spans.a.x0
        ? ["b", "a"]
        : ["a", "b"];
    const lb = boxes[l]!;
    const rb = boxes[r]!;
    const x = rb.x - lb.w - 2;
    if (x >= laneLo) return { ...boxes, [l]: { ...lb, x } } as typeof boxes;
    // Two bands cut by the scrolled view's left edge pin both tabs there:
    // the later band's goes right of the earlier one's when it fits.
    if (overflow && lb.x + lb.w + 2 + rb.w <= laneHi) {
      return {
        ...boxes,
        [r]: { ...rb, x: lb.x + lb.w + 2 },
      } as typeof boxes;
    }
    return null;
  };
  const short = (s: Side) => tabs[s].short ?? s.toUpperCase();
  const letter = (s: Side) => s.toUpperCase();
  const tabTexts = { a: tabs.a.label, b: tabs.b.label };
  let laid = layTabs(tabTexts.a, tabTexts.b);
  for (const [ta, tb] of [
    [short("a"), short("b")],
    [letter("a"), short("b")],
    [letter("a"), letter("b")],
  ]) {
    if (laid !== null) break;
    tabTexts.a = ta;
    tabTexts.b = tb;
    laid = layTabs(ta, tb);
  }
  // A and B on the same first bars: the letters may still touch; draw them.
  const tabBoxes = laid ?? {
    a: tabBox("a", tabTexts.a),
    b: tabBox("b", tabTexts.b),
  };

  // ── scrolling: every offset this chart sets goes through scrollTo; the
  // footer scrollbar follows the plot's scroller, whoever moved it. A write
  // to either scroller is kept until that scroller's next scroll event, so
  // its echo is known by the offset written, not by where the other
  // scroller is by then (a fling or a drag may have moved it on) ──
  const syncFooter = (at: number) => {
    const f = footerRef.current;
    if (f !== null && Math.abs(f.scrollLeft - at) >= 1) {
      footerFollow.current = at;
      f.scrollLeft = at;
    }
  };
  const scrollTo = (to: number) => {
    const el = scrollerRef.current;
    const t = clampScroll(to, layout);
    if (el !== null && el.scrollLeft !== t) {
      ownScroll.current = t;
      el.scrollLeft = t;
    }
    syncFooter(t);
    offset.current = t;
    pinned.current = !overflow || t >= maxScroll - 1;
    setView(t);
  };
  // A side's band into view by the nearest edge, unless all of it shows.
  const showSide = (s: Side, from: number) => {
    const span = spans[s];
    return span === null || inView(span.x0, span.x1, from, layout)
      ? from
      : scrollToShow(span.x0, span.x1, from, layout);
  };

  // ── hit testing: content x is the pointer's x in the view plus the scroll
  // offset; a drag's x stays inside the view, which scrolls instead ──
  const pointAt = (clientX: number, clientY: number, inside: boolean) => {
    const el = scrollerRef.current;
    let vx = clientX - (el?.getBoundingClientRect().left ?? 0);
    if (inside && overflow) vx = Math.max(0, Math.min(plotW - 0.01, vx));
    const top = svgRef.current?.getBoundingClientRect().top ?? 0;
    return {
      x: vx + (overflow ? el?.scrollLeft ?? 0 : 0),
      y: clientY - top,
    };
  };
  const barAtX = (x: number) =>
    Math.max(0, Math.min(n - 1, Math.floor(x / slot)));
  const roleAt = (x: number, y: number, touch: boolean): Role => {
    const { inside, outside } = edgeZones(slot, touch);
    const order: Side[] = picker.armed === "a" ? ["a", "b"] : ["b", "a"];
    if (y < plotTop) {
      for (const s of order) {
        const t = tabBoxes[s];
        if (t !== null && x >= t.x && x <= t.x + t.w)
          return { kind: "tab", side: s };
      }
      return { kind: "draw" };
    }
    for (const s of order) {
      const span = spans[s];
      if (span === null) continue;
      if (!span.clipped && x >= span.x0 - outside && x <= span.x0 + inside) {
        return { kind: "edge", side: s, edge: "from" };
      }
      if (x >= span.x1 - inside && x <= span.x1 + outside) {
        return { kind: "edge", side: s, edge: "to" };
      }
    }
    return { kind: "draw" };
  };

  // Reports the drag at a pointer x, from the bar under it in view.
  const dragTo = (clientX: number) => {
    const d = drag.current;
    if (d === null || !d.moved) return;
    const bar = barAtX(pointAt(clientX, 0, true).x);
    if (bar === d.lastBar) return;
    d.lastBar = bar;
    const at = bars[bar].start;
    if (d.role.kind === "draw") {
      props.onDrag({
        type: "draw",
        side: d.side,
        from: bars[d.bar0].start,
        to: at,
      });
    } else if (d.role.kind === "edge") {
      props.onDrag({ type: "stretch", side: d.side, edge: d.role.edge, at });
    } else {
      props.onDrag({ type: "slide", side: d.side, by: bar - d.bar0 });
    }
  };

  // Edge auto-scroll: while a drag holds the pointer in a HOT zone with bars
  // beyond it, each frame scrolls (deeper, faster: up to a slot a frame)
  // and reports the drag again at the pointer's last x, so a still pointer
  // keeps extending. A drag pressed inside a zone scrolls only once it moves
  // toward that edge (hotEdge). A release, a cancel or Esc stops it.
  const stopAuto = () => {
    if (frame.current !== null) cancelFrame(frame.current);
    frame.current = null;
  };
  const viewX = (clientX: number) =>
    clientX - (scrollerRef.current?.getBoundingClientRect().left ?? 0);
  const hotAt = (d: Drag) => {
    const el = scrollerRef.current;
    if (el === null) return { dir: 0 as const, depth: 0 };
    return hotEdge(viewX(d.lastX), el.scrollLeft, layout, d.been);
  };
  useIsomorphicLayoutEffect(() => {
    tick.current = () => {
      frame.current = null;
      const d = drag.current;
      const el = scrollerRef.current;
      if (d === null || !d.moved || el === null) return stopAuto();
      const edge = hotAt(d);
      if (edge.dir === 0) return stopAuto();
      // Within a px of an end, the end (hotEdge stops a px short of it).
      const to = el.scrollLeft + edge.dir * autoStep(edge.depth, slot);
      scrollTo(to <= 1 ? 0 : to >= maxScroll - 1 ? maxScroll : to);
      dragTo(d.lastX);
      frame.current = nextFrame(() => tick.current());
    };
  });
  const autoScroll = () => {
    const d = drag.current;
    if (d === null || !d.moved) return;
    const edge = hotAt(d);
    if (edge.dir !== 0 && frame.current === null) {
      frame.current = nextFrame(() => tick.current());
    } else if (edge.dir === 0 && frame.current !== null) stopAuto();
  };

  const onPointerDown = (event: PointerEvent<SVGSVGElement>) => {
    if (event.button !== 0 || n === 0) return;
    follow.current = null;
    const { x, y } = pointAt(event.clientX, event.clientY, false);
    const touch = event.pointerType === "touch";
    const role = roleAt(x, y, touch);
    const side =
      role.kind === "draw" ? (event.shiftKey ? "a" : picker.armed) : role.side;
    const vx = viewX(event.clientX);
    drag.current = {
      role,
      side,
      x0: event.clientX,
      lastX: event.clientX,
      been: { min: vx, max: vx },
      bar0: barAtX(x),
      lastBar: -1,
      moved: false,
      pointerId: event.pointerId,
    };
    svgRef.current?.setPointerCapture?.(event.pointerId);
    boxRef.current?.focus({ preventScroll: true });
    if (!touch) event.preventDefault();
  };

  const onPointerMove = (event: PointerEvent<SVGSVGElement>) => {
    if (n === 0) return;
    const d = drag.current;
    if (d !== null) {
      d.lastX = event.clientX;
      const vx = viewX(event.clientX);
      d.been = { min: Math.min(d.been.min, vx), max: Math.max(d.been.max, vx) };
      if (!d.moved) {
        if (Math.abs(event.clientX - d.x0) < DRAG_PX) return;
        d.moved = true;
        setDragging(d.role);
        setHover(null);
        props.onDragStart();
      }
      dragTo(event.clientX);
      autoScroll();
      return;
    }
    const { x, y } = pointAt(event.clientX, event.clientY, false);
    const touch = event.pointerType === "touch";
    const next: Hover = {
      bar: barAtX(x),
      role: roleAt(x, y, touch),
      shift: event.shiftKey,
      touch,
    };
    setKeyTip(false);
    setHover((h) =>
      h !== null &&
      h.bar === next.bar &&
      h.shift === next.shift &&
      h.touch === next.touch &&
      JSON.stringify(h.role) === JSON.stringify(next.role)
        ? h
        : next
    );
  };

  const endDrag = (commit: boolean) => {
    const d = drag.current;
    drag.current = null;
    setDragging(null);
    stopAuto();
    if (d === null) return;
    if (d.moved) {
      follow.current = { kind: "none" };
      props.onDragEnd(commit);
      return;
    }
    if (!commit) return;
    if (d.role.kind === "tab")
      props.onAction({ type: "arm", side: d.role.side });
    else {
      const side = d.role.kind === "draw" ? d.side : picker.armed;
      // A click places what its ghost showed, then shows all of it.
      follow.current = { kind: "band", side };
      props.onAction({ type: "place", side, at: bars[d.bar0].start });
    }
  };

  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key === "Escape") {
      if (drag.current !== null) {
        const moved = drag.current.moved;
        drag.current = null;
        setDragging(null);
        stopAuto();
        if (moved) {
          follow.current = { kind: "none" };
          props.onDragEnd(false);
        }
        event.preventDefault();
        event.stopPropagation();
        return;
      }
      if (keyTip) {
        setKeyTip(false);
        event.preventDefault();
      }
      return;
    }
    follow.current = null;
    // Home and End scroll the view to the window's ends; A and B stay.
    if (
      (event.key === "Home" || event.key === "End") &&
      overflow &&
      !event.defaultPrevented &&
      !event.metaKey &&
      !event.ctrlKey &&
      !event.altKey
    ) {
      scrollTo(event.key === "Home" ? 0 : maxScroll);
      setHover(null);
      setKeyTip(false);
      event.preventDefault();
      return;
    }
    const armed = picker.armed;
    const before = picker.sel[armed];
    if (props.onKey(event)) {
      if (["ArrowLeft", "ArrowRight", "[", "]"].includes(event.key)) {
        follow.current = {
          kind: "edge",
          side: armed,
          before,
          by: event.key === "ArrowLeft" || event.key === "[" ? -1 : 1,
        };
        setHover(null);
        setKeyTip(true);
      }
    }
  };

  // The view moved to `at`: hover and its ghost clear (they'd name the bar
  // under the pointer before it moved); the reader's move (not `own`, this
  // chart's) also closes the key card, and a drag it scrolls reports the
  // bar now under it.
  const viewMoved = (at: number, own: boolean) => {
    offset.current = at;
    pinned.current = at >= maxScroll - 1;
    setView(at);
    setHover(null);
    if (own) return;
    setKeyTip(false);
    const d = drag.current;
    if (d !== null && d.moved) dragTo(d.lastX);
  };
  // The scroller's scroll event, the reader's or this chart's own: the
  // footer scrollbar follows. The echo of a footer move does nothing: that
  // move moved the view, and the footer may be further on by now.
  const onScroll = () => {
    const el = scrollerRef.current;
    if (el === null || !overflow) return;
    const at = el.scrollLeft;
    const own = isEcho(at, ownScroll.current);
    const echo = isEcho(at, plotFollow.current);
    ownScroll.current = null;
    plotFollow.current = null;
    if (echo) return;
    syncFooter(at);
    viewMoved(at, own);
  };
  // The footer scrollbar's scroll event: the reader moved it, so the plot
  // goes there as when scrolled itself (as RunGrid's two scrollers keep in
  // step). The echo of the plot's move does nothing, even when the plot is
  // further on by now (its own event brings the footer there), as does a
  // footer already in step.
  const onFooterScroll = () => {
    const el = scrollerRef.current;
    const f = footerRef.current;
    if (el === null || f === null || !overflow) return;
    const at = f.scrollLeft;
    const echo = isEcho(at, footerFollow.current);
    footerFollow.current = null;
    if (echo || Math.abs(el.scrollLeft - at) < 1) return;
    el.scrollLeft = at;
    plotFollow.current = el.scrollLeft;
    viewMoved(el.scrollLeft, false);
  };

  // ── where the view goes. On the first layout, a new window (Show,
  // rollup, the answer's days) or a new width: the newest bars while the
  // reader hasn't scrolled away, else the day at the view's left edge stays
  // there; then B (or the side whose pill widened Show) into view. The first
  // layout is the first at the measured width (the 960 px one before it never
  // paints), and bars that outgrow the plot on a new width count as a new
  // window: all of them showed a moment ago, B with them. On a new A or B:
  // what the gesture asked for (see Follow). Before paint, so no frame shows
  // the view elsewhere ──
  const windowKey = `${folded.rollup}|${n}|${bars[0]?.start}|${
    bars[n - 1]?.start
  }`;
  const sizeKey = `${plotW}|${slot}`;
  const sel = picker.sel;
  const selKey = `${sel.a.from}|${sel.a.to}|${sel.b.from}|${sel.b.to}`;
  const measured = width !== null;
  useIsomorphicLayoutEffect(() => {
    const prev = seen.current;
    seen.current = {
      windowKey,
      sizeKey,
      selKey,
      bars,
      slot,
      overflow,
      measured,
    };
    const intent = follow.current;
    follow.current = null;
    if (!overflow) {
      // Every bar shows, the side a pill widened Show for with them.
      if (prev === null || prev.windowKey !== windowKey) reveal.current = null;
      pinned.current = true;
      offset.current = 0;
      if (view !== 0) setView(0);
      return;
    }
    if (scrollerRef.current === null) return;
    const first = prev === null || (measured && !prev.measured);
    const newWindow = first || prev.windowKey !== windowKey || !prev.overflow;
    if (newWindow || prev.sizeKey !== sizeKey) {
      let to = maxScroll;
      if (!first && !pinned.current && prev.bars.length > 0) {
        const at = offset.current / prev.slot;
        const i = Math.max(0, Math.min(prev.bars.length - 1, Math.floor(at)));
        to = (barIndex(prev.bars[i].start) + (at - i)) * slot;
      }
      to = clampScroll(to, layout);
      const side = newWindow ? reveal.current ?? "b" : "b";
      if (newWindow) reveal.current = null;
      if (newWindow || !pinned.current) to = showSide(side, to);
      scrollTo(to);
      return;
    }
    if (prev.selKey === selKey || drag.current?.moved) return;
    if (intent?.kind === "none") return;
    let to = left;
    if (intent?.kind === "edge") {
      const span = spans[intent.side];
      if (span === null) return;
      if (span.x1 - span.x0 + 2 * NEAR <= plotW) {
        if (span.x0 < left + NEAR || span.x1 > left + plotW - NEAR)
          to = scrollToShow(span.x0, span.x1, left, layout);
      } else {
        // Wider than the view: the edge that moved.
        const was = spanOf(intent.before);
        const x =
          was !== null && was.x0 === span.x0 && was.x1 !== span.x1
            ? span.x1
            : was !== null && was.x1 === span.x1 && was.x0 !== span.x0
            ? span.x0
            : intent.by < 0
            ? span.x0
            : span.x1;
        to = scrollToX(x, left, layout);
      }
    } else {
      to = showSide(intent?.kind === "band" ? intent.side : "b", left);
    }
    if (to !== left) scrollTo(to);
    // Keyed by what moves the view, not every value it reads.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [windowKey, sizeKey, selKey, overflow, measured]);

  // ── the tooltip's bar: hovered over the bars (never over a tab or an
  // edge knob, which have their own gestures), or with keys the armed
  // period's first in view ──
  const shown = visibleBars(left, layout, n);
  const armedSpan = spans[picker.armed];
  const keyBar =
    armedSpan === null || armedSpan.e < shown.first || armedSpan.s > shown.last
      ? -1
      : Math.max(armedSpan.s, shown.first);
  const tipBar =
    dragging !== null
      ? -1
      : hover !== null
      ? hover.role.kind === "draw"
        ? hover.bar
        : -1
      : keyTip
      ? keyBar
      : -1;
  const tipSides: Side[] =
    tipBar < 0
      ? []
      : (["a", "b"] as const).filter((s) =>
          inRange(picker.sel[s], bars[tipBar].start, bars[tipBar].last)
        );
  // The card opens toward the room: by the bar's place in the view.
  const placeRight = overflow
    ? X(tipBar) - left < plotW * 0.55
    : tipBar < n * 0.55;
  const tipAnchor =
    tipBar < 0
      ? null
      : {
          getBoundingClientRect: () => {
            const r = svgRef.current?.getBoundingClientRect();
            const far =
              ghostSpan === null
                ? null
                : placeRight
                ? ghostSpan.x1
                : ghostSpan.x0;
            let x = placeRight
              ? Math.max(X(tipBar + 1), far ?? 0)
              : Math.min(X(tipBar), far ?? Infinity);
            // A ghost running past the view: the card stays at its edge.
            if (overflow) x = Math.max(left, Math.min(left + plotW, x));
            const leftPx = (r?.left ?? 0) + x;
            const top = (r?.top ?? 0) + plotTop;
            return new DOMRect(leftPx, top, 0, 0);
          },
        };
  const click =
    ghost !== null && ghostSide !== null
      ? `Click: ${ghostSide.toUpperCase()} → ${rangeText(ghost, false)}`
      : null;

  // ── marks ──
  const paper = theme.palette.background.paper;
  const hatchColor = theme.palette.grey[500];
  // A focus from other stacks (past the keys) draws as none.
  const lit =
    focus !== null && focus >= 0 && focus < stacks.keys.length ? focus : null;
  const usd = stacks.unit === "usd";

  // Each bar's segments, built once per scale and stack: hovering, a drag
  // and scrolling only change the opacity of the bars' groups below.
  const segMarks = useMemo(() => {
    const y = (v: number) => plotBottom - (v / yMax) * PLOT_H;
    const faded = theme.palette.mode === "dark" ? 0.26 : 0.2;
    const drawOrder =
      lit === null
        ? stacks.keys.map((_, k) => k)
        : [lit, ...stacks.keys.map((_, k) => k).filter((k) => k !== lit)];
    const gap = barW >= 4 ? 1 : 0;
    return bars.map((bar, i) => {
      const bx = i * slot + (slot - barW) / 2;
      const total = stacks.total[i];
      const segs: ReactNode[] = [];
      let cum = 0;
      const visible = drawOrder.filter((k) => (stacks.value[k]?.[i] ?? 0) > 0);
      visible.forEach((k, j) => {
        const v = stacks.value[k][i];
        const y0 = y(cum);
        const y1 = y(cum + v);
        cum += v;
        const fill = paintFill(theme, stacks.keys[k].paint);
        const top = j === visible.length - 1;
        const h = Math.max(0, y0 - y1 - (top ? 0 : gap));
        const yTop = y0 - h;
        const r = top ? Math.min(3, barW / 2, h) : 0;
        const d =
          r > 0
            ? `M${bx},${y0}V${yTop + r}Q${bx},${yTop} ${bx + r},${yTop}H${
                bx + barW - r
              }Q${bx + barW},${yTop} ${bx + barW},${yTop + r}V${y0}Z`
            : `M${bx},${y0}V${yTop}H${bx + barW}V${y0}Z`;
        segs.push(
          <path
            key={k}
            d={d}
            fill={fill.hatch ? `url(#${id}-hatch)` : fill.color}
            opacity={
              // The grey rest under a hovered row is already muted.
              lit !== null && k !== lit && stacks.keys[k].paint.kind !== "pale"
                ? faded
                : 1
            }
          />
        );
      });
      const partial = isPartialBar(bar) && bar.data > 0 && total > 0;
      const stub = usd && bar.data > 0 && stacks.pricedDays[i] === 0;
      return (
        <Fragment key={bar.start}>
          {segs}
          {partial && (
            <path
              d={`M${bx - 1},${plotBottom}V${y(total) - 1}H${
                bx + barW + 1
              }V${plotBottom}`}
              fill="none"
              stroke={theme.palette.text.secondary}
              strokeWidth={1}
              strokeDasharray="3 2"
            />
          )}
          {stub && (
            <rect
              x={bx}
              y={plotBottom - 5}
              width={barW}
              height={5}
              fill={`url(#${id}-gap)`}
            />
          )}
        </Fragment>
      );
    });
  }, [bars, stacks, slot, barW, yMax, lit, theme, id, usd, plotBottom]);
  const { from: aFrom, to: aTo } = picker.sel.a;
  const { from: bFrom, to: bTo } = picker.sel.b;
  const ghostS = ghostSpan?.s ?? -1;
  const ghostE = ghostSpan?.e ?? -1;
  const barMarks = useMemo(
    () =>
      bars.map((bar, i) => {
        const inBand =
          inRange({ from: aFrom, to: aTo }, bar.start, bar.last) ||
          inRange({ from: bFrom, to: bTo }, bar.start, bar.last);
        const underGhost = i >= ghostS && i <= ghostE;
        return (
          <g key={bar.start} opacity={inBand ? 1 : underGhost ? 0.8 : 0.5}>
            {segMarks[i]}
          </g>
        );
      }),
    [bars, segMarks, aFrom, aTo, bFrom, bTo, ghostS, ghostE]
  );

  const bandMarks = (["a", "b"] as const).map((s) => {
    const span = spans[s];
    if (span === null) return null;
    const color = sideColor(theme, s);
    return (
      <g key={s}>
        <rect
          x={span.x0}
          y={0}
          width={span.x1 - span.x0}
          height={plotBottom}
          fill={alpha(color, dark ? 0.14 : 0.08)}
        />
        <rect
          x={span.x0}
          y={plotTop}
          width={span.x1 - span.x0}
          height={2}
          fill={color}
        />
      </g>
    );
  });

  // A band's average line, only over two bars or more: over one bar it is
  // that bar's own top and says nothing.
  const avgMarks = (["a", "b"] as const).map((s) => {
    const span = spans[s];
    const v = avgOf(s);
    if (span === null || v === null) return null;
    return (
      <line
        key={s}
        x1={span.x0 + 1}
        x2={span.x1 - 1}
        y1={Y(v)}
        y2={Y(v)}
        stroke={sideColor(theme, s)}
        strokeWidth={2}
      />
    );
  });

  const tabMarks = (["a", "b"] as const).map((s) => {
    const box = tabBoxes[s];
    if (box === null) return null;
    const sliding = dragging?.kind === "tab" && dragging.side === s;
    const hotTab = hover?.role.kind === "tab" && hover.role.side === s;
    return (
      <Tooltip
        key={s}
        open={tabTip === s && dragging === null}
        title={
          tabs[s].title ??
          `${s.toUpperCase()} · ${rangeText(picker.sel[s], false)}`
        }
        placement="top"
        disableInteractive
        disableHoverListener
        disableFocusListener
        disableTouchListener
      >
        <g data-tab={s} style={{ cursor: sliding ? "grabbing" : "grab" }}>
          <rect
            x={box.x}
            y={2}
            width={box.w}
            height={TAB_H - 4}
            rx={3}
            fill={sideColor(theme, s)}
          />
          <text
            x={box.x + 7}
            y={TAB_H - 6}
            fontSize={11}
            fontWeight={700}
            fill={sideText(theme, s)}
          >
            {tabTexts[s]}
          </text>
          {(hotTab || sliding) && (
            <text
              x={box.x + box.w - 9}
              y={TAB_H - 6}
              fontSize={10}
              fill={sideText(theme, s)}
              opacity={0.8}
            >
              ⋮
            </text>
          )}
        </g>
      </Tooltip>
    );
  });

  // Edge knobs: hidden at rest, shown while the pointer is over the chart.
  const showKnobs = hover !== null || dragging !== null;
  const knobMarks = (["a", "b"] as const).flatMap((s) => {
    const span = spans[s];
    if (span === null || !showKnobs) return [];
    const color = sideColor(theme, s);
    const mid = (plotTop + plotBottom) / 2;
    return (["from", "to"] as const)
      .filter((edge) => edge === "to" || !span.clipped)
      .map((edge) => {
        const hotKnob =
          (hover?.role.kind === "edge" &&
            hover.role.side === s &&
            hover.role.edge === edge) ||
          (dragging?.kind === "edge" &&
            dragging.side === s &&
            dragging.edge === edge);
        const ex = edge === "from" ? span.x0 : span.x1;
        const w = hotKnob ? 6 : 4;
        const h = hotKnob ? 36 : 24;
        return (
          <g key={`${s}-${edge}`}>
            {hotKnob && (
              <rect
                x={ex - 1}
                y={plotTop}
                width={2}
                height={PLOT_H}
                fill={color}
              />
            )}
            <rect
              x={edge === "from" ? ex + 1 : ex - w - 1}
              y={mid - h / 2}
              width={w}
              height={h}
              rx={2}
              fill={color}
              opacity={hotKnob ? 1 : 0.8}
            />
          </g>
        );
      });
  });

  const ghostMark =
    ghostSpan === null || ghostSide === null ? null : (
      <g pointerEvents="none">
        <rect
          x={ghostSpan.x0 + 1}
          y={plotTop + 1}
          width={ghostSpan.x1 - ghostSpan.x0 - 2}
          height={PLOT_H - 2}
          fill="none"
          stroke={sideColor(theme, ghostSide)}
          strokeWidth={1.5}
          strokeDasharray="4 3"
        />
        <rect
          x={ghostSpan.x0 + 1}
          y={plotTop + 1}
          width={14}
          height={14}
          rx={2}
          fill={sideColor(theme, ghostSide)}
          opacity={0.85}
        />
        <text
          x={ghostSpan.x0 + 4.5}
          y={plotTop + 12}
          fontSize={10}
          fontWeight={700}
          fill={sideText(theme, ghostSide)}
        >
          {ghostSide.toUpperCase()}
        </text>
      </g>
    );

  // Days of a strip span tinted on the bars (rate strip hover).
  const dayX = (day: Day) => {
    const i = Math.min(n - 1, barIndex(day));
    const bar = bars[i];
    const off =
      (Date.parse(`${day}T00:00:00Z`) - Date.parse(`${bar.start}T00:00:00Z`)) /
      86_400_000;
    return X(i) + (slot * Math.max(0, off)) / bar.calendar;
  };
  const tint =
    hoverSpan === null || n === 0 || hoverSpan.to < bars[0].start ? null : (
      <rect
        x={dayX(
          hoverSpan.from < bars[0].start ? bars[0].start : hoverSpan.from
        )}
        y={plotTop}
        width={Math.max(
          1,
          dayX(hoverSpan.to) +
            slot / bars[barIndex(hoverSpan.to)].calendar -
            dayX(
              hoverSpan.from < bars[0].start ? bars[0].start : hoverSpan.from
            )
        )}
        height={PLOT_H}
        fill={alpha(theme.palette.text.primary, 0.08)}
        pointerEvents="none"
      />
    );

  // ── axis: its labels and notes, centred under their bars; a scrolled
  // view drops the ones its edges would cut ──
  const rollup = folded.rollup;
  const axisItems = useMemo(() => {
    const monday = rollup === "day" && n > 20;
    const every = Math.max(1, Math.ceil(n / 10));
    return bars.flatMap((bar, i) => {
      const labeled = monday
        ? new Date(`${bar.start}T00:00:00Z`).getUTCDay() === 1
        : i % every === 0;
      const m = Number(bar.start.slice(5, 7)) - 1;
      const label = !labeled
        ? null
        : rollup !== "month"
        ? dayLabel(bar.start)
        : m === 0
        ? `${MONTHS[m]} ${bar.start.slice(0, 4)}`
        : MONTHS[m];
      const days = daysNote(bar);
      const note =
        days === null ? null : days.replace(" days", "").replace(" so far", "");
      return label === null && note === null
        ? []
        : [{ key: bar.start, cx: i * slot + slot / 2, label, note }];
    });
  }, [bars, n, slot, rollup]);

  const cursor =
    dragging?.kind === "draw"
      ? "col-resize"
      : dragging?.kind === "edge" || hover?.role.kind === "edge"
      ? "ew-resize"
      : dragging?.kind === "tab"
      ? "grabbing"
      : hover?.role.kind === "tab"
      ? "grab"
      : "pointer";
  const muted = theme.palette.text.secondary;
  const hasStrip = strip !== null && strip !== undefined && strip !== false;
  // The hatch tiles from the group's left edge, as when the y-axis shared
  // the plot's SVG: the plot starts GUTTER in, along the tile's 45°.
  const tile = GUTTER * Math.SQRT1_2;
  // A and B on the footer scrollbar's track, where they lie in the window:
  // the wider drawn first, so a band inside the other still shows.
  const trackMarks = (["a", "b"] as const)
    .flatMap((s) => {
      const span = spans[s];
      return span === null
        ? []
        : [{ side: s, ...trackMark(span.x0, span.x1, layout) }];
    })
    .sort((p, q) => q.w - p.w);

  const pill = (p: Pill, edge: "left" | "right") => {
    const r = picker.sel[p.side];
    const name = p.side.toUpperCase();
    const range = rangeText(r, false);
    const beforeData =
      p.kind === "widen" &&
      folded.dataStart !== null &&
      r.to < folded.dataStart;
    const title =
      p.kind === "scroll"
        ? `Scroll to ${name} · ${range}`
        : beforeData
        ? `${name} · ${range} has no data`
        : `${name} · ${range} is off the chart · widens Show`;
    const color = sideColor(theme, p.side);
    const onClick =
      p.kind === "scroll"
        ? () => {
            // The pill goes once its band shows: the keys stay on the chart.
            boxRef.current?.focus({ preventScroll: true });
            const span = spans[p.side];
            if (span !== null)
              scrollTo(scrollToShow(span.x0, span.x1, left, layout));
          }
        : beforeData
        ? undefined
        : () => {
            if (props.onWiden(p.side)) reveal.current = p.side;
          };
    return (
      <Tooltip key={`${p.kind}-${p.side}`} title={title} enterDelay={600}>
        <ButtonBase
          onClick={onClick}
          aria-disabled={beforeData || undefined}
          sx={{
            position: "absolute",
            [edge]: p.at,
            top: 1,
            px: 0.75,
            height: TAB_H - 2,
            borderRadius: "9px",
            fontSize: 11,
            fontWeight: 600,
            whiteSpace: "nowrap",
            color: sideText(theme, p.side),
            backgroundColor: color,
            opacity: beforeData ? 0.7 : 0.9,
            cursor: beforeData ? "default" : "pointer",
            // Widening Show reads apart from scrolling to a band.
            ...(p.kind === "widen"
              ? { outline: `1px dashed ${color}`, outlineOffset: "1px" }
              : {}),
          }}
        >
          {p.text}
        </ButtonBase>
      </Tooltip>
    );
  };

  return (
    <Box
      ref={boxRef}
      role="group"
      aria-roledescription="period picker"
      aria-label={ariaLabel}
      tabIndex={0}
      onKeyDown={onKeyDown}
      onBlur={(event: FocusEvent<HTMLDivElement>) => {
        setKeyTip(false);
        if (!event.currentTarget.contains(event.relatedTarget as Node | null))
          follow.current = null;
      }}
      sx={{
        position: "relative",
        outline: "none",
        borderRadius: "4px",
        "&:focus-visible": {
          boxShadow: `0 0 0 2px ${alpha(theme.palette.primary.main, 0.5)}`,
        },
        "@media (prefers-reduced-motion: no-preference)": {
          "& svg path, & svg rect": { transition: "opacity 120ms" },
        },
      }}
    >
      <Box sx={{ display: "flex", alignItems: "flex-start" }}>
        {/* The y-axis, fixed beside the plot, and the rate strip's caption. */}
        <Box sx={{ flex: "none", width: GUTTER }}>
          <svg
            width={GUTTER}
            height={plotBottom + 6}
            aria-hidden
            style={{ display: "block", opacity: dimmed ? 0.5 : 1 }}
          >
            {ticks.map((t) => (
              <text
                key={t}
                x={GUTTER - 6}
                y={Y(t) + 4}
                fontSize={11}
                textAnchor="end"
                fill={muted}
              >
                {amountLabel(costUnit(stacks.unit), t).replace("<1 h", "0")}
              </text>
            ))}
          </svg>
          {hasStrip && (
            <Box
              aria-hidden
              sx={{
                pr: "6px",
                boxSizing: "border-box",
                textAlign: "right",
                fontSize: 11,
                lineHeight: "14px",
                color: "text.secondary",
              }}
            >
              rates
            </Box>
          )}
        </Box>
        <Box sx={{ flex: "1 1 auto", minWidth: 0, mr: `${RIGHT}px` }}>
          <Box
            sx={{
              position: "relative",
              "& > div:first-of-type::-webkit-scrollbar": { display: "none" },
            }}
          >
            {/* The plot, the rate strip and the axis on one x, a plain
                element so its offset and width read the same everywhere. Its
                own scrollbar is hidden, the footer's thin one standing for
                it (as RunGrid's plot); it takes no tab stop of its own, the
                chart group keeps the keys. */}
            <div
              ref={scrollerRef}
              data-scroller
              tabIndex={-1}
              onScroll={onScroll}
              onMouseDown={(event) => {
                // A press on the axis or the rate strip keeps the focus on
                // the chart (the plot focuses it on its own).
                if (
                  event.button !== 0 ||
                  svgRef.current?.contains(event.target as Node)
                )
                  return;
                event.preventDefault();
                boxRef.current?.focus({ preventScroll: true });
              }}
              style={
                overflow
                  ? {
                      outline: "none",
                      overflowX: "auto",
                      overflowY: "hidden",
                      overscrollBehaviorX: "contain",
                      scrollbarWidth: "none",
                    }
                  : { outline: "none", overflow: "visible" }
              }
            >
              <svg
                ref={svgRef}
                data-bars={n}
                width={overflow ? contentW : "100%"}
                height={plotBottom + 6}
                style={{
                  display: "block",
                  // Fitting, what reaches past the plot (a label, an edge
                  // knob) draws as when the y-axis shared this SVG.
                  overflow: overflow ? "hidden" : "visible",
                  cursor,
                  touchAction: "pan-y",
                  userSelect: "none",
                  opacity: dimmed ? 0.5 : 1,
                }}
                onPointerDown={onPointerDown}
                onPointerMove={onPointerMove}
                onPointerUp={() => endDrag(true)}
                onPointerCancel={() => endDrag(false)}
                onLostPointerCapture={(event) => {
                  // Capture lost mid-drag (never after an up or a cancel,
                  // which end it first): the drag ends as cancelled.
                  if (drag.current?.pointerId === event.pointerId)
                    endDrag(false);
                }}
                onPointerLeave={() => {
                  if (drag.current !== null) return;
                  setHover(null);
                  follow.current = null;
                }}
              >
                <defs>
                  <pattern
                    id={`${id}-hatch`}
                    patternUnits="userSpaceOnUse"
                    x={-tile}
                    y={tile}
                    width={4}
                    height={4}
                    patternTransform="rotate(45)"
                  >
                    <rect width={4} height={4} fill={paper} />
                    <rect width={2} height={4} fill={hatchColor} />
                  </pattern>
                  <pattern
                    id={`${id}-gap`}
                    patternUnits="userSpaceOnUse"
                    x={-tile}
                    y={tile}
                    width={4}
                    height={4}
                    patternTransform="rotate(45)"
                  >
                    <rect
                      width={2}
                      height={4}
                      fill={theme.palette.text.disabled}
                    />
                  </pattern>
                </defs>
                {ticks.map((t) => (
                  <line
                    key={t}
                    x1={0}
                    x2={contentW}
                    y1={Y(t)}
                    y2={Y(t)}
                    stroke={theme.palette.divider}
                    strokeWidth={1}
                  />
                ))}
                {bandMarks}
                {tint}
                <g pointerEvents="none">{barMarks}</g>
                {ghostMark}
                <g pointerEvents="none">{avgMarks}</g>
                {knobMarks}
                {tabMarks}
                {preview && (
                  <rect
                    x={left + 0.5}
                    y={plotTop + 0.5}
                    width={plotW - 1}
                    height={PLOT_H - 1}
                    fill="none"
                    stroke={muted}
                    strokeDasharray="5 4"
                    pointerEvents="none"
                  />
                )}
              </svg>
              {hasStrip && (
                <Box sx={{ width: overflow ? contentW : "100%" }}>{strip}</Box>
              )}
              <svg
                width={overflow ? contentW : "100%"}
                height={AXIS_H}
                style={{
                  display: "block",
                  overflow: overflow ? "hidden" : "visible",
                }}
                aria-hidden
              >
                {axisItems.map((item) => {
                  const label =
                    item.label !== null &&
                    !labelCut(item.cx, item.label, left, layout)
                      ? item.label
                      : null;
                  const note =
                    item.note !== null &&
                    !labelCut(item.cx, item.note, left, layout)
                      ? item.note
                      : null;
                  if (label === null && note === null) return null;
                  return (
                    <g key={item.key}>
                      {label !== null && (
                        <text
                          x={item.cx}
                          y={13}
                          fontSize={11}
                          textAnchor="middle"
                          fill={muted}
                        >
                          {label}
                        </text>
                      )}
                      {note !== null && (
                        <text
                          x={item.cx}
                          y={27}
                          fontSize={10}
                          textAnchor="middle"
                          fill={muted}
                          fontStyle="italic"
                        >
                          {note}
                        </text>
                      )}
                    </g>
                  );
                })}
              </svg>
            </div>
            {leftPills.map((p) => pill(p, "left"))}
            {rightPills.map((p) => pill(p, "right"))}
          </Box>
          {/* The footer scrollbar, only while the bars overflow: a thin
              scroller as wide as the plot holding only the content's width,
              in RunGrid's footer scrollbar style (its values, mirrored from
              components/tests/RunGrid.tsx), in step with the plot's scroller
              both ways. A plain element, as the plot's scroller; WebKit's
              scrollbar is styled from the box around it. It stands on the
              10 px row's bottom edge, at least the row's height: a native
              bar thicker than the row (where the browser draws its own thin
              one) grows it up into the axis's empty foot rather than being
              squeezed. A and B lie on its track as quiet marks in their
              colours, placed over the whole window as its thumb is; they
              take no pointer, so the scrollbar works under them. No tab
              stop, and a press on it hands the focus back to the chart
              group, which keeps the keys. */}
          {overflow && (
            <Box
              sx={{
                position: "relative",
                height: SCROLLBAR_H,
                "& > [data-scrollbar]::-webkit-scrollbar": { height: 8 },
                "& > [data-scrollbar]::-webkit-scrollbar-thumb": {
                  backgroundColor: theme.palette.action.disabled,
                  borderRadius: 4,
                },
              }}
            >
              <div
                ref={footerRef}
                data-scrollbar
                tabIndex={-1}
                onScroll={onFooterScroll}
                onFocus={() => boxRef.current?.focus({ preventScroll: true })}
                style={{
                  position: "absolute",
                  left: 0,
                  right: 0,
                  bottom: 0,
                  minHeight: SCROLLBAR_H,
                  outline: "none",
                  overflowX: "auto",
                  overflowY: "hidden",
                  overscrollBehaviorX: "contain",
                  scrollbarWidth: "thin",
                  scrollbarColor: `${theme.palette.action.disabled} transparent`,
                }}
              >
                <div style={{ width: contentW, height: 1 }} />
              </div>
              <svg
                aria-hidden
                data-track-marks
                width={plotW}
                height={MARK_H}
                style={{
                  position: "absolute",
                  left: 0,
                  bottom: 0,
                  display: "block",
                  pointerEvents: "none",
                  opacity: dimmed ? 0.5 : 1,
                }}
              >
                {trackMarks.map((m) => (
                  <rect
                    key={m.side}
                    data-side={m.side}
                    x={m.x}
                    y={0}
                    width={m.w}
                    height={MARK_H}
                    rx={1}
                    fill={sideColor(theme, m.side)}
                  />
                ))}
              </svg>
            </Box>
          )}
        </Box>
      </Box>
      <TrendTooltip
        open={tipBar >= 0}
        anchor={tipAnchor}
        placement={placeRight ? "right-start" : "left-start"}
        folded={folded}
        stacks={stacks}
        bar={tipBar}
        sides={tipSides}
        click={click}
        pricer={pricer}
      />
    </Box>
  );
}
