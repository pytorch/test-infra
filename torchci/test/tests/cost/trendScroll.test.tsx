// The Trends chart over a window too long for its room (TrendBars with
// lib/tests/cost/trendLayout.ts), from trend.json with its data start moved
// back to Jun 1 so Day 180 draws 157 bars: 1,570 px of 10 px slots in an
// 896 px view (a 960 px chart). Driven through its handlers with
// react-test-renderer: it opens at the newest bars, the plot's own
// scrollbar hidden and a thin footer scrollbar under the axis in step with
// it both ways (the tests page's RunGrid idiom), A and B marked on its
// track; scrolling, the footer, Home/End and the pills move only the view
// (never the URL); a band scrolled wholly out of view trades its tab for a
// pill at that edge that scrolls it back, apart from the dashed pill of a
// band before the bars, which widens Show; a drag held at the view's edge
// scrolls and keeps growing B, Esc stops it; a click and the keys keep the
// band they moved in view; a new Show pins to the newest bars or brings B
// in. A window that fits draws none of it, until a narrow view makes it
// scroll. Its colours come from the theme, dark or light.

import { ThemeContext } from "@emotion/react";
import { createTheme, type Theme } from "@mui/material";
import { sideColor } from "components/tests/cost/trends/TrendBars";
import TrendsPanel from "components/tests/cost/trends/TrendsPanel";
import {
  addDays,
  type BarsScope,
  type TrendsPanelProps,
  type TrendsQuery,
} from "lib/api/tests/cost/contracts";
import { CostTrendSchema } from "lib/api/tests/cost/types";
import { makePricer, parseRatesFiles } from "lib/tests/cost/ratePeriods";
import { resolveCompare, trendContext } from "lib/tests/cost/select";
import { layoutFor } from "lib/tests/cost/trendLayout";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { renderToStaticMarkup } from "react-dom/server";
import { act, create, type ReactTestInstance } from "react-test-renderer";
import TREND_JSON from "./trend.json";

// The Show key as a button and the bar card as a line naming its bar and
// side: MUI's menus and poppers want a browser.
jest.mock("components/tests/HeaderSelect", () => ({
  __esModule: true,
  default: function HeaderSelect(props: { label: string; display: string }) {
    return require("react").createElement(
      "button",
      { "aria-label": `${props.label}: ${props.display}` },
      props.display
    );
  },
}));
jest.mock("components/tests/cost/trends/TrendTooltip", () => ({
  __esModule: true,
  default: function TrendTooltip(props: {
    open: boolean;
    bar: number;
    placement: string;
  }) {
    return props.open
      ? require("react").createElement(
          "output",
          null,
          `tooltip ${props.bar} ${props.placement}`
        )
      : null;
  },
}));

const answer = CostTrendSchema.parse(TREND_JSON);
const ctx = trendContext(answer);
const FIRST = "2026-06-01";
const LONG = { ...ctx, firstDay: FIRST }; // Day 180 draws Jun 1 – Nov 4
const day = (i: number) => addDays(FIRST, i); // bar i of the long window
const N = 157;
const ROOT: BarsScope = {
  trail: [],
  root: "o",
  by: "o",
  fromTrend: true,
  preview: false,
  hover: null,
};
const query = (patch: Partial<TrendsQuery> = {}): TrendsQuery => ({
  rollup: "day",
  show: null,
  cmp: null,
  a: null,
  b: null,
  per: "day",
  unit: "hours",
  ...patch,
});

function props(
  q: TrendsQuery = query({ show: 180 }),
  patch: Partial<TrendsPanelProps> = {}
): TrendsPanelProps {
  const c = patch.context ?? LONG;
  return {
    answer,
    context: c,
    loading: false,
    query: q,
    compare: resolveCompare(q, c),
    onQueryChange: jest.fn(),
    pricer: null,
    runnerHours: undefined,
    scope: ROOT,
    series: undefined,
    seriesLoading: false,
    workflowScope: null,
    slots: {},
    ...patch,
  };
}

const GUTTER = 56;
const textOf = (n: ReactTestInstance): string =>
  n.children.map((c) => (typeof c === "string" ? c : textOf(c))).join("");
const pointer = (x: number, extra: object = {}) => ({
  button: 0,
  clientX: x,
  clientY: 120,
  pointerId: 1,
  pointerType: "mouse",
  shiftKey: false,
  preventDefault: () => {},
  ...extra,
});
const key = (k: string, extra: object = {}) => ({
  key: k,
  shiftKey: false,
  metaKey: false,
  ctrlKey: false,
  altKey: false,
  target: {},
  defaultPrevented: false,
  preventDefault: jest.fn(),
  stopPropagation: jest.fn(),
  ...extra,
});

