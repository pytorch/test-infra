// The Trends chart's horizontal layout, pure: how wide its bars' slots are,
// whether the bars overflow the plot (then the plot scrolls under the fixed
// y-axis), and where a scrolled view stands. Content x runs from the first
// bar's left edge (0) to the last's right edge (contentW); the view is the
// plotW-wide window of it from the scroller's scrollLeft.

export const GUTTER = 56; // y-axis labels, fixed beside the plot
export const RIGHT = 8;
// No bar's slot is thinner than this (a 7 px bar and a 3 px gap): past it,
// the plot scrolls rather than squeezing the bars.
export const MIN_SLOT = 10;
export const MAX_BAR_WIDTH = 24;
// A moved edge nearer a view edge than this is brought EDGE_M in (the keys).
export const NEAR = 20;
export const HOT = 32; // a drag this near a view edge scrolls the view
export const EDGE_M = 24; // a band scrolled into view sits this far in from the edge
const CHAR_PX = 6.1; // an 11 px axis label's character, about

export interface TrendLayout {
  plotW: number; // the plot's room beside the y-axis: the view's width
  slot: number; // one bar's slot
  barW: number;
  contentW: number; // every bar's slots end to end (plotW when they fit)
  overflow: boolean; // the bars need more room than plotW: the plot scrolls
  maxScroll: number; // contentW − plotW
}

// The slot fills the plot (today's formula) while every bar keeps minSlot;
// past that, the slot stays minSlot and the content outgrows the plot.
// minSlot is MIN_SLOT but for the page's debug minslot (0: never scrolls).
export function layoutFor(
  width: number,
  n: number,
  minSlot: number = MIN_SLOT
): TrendLayout {
  const plotW = Math.max(40, width - GUTTER - RIGHT);
  const overflow = n > 0 && n * minSlot > plotW;
  const slot = overflow ? minSlot : n > 0 ? plotW / n : plotW;
  const barW = Math.max(1, Math.min(MAX_BAR_WIDTH, 0.7 * slot));
  const contentW = overflow ? n * slot : plotW;
  return {
    plotW,
    slot,
    barW,
    contentW,
    overflow,
    maxScroll: overflow ? contentW - plotW : 0,
  };
}

// A band edge's grab zone, px inside and outside the band. The mouse's
// inside zone shrinks with the slot (8 px at today's sizes, 4 at MIN_SLOT)
// so a one-bar band keeps a middle that draws and its neighbours stay
// clickable; touch keeps its 12 px either side.
export function edgeZones(
  slot: number,
  touch: boolean
): { inside: number; outside: number } {
  return touch
    ? { inside: 12, outside: 12 }
    : { inside: Math.min(8, 0.4 * slot), outside: 2 };
}

const clamp = (v: number, lo: number, hi: number) =>
  Math.max(lo, Math.min(hi, v));

// A scroll offset kept to the content: whole px, 0 when the bars fit.
export function clampScroll(left: number, layout: TrendLayout): number {
  return layout.overflow ? clamp(Math.round(left), 0, layout.maxScroll) : 0;
}

// The bars whose middles are in view: every bar when they fit.
export function visibleBars(
  left: number,
  layout: TrendLayout,
  n: number
): { first: number; last: number } {
  if (!layout.overflow) return { first: 0, last: n - 1 };
  const { slot, plotW } = layout;
  return {
    first: clamp(Math.ceil(left / slot - 0.5), 0, n - 1),
    last: clamp(Math.floor((left + plotW) / slot - 0.5), 0, n - 1),
  };
}

// Content [x0, x1) wholly in view.
export function inView(
  x0: number,
  x1: number,
  left: number,
  layout: TrendLayout
): boolean {
  return (
    !layout.overflow || (x0 >= left - 0.5 && x1 <= left + layout.plotW + 0.5)
  );
}

