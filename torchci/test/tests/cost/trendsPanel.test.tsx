// The Trends panel (components/tests/cost/trends) from trend.json (a day
// answer ending Nov 5: cells Oct 22 – Nov 4) read as words under SSR, and
// driven through its handlers with react-test-renderer: a click places B, A
// arms with its key, Esc mid-drag restores (and calls preventDefault), a
// drag writes once on release, and no hint beyond the one foot line shows.

import TrendsPanel, {
  disclosures,
  pricedNote,
} from "components/tests/cost/trends/TrendsPanel";
import {
  barHead,
  daysLine,
  perLabel,
} from "components/tests/cost/trends/TrendTooltip";
import type {
  BarsScope,
  CostSeries,
  Day,
  Pricer,
  TrendsPanelProps,
  TrendsQuery,
} from "lib/api/tests/cost/contracts";
import { CostTrendSchema } from "lib/api/tests/cost/types";
import { foldBars, trendDayCells } from "lib/tests/cost/fold";
import { makePricer, parseRatesFiles } from "lib/tests/cost/ratePeriods";
import { prepareRunnerHours } from "lib/tests/cost/runnerHours";
import {
  resolveCompare,
  shownRange,
  trendContext,
} from "lib/tests/cost/select";
import { trendStacks } from "lib/tests/cost/stacks";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { renderToStaticMarkup } from "react-dom/server";
import { act, create, type ReactTestInstance } from "react-test-renderer";
import ANSWER_JSON from "./answer.json";
import SERIES_OWNER from "./series_owner.json";
import TREND_JSON from "./trend.json";

// The Show key as its props and its words: its menu is MUI's, whose popover
// listens on a browser's window, which these tests have none of.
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

// The breakdown card is MUI's Popper, which needs a document.
jest.mock("components/tests/cost/trends/TrendTooltip", () => ({
  __esModule: true,
  ...jest.requireActual("components/tests/cost/trends/TrendTooltip"),
  default: function TrendTooltip(props: { open: boolean; bar: number }) {
    return props.open
      ? require("react").createElement("output", null, `tooltip ${props.bar}`)
      : null;
  },
}));

const answer = CostTrendSchema.parse(TREND_JSON);
const ctx = trendContext(answer);
const runnerHours = prepareRunnerHours(ANSWER_JSON as never);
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

function props(patch: Partial<TrendsPanelProps> = {}): TrendsPanelProps {
  const q = patch.query ?? query();
  return {
    answer,
    context: ctx,
    loading: false,
    query: q,
    compare: resolveCompare(q, ctx),
    onQueryChange: jest.fn(),
    pricer: null,
    runnerHours,
    scope: ROOT,
    series: undefined,
    seriesLoading: false,
    workflowScope: null,
    slots: {},
    ...patch,
  };
}