// Mounts the panel with a scroller `view` px wide (the chart 64 px wider;
// left alone, the 960 px it renders with), under `theme` when given (through
// the theme's context: MUI's ThemeProvider wants a document). The scroller
// and the footer scrollbar start right of the y-axis gutter; the plot SVG
// moves with the scroll. Setting a node's scrollLeft fires no event here: a
// test fires the one it means.
function mount(p: TrendsPanelProps, view?: number, theme?: Theme) {
  let scroller: { scrollLeft: number } | null = null;
  let footer: { scrollLeft: number } | null = null;
  const nodeMock = (element: {
    type: unknown;
    props: Record<string, unknown>;
  }) => {
    const isScroller =
      element.type === "div" && element.props["data-scroller"] !== undefined;
    const isFooter =
      element.type === "div" && element.props["data-scrollbar"] !== undefined;
    const isPlot =
      element.type === "svg" && element.props["data-bars"] !== undefined;
    const node = {
      scrollLeft: 0,
      clientWidth: isScroller || isFooter ? view : undefined,
      getBoundingClientRect: () => ({
        left:
          isScroller || isFooter
            ? GUTTER
            : isPlot
            ? GUTTER - (scroller?.scrollLeft ?? 0)
            : 0,
        top: 0,
        width: 960,
        height: 300,
      }),
      contains: () => false,
      focus: () => {},
      setPointerCapture: () => {},
      getAttribute: (name: string) => element.props[name] ?? null,
      setAttribute: () => {},
      removeAttribute: () => {},
      addEventListener: () => {},
      removeEventListener: () => {},
      style: {},
    };
    if (isScroller) scroller = node;
    if (isFooter) footer = node;
    return node;
  };
  let r!: ReturnType<typeof create>;
  const panel = <TrendsPanel {...p} />;
  act(() => {
    r = create(
      theme === undefined ? (
        panel
      ) : (
        <ThemeContext.Provider value={theme}>{panel}</ThemeContext.Provider>
      ),
      { createNodeMock: nodeMock }
    );
  });
  const host = (pred: (_n: ReactTestInstance) => boolean) =>
    r.root.find((n) => typeof n.type === "string" && pred(n));
  const plot = () => host((n) => n.props["data-bars"] !== undefined);
  const scrollerNode = () =>
    host((n) => n.type === "div" && n.props["data-scroller"] !== undefined);
  const group = () => host((n) => n.props.role === "group");
  // The footer scrollbar's scroller (none while the bars fit), and the
  // content width it holds.
  const footers = () =>
    r.root.findAll(
      (n) => n.type === "div" && n.props["data-scrollbar"] !== undefined
    );
  const footerNode = () => footers()[0];
  const footerWidth = () =>
    (footerNode().children[0] as ReactTestInstance).props.style.width;
  // The box around it, whose sx styles WebKit's scrollbar on it.
  const footerBox = () =>
    r.root.find(
      (n) =>
        n.props.sx?.["& > [data-scrollbar]::-webkit-scrollbar"] !== undefined
    );
  // A and B's marks on its track: side, x, width and colour.
  const trackSvg = () =>
    host((n) => n.type === "svg" && n.props["data-track-marks"] !== undefined);
  const trackMarks = () =>
    trackSvg()
      .findAll((n) => n.type === "rect")
      .map((n) => ({
        side: n.props["data-side"] as string,
        x: n.props.x as number,
        w: n.props.width as number,
        fill: n.props.fill as string,
      }));
  // Pills by their arrows: ◂ at the view's left edge, ▸ at its right.
  const pills = () =>
    r.root
      .findAll((n) => n.type === "button")
      .map(textOf)
      .filter((t) => /[◂▸]/.test(t));
  const pill = (text: string) =>
    r.root.find((n) => n.type === "button" && textOf(n) === text);
  // A pill's sx, on the MUI element holding its text.
  const pillSx = (text: string) =>
    r.root.find(
      (n) =>
        typeof n.type !== "string" &&
        n.props.sx !== undefined &&
        n.props.children === text
    ).props.sx as Record<string, unknown>;
  const chip = (label: string) =>
    host((n) => n.props["aria-pressed"] !== undefined && textOf(n) === label);
  // The pick row's A and B chips: their text, B's armed.
  const picks = () =>
    r.root
      .findAll(
        (n) =>
          typeof n.type === "string" && n.props["aria-pressed"] !== undefined
      )
      .filter((n) => /^[AB][A-Z][a-z]{2} \d/.test(textOf(n)))
      .map((n) => `${textOf(n)}${n.props["aria-pressed"] ? " (armed)" : ""}`);
  const tooltip = () =>
    r.root.findAll((n) => n.type === "output").map((n) => textOf(n));
  // A and B's tabs in the plot: content x and width.
  const tabRects = () =>
    plot()
      .findAll((n) => n.type === "g" && n.props["data-tab"] !== undefined)
      .map((g) => g.findAll((n) => n.type === "rect")[0])
      .map((n) => ({ x: n.props.x as number, w: n.props.width as number }));
  // The sides whose tabs are drawn.
  const tabSides = () =>
    plot()
      .findAll((n) => n.type === "g" && n.props["data-tab"] !== undefined)
      .map((g) => g.props["data-tab"] as string);
  const left = () => scroller!.scrollLeft;
  const footerLeft = () => footer!.scrollLeft;
  // The reader scrolls the plot: its offset, then its scroll event.
  const scroll = (to: number) => {
    scroller!.scrollLeft = to;
    act(() => scrollerNode().props.onScroll({}));
  };
  // The reader drags the footer scrollbar: its offset, then its event.
  const scrollFooter = (to: number) => {
    footer!.scrollLeft = to;
    act(() => footerNode().props.onScroll({}));
  };
  // A scroller moved on before its event fires (the browser fires a scroll
  // event a frame later), and each scroller's pending event.
  const movePlot = (to: number) => {
    scroller!.scrollLeft = to;
  };
  const moveFooter = (to: number) => {
    footer!.scrollLeft = to;
  };
  const firePlot = () => act(() => scrollerNode().props.onScroll({}));
  const fireFooter = () => act(() => footerNode().props.onScroll({}));
  // A pointer at content x (bars from 0), through the current scroll.
  const at = (x: number) => GUTTER + x - left();
  const press = (k: string, extra: object = {}) => {
    const e = key(k, extra);
    act(() => group().props.onKeyDown(e));
    return e;
  };
  const writes = () =>
    (p.onQueryChange as jest.Mock).mock.calls.map((c) => c[0]);
  return {
    r,
    plot,
    scrollerNode,
    group,
    footers,
    footerNode,
    footerWidth,
    footerBox,
    trackSvg,
    trackMarks,
    pills,
    pill,
    pillSx,
    chip,
    picks,
    tabRects,
    tabSides,
    tooltip,
    left,
    footerLeft,
    scroll,
    scrollFooter,
    movePlot,
    moveFooter,
    firePlot,
    fireFooter,
    at,
    press,
    writes,
  };
}

describe("a window that fits", () => {
  it("draws as before: no footer scrollbar, no pills, never scrolled", () => {
    const m = mount(props(query()));
    expect(m.plot().props["data-bars"]).toBe(42);
    expect(m.plot().props.width).toBe("100%");
    expect(m.footers()).toHaveLength(0);
    expect(
      m.r.root.findAll((n) => n.props["data-track-marks"] !== undefined)
    ).toHaveLength(0);
    expect(m.pills()).toEqual([]);
    expect(m.scrollerNode().props.style).toEqual({
      outline: "none",
      overflow: "visible",
    });
    expect(m.left()).toBe(0);
    // Home and End are the page's when there is nothing to scroll.
    const e = m.press("End");
    expect(e.preventDefault).not.toHaveBeenCalled();
    expect(m.left()).toBe(0);
  });

  it("scrolls in a narrow view, opening with B in view, not just the newest bars", () => {
    // Day 42 fits the 960 px it renders with first; the measured 300 px
    // view doesn't hold its 420 px. B on Sep 29 (bar 5, 50 – 60 px), A the
    // day before: both in view, no pills.
    const m = mount(
      props(query({ b: { from: "2026-09-29", to: "2026-09-29" } })),
      300
    );
    expect(m.footers()).toHaveLength(1);
    expect(m.footerWidth()).toBe(420);
    expect(m.left()).toBe(50 - 24);
    expect(m.footerLeft()).toBe(50 - 24);
    expect(m.pills()).toEqual([]);
    // B on the newest bar: the view opens at the end.
    const end = mount(props(query()), 300);
    expect(end.left()).toBe(420 - 300);
    expect(end.footerLeft()).toBe(420 - 300);
    expect(end.pills()).toEqual([]);
  });

  it("scrolls under the debug minslot, and never under minslot 0", () => {
    // Day 42 fits the 960 px chart at 10 px; at 64 px its 42 bars need
    // 2,688 px: the footer scrollbar shows and the view opens at the newest
    // bars.
    const wide = mount(props(query({ minSlot: 64 })));
    expect(wide.plot().props.width).toBe(42 * 64);
    expect(wide.footers()).toHaveLength(1);
    expect(wide.footerWidth()).toBe(42 * 64);
    expect(wide.left()).toBe(42 * 64 - 896);
    // Day 180 (157 bars) scrolls at 10 px; minslot 0 squeezes it to fit.
    const thin = mount(props(query({ show: 180, minSlot: 0 })));
    expect(thin.plot().props.width).toBe("100%");
    expect(thin.footers()).toHaveLength(0);
    expect(thin.left()).toBe(0);
  });

  it("server-renders without the footer scrollbar, a long window with it", () => {
    const fits = renderToStaticMarkup(<TrendsPanel {...props(query())} />);
    expect(fits).not.toContain("data-scrollbar");
    expect(fits).not.toContain("data-track-marks");
    expect(fits).not.toContain("scrollbar-width");
    const long = renderToStaticMarkup(<TrendsPanel {...props()} />);
    expect(long).toContain(`data-bars="${N}"`);
    expect(long).toContain(`width="${N * 10}"`);
    // The footer holds the content's width; the plot's own bar is hidden,
    // the footer's thin.
    expect(long).toContain("data-scrollbar");
    expect(long).toContain(`width:${N * 10}px`);
    expect(long).toContain("scrollbar-width:none");
    expect(long).toContain("scrollbar-width:thin");
  });
});