// Which edge a range lies wholly past, or null when any of it is in view.
export function offView(
  x0: number,
  x1: number,
  left: number,
  layout: TrendLayout
): "left" | "right" | null {
  if (!layout.overflow) return null;
  if (x1 <= left + 0.5) return "left";
  if (x0 >= left + layout.plotW - 0.5) return "right";
  return null;
}

// The offset that brings content [x0, x1) into view by the nearest edge,
// never centred: EDGE_M in from that edge where there is room. A range
// wider than the view shows its start, or its end when that is nearer.
export function scrollToShow(
  x0: number,
  x1: number,
  left: number,
  layout: TrendLayout
): number {
  if (!layout.overflow) return 0;
  const w = layout.plotW;
  let t = left;
  if (x1 - x0 <= w) {
    const m = Math.min(EDGE_M, (w - (x1 - x0)) / 2);
    if (x0 - m < left) t = x0 - m;
    else if (x1 + m > left + w) t = x1 + m - w;
  } else if (x0 > left) t = x0 - Math.min(EDGE_M, x0 - left);
  else if (x1 < left + w) t = x1 - w + Math.min(EDGE_M, left + w - x1);
  return clampScroll(t, layout);
}

// The offset that keeps one content x NEAR px or more in from the view's
// edges, moving the view as little as it can.
export function scrollToX(
  x: number,
  left: number,
  layout: TrendLayout
): number {
  if (!layout.overflow) return 0;
  if (x < left + NEAR) return clampScroll(x - EDGE_M, layout);
  if (x > left + layout.plotW - NEAR)
    return clampScroll(x + EDGE_M - layout.plotW, layout);
  return left;
}

// A drag at view x (from the view's left edge) inside a HOT zone with bars
// beyond it (more than a px: a zoomed view may stop a fraction short of
// maxScroll): the direction to scroll and how deep in it is, 0..1. A zone
// starts no deeper than the drag has been since its press (`been`: the view
// x's it has run between), so a drag pressed 10 px in from the left edge
// scrolls left only once it moves left of there, and never while it moves
// away.
export function hotEdge(
  vx: number,
  left: number,
  layout: TrendLayout,
  been: { min: number; max: number } = { min: -Infinity, max: Infinity }
): { dir: -1 | 0 | 1; depth: number } {
  if (!layout.overflow) return { dir: 0, depth: 0 };
  const lo = Math.max(0, Math.min(HOT, been.max)); // the left zone's inner edge
  if (vx < lo && left > 1)
    return { dir: -1, depth: Math.min(1, (lo - vx) / Math.max(1, lo)) };
  const w = layout.plotW;
  const hi = Math.min(w, Math.max(w - HOT, been.min)); // the right zone's
  if (vx > hi && left < layout.maxScroll - 1)
    return { dir: 1, depth: Math.min(1, (vx - hi) / Math.max(1, w - hi)) };
  return { dir: 0, depth: 0 };
}

// Px an auto-scroll frame moves at a depth: at least 1, up to a slot.
export const autoStep = (depth: number, slot: number): number =>
  Math.max(1, Math.round(depth * slot));

// Content [x0, x1)'s mark on the footer scrollbar's track, which is plotW
// wide and stands for the whole content (as the native thumb does): its
// share of the content, at least 3 px wide and kept on the track.
export function trackMark(
  x0: number,
  x1: number,
  layout: TrendLayout
): { x: number; w: number } {
  const k = layout.plotW / layout.contentW;
  const w = Math.min(layout.plotW, Math.max(3, (x1 - x0) * k));
  return { x: Math.max(0, Math.min(x0 * k, layout.plotW - w)), w };
}

// An axis label centred at content x that the view's edges would cut.
export function labelCut(
  cx: number,
  text: string,
  left: number,
  layout: TrendLayout
): boolean {
  if (!layout.overflow) return false;
  const half = (text.length * CHAR_PX) / 2;
  return cx - half < left || cx + half > left + layout.plotW;
}