function words(markup: string): string {
  return markup
    .replace(/<style\b[^>]*>[\s\S]*?<\/style>/g, "")
    .replace(/<[^>]+>/g, " ")
    .replace(/&#x27;/g, "'")
    .replace(/&quot;/g, '"')
    .replace(/&amp;/g, "&")
    .replace(/\s+/g, " ")
    .trim();
}

describe("TrendsPanel under SSR", () => {
  const markup = renderToStaticMarkup(<TrendsPanel {...props()} />);
  const text = words(markup);

  it("draws the band and the pick and quick rows, with no hint line", () => {
    expect(text).toContain("Trends");
    // The band says the workflow scope only: no "last N days" or "since".
    expect(text).toContain("Trends · all workflows Day Week Month");
    expect(text).toContain("Pick A Nov 3 · 1 day B Nov 4 · 1 day ⇄ Swap");
    expect(text).toContain(
      "Quick Day over day Week over week Month over month Last 7 vs prior 7 Last 28 vs prior 28"
    );
    // How to pick periods is behind the band's (i), not on the page.
    expect(text).not.toContain("Click a bar to place");
    // A and B on neighbouring bars: the tabs keep their letters; the live
    // line says B's figure.
    expect(text).toContain("B: Nov 4, 1 day, 38 h a day, ±0% vs A");
  });

  it("disables MoM, WoW and 28v28 on the fixture's dates", () => {
    const chip = (label: string) =>
      markup.match(new RegExp(`<[^>]*aria-[^>]*>${label}<`))?.[0] ?? "";
    expect(chip("Day over day")).toContain('aria-pressed="true"');
    expect(chip("Last 7 vs prior 7")).not.toContain("aria-disabled");
    for (const label of [
      "Week over week",
      "Month over month",
      "Last 28 vs prior 28",
    ]) {
      expect(chip(label)).toContain('aria-disabled="true"');
    }
  });

  it("keeps the band's (i) to three short lines, true to how A and B read", () => {
    const tip = /aria-label="(Test-job runner-hours[^"]*)"/.exec(markup)?.[1];
    expect(tip).toBeDefined();
    expect(tip!.split("\n").length).toBeLessThanOrEqual(3);
    expect(tip!.split(/\s+/).length).toBeLessThanOrEqual(30);
    // A, B and the drill count a partial bar as one whole bar.
    expect(tip).not.toMatch(/share of days/);
    // No data start date, which would grow stale.
    expect(tip).not.toMatch(/starts|before the first day|not tracked/i);
  });

  it("has no coach, toast, keycaps or Shift-drag caption", () => {
    for (const gone of [
      "Shift-drag",
      "Got it",
      "Show me",
      "Skip",
      "Release to set",
      "Drag to stretch",
      "set to",
      "Swapped",
      "Faded bars",
    ]) {
      expect(text).not.toContain(gone);
    }
  });

  it("keeps the last bars dimmed while a scope's series loads", () => {
    const loading = renderToStaticMarkup(
      <TrendsPanel
        {...props({
          scope: {
            ...ROOT,
            trail: [{ dim: "o", value: "inductor" }],
            by: "m",
            fromTrend: false,
          },
          seriesLoading: true,
        })}
      />
    );
    expect(loading).toContain("opacity:0.5");
    expect(words(loading)).toContain("inductor"); // the owner stack stays meanwhile
  });

  it("stacks a scope's series by machine (the live inductor answer)", () => {
    const series = SERIES_OWNER as unknown as CostSeries;
    const end = "2026-11-19";
    const c = {
      ...ctx,
      end,
      lastFull: "2026-11-18",
      days: new Set(series.days),
      filling: new Set(["2026-11-18"]),
      firstDay: series.days[0],
    };
    const q = query({
      a: { from: "2026-11-05", to: "2026-11-11" },
      b: { from: "2026-11-12", to: "2026-11-18" },
    });
    const text = words(
      renderToStaticMarkup(
        <TrendsPanel
          {...props({
            context: c,
            query: q,
            compare: resolveCompare(q, c),
            scope: {
              ...ROOT,
              trail: [{ dim: "o", value: "inductor" }],
              by: "m",
              fromTrend: false,
            },
            series,
          })}
        />
      )
    );
    expect(text).toContain("Linux x86_64 avx512");
    expect(text).toContain("Other machines");
    expect(text).not.toContain("Unknown machine"); // none in this answer
    // Inductor 14.4K → 11.8K h a day.
    expect(text).toContain("A · 14.4K h a day");
    expect(text).toContain("B · 11.8K h a day");
    expect(text).toContain("Nov 18 is still filling");
  });

  it("reads week bars as totals and A and B a week (the live inductor answer)", () => {
    const series = SERIES_OWNER as unknown as CostSeries;
    const end = "2026-11-19";
    const c = {
      ...ctx,
      end,
      lastFull: "2026-11-18",
      days: new Set(series.days),
      filling: new Set(["2026-11-18"]),
      firstDay: series.days[0],
    };
    const q = query({
      rollup: "week",
      a: { from: "2026-11-02", to: "2026-11-08" },
      b: { from: "2026-11-09", to: "2026-11-15" },
    });
    const text = words(
      renderToStaticMarkup(
        <TrendsPanel
          {...props({
            context: c,
            query: q,
            compare: resolveCompare(q, c),
            scope: {
              ...ROOT,
              trail: [{ dim: "o", value: "inductor" }],
              by: "m",
              fromTrend: false,
            },
            series,
          })}
        />
      )
    );
    // Whole weeks: a week is the week's sum, 121.5K → 82.8K h (−32%).
    expect(text).toContain("A · 121.5K h a week");
    expect(text).toContain("B · 82.8K h a week");
    expect(text).toContain("▼ 32% vs A");
    // The axis is in the bars' unit: week sums reach past 100K h.
    expect(text).toMatch(/\b1[0-9]0K h\b/);
    expect(text).toContain("Total Per commit");
    expect(text).not.toContain("Per day");
  });
});