describe("a window too long for its room", () => {
  const l = layoutFor(960, N);
  const END = l.maxScroll; // 674

  it("opens at the newest bars, the footer scrollbar there with it", () => {
    expect(END).toBe(674);
    const m = mount(props());
    expect(m.plot().props.width).toBe(N * 10);
    expect(m.left()).toBe(END);
    expect(m.footers()).toHaveLength(1);
    expect(m.footerWidth()).toBe(N * 10);
    expect(m.footerLeft()).toBe(END);
    // A (Nov 3) and B (Nov 4) are both in view: no pills.
    expect(m.pills()).toEqual([]);
  });

  it("scrolls without writing: the scroller, Home/End, the footer scrollbar, the pills", () => {
    const p = props();
    const m = mount(p);
    const ticks = () =>
      m.r.root
        .findAll((n) => n.type === "text" && n.props.textAnchor === "end")
        .map(textOf);
    const before = ticks();
    m.scroll(120);
    expect(m.left()).toBe(120);
    expect(ticks()).toEqual(before); // the y-scale is the whole window's
    m.press("Home");
    expect(m.left()).toBe(0);
    expect(m.press("End").preventDefault).toHaveBeenCalled();
    expect(m.left()).toBe(END);
    m.scrollFooter(10);
    expect(m.left()).toBe(10);
    expect(ticks()).toEqual(before);
    // B's pill brings it back, the footer with it.
    act(() => m.pill("B · Nov 4 ▸").props.onClick());
    expect(m.left()).toBe(END);
    expect(m.footerLeft()).toBe(END);
    expect(p.onQueryChange).not.toHaveBeenCalled();
    // A and B stay where they were, B armed.
    expect(m.picks()).toEqual([
      expect.stringMatching(/^ANov 3/),
      expect.stringMatching(/^BNov 4.*\(armed\)$/),
    ]);
  });

  it("keeps the footer scrollbar and the plot in step both ways", () => {
    // B on Oct 29 (bar 150), in view at the newest bars.
    const q = query({ show: 180, b: { from: day(150), to: day(150) } });
    const p = props(q);
    const m = mount(p);
    const labels = () =>
      m.r.root
        .findAll(
          (n) =>
            n.type === "text" &&
            n.props.textAnchor === "middle" &&
            n.props.y === 13
        )
        .map(textOf);
    expect(m.footerLeft()).toBe(END);
    // The reader scrolls the plot (a trackpad): the footer follows.
    m.scroll(300);
    expect(m.footerLeft()).toBe(300);
    // The reader drags the footer's thumb: the plot follows, its axis laid
    // out for the new view (Jun 8, centred 75 px in, cut; Jun 15 shows).
    m.scrollFooter(120);
    expect(m.left()).toBe(120);
    expect(m.footerLeft()).toBe(120);
    expect(labels()).not.toContain("Jun 8");
    expect(labels()).toContain("Jun 15");
    // It is the reader's scroll: away from the newest bars, a new Show keeps
    // the view's first day. Aug 5 (bar 65) at the left, B in view; Day 150
    // starts Jun 8, so Aug 5 is its bar 58.
    m.scrollFooter(650);
    expect(m.left()).toBe(650);
    const p150 = {
      ...props({ ...q, show: 150 }),
      onQueryChange: p.onQueryChange,
    };
    act(() => m.r.update(<TrendsPanel {...p150} />));
    expect(m.left()).toBe(580);
    expect(m.footerLeft()).toBe(580);
    // The chart's own scrolls (End, Home) move it too.
    m.press("End");
    expect(m.footerLeft()).toBe(1500 - 896);
    m.press("Home");
    expect(m.footerLeft()).toBe(0);
    expect(p.onQueryChange).not.toHaveBeenCalled();
  });

  it("never pulls back the scroller the reader is moving to an echo's offset", () => {
    const m = mount(props());
    // A fling on the plot: the footer follows to 300, but the plot is at 340
    // by the time the footer's echo of 300 fires; then the plot's event
    // brings the footer on.
    m.scroll(300);
    expect(m.footerLeft()).toBe(300);
    m.movePlot(340);
    m.fireFooter();
    expect(m.left()).toBe(340);
    m.firePlot();
    expect(m.left()).toBe(340);
    expect(m.footerLeft()).toBe(340);
    // The reader drags the footer's thumb to 300: the plot follows, but the
    // thumb is at 360 by the time the plot's echo of 300 fires; then the
    // footer's event brings the plot on.
    m.scrollFooter(300);
    expect(m.left()).toBe(300);
    m.moveFooter(360);
    m.firePlot();
    expect(m.footerLeft()).toBe(360);
    m.fireFooter();
    expect(m.left()).toBe(360);
    expect(m.footerLeft()).toBe(360);
    // The view is laid out for where the plot is: Jul 6 (bar 35, centred
    // 355 px in) cut by its left edge, Jul 13 shown; Home still reaches the
    // start.
    const labels = m.r.root
      .findAll(
        (n) =>
          n.type === "text" &&
          n.props.textAnchor === "middle" &&
          n.props.y === 13
      )
      .map(textOf);
    expect(labels).not.toContain("Jul 6");
    expect(labels).toContain("Jul 13");
    m.press("Home");
    expect(m.left()).toBe(0);
    expect(m.footerLeft()).toBe(0);
  });

  it("takes the footer's echo of the chart's own scroll as no reader's", () => {
    // B Jun 11 – Sep 8 (bars 10 – 99): ] moves its end and the view, the
    // key card on B's first bar in view.
    const m = mount(
      props(query({ show: 180, b: { from: day(10), to: day(99) } }))
    );
    m.press("]");
    const card = [expect.stringMatching(/^tooltip 14 /)];
    expect(m.tooltip()).toEqual(card);
    expect(m.footerLeft()).toBe(m.left());
    // The two scroll events that view's move fires, the plot's then the
    // footer's: the card stays.
    act(() => m.scrollerNode().props.onScroll({}));
    act(() => m.footerNode().props.onScroll({}));
    expect(m.tooltip()).toEqual(card);
    // The reader's own drag of the footer: the card goes, as on a scroll of
    // the plot.
    m.scrollFooter(m.left() - 50);
    expect(m.tooltip()).toEqual([]);
  });

  it("clears the hover on scroll and opens the card toward the view's room", () => {
    const m = mount(props());
    m.press("Home");
    // Bar 80 sits right of the view's middle: the card opens to its left
    // (by its index among all 157 bars it would open right).
    act(() => m.plot().props.onPointerMove(pointer(m.at(805))));
    expect(m.tooltip()).toEqual(["tooltip 80 left-start"]);
    m.scroll(400);
    expect(m.tooltip()).toEqual([]);
    act(() => m.plot().props.onPointerMove(pointer(m.at(805))));
    expect(m.tooltip()).toEqual(["tooltip 80 right-start"]);
    // A drag of the footer clears it too.
    m.scrollFooter(420);
    expect(m.tooltip()).toEqual([]);
  });

  it("keeps a held drag at the right edge growing B as the view scrolls", () => {
    jest.useFakeTimers();
    try {
      const p = props();
      const m = mount(p);
      m.press("Home");
      // Press on bar 80 and drag past the view's right edge: B draws to
      // the last bar in view (89), never to bars out of sight.
      act(() => m.plot().props.onPointerDown(pointer(m.at(805))));
      act(() => m.plot().props.onPointerMove(pointer(GUTTER + 990)));
      expect(m.picks()[1]).toMatch(/^BAug 20 – Aug 29/);
      act(() => m.plot().props.onPointerUp(pointer(GUTTER + 990)));
      expect(m.left()).toBe(0);
      m.press("Home");
      (p.onQueryChange as jest.Mock).mockClear();
      // Again, held 26 px into the right edge's hot zone.
      act(() => m.plot().props.onPointerDown(pointer(m.at(805))));
      act(() => m.plot().props.onPointerMove(pointer(GUTTER + 890)));
      // Each frame scrolls 8 px (26 / 32 of a 10 px slot) and draws on,
      // the footer scrollbar with it.
      act(() => {
        jest.advanceTimersByTime(16 * 10);
      });
      expect(m.left()).toBe(80);
      expect(m.footerLeft()).toBe(80);
      expect(m.picks()[1]).toMatch(/^BAug 20 – Sep 6/);
      act(() => m.plot().props.onPointerUp(pointer(GUTTER + 890)));
      expect(m.writes()).toEqual([
        expect.objectContaining({ b: { from: day(80), to: day(97) } }),
      ]);
      // Released: the scrolling stops.
      act(() => {
        jest.advanceTimersByTime(16 * 10);
      });
      expect(m.left()).toBe(80);
    } finally {
      jest.useRealTimers();
    }
  });

  it("stops the auto-scroll and restores A/B on Esc", () => {
    jest.useFakeTimers();
    try {
      const p = props();
      const m = mount(p);
      m.press("Home");
      act(() => m.plot().props.onPointerDown(pointer(m.at(805))));
      act(() => m.plot().props.onPointerMove(pointer(GUTTER + 890)));
      act(() => {
        jest.advanceTimersByTime(16 * 5);
      });
      expect(m.left()).toBe(40);
      const esc = m.press("Escape");
      expect(esc.preventDefault).toHaveBeenCalled();
      act(() => {
        jest.advanceTimersByTime(16 * 10);
      });
      expect(m.left()).toBe(40);
      // The drag is over: the pointer, still held at the edge, scrolls
      // nothing more.
      act(() => m.plot().props.onPointerMove(pointer(GUTTER + 892)));
      act(() => {
        jest.advanceTimersByTime(16 * 10);
      });
      expect(m.left()).toBe(40);
      act(() => m.plot().props.onPointerUp(pointer(GUTTER + 892)));
      expect(p.onQueryChange).not.toHaveBeenCalled();
      expect(m.picks()[1]).toMatch(/^BNov 4/);
    } finally {
      jest.useRealTimers();
    }
  });

  it("scrolls a band its pill names into view, by the nearest edge", () => {
    const p = props();
    const m = mount(p);
    m.press("Home");
    // Both sides lie right of the view: no tabs, a pill each instead; B,
    // farther out, at the edge and A left of it (listed from the edge in),
    // so they read in date order.
    expect(m.tabRects()).toEqual([]);
    expect(m.pills()).toEqual(["B · Nov 4 ▸", "A · Nov 3 ▸"]);
    expect(m.pillSx("B · Nov 4 ▸")).toMatchObject({ right: 0 });
    expect(m.pillSx("A · Nov 3 ▸").right).toBeGreaterThan(0);
    // B to bar 3 with a click, then to the newest bars: B's pill on the left,
    // its tab gone meanwhile (A's, in view, stays).
    act(() => m.plot().props.onPointerDown(pointer(m.at(35))));
    act(() => m.plot().props.onPointerUp(pointer(m.at(35))));
    m.press("End");
    expect(m.left()).toBe(END);
    expect(m.pills()).toEqual([`◂ B · Jun 4`]);
    expect(m.pillSx("◂ B · Jun 4")).toMatchObject({ left: 0 });
    expect(m.tabSides()).toEqual(["a"]);
    const writes = m.writes().length;
    act(() => m.pill("◂ B · Jun 4").props.onClick());
    // Its start 24 px in from the view's left edge, the footer with it;
    // nothing written. B's tab is back; A, now off to the right, trades its
    // tab for a pill.
    expect(m.left()).toBe(30 - 24);
    expect(m.footerLeft()).toBe(30 - 24);
    expect(m.writes()).toHaveLength(writes);
    expect(m.pills()).toEqual(["A · Nov 3 ▸"]);
    expect(m.tabSides()).toEqual(["b"]);
  });

  it("brings a band in by the edge it lies past, never centring it", () => {
    const p = props(
      query({
        show: 180,
        a: { from: day(60), to: day(66) }, // 600 – 670 px
        b: { from: day(100), to: day(106) }, // 1,000 – 1,070 px
      })
    );
    const m = mount(p);
    // From the start, B lies right of the view: its end comes in 24 px from
    // the right edge.
    m.press("Home");
    expect(m.pills()).toEqual(["B · Sep 9 – 15 ▸"]);
    act(() => m.pill("B · Sep 9 – 15 ▸").props.onClick());
    expect(m.left()).toBe(1070 + 24 - 896);
    // From the end, A lies left of it: its start comes in 24 px from the
    // left edge.
    m.press("End");
    expect(m.pills()).toEqual(["◂ A · Jul 31 – Aug 6"]);
    act(() => m.pill("◂ A · Jul 31 – Aug 6").props.onClick());
    expect(m.left()).toBe(600 - 24);
    expect(m.pills()).toEqual([]);
    expect(p.onQueryChange).not.toHaveBeenCalled();
  });

  it("lists two pills on one edge in date order, whichever side is first", () => {
    // B (bars 10 – 16) before A (bars 30 – 36), both left of the view at
    // the newest bars: B's pill at the edge, A's after it.
    const lefts = mount(
      props(
        query({
          show: 180,
          a: { from: day(30), to: day(36) },
          b: { from: day(10), to: day(16) },
        })
      )
    );
    lefts.press("End");
    expect(lefts.pills()).toEqual(["◂ B · Jun 11 – 17", "◂ A · Jul 1 – 7"]);
    expect(lefts.pillSx("◂ B · Jun 11 – 17").left).toBe(0);
    expect(lefts.pillSx("◂ A · Jul 1 – 7").left).toBeGreaterThan(0);
    expect(lefts.tabSides()).toEqual([]);
    // A (Nov 3) after B (Oct 29), both right of the oldest bars: A's pill
    // at the edge, B's left of it.
    const rights = mount(
      props(
        query({
          show: 180,
          a: { from: day(155), to: day(155) },
          b: { from: day(150), to: day(150) },
        })
      )
    );
    rights.press("Home");
    expect(rights.pills()).toEqual(["A · Nov 3 ▸", "B · Oct 29 ▸"]);
    expect(rights.pillSx("A · Nov 3 ▸").right).toBe(0);
    expect(rights.pillSx("B · Oct 29 ▸").right).toBeGreaterThan(0);
  });

  it("gives a band a pill only once it is wholly out of view on that side", () => {
    const m = mount(
      props(
        query({
          show: 180,
          a: { from: day(60), to: day(66) }, // 600 – 670 px
          b: { from: day(100), to: day(106) }, // 1,000 – 1,070 px
        })
      )
    );
    // The view's left edge on A's last px: its tab, no pill.
    m.scroll(669);
    expect(m.pills()).toEqual([]);
    expect(m.tabSides()).toEqual(["a", "b"]);
    // Past its end: its pill on the left, its tab gone.
    m.scroll(670);
    expect(m.pills()).toEqual(["◂ A · Jul 31 – Aug 6"]);
    expect(m.tabSides()).toEqual(["b"]);
    // The view's right edge on B's first px (105 + 896 = 1,001): B's tab;
    // at B's start, B's pill on the right.
    m.scroll(105);
    expect(m.pills()).toEqual([]);
    expect(m.tabSides()).toEqual(["a", "b"]);
    m.scroll(104);
    expect(m.pills()).toEqual(["B · Sep 9 – 15 ▸"]);
    expect(m.tabSides()).toEqual(["a"]);
  });

  it("scrolls a click's band into view when it runs past the view", () => {
    const p = props();
    const m = mount(p);
    act(() => m.chip("Last 7 vs prior 7").props.onClick({}));
    m.press("Home");
    // B's 7 days placed from bar 85 run to bar 91, past the view's 896 px.
    act(() => m.plot().props.onPointerDown(pointer(m.at(855))));
    act(() => m.plot().props.onPointerUp(pointer(m.at(855))));
    expect(m.writes().at(-1)).toEqual(
      expect.objectContaining({ b: { from: day(85), to: day(91) } })
    );
    expect(m.left()).toBe(920 + 24 - 896);
    expect(m.footerLeft()).toBe(920 + 24 - 896);
  });

  it("keeps the band the keys move in view, clear of the view's edge", () => {
    const p = props();
    const m = mount(p);
    // B from Nov 4 back 100 bars (hopping A's Nov 3): Jul 26, bar 55.
    for (let i = 0; i < 100; i++) m.press("ArrowLeft");
    expect(m.writes().at(-1)).toEqual(
      expect.objectContaining({ b: { from: day(55), to: day(55) } })
    );
    expect(m.left()).toBe(550 - 24);
    // ] grows B at its end; the view keeps it.
    for (let i = 0; i < 3; i++) m.press("]");
    expect(m.writes().at(-1)).toEqual(
      expect.objectContaining({ b: { from: day(55), to: day(58) } })
    );
    expect(m.left()).toBe(550 - 24);
  });

  it("pins a new Show to the newest bars, else keeps the view and B in it", () => {
    const p = props(query({ show: 180 }));
    const m = mount(p, 436);
    expect(m.left()).toBe(1570 - 436);
    // Day 90 (Aug 7 – Nov 4) while at the newest bars: still there.
    const p90 = {
      ...p,
      ...props(query({ show: 90 })),
      onQueryChange: p.onQueryChange,
    };
    act(() => m.r.update(<TrendsPanel {...p90} />));
    expect(m.left()).toBe(900 - 436);
    expect(m.footerWidth()).toBe(900);
    expect(m.footerLeft()).toBe(900 - 436);
    // Scrolled to its oldest bars, B placed on Aug 17 (bar 10).
    m.press("Home");
    act(() => m.plot().props.onPointerDown(pointer(m.at(105))));
    act(() => m.plot().props.onPointerUp(pointer(m.at(105))));
    expect(m.left()).toBe(0);
    // Back to Day 180: Aug 7, the view's first day, stays first (bar 67),
    // with B (bar 77) in view.
    const p180 = { ...p, onQueryChange: p.onQueryChange };
    act(() => m.r.update(<TrendsPanel {...p180} />));
    expect(m.left()).toBe(670);
    expect(m.footerLeft()).toBe(670);
    // A load keeps the view, the track's marks dimmed with the plot.
    const opacity = () => m.trackSvg().props.style.opacity;
    expect(opacity()).toBe(1);
    act(() => m.r.update(<TrendsPanel {...p180} loading />));
    expect(m.left()).toBe(670);
    expect(m.plot().props.style.opacity).toBe(0.5);
    expect(opacity()).toBe(0.5);
  });

  it("brings B into view when it moves from outside the chart (Swap)", () => {
    const m = mount(props());
    m.press("Home");
    act(() =>
      m.r.root
        .find((n) => n.type === "button" && textOf(n) === "⇄ Swap")
        .props.onClick({})
    );
    // B is now Nov 3 (1,550 – 1,560 px): the view's end shows it.
    expect(m.picks()[1]).toMatch(/^BNov 3/);
    expect(m.left()).toBe(END);
  });

  it("keeps the middle of a one-day band drawable at 10 px slots", () => {
    const m = mount(
      props(query({ show: 180, b: { from: day(100), to: day(100) } }))
    );
    m.scroll(500);
    // 5 px into B's 10 px bar: 4 px edge zones either side leave it a
    // bar to hover (and click), not an edge.
    act(() => m.plot().props.onPointerMove(pointer(m.at(1005))));
    expect(m.tooltip()).toEqual([expect.stringMatching(/^tooltip 100 /)]);
  });

  it("keeps a band the view cuts with its tab on the part in view", () => {
    const m = mount(props());
    act(() => m.chip("Last 7 vs prior 7").props.onClick({}));
    // B is bars 150 – 156 (1,500 – 1,570 px); the view ends at 1,535 px.
    m.scroll(1535 - 896);
    const tabs = m.tabRects();
    expect(tabs).toHaveLength(2);
    for (const t of tabs) {
      expect(t.x).toBeGreaterThanOrEqual(m.left());
      expect(t.x + t.w).toBeLessThanOrEqual(m.left() + 896);
    }
    // Scrolled past both: no tabs, two pills instead.
    m.press("Home");
    expect(m.tabRects()).toEqual([]);
    expect(m.pills()).toEqual(["B · Oct 29 – Nov 4 ▸", "A · Oct 22 – 28 ▸"]);
  });

  it("pins a cut band's tab to the view's edge that cuts it", () => {
    const m = mount(
      props(
        query({
          show: 180,
          a: { from: day(60), to: day(66) }, // 600 – 670 px
          b: { from: day(100), to: day(106) }, // 1,000 – 1,070 px
        })
      )
    );
    // The view's right edge (1,046 px) cuts B: its tab ends there.
    m.scroll(150);
    let [a, b] = m.tabRects();
    expect(a.x).toBe(600);
    expect(b.x + b.w).toBeCloseTo(150 + 896, 6);
    // Its left edge (630 px) cuts A: its tab starts there.
    m.scroll(630);
    [a, b] = m.tabRects();
    expect(a.x).toBe(630);
    expect(b.x).toBe(1000);
  });

  it.each([600, 1200])(
    "never lays a tab under a pill, on a %i px chart",
    (width) => {
      const view = width - 64;
      // Pills and tabs in view x, as the chart sizes them (6.4 px a
      // character; a pill's 6 px padding either side, a tab's 14 px in all).
      const pillBoxes = (m: ReturnType<typeof mount>) =>
        m.pills().map((t) => {
          const sx = m.pillSx(t);
          const w = t.length * 6.4 + 12;
          return typeof sx.left === "number"
            ? { x0: sx.left, x1: sx.left + w }
            : {
                x0: view - (sx.right as number) - w,
                x1: view - (sx.right as number),
              };
        });
      const tabBoxes = (m: ReturnType<typeof mount>) =>
        m.tabRects().map((t) => ({
          x0: t.x - m.left(),
          x1: t.x - m.left() + t.w,
        }));
      const clear = (m: ReturnType<typeof mount>) => {
        const pills = pillBoxes(m);
        const tabs = tabBoxes(m);
        expect(pills).toHaveLength(1);
        expect(tabs).toHaveLength(1);
        for (const p of pills)
          for (const t of tabs) expect(t.x1 <= p.x0 || p.x1 <= t.x0).toBe(true);
      };
      // A scrolled out past the left edge (bars 10 – 16), B cut by it (bars
      // 35 – 50, 350 – 510 px): B's tab right of A's pill.
      const lefts = mount(
        props(
          query({
            show: 180,
            a: { from: day(10), to: day(16) },
            b: { from: day(35), to: day(50) },
          })
        ),
        view
      );
      lefts.scroll(400);
      expect(lefts.pills()).toEqual(["◂ A · Jun 11 – 17"]);
      clear(lefts);
      // B scrolled out past the right edge (bars 145 – 151), A cut by it
      // (bars 120 – 136, 1,200 – 1,370 px; the edge at 1,300 px): A's tab
      // left of B's pill.
      const rights = mount(
        props(
          query({
            show: 180,
            a: { from: day(120), to: day(136) },
            b: { from: day(145), to: day(151) },
          })
        ),
        view
      );
      rights.scroll(1300 - view);
      expect(rights.pills()).toEqual(["B · Oct 24 – 30 ▸"]);
      clear(rights);
      // Day 90 (Aug 7 – Nov 4) with A in July, before the bars: B's tab
      // (bars 5 – 30) right of A's widen pill, scrolled to the start or not.
      const widen = mount(
        props(
          query({
            show: 90,
            a: { from: "2026-07-01", to: "2026-07-07" },
            b: { from: "2026-08-12", to: "2026-09-06" },
          })
        ),
        view
      );
      if (widen.footers().length > 0) widen.press("Home");
      expect(widen.pills()).toEqual(["◂ A · Jul 1 – 7"]);
      clear(widen);
    }
  );

  it("widens Show from a dashed pill, then scrolls the side it showed into view", () => {
    const q = query({
      a: { from: "2026-07-01", to: "2026-07-07" },
      b: { from: "2026-10-29", to: "2026-11-04" },
    });
    const fits = props(q); // Day 42
    const p = {
      ...props({ ...q, show: 180 }),
      onQueryChange: fits.onQueryChange,
    };
    const m = mount(fits);
    expect(m.footers()).toHaveLength(0);
    expect(m.pills()).toEqual(["◂ A · Jul 1 – 7"]);
    // Dashed and titled as widening Show, unlike a pill that scrolls.
    expect(m.pill("◂ A · Jul 1 – 7").props["aria-label"]).toBe(
      "A · Jul 1 – Jul 7 is off the chart · widens Show"
    );
    expect(m.pillSx("◂ A · Jul 1 – 7")).toMatchObject({
      left: 0,
      outline: `1px dashed ${sideColor(createTheme(), "a")}`,
      outlineOffset: "1px",
    });
    expect(renderToStaticMarkup(<TrendsPanel {...fits} />)).toContain(
      "outline:1px dashed"
    );
    const widen = m.pill("◂ A · Jul 1 – 7");
    act(() => widen.props.onClick());
    expect(m.writes()).toEqual([{ show: 180 }]);
    // The page answers with Day 180: A (bars 30 – 36) scrolled into view;
    // B, off to the right, gets a pill that scrolls, solid.
    act(() => m.r.update(<TrendsPanel {...p} />));
    expect(m.footers()).toHaveLength(1);
    expect(m.left()).toBe(300 - 24);
    expect(m.footerLeft()).toBe(300 - 24);
    expect(m.pills()).toEqual(["B · Oct 29 – Nov 4 ▸"]);
    expect(m.pill("B · Oct 29 – Nov 4 ▸").props["aria-label"]).toBe(
      "Scroll to B · Oct 29 – Nov 4"
    );
    expect(m.pillSx("B · Oct 29 – Nov 4 ▸").outline).toBeUndefined();
    expect(m.writes()).toEqual([{ show: 180 }]);
  });

  it("scrolls a drag pressed in a hot zone only once it moves toward that edge", () => {
    jest.useFakeTimers();
    try {
      const p = props();
      const m = mount(p);
      m.scroll(500);
      // Pressed 10 px into the view (bar 51) and dragged 6 px right, away
      // from the left edge: the view holds still, B stays on bar 51.
      act(() => m.plot().props.onPointerDown(pointer(GUTTER + 10)));
      act(() => m.plot().props.onPointerMove(pointer(GUTTER + 16)));
      act(() => {
        jest.advanceTimersByTime(16 * 12);
      });
      expect(m.left()).toBe(500);
      expect(m.picks()[1]).toMatch(/^BJul 22·/);
      // Back toward the edge: it scrolls, and B draws leftwards.
      act(() => m.plot().props.onPointerMove(pointer(GUTTER + 4)));
      act(() => {
        jest.advanceTimersByTime(16 * 4);
      });
      expect(m.left()).toBeLessThan(500);
      act(() => m.plot().props.onPointerUp(pointer(GUTTER + 4)));
      expect(m.writes()).toEqual([
        expect.objectContaining({
          b: { from: day(Math.floor((m.left() + 4) / 10)), to: day(51) },
        }),
      ]);
    } finally {
      jest.useRealTimers();
    }
  });

  it("auto-scrolls all the way to the end, however slowly", () => {
    jest.useFakeTimers();
    try {
      const m = mount(props());
      m.scroll(END - 2);
      // 1 px into the right edge's hot zone: a px a frame, then the end.
      act(() => m.plot().props.onPointerDown(pointer(GUTTER + 500)));
      act(() => m.plot().props.onPointerMove(pointer(GUTTER + 896 - 31)));
      act(() => {
        jest.advanceTimersByTime(16 * 5);
      });
      expect(m.left()).toBe(END);
      expect(m.footerLeft()).toBe(END);
      act(() => m.plot().props.onPointerUp(pointer(GUTTER + 896 - 31)));
    } finally {
      jest.useRealTimers();
    }
  });

  it("cancels a drag whose pointer capture is lost", () => {
    jest.useFakeTimers();
    try {
      const p = props();
      const m = mount(p);
      m.press("Home");
      act(() => m.plot().props.onPointerDown(pointer(m.at(805))));
      act(() => m.plot().props.onPointerMove(pointer(GUTTER + 890)));
      act(() => {
        jest.advanceTimersByTime(16 * 3);
      });
      const left = m.left();
      expect(left).toBeGreaterThan(0);
      act(() => m.plot().props.onLostPointerCapture({ pointerId: 1 }));
      act(() => {
        jest.advanceTimersByTime(16 * 10);
      });
      expect(m.left()).toBe(left);
      act(() => m.plot().props.onPointerUp(pointer(GUTTER + 890)));
      expect(p.onQueryChange).not.toHaveBeenCalled();
      expect(m.picks()[1]).toMatch(/^BNov 4/);
    } finally {
      jest.useRealTimers();
    }
  });

  it("keeps the day at the view's left edge on a new Show once the reader scrolls away", () => {
    // B on Oct 29 (bar 150), in view at the newest bars.
    const q = query({ show: 180, b: { from: day(150), to: day(150) } });
    const p = props(q);
    const m = mount(p);
    expect(m.left()).toBe(END);
    // The reader's own scroll, B still in view: Aug 5 (bar 65) at the left.
    m.scroll(650);
    // Day 150 starts Jun 8: Aug 5 is its bar 58, and B (bar 143) shows.
    const p150 = {
      ...props({ ...q, show: 150 }),
      onQueryChange: p.onQueryChange,
    };
    act(() => m.r.update(<TrendsPanel {...p150} />));
    expect(m.left()).toBe(580);
    // At the newest bars again, a new Show stays there.
    m.scroll(1500 - 896);
    act(() => m.r.update(<TrendsPanel {...p} />));
    expect(m.left()).toBe(END);
  });

  it("drops the axis labels the view's edges would cut", () => {
    const m = mount(props());
    const labels = () =>
      m.r.root
        .findAll(
          (n) =>
            n.type === "text" &&
            n.props.textAnchor === "middle" &&
            n.props.y === 13
        )
        .map(textOf);
    // Mondays: Jun 1 (bar 0, centred 5 px in) would be cut by the left edge.
    m.press("Home");
    expect(labels()).not.toContain("Jun 1");
    expect(labels()).toContain("Jun 8");
    m.scroll(70);
    expect(labels()).not.toContain("Jun 8");
    expect(labels()).toContain("Jun 15");
  });

  it("opens the key card on a bar of the moved band in view", () => {
    // B Jun 11 – Sep 8 (bars 10 – 99), wider than the view.
    const m = mount(
      props(query({ show: 180, b: { from: day(10), to: day(99) } }))
    );
    m.press("]");
    // The moved end (1,010 px) 24 px in from the right edge: bars 14 on in
    // view; the card on bar 14, B's first in view, not its first (bar 10).
    expect(m.left()).toBe(1010 + 24 - 896);
    expect(m.tooltip()).toEqual([expect.stringMatching(/^tooltip 14 /)]);
  });

  it("brings B into view on a new Show after a widen pill that widened nothing", () => {
    // Data from Jan 1, 2025; A on Jun 2 – 8, 2025, past Day 365's reach.
    const OLD = { ...ctx, firstDay: "2025-01-01" };
    const q = query({
      show: 180,
      a: { from: "2025-06-02", to: "2025-06-08" },
      b: { from: "2026-08-01", to: "2026-08-01" },
    });
    const p = props(q, { context: OLD });
    const m = mount(p);
    expect(m.pills()).toEqual(["◂ A · Jun 2 – 8"]);
    act(() => m.pill("◂ A · Jun 2 – 8").props.onClick());
    expect(m.writes()).toEqual([]);
    m.press("End");
    // B scrolled out to the left: its pill after the widen pill.
    expect(m.pills()).toEqual(["◂ A · Jun 2 – 8", "◂ B · Aug 1"]);
    // Show 300 from a URL: B (bar 204, 2,040 px) comes into view.
    const p300 = {
      ...props({ ...q, show: 300 }, { context: OLD }),
      onQueryChange: p.onQueryChange,
    };
    act(() => m.r.update(<TrendsPanel {...p300} />));
    expect(m.left()).toBe(2040 - 24);
    expect(m.pills().filter((t) => t.includes("B"))).toEqual([]);
  });

  it("names every pill by its title; a pill before the data stays disabled", () => {
    const m = mount(
      props(
        query({
          show: 180,
          a: { from: "2026-05-01", to: "2026-05-07" },
          b: { from: day(10), to: day(10) },
        })
      )
    );
    m.press("End");
    const named = m.r.root
      .findAll((n) => n.type === "button")
      .filter((n) => /[◂▸]/.test(textOf(n)))
      .map((n) => n.props["aria-label"]);
    expect(named).toEqual([
      "A · May 1 – May 7 has no data",
      "Scroll to B · Jun 11",
    ]);
    // A, before the data, can't widen Show: its pill does nothing.
    const none = m.pill("◂ A · May 1 – 7");
    expect(none.props["aria-disabled"]).toBe(true);
    expect(none.props.onClick).toBeUndefined();
    expect(m.pill("◂ B · Jun 11").props["aria-disabled"]).toBeUndefined();
  });

  it("lays the rate strip at the content's width, scrolling with the bars", () => {
    const rates = (name: string) => ({
      name,
      text: readFileSync(join(__dirname, name), "utf8"),
    });
    const pricer = makePricer(
      parseRatesFiles([
        rates("rates_FAKE_weekly.json"),
        rates("rates_FAKE_weekly.meta.json"),
      ])
    );
    function Probe() {
      return <div data-probe />;
    }
    const strip = () => <Probe />;
    // The box holding the strip, inside the scroller.
    const holder = (m: ReturnType<typeof mount>) =>
      m
        .scrollerNode()
        .find(
          (n) => n.props.sx !== undefined && n.props.children?.type === Probe
        ).props.sx;
    const long = mount(
      props(query({ show: 180, unit: "usd" }), { pricer, renderStrip: strip })
    );
    expect(holder(long)).toEqual({ width: N * 10 });
    const fits = mount(
      props(query({ unit: "usd" }), { pricer, renderStrip: strip })
    );
    expect(holder(fits)).toEqual({ width: "100%" });
  });
});

