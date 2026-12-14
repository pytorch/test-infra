// The Trends chart's horizontal layout (lib/tests/cost/trendLayout.ts): while
// every bar keeps a 10 px slot the slot is today's (the plot's room over the
// bars), so a window that fits draws as it always has; past that the slot
// stays 10 px and the plot scrolls. Then where a scrolled view stands: the
// bars in it, what it brings into view, its hot edges, and where A and B lie
// on the footer scrollbar's track.

import {
  autoStep,
  clampScroll,
  EDGE_M,
  edgeZones,
  GUTTER,
  HOT,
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

// Today's formula (TrendBars before the minimum slot).
const today = (width: number, n: number) => {
  const plotW = Math.max(40, width - 56 - 8);
  const slot = n > 0 ? plotW / n : plotW;
  return { plotW, slot, barW: Math.max(1, Math.min(24, 0.7 * slot)) };
};

describe("layoutFor", () => {
  it("is today's formula, exactly, whenever every bar keeps MIN_SLOT", () => {
    expect([GUTTER, RIGHT, MIN_SLOT]).toEqual([56, 8, 10]);
    let checked = 0;
    for (const width of [300, 584, 648, 800, 960, 1137, 1200, 1800, 2400]) {
      for (const n of [0, 1, 6, 12, 13, 14, 26, 35, 42, 52, 73, 90, 113]) {
        const t = today(width, n);
        if (n * MIN_SLOT > t.plotW) continue;
        const l = layoutFor(width, n);
        expect(l).toEqual({
          plotW: t.plotW,
          slot: t.slot,
          barW: t.barW,
          contentW: t.plotW,
          overflow: false,
          maxScroll: 0,
        });
        checked++;
      }
    }
    expect(checked).toBeGreaterThan(80);
  });

  it("overflows by pixels, not bars: past plotW / 10 bars the slot stays 10 px", () => {
    // An 800, 1,200 or 1,800 px chart (a 736, 1,136 or 1,736 px plot) fits
    // 73, 113 or 173 bars at 10 px.
    for (const [width, fits] of [
      [800, 73],
      [1200, 113],
      [1800, 173],
    ]) {
      expect(layoutFor(width, fits).overflow).toBe(false);
      const over = layoutFor(width, fits + 1);
      expect(over.overflow).toBe(true);
      expect(over.slot).toBe(10);
      expect(over.barW).toBe(7);
      expect(over.contentW).toBe((fits + 1) * 10);
      expect(over.maxScroll).toBe((fits + 1) * 10 - (width - 64));
    }
    // Exactly 10 px a bar still fits.
    expect(layoutFor(64 + 730, 73)).toMatchObject({
      overflow: false,
      slot: 10,
    });
    // Day 365 on a 1,200 px chart: 3,650 px of bars, 2,514 of them scrolled.
    expect(layoutFor(1200, 365)).toMatchObject({
      overflow: true,
      contentW: 3650,
      maxScroll: 2514,
    });
    // Week 52 fits from 584 px; Month 12 always does.
    expect(layoutFor(584, 52).overflow).toBe(false);
    expect(layoutFor(583, 52).overflow).toBe(true);
    expect(layoutFor(300, 12).overflow).toBe(false);
  });

  it("takes the page's debug minslot as the least slot: 0 never scrolls", () => {
    // 14 bars fit 1,136 px at 10 px; at 100 px they need 1,400 and scroll.
    expect(layoutFor(1200, 14).overflow).toBe(false);
    expect(layoutFor(1200, 14, 100)).toMatchObject({
      overflow: true,
      slot: 100,
      barW: 24,
      contentW: 1400,
      maxScroll: 1400 - 1136,
    });
    // 0: the bars thin to fit however many, as before the minimum.
    const thin = layoutFor(1200, 365, 0);
    expect(thin.overflow).toBe(false);
    expect(thin.slot).toBeCloseTo(1136 / 365, 10);
    expect(thin.barW).toBeCloseTo(Math.max(1, 0.7 * (1136 / 365)), 10);
    // MIN_SLOT is the default.
    expect(layoutFor(1200, 365, MIN_SLOT)).toEqual(layoutFor(1200, 365));
  });
});

describe("edgeZones", () => {
  it("keeps today's 8 px inside at wide slots and shrinks it with the slot", () => {
    expect(edgeZones(21.3, false)).toEqual({ inside: 8, outside: 2 });
    expect(edgeZones(20, false)).toEqual({ inside: 8, outside: 2 });
    expect(edgeZones(MIN_SLOT, false)).toEqual({ inside: 4, outside: 2 });
    expect(edgeZones(12.5, false).inside).toBe(5);
    // A one-bar band at 10 px keeps 2 px in its middle that draws.
    const { inside } = edgeZones(MIN_SLOT, false);
    expect(MIN_SLOT - 2 * inside).toBe(2);
    expect(edgeZones(MIN_SLOT, true)).toEqual({ inside: 12, outside: 12 });
  });
});

describe("a scrolled view", () => {
  // 365 day bars on a 1,200 px chart: a 1,136 px view of 3,650 px.
  const l = layoutFor(1200, 365);

  it("keeps offsets to the content, and 0 while the bars fit", () => {
    expect(clampScroll(-5, l)).toBe(0);
    expect(clampScroll(99999, l)).toBe(2514);
    expect(clampScroll(10.4, l)).toBe(10);
    expect(clampScroll(300, layoutFor(1200, 42))).toBe(0);
  });

  it("lists the bars whose middles show", () => {
    expect(visibleBars(0, l, 365)).toEqual({ first: 0, last: 113 });
    expect(visibleBars(2514, l, 365)).toEqual({ first: 251, last: 364 });
    expect(visibleBars(4, l, 365)).toEqual({ first: 0, last: 113 });
    expect(visibleBars(6, l, 365)).toEqual({ first: 1, last: 113 });
    expect(visibleBars(10, l, 365)).toEqual({ first: 1, last: 114 });
    expect(visibleBars(0, layoutFor(1200, 42), 42)).toEqual({
      first: 0,
      last: 41,
    });
  });

  it("knows a range in view, and which edge one lies past", () => {
    expect(inView(100, 110, 100, l)).toBe(true);
    expect(inView(90, 110, 100, l)).toBe(false);
    expect(offView(80, 100, 100, l)).toBe("left");
    expect(offView(1236, 1246, 100, l)).toBe("right");
    expect(offView(1230, 1246, 100, l)).toBeNull();
    // Nothing is ever off view while the bars fit.
    const fit = layoutFor(1200, 42);
    expect(offView(2000, 2010, 0, fit)).toBeNull();
    expect(inView(2000, 2010, 0, fit)).toBe(true);
  });

  it("brings a range in by the nearest edge, EDGE_M in, never centred", () => {
    // Off to the right: its end EDGE_M in from the view's right edge.
    expect(scrollToShow(2000, 2070, 0, l)).toBe(2070 + EDGE_M - 1136);
    // Off to the left: its start EDGE_M in from the left edge.
    expect(scrollToShow(500, 570, 1000, l)).toBe(500 - EDGE_M);
    // In view, clear of the edges: stays.
    expect(scrollToShow(1100, 1170, 1000, l)).toBe(1000);
    // The newest bar from the start: clamped at the end.
    expect(scrollToShow(3640, 3650, 0, l)).toBe(2514);
    // Wider than the view: its start shows (or its end, when nearer).
    expect(scrollToShow(1500, 3000, 0, l)).toBe(1500 - EDGE_M);
    expect(scrollToShow(0, 1500, 2000, l)).toBe(1500 - 1136 + EDGE_M);
    expect(scrollToShow(100, 3000, 500, l)).toBe(500);
  });

  it("keeps a moved edge NEAR px or more in from the view's edges", () => {
    expect(NEAR).toBe(20);
    expect(scrollToX(1105, 0, l)).toBe(0);
    expect(scrollToX(1125, 0, l)).toBe(1125 + EDGE_M - 1136);
    expect(scrollToX(1110, 1000, l)).toBe(1000);
    expect(scrollToX(1010, 1000, l)).toBe(1010 - EDGE_M);
  });

  it("scrolls a drag in a hot edge with bars beyond it, faster deeper in", () => {
    expect(hotEdge(1136 - HOT - 1, 100, l).dir).toBe(0);
    expect(hotEdge(1136 - HOT / 2, 100, l)).toEqual({ dir: 1, depth: 0.5 });
    expect(hotEdge(1200, 100, l)).toEqual({ dir: 1, depth: 1 });
    expect(hotEdge(0, 100, l)).toEqual({ dir: -1, depth: 1 });
    // Nothing beyond that edge, or bars that fit: no auto-scroll.
    expect(hotEdge(1130, 2514, l).dir).toBe(0);
    expect(hotEdge(2, 0, l).dir).toBe(0);
    expect(hotEdge(2, 0, layoutFor(1200, 42)).dir).toBe(0);
    // Within a px of an end (a zoomed view's real end a fraction short of
    // maxScroll): nothing beyond it.
    expect(hotEdge(1130, 2514 - 0.6, l).dir).toBe(0);
    expect(hotEdge(2, 0.6, l).dir).toBe(0);
    // At least a pixel a frame, at most a slot.
    expect(autoStep(0.01, 10)).toBe(1);
    expect(autoStep(1, 10)).toBe(10);
  });

  it("starts a hot zone no deeper than the drag has been since its press", () => {
    // Pressed 10 px in from the left edge: the press, then moving right,
    // never scrolls left.
    expect(hotEdge(10, 500, l, { min: 10, max: 10 }).dir).toBe(0);
    expect(hotEdge(16, 500, l, { min: 10, max: 16 }).dir).toBe(0);
    // Moving back toward the edge does, measured from where it turned.
    expect(hotEdge(8, 500, l, { min: 8, max: 16 })).toEqual({
      dir: -1,
      depth: 0.5,
    });
    // Once out past the zone, the whole zone again.
    expect(hotEdge(HOT / 2, 500, l, { min: 10, max: 300 })).toEqual({
      dir: -1,
      depth: 0.5,
    });
    // The same at the right edge.
    expect(hotEdge(1126, 500, l, { min: 1126, max: 1130 }).dir).toBe(0);
    expect(hotEdge(1131, 500, l, { min: 1126, max: 1131 })).toEqual({
      dir: 1,
      depth: 0.5,
    });
    expect(hotEdge(1136 - HOT / 2, 500, l, { min: 600, max: 1131 })).toEqual({
      dir: 1,
      depth: 0.5,
    });
    // Pressed on the edge's last px, then past the view: full speed.
    expect(hotEdge(-5, 500, l, { min: -5, max: 0 })).toEqual({
      dir: -1,
      depth: 1,
    });
  });

  it("marks a range on the footer track by its share of the content", () => {
    // The track is the view's 1,136 px for all 3,650: bars 100 – 106 (1,000
    // – 1,070 px) at 1,000 / 3,650 of it, 70 / 3,650 wide.
    const k = 1136 / 3650;
    const week = trackMark(1000, 1070, l);
    expect(week.x).toBeCloseTo(1000 * k, 9);
    expect(week.w).toBeCloseTo(70 * k, 9);
    // One bar (3.1 px) stays above 3 px; a 1 px range widens to 3.
    expect(trackMark(0, 10, l).w).toBeCloseTo(10 * k, 9);
    expect(trackMark(500, 501, l).w).toBe(3);
    // The newest bar stays on the track, its right end at the track's.
    const last = trackMark(3640, 3650, l);
    expect(last.x + last.w).toBeCloseTo(1136, 9);
    // The whole window fills it.
    expect(trackMark(0, 3650, l)).toEqual({ x: 0, w: 1136 });
  });

  it("drops axis labels the view's edges would cut, only when scrolled", () => {
    // "Nov 23" is about 37 px wide.
    expect(labelCut(10, "Nov 23", 0, l)).toBe(true);
    expect(labelCut(25, "Nov 23", 0, l)).toBe(false);
    expect(labelCut(1130, "Nov 23", 0, l)).toBe(true);
    expect(labelCut(10, "Nov 23", 0, layoutFor(1200, 42))).toBe(false);
  });
});