// A node with a box: the chart 960 px wide, so 42 bars of (960 − 64) / 42
// px; the plot and its scroller start right of the 56 px y-axis gutter.
const nodeMock = (element: {
  type: unknown;
  props: Record<string, unknown>;
}) => ({
  getBoundingClientRect: () => ({
    left:
      element.props["data-scroller"] !== undefined ||
      (element.type === "svg" && element.props.onPointerDown !== undefined)
        ? 56
        : 0,
    top: 0,
    width: 960,
    height: 300,
  }),
  focus: () => {},
  setPointerCapture: () => {},
  // MUI's Tooltip reads back the attribute it put on its child.
  getAttribute: (name: string) => element.props[name] ?? null,
  setAttribute: () => {},
  removeAttribute: () => {},
  addEventListener: () => {},
  removeEventListener: () => {},
  style: {},
});
const SLOT = (960 - 64) / 42;
const barX = (i: number) => 56 + (i + 0.5) * SLOT;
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

function mount(p: TrendsPanelProps) {
  let r!: ReturnType<typeof create>;
  act(() => {
    r = create(<TrendsPanel {...p} />, { createNodeMock: nodeMock });
  });
  const svg = () =>
    r.root.find(
      (n: ReactTestInstance) =>
        n.type === "svg" && n.props.onPointerDown !== undefined
    );
  const group = () =>
    r.root.find(
      (n: ReactTestInstance) =>
        typeof n.type === "string" && n.props.role === "group"
    );
  const chips = () =>
    r.root
      .findAll(
        (n: ReactTestInstance) =>
          typeof n.type === "string" && n.props["aria-pressed"] !== undefined
      )
      .map((n) => n.props["aria-pressed"]);
  return { r, svg, group, chips };
}

describe("bars kept while a scope's series loads", () => {
  it("are the same split's only: a new split's trend draws its own owners meanwhile", () => {
    const series = SERIES_OWNER as unknown as CostSeries;
    const c = {
      ...ctx,
      end: "2026-11-19",
      lastFull: "2026-11-18",
      days: new Set(series.days),
      filling: new Set(["2026-11-18"]),
      firstDay: series.days[0],
    };
    const q = query({
      a: { from: "2026-11-05", to: "2026-11-11" },
      b: { from: "2026-11-12", to: "2026-11-18" },
    });
    const p = props({
      context: c,
      query: q,
      compare: resolveCompare(q, c),
      scope: {
        ...ROOT,
        trail: [{ dim: "o", value: "inductor" }],
        by: "m",
        fromTrend: false,
      },
      series,
    });
    const { r } = mount(p);
    const drawn = () => JSON.stringify(r.toJSON());
    expect(drawn()).toContain("Linux x86_64 avx512");
    // The same split's series loading: inductor's machines stay.
    const loading = { ...p, series: undefined, seriesLoading: true };
    act(() => r.update(<TrendsPanel {...loading} />));
    expect(drawn()).toContain("Linux x86_64 avx512");
    // Test ratio's trend in, its series not: occupancy's machines never.
    const ratio = { ...answer, attribution: "test_ratio" as const };
    act(() => r.update(<TrendsPanel {...loading} answer={ratio} />));
    expect(drawn()).not.toContain("Linux x86_64 avx512");
    act(() => r.unmount());
  });
});