describe("the scrolling chart's surfaces", () => {
  const l = layoutFor(960, N);

  it("keeps one tab stop, the touch and swipe rules, and Home/End named", () => {
    const m = mount(props());
    // The chart group is the tab stop; neither scroller takes one.
    expect(m.group().props.tabIndex).toBe(0);
    expect(m.scrollerNode().props.tabIndex).toBe(-1);
    expect(m.footerNode().props.tabIndex).toBe(-1);
    // A press on the footer hands the focus back to the group (a MUI Box,
    // whose ref this renderer leaves empty: here, only that it is safe).
    expect(m.footerNode().props.onFocus).toEqual(expect.any(Function));
    expect(() => m.footerNode().props.onFocus({})).not.toThrow();
    expect(m.group().props["aria-label"]).toMatch(
      /Home and End scroll a long window to its start or end\.$/
    );
    // A sideways swipe on the bars picks; the footer scrolls natively.
    expect(m.plot().props.style.touchAction).toBe("pan-y");
    // A swipe past the end never navigates back; the wheel scrolls the page.
    const style = m.scrollerNode().props.style;
    expect(style.overscrollBehaviorX).toBe("contain");
    expect(style.overflowY).toBe("hidden");
    const footer = m.footerNode().props.style;
    expect(footer.overscrollBehaviorX).toBe("contain");
    expect(footer.overflowY).toBe("hidden");
  });

  it("hides the plot's own scrollbar, as RunGrid's plot does", () => {
    const m = mount(props());
    expect(m.scrollerNode().props.style).toMatchObject({
      overflowX: "auto",
      scrollbarWidth: "none",
    });
    // WebKit's, from the box around it (the scroller is its first div).
    const around = m.r.root.find(
      (n) =>
        n.props.sx?.["& > div:first-of-type::-webkit-scrollbar"] !== undefined
    );
    expect(around.props.sx["& > div:first-of-type::-webkit-scrollbar"]).toEqual(
      { display: "none" }
    );
    expect(around.findByProps({ "data-scroller": true }).type).toBe("div");
  });

  it.each([
    ["light", createTheme()],
    ["dark", createTheme({ palette: { mode: "dark" } })],
  ])(
    "draws the footer scrollbar as RunGrid's, A and B on its track, in the %s theme",
    (_mode, theme) => {
      const m = mount(
        props(
          query({
            show: 180,
            a: { from: day(60), to: day(66) }, // 600 – 670 px
            b: { from: day(100), to: day(106) }, // 1,000 – 1,070 px
          })
        ),
        undefined,
        theme
      );
      // RunGrid's footer scrollbar: thin, its thumb the theme's disabled
      // action colour, on the bottom edge of a 10 px row under the axis, at
      // least the row's height and free to grow up past it for a thicker
      // native bar; WebKit's from the box around it.
      const thumb = theme.palette.action.disabled;
      const style = m.footerNode().props.style;
      expect(style).toMatchObject({
        position: "absolute",
        left: 0,
        right: 0,
        bottom: 0,
        minHeight: 10,
        overflowX: "auto",
        scrollbarWidth: "thin",
        scrollbarColor: `${thumb} transparent`,
      });
      expect(style.height).toBeUndefined();
      expect(style.top).toBeUndefined();
      expect(m.footerBox().props.sx).toMatchObject({
        height: 10,
        "& > [data-scrollbar]::-webkit-scrollbar": { height: 8 },
        "& > [data-scrollbar]::-webkit-scrollbar-thumb": {
          backgroundColor: thumb,
          borderRadius: 4,
        },
      });
      // A and B at their share of the whole window across the 896 px track,
      // in their colours: grey A, blue B.
      const k = l.plotW / l.contentW;
      const marks = m.trackMarks();
      expect(marks.map((t) => [t.side, t.fill])).toEqual([
        ["a", sideColor(theme, "a")],
        ["b", sideColor(theme, "b")],
      ]);
      expect(marks[0].x).toBeCloseTo(600 * k, 9);
      expect(marks[0].w).toBeCloseTo(70 * k, 9);
      expect(marks[1].x).toBeCloseTo(1000 * k, 9);
      expect(marks[1].w).toBeCloseTo(70 * k, 9);
      // Quiet and out of the way: 3 px at the track's bottom edge, hidden
      // from screen readers, taking no pointer so the scrollbar works under
      // them.
      const svg = m.trackSvg();
      expect(svg.props["aria-hidden"]).toBe(true);
      expect(svg.props.width).toBe(l.plotW);
      expect(svg.props.height).toBe(3);
      expect(svg.props.style).toMatchObject({
        position: "absolute",
        left: 0,
        bottom: 0,
        pointerEvents: "none",
      });
      // They stay put as the view scrolls, and follow A and B.
      m.scroll(300);
      expect(m.trackMarks()).toEqual(marks);
      act(() => m.plot().props.onPointerDown(pointer(m.at(1205))));
      act(() => m.plot().props.onPointerUp(pointer(m.at(1205))));
      const moved = m.trackMarks().find((t) => t.side === "b")!;
      expect(moved.x).toBeCloseTo(1200 * k, 9);
    }
  );

  it("marks a band the window's start cuts, one spanning it all, and one inside the other", () => {
    const k = l.plotW / l.contentW;
    const marksFor = (a: { from: string; to: string }) =>
      mount(props(query({ show: 180, a, b: { from: day(100), to: day(100) } })))
        .trackMarks()
        .find((t) => t.side === "a")!;
    // A from before the data's start to Jun 6 (bars 0 – 5): from the
    // track's start, its drawn bars' share.
    const cut = marksFor({ from: "2026-05-20", to: day(5) });
    expect(cut.x).toBe(0);
    expect(cut.w).toBeCloseTo(60 * k, 9);
    // A over every bar: the whole track.
    const all = marksFor({ from: "2026-05-20", to: day(N - 1) });
    expect(all.x).toBe(0);
    expect(all.w).toBe(l.plotW);
    // A inside B, and B inside A: the wider drawn first, the narrower on
    // top of it, so both show.
    const inB = mount(
      props(
        query({
          show: 180,
          a: { from: day(80), to: day(86) },
          b: { from: day(60), to: day(106) },
        })
      )
    );
    expect(inB.trackMarks().map((t) => [t.side, t.x])).toEqual([
      ["b", 600 * k],
      ["a", 800 * k],
    ]);
    const inA = mount(
      props(
        query({
          show: 180,
          a: { from: day(60), to: day(106) },
          b: { from: day(80), to: day(86) },
        })
      )
    );
    expect(inA.trackMarks().map((t) => t.side)).toEqual(["a", "b"]);
  });
});