describe("TrendsPanel gestures", () => {
  // Bar 40 is Nov 3 (bars run Sep 24 – Nov 4).
  it("places B with a click and writes only a and b", () => {
    const p = props();
    const { svg } = mount(p);
    act(() => svg().props.onPointerDown(pointer(barX(30))));
    act(() => svg().props.onPointerUp(pointer(barX(30))));
    expect(p.onQueryChange).toHaveBeenCalledTimes(1);
    expect(p.onQueryChange).toHaveBeenCalledWith({
      rollup: "day",
      cmp: null,
      a: { from: "2026-11-03", to: "2026-11-03" },
      b: { from: "2026-10-24", to: "2026-10-24" },
    });
  });

  it("arms A with its key and moves it with the arrows", () => {
    const p = props();
    const { group, chips } = mount(p);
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
    act(() => group().props.onKeyDown(key("a")));
    expect(chips().slice(0, 2)).toEqual([true, false]);
    act(() => group().props.onKeyDown(key("ArrowLeft")));
    expect(p.onQueryChange).toHaveBeenLastCalledWith({
      rollup: "day",
      cmp: null,
      a: { from: "2026-11-02", to: "2026-11-02" },
      b: { from: "2026-11-04", to: "2026-11-04" },
    });
  });

  it("restores A/B on Esc mid-drag and calls preventDefault", () => {
    const p = props();
    const { svg, group, r } = mount(p);
    act(() => svg().props.onPointerDown(pointer(barX(20))));
    act(() => svg().props.onPointerMove(pointer(barX(25))));
    // Live: B's chip reads the drawn days while the drag runs.
    expect(words(JSON.stringify(r.toJSON()))).toContain("Oct 14 – Oct 19");
    const esc = {
      key: "Escape",
      target: {},
      preventDefault: jest.fn(),
      stopPropagation: jest.fn(),
    };
    act(() => group().props.onKeyDown(esc));
    expect(esc.preventDefault).toHaveBeenCalled();
    act(() => svg().props.onPointerUp(pointer(barX(25))));
    expect(p.onQueryChange).not.toHaveBeenCalled();
    expect(words(JSON.stringify(r.toJSON()))).not.toContain("Oct 14 – Oct 19");
  });

  it("writes a drag once, on release", () => {
    const p = props();
    const { svg } = mount(p);
    act(() => svg().props.onPointerDown(pointer(barX(20))));
    act(() => svg().props.onPointerMove(pointer(barX(22))));
    act(() => svg().props.onPointerMove(pointer(barX(25))));
    expect(p.onQueryChange).not.toHaveBeenCalled();
    act(() => svg().props.onPointerUp(pointer(barX(25))));
    expect(p.onQueryChange).toHaveBeenCalledTimes(1);
    expect(p.onQueryChange).toHaveBeenCalledWith(
      expect.objectContaining({ b: { from: "2026-10-14", to: "2026-10-19" } })
    );
  });

  it("treats a 3 px wobble as a click", () => {
    const p = props();
    const { svg } = mount(p);
    act(() => svg().props.onPointerDown(pointer(barX(30))));
    act(() => svg().props.onPointerMove(pointer(barX(30) + 3)));
    act(() => svg().props.onPointerUp(pointer(barX(30) + 3)));
    expect(p.onQueryChange).toHaveBeenCalledWith(
      expect.objectContaining({ b: { from: "2026-10-24", to: "2026-10-24" } })
    );
  });
});

describe("disclosures", () => {
  const shown = shownRange("day", 42, ctx.end);
  const folded = foldBars(trendDayCells(answer), "day", shown, ctx);
  const stacks = trendStacks(folded, {
    repo: "pytorch/pytorch",
    unit: "hours",
    per: "commit",
    pricer: null,
    scope: ROOT,
    colored: [],
  });
  it("orders filling, coverage, weekends, overlap and per-commit noise", () => {
    const items = disclosures({
      folded,
      stacks,
      sel: {
        rollup: "day",
        a: { from: "2026-10-01", to: "2026-10-03" },
        b: { from: "2026-10-03", to: "2026-10-03" },
        preset: null,
      },
      per: "commit",
      unit: "hours",
      pricer: null,
      context: { ...ctx, filling: new Set(["2026-11-04"]) },
    });
    expect(items).toEqual([
      "Nov 4 is still filling (reads low until the 03:30 UTC rerun)",
      "A has no data, B has no data",
      "A and B overlap by 1 day",
    ]);
  });

  it("says a side before the data has no data, with no start date", () => {
    const items = disclosures({
      folded,
      stacks,
      sel: {
        rollup: "day",
        a: { from: "2026-10-01", to: "2026-10-07" },
        b: { from: "2026-11-03", to: "2026-11-03" },
        preset: null,
      },
      per: "day",
      unit: "hours",
      pricer: null,
      context: { ...ctx, firstDay: "2026-10-22" },
    });
    expect(items).toContain("A has no data");
    expect(items.join(" · ")).not.toMatch(/starts|Oct 22/);
  });
});

describe("priced days", () => {
  it("notes a side with fewer priced days than days, never one with none", () => {
    expect(pricedNote({ days: 7, pricedDays: 3 })).toBe("3 of 7 days priced");
    expect(pricedNote({ days: 7, pricedDays: 7 })).toBeNull();
    expect(pricedNote({ days: 7, pricedDays: 0 })).toBeNull();
  });
});

describe("disclosures in $ (gap file)", () => {
  const pricer = makePricer(
    parseRatesFiles([
      {
        name: "rates_FAKE_weekly_gap.json",
        text: readFileSync(
          join(__dirname, "rates_FAKE_weekly_gap.json"),
          "utf8"
        ),
      },
    ])
  );
  const shown = shownRange("month", 12, ctx.end);
  const folded = foldBars(trendDayCells(answer), "month", shown, ctx);
  const stacks = trendStacks(folded, {
    repo: "pytorch/pytorch",
    unit: "usd",
    per: "day",
    pricer,
    scope: ROOT,
    colored: [],
  });
  it("says how many of B's days are priced and lists gaps only from the data start", () => {
    const items = disclosures({
      folded,
      stacks,
      sel: {
        rollup: "month",
        a: { from: "2026-10-01", to: "2026-10-31" },
        b: { from: "2026-11-01", to: "2026-11-30" },
        preset: null,
      },
      per: "day",
      unit: "usd",
      pricer,
      context: ctx,
    });
    const text = items.join(" · ");
    // Nov 1 has rates; Nov 2–4 fall in the file's Nov 2–8 gap.
    expect(text).toContain("B: 1 of 4 days priced");
    // The file starts Oct 19; days before the data never read as gaps.
    const rates = items.find((i) => i.startsWith("Rates "))!;
    expect(rates).toContain("no rates");
    const firstGap = rates.match(/· ([A-Z][a-z]{2} \d+)[^·]*no rates/)?.[1];
    expect(firstGap).toBeDefined();
    expect(Date.parse(`${firstGap} 2026`)).toBeGreaterThanOrEqual(
      Date.parse(`${ctx.firstDay}T00:00:00`)
    );
  });
});

// Per active PR on trend.json: Oct 22 has no PR split; Nov 4 holds 19 PR
// hours over 4 active PRs, Oct 23 – 28 18.5 a day over 30 in all.
describe("per active PR", () => {
  const shown = shownRange("day", 42, ctx.end);
  const folded = foldBars(trendDayCells(answer), "day", shown, ctx);
  const stacksOf = (per: TrendsQuery["per"]) =>
    trendStacks(folded, {
      repo: "pytorch/pytorch",
      unit: "hours",
      per,
      pricer: null,
      scope: ROOT,
      colored: [],
    });
  const stacks = stacksOf("pr");
  const at = (day: string) => folded.bars.findIndex((b) => b.start === day);

  it("offers Per active PR beside Total and Per commit, and writes per=pr", () => {
    const text = words(renderToStaticMarkup(<TrendsPanel {...props()} />));
    expect(text).toContain("Total Per commit Per active PR");
    const p = props();
    const { r } = mount(p);
    const key = r.root.find(
      (n: ReactTestInstance) =>
        typeof n.type === "string" &&
        n.props["aria-pressed"] === false &&
        n.children.includes("Per active PR")
    );
    act(() => key.props.onClick());
    expect(p.onQueryChange).toHaveBeenCalledWith({ per: "pr" });
  });

  it("reads A without a PR split as no PR data, never 0, and B per active PR", () => {
    const q = query({
      per: "pr",
      a: { from: "2026-10-22", to: "2026-10-22" },
      b: { from: "2026-11-04", to: "2026-11-04" },
    });
    const text = words(
      renderToStaticMarkup(
        <TrendsPanel
          {...props({ query: q, compare: resolveCompare(q, ctx) })}
        />
      )
    );
    expect(text).toContain("A · no PR data");
    expect(text).toContain("B · 4.8 h per active PR");
    expect(text).toContain("B: Nov 4, 1 day, 4.8 h per active PR");
    expect(text).not.toContain("vs A");
    expect(text).not.toMatch(/A · 0 h/);
  });

  it("discloses the days without a PR split, a side's coverage and one day's noise", () => {
    const items = disclosures({
      folded,
      stacks,
      sel: {
        rollup: "day",
        a: { from: "2026-10-22", to: "2026-10-28" },
        b: { from: "2026-11-04", to: "2026-11-04" },
        preset: null,
      },
      per: "pr",
      unit: "hours",
      pricer: null,
      context: ctx,
    });
    expect(items).toEqual([
      "1 of 14 days shown have no PR split (no bar)",
      "A: 6 of 7 days have PR split",
      "per active PR varies from day to day; compare 7 days to spot smaller changes",
    ]);
    const none = disclosures({
      folded,
      stacks,
      sel: {
        rollup: "day",
        a: { from: "2026-10-22", to: "2026-10-22" },
        b: { from: "2026-10-29", to: "2026-11-04" },
        preset: null,
      },
      per: "pr",
      unit: "hours",
      pricer: null,
      context: ctx,
    });
    expect(none).toContain("A has no PR split");
    // Per day and per commit say nothing of the split.
    for (const per of ["day", "commit"] as const) {
      const text = disclosures({
        folded,
        stacks: stacksOf(per),
        sel: {
          rollup: "day",
          a: { from: "2026-10-22", to: "2026-10-28" },
          b: { from: "2026-10-29", to: "2026-11-04" },
          preset: null,
        },
        per,
        unit: "hours",
        pricer: null,
        context: ctx,
      }).join(" · ");
      expect(text).not.toMatch(/PR split/);
    }
  });

  it("heads a bar without a PR split no PR data; a bar without data no data", () => {
    expect(barHead(stacks, folded, at("2026-10-22"))).toBe("no PR data");
    expect(barHead(stacks, folded, at("2026-10-01"))).toBe("no data");
    expect(barHead(stacks, folded, at("2026-11-04"))).toBe(
      "4.8 h per active PR"
    );
    // Per day and per commit as before.
    expect(barHead(stacksOf("day"), folded, at("2026-10-22"))).toBe("37 h");
    expect(barHead(stacksOf("commit"), folded, at("2026-11-04"))).toBe(
      "1.3 h per commit"
    );
    expect(perLabel("hours", "pr", 3.7)).toBe("3.7 h per active PR");
  });
});

// Per active PR with nothing to divide: a side or bar whose PR split holds
// no active PR, or ($) whose PR hours are all unpriced, reads blank as the
// drill does, never 0.
describe("per active PR without a divisor", () => {
  // Every day priced but the gaps, each label at the price.
  const stub = (price: number | null, gaps: Day[] = []): Pricer => ({
    set: {
      file: "rates.json",
      metaFile: null,
      basis: null,
      generatedAt: null,
      legacy: true,
      periods: [],
    },
    rate: (_label, day) => (gaps.includes(day) ? null : price),
    piece: () => ({ rate: null, priced: 0, exact: true }),
    dayKind: (day) => (gaps.includes(day) ? "gap" : "legacy"),
    segments: () => [],
    coverageLine: () => null,
  });
  const withPrs = (prs: (_day: Day, _prs: number) => number) =>
    CostTrendSchema.parse({
      ...TREND_JSON,
      daily: {
        ...TREND_JSON.daily,
        active_prs: TREND_JSON.daily.active_prs.map((n, i) =>
          prs(TREND_JSON.daily.days[i], n)
        ),
      },
    });
  // Oct 29 holds 19 PR hours over no active PR.
  const noOct29 = withPrs((d, n) => (d === "2026-10-29" ? 0 : n));
  const sides = {
    a: { from: "2026-10-29", to: "2026-10-29" },
    b: { from: "2026-11-04", to: "2026-11-04" },
  };
  const panel = (patch: Partial<TrendsQuery>, p: Partial<TrendsPanelProps>) => {
    const q = query({ per: "pr", ...sides, ...patch });
    return words(
      renderToStaticMarkup(
        <TrendsPanel
          {...props({ query: q, compare: resolveCompare(q, ctx), ...p })}
        />
      )
    );
  };
  const stacksOf = (
    folded: ReturnType<typeof foldBars>,
    per: TrendsQuery["per"],
    pricer: Pricer | null = null
  ) =>
    trendStacks(folded, {
      repo: "pytorch/pytorch",
      unit: pricer === null ? "hours" : "usd",
      per,
      pricer,
      scope: ROOT,
      colored: [],
    });
  const dayFold = (a = answer) =>
    foldBars(trendDayCells(a), "day", shownRange("day", 42, ctx.end), ctx);
  const at = (f: ReturnType<typeof foldBars>, day: string) =>
    f.bars.findIndex((b) => b.start === day);

  it("reads a side with a PR split and no active PR as –, comparing nothing", () => {
    const text = panel({}, { answer: noOct29 });
    expect(text).toContain("A · –");
    expect(text).toContain("B · 4.8 h per active PR");
    expect(text).not.toContain("vs A");
    expect(text).not.toMatch(/A · 0 h/);
  });

  it("in $ reads no rates when every PR hour is unpriced, – with no priced active PR", () => {
    const none = panel({ unit: "usd" }, { pricer: stub(null) });
    expect(none).toContain("A · no rates");
    expect(none).toContain("B · no rates");
    expect(none).not.toMatch(/\$0[.0-9]* per active PR/);
    const zero = panel({ unit: "usd" }, { answer: noOct29, pricer: stub(2) });
    expect(zero).toContain("A · –");
    expect(zero).toContain("B · $9.50 per active PR");
    expect(zero).not.toContain("vs A");
  });

  it("heads a bar with no active PR –, and one with every PR hour unpriced no rates", () => {
    const f = dayFold(noOct29);
    expect(barHead(stacksOf(f, "pr"), f, at(f, "2026-10-29"))).toBe("–");
    const unpriced = stacksOf(dayFold(), "pr", stub(null));
    expect(barHead(unpriced, dayFold(), at(dayFold(), "2026-11-04"))).toBe(
      "no rates"
    );
    // Per day and per commit as before: their days are priced.
    for (const per of ["day", "commit"] as const) {
      const st = stacksOf(dayFold(), per, stub(null));
      expect(barHead(st, dayFold(), at(dayFold(), "2026-11-04"))).toBe(
        perLabel("usd", per, 0)
      );
    }
  });

  it("heads a week whose days with a PR split are all in a rate gap no rates", () => {
    // Oct 19 – 25: Oct 22 (no split) priced, Oct 23 – 25 in a gap.
    const week = foldBars(
      trendDayCells(answer),
      "week",
      shownRange("week", 4, ctx.end),
      ctx
    );
    const b = at(week, "2026-10-19");
    const gap = stub(2, ["2026-10-23", "2026-10-24", "2026-10-25"]);
    const st = stacksOf(week, "pr", gap);
    expect(st.pricedDays[b]).toBe(1);
    expect(st.pricedPrDays[b]).toBe(0);
    expect(barHead(st, week, b)).toBe("no rates");
    expect(barHead(stacksOf(week, "day", gap), week, b)).not.toBe("no rates");
  });

  it("leaves the total off a partial bar with no active PR", () => {
    const week = (a: typeof answer) =>
      foldBars(trendDayCells(a), "week", shownRange("week", 4, ctx.end), ctx);
    const none = week(withPrs(() => 0));
    const b = at(none, "2026-11-02");
    expect(daysLine(stacksOf(none, "pr"), none, b)).toBe(
      "3 of 7 days so far with data"
    );
    const some = week(answer);
    expect(daysLine(stacksOf(some, "pr"), some, b)).toBe(
      "3 of 7 days so far with data · 57 h total"
    );
    // In $ with every PR hour unpriced the bar heads no rates: no $0 total.
    const unpriced = stacksOf(some, "pr", stub(null));
    expect(barHead(unpriced, some, b)).toBe("no rates");
    expect(daysLine(unpriced, some, b)).toBe("3 of 7 days so far with data");
    // Per commit and per day as before.
    expect(daysLine(stacksOf(none, "commit"), none, b)).toMatch(/ h total$/);
    expect(daysLine(stacksOf(none, "day"), none, b)).toBe(
      "3 of 7 days so far with data"
    );
  });
});
