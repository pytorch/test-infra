// The Growth tab's panel (components/tests/cost/growth) on growth_trend.json
// (2026-10-29..12-21; inductor, core_tests and a pseudo-owner): the
// readout's numbers at the defaults (5-day window, the last 90 days shown,
// the first 28 days with data as the baseline, X = 25%) and at other
// choices, read as words under SSR in both modes; and through
// react-test-renderer, the writes each control makes with the answer's
// defaults: the bucket chips, Show, the baseline band's gestures (a drag
// shown as it moves and written once on release, even in the last move's
// batch, Esc dropping it, a click placing a band, the tab sliding it, the
// pill widening Show, the same in a 380 px column) and a baseline typed
// in. Also: an owner the URL names without hours in these days, a kept
// answer drawn with its own choices (inert: no editor, gesture or write),
// a baseline without whole days, baseline days set on the default's, and
// the daily table folded and through a drag.

import {
  Autocomplete,
  Button,
  InputBase,
  TextField,
  ToggleButtonGroup,
} from "@mui/material";
import { createTheme, ThemeProvider } from "@mui/material/styles";
import GrowthChart from "components/tests/cost/growth/GrowthChart";
import GrowthPanel, {
  type GrowthPanelProps,
} from "components/tests/cost/growth/GrowthPanel";
import GrowthReadout from "components/tests/cost/growth/GrowthReadout";
import { type CostTrend, CostTrendSchema } from "lib/api/tests/cost/types";
import {
  DEFAULT_GROWTH_QUERY,
  type GrowthQuery,
} from "lib/tests/cost/growthUrl";
import { renderToStaticMarkup } from "react-dom/server";
import { act, create, type ReactTestInstance } from "react-test-renderer";
import TREND_JSON from "./growth_trend.json";

// MUI's Slider needs a DOM to listen on, and a Popover a portal; stubs
// stand in for them here: the slider's props read as the slider's, the
// popover draws its children in place while open.
jest.mock("@mui/material", () => {
  const actual = jest.requireActual("@mui/material");
  const Slider = () => null;
  Slider.displayName = "Slider";
  const Popover = ({
    open,
    children,
  }: {
    open: boolean;
    children: React.ReactNode;
  }) => (open ? <div data-popover>{children}</div> : null);
  return { ...actual, Slider, Popover };
});
// MUI's Select (Show's) reaches for the document once mounted; TextField
// takes this stub instead, and Show's choices are read off its own props.
jest.mock("@mui/material/Select", () => {
  const Select = () => null;
  Select.muiName = "Select";
  return { __esModule: true, default: Select };
});

const TREND = CostTrendSchema.parse(TREND_JSON);
// The days a baseline may take on growth_trend.json (today 2026-12-22).
const BOUNDS = { from: "2025-12-22", to: "2026-12-21" };
const DEFAULTS = {
  owner: "inductor",
  baseline: { from: "2026-10-29", to: "2026-11-25" },
  bounds: BOUNDS,
};

function props(
  query: Partial<GrowthQuery> = {},
  onChange: GrowthPanelProps["onChange"] = () => {}
): GrowthPanelProps {
  return {
    answer: TREND,
    loading: false,
    query: { ...DEFAULT_GROWTH_QUERY, ...query },
    onChange,
  };
}

// Emotion's style tags are left out: the words and the marks remain.
const STYLE = /<style\b[^>]*>[\s\S]*?<\/style>/g;

function markup(p: GrowthPanelProps, mode: "light" | "dark" = "light") {
  return renderToStaticMarkup(
    <ThemeProvider theme={createTheme({ palette: { mode } })}>
      <GrowthPanel {...p} />
    </ThemeProvider>
  ).replace(STYLE, "");
}

// The readout's rows as their cells' words.
function readout(html: string): string[][] {
  const table =
    /<table[^>]*>(?:(?!<\/table>)[\s\S])*?Days exceeding projected growth[\s\S]*?<\/table>/.exec(
      html
    )?.[0];
  expect(table).toBeDefined();
  const body = /<tbody>([\s\S]*)<\/tbody>/.exec(table as string)?.[1] ?? "";
  return Array.from(body.matchAll(/<tr[^>]*>([\s\S]*?)<\/tr>/g), (row) =>
    Array.from(row[1].matchAll(/<td[^>]*>([\s\S]*?)<\/td>/g), (cell) =>
      cell[1]
        .replace(/<[^>]+>/g, " ")
        .replace(/&amp;/g, "&")
        .replace(/\s+/g, " ")
        .trim()
    )
  );
}

describe("readout", () => {
  test("inductor at the defaults: the reference numbers", () => {
    const rows = readout(markup(props()));
    expect(rows.map((r) => r.slice(0, 4))).toEqual([
      ["Elastic CPU", "31.25 h/commit", "34.61", "43.26 +8.65 h · 25%"],
      ["Elastic GPU", "12.31 h/commit", "14.06", "17.58 +3.52 h · 25%"],
      ["Fixed hidden", "19.56 h/commit", "17.33", "21.66 +4.33 h · 25%"],
    ]);
    expect(rows.map((r) => r[6])).toEqual(["X ≥ 17%", "X ≥ 25%", "X ≥ 17%"]);
    expect(rows.map((r) => r[7])).toEqual(["0 of 50", "0 of 50", "0 of 50"]);
  });

  test("core_tests: CPU above Nov 2 – 7, fixed above Dec 16 – 21", () => {
    const rows = readout(markup(props({ owner: "core_tests" })));
    expect(rows.map((r) => r[7])).toEqual([
      "6 of 50 Nov 2 – 7",
      "0 of 50",
      "6 of 50 Dec 16 – 21",
    ]);
    expect(rows[1][6]).toBe("X ≥ 10%");
  });

  test("another window and X", () => {
    expect(readout(markup(props({ window: 7 })))[0][1]).toBe("31.65 h/commit");
    const fixed = readout(markup(props({ growth: 10 })))[2];
    expect(fixed[3]).toBe("19.06 +1.73 h · 10%");
    expect(fixed[7]).toBe("16 of 50 Nov 3 – 5, Dec 8 – 10, …");
  });

  test("the header names the window, its last day and the baseline", () => {
    const html = markup(props());
    expect(html).toContain("5d value · Dec 21");
    expect(html).toContain("Baseline · Oct 29 – Nov 25");
    expect(markup(props({ window: 3 }))).toContain("3d value · Dec 21");
  });

  test("each mode draws its own bucket hues and red", () => {
    const light = markup(props({ owner: "core_tests" }));
    const dark = markup(props({ owner: "core_tests" }), "dark");
    expect(light).toContain("#0072B2");
    expect(light).toContain("#C62828");
    expect(light).not.toContain("#56B4E9");
    expect(dark).toContain("#56B4E9");
    expect(dark).toContain("#E69F00");
    expect(dark).toContain("#EF5350");
    expect(dark).not.toContain("#0072B2");
  });

  test("no verbose hints: no formula, settings sentence or info tag", () => {
    const html = markup(props({ buckets: ["elastic_cpu", "fixed"] }));
    expect(html).not.toContain("max(X%");
    expect(html).not.toContain("5-day pooled h/commit vs baseline");
    expect(html).not.toContain("info only");
    expect(html).not.toContain("(info)");
  });

  test("the days shown bound the strip and the stats; before the data, hatched", () => {
    const html = markup(props({ owner: "core_tests" }));
    expect(html).toContain("Peak 5d rise · shown range");
    expect(html).toContain("Days exceeding projected growth · shown range");
    expect(html).toContain("no owner data before Oct 29");
    // The last 30 days: the default baseline is their first 28 with data,
    // and CPU's November stretch is no longer shown.
    const rows = readout(markup(props({ owner: "core_tests", range: 30 })));
    expect(html).toContain("Baseline · Oct 29 – Nov 25");
    expect(rows.map((r) => r[7])).toEqual([
      "0 of 30",
      "0 of 30",
      expect.stringMatching(/^\d+ of 30 /),
    ]);
    expect(markup(props({ range: 30 }))).toContain(
      "Baseline · Nov 22 – Dec 19"
    );
  });

  test("the band says the scope, push:main a step heavier", () => {
    for (const mode of ["light", "dark"] as const) {
      const html = markup(props(), mode);
      expect(html).toMatch(
        /<h2[^>]*>Growth<\/h2>(?:(?!<h2)[\s\S])*?<span class="[^"]*">· <span class="[^"]*">push:main<\/span> runner-hours per commit<\/span>/
      );
    }
  });

  test.each([3, 5, 7] as const)(
    "the strip's title, then its subtitle on the same line of text, never over it (%sd)",
    (window) => {
      const html = markup(props({ window }));
      // One <text>: the subtitle's tspan follows the title's, a gap apart.
      expect(html).toMatch(
        new RegExp(
          `<text x="\\d+(?:\\.\\d+)?" y="[^"]+" font-size="11"><tspan font-weight="600" letter-spacing="0.06em" fill="[^"]+">EXCEEDS PROJECTED GROWTH</tspan><tspan dx="12" fill="[^"]+">${window}d value above its open line · shown range</tspan></text>`
        )
      );
      expect(html).not.toContain("WOULD HAVE OPENED");
    }
  );

  test("the strip has a row per bucket drawn", () => {
    const strip = (html: string) =>
      Array.from(
        html.matchAll(
          /font-size="11.5" fill="[^"]+">(Elastic CPU|Elastic GPU|Fixed)</g
        ),
        (m) => m[1]
      );
    expect(strip(markup(props()))).toEqual(["Elastic CPU", "Elastic GPU"]);
    expect(strip(markup(props({ buckets: ["fixed"] })))).toEqual(["Fixed"]);
  });

  test("a baseline typed in: its cell, its source, the header", () => {
    const html = markup(props({ baselines: { elastic_cpu: 33 } }));
    const rows = readout(html);
    expect(rows[0][2]).toBe("33.00 h/commit · entered ↺");
    expect(rows[1][2]).toBe("14.06 h/commit · Oct 29 – Nov 25");
    expect(rows[0][3]).toBe("41.25 +8.25 h · 25%");
    // The readout's header names no range; the band stays for GPU.
    expect(html).toMatch(/>Baseline<\/th>/);
    expect(html).toContain("Baseline · Oct 29 – Nov 25 · 28 d");
    expect(html).toContain("entered · 33.00");
  });

  test("a baseline wholly before the days shown is a pill that widens Show", () => {
    const html = markup(
      props({ range: 30, from: "2026-10-29", to: "2026-11-18" })
    );
    expect(html).toContain("◂ Baseline · Oct 29 – Nov 18");
    expect(html).not.toContain("Baseline · Oct 29 – Nov 18 · 21 d");
  });

  test("an owner the URL names without hours here stays, with nothing computed", () => {
    // ?owner=nativert&range=30&baseline=cpu:0.10 on an answer without
    // nativert: never inductor's numbers under nativert's baseline.
    const p = props({
      owner: "nativert",
      range: 30,
      baselines: { elastic_cpu: 0.1 },
    });
    const html = markup(p);
    expect(html).toContain("No push:main hours for nativert in these days.");
    expect(html).not.toContain("Days exceeding projected growth");
    expect(html).not.toContain("EXCEEDS PROJECTED GROWTH");
    expect(html).not.toContain("inductor");
  });

  test("a kept answer is drawn with its own choices, dimmed", () => {
    // core_tests on the 34 days asked for Show 30, kept while Show 90's
    // request settles: its baseline (11.57), not one over the days it holds
    // of Show 90's (11.47, 0 of 30).
    const short = lastDays(34);
    const was: GrowthQuery = {
      ...DEFAULT_GROWTH_QUERY,
      owner: "core_tests",
      range: 30,
    };
    const kept = markup({
      ...props({ owner: "core_tests", range: 90 }),
      answer: short,
      answerQuery: was,
    });
    const rows = readout(kept);
    expect(rows[0][2]).toBe("11.57");
    expect(rows.map((r) => r[7].split(" ").slice(0, 3).join(" "))).toEqual([
      "0 of 30",
      "0 of 30",
      "1 of 30",
    ]);
    expect(rows.flat().join(" ")).not.toContain("11.47");
    expect(kept).toContain('aria-busy="true"');
    expect(kept).toMatch(/aria-busy="true" inert=""/);
    // The same choices: drawn as current.
    const same = markup({ ...props(was), answer: short, answerQuery: was });
    expect(readout(same)[0][2]).toBe("11.57");
    expect(same).toContain('aria-busy="false"');
    expect(same).not.toMatch(/\binert=/);
  });

  test("a baseline without a whole day is unavailable, never 0 of N", () => {
    // Dec 21 still filling and the baseline Dec 21 alone.
    const filling: CostTrend = JSON.parse(JSON.stringify(TREND));
    filling.daily.filling = ["2026-12-21"];
    const html = markup({
      ...props({ from: "2026-12-21", to: "2026-12-21" }),
      answer: filling,
    });
    const rows = readout(html);
    expect(rows.map((r) => r[7])).toEqual([
      "unavailable",
      "unavailable",
      "unavailable",
    ]);
    expect(rows[0][2]).toBe("— 0 of 1 d");
    expect(rows[0][3]).toBe("—");
    // The strip: no day drawn closed, no count.
    expect(html).not.toMatch(/<rect[^>]*height="13"/);
    expect(html).not.toMatch(/>0 d</);
    expect(html).toMatch(/text-anchor="end"[^>]*>—</);
  });

  test("a baseline reaching before the days the answer holds says the days pooled", () => {
    const rows = (from: string) =>
      readout(markup(props({ from, to: "2026-11-25" })));
    expect(rows("2025-12-22")[0][2]).toBe("34.61 h/commit · 28 of 339 d");
    // Before the last year (a URL typed by hand): from its first day.
    expect(rows("0026-10-05")[0][2]).toBe("34.61 h/commit · 28 of 339 d");
  });

  test("while the answer loads, a placeholder and no readout", () => {
    const html = markup({ ...props(), answer: undefined, loading: true });
    expect(html).toContain("MuiSkeleton");
    expect(html).not.toContain("Days exceeding projected growth");
  });
});

// What an element is to the components' refs: enough of the DOM for the
// slider's and the picker's listeners, and a box of 1200 × 446 px.
const NODE = {
  addEventListener: () => {},
  removeEventListener: () => {},
  focus: () => {},
  setSelectionRange: () => {},
  contains: () => false,
  getAttribute: () => "true",
  setAttribute: () => {},
  removeAttribute: () => {},
  clientWidth: 0,
  getBoundingClientRect: () => ({ left: 0, top: 0, width: 1200, height: 446 }),
  ownerDocument: {
    addEventListener: () => {},
    removeEventListener: () => {},
    activeElement: null,
  },
};

// A rendered panel (the default theme: MUI's ThemeProvider needs a
// document) whose writes are recorded; the chart's svg is measured
// as 1200 × 446 px, its own size, so pointer x's are its x's.
// Each test's panels are unmounted after it, so no timer of theirs (the
// tab's tooltip) outlives it.
const panels: ReturnType<typeof create>[] = [];
afterEach(() => {
  act(() => panels.splice(0).forEach((r) => r.unmount()));
});

function mounted(query: Partial<GrowthQuery> = {}) {
  return mountedWith(props(query));
}

function mountedWith(p: GrowthPanelProps) {
  const writes: unknown[] = [];
  let renderer!: ReturnType<typeof create>;
  const onChange: GrowthPanelProps["onChange"] = (patch, options) =>
    writes.push({ patch, ...options });
  act(() => {
    renderer = create(<GrowthPanel {...p} onChange={onChange} />, {
      createNodeMock: () => NODE,
    });
  });
  panels.push(renderer);
  return { renderer, writes };
}

// The answer as asked for its last n days: its periods and cells cut.
function lastDays(n: number): CostTrend {
  const t: CostTrend = JSON.parse(JSON.stringify(TREND));
  const drop = t.periods.length - n;
  t.periods = t.periods.slice(drop);
  t.start = t.periods[0];
  t.cells = t.cells
    .filter((c) => c[0] >= drop)
    .map(([p, ...rest]) => [p - drop, ...rest] as CostTrend["cells"][number]);
  return t;
}

// A node's words.
const text = (node: ReactTestInstance | string): string =>
  typeof node === "string" ? node : node.children.map(text).join("");

describe("writes", () => {
  test("the owner pushes, the window replaces, each with the answer's defaults", () => {
    const { renderer, writes } = mounted();
    const picker = renderer.root.findByType(Autocomplete);
    act(() =>
      picker.props.onChange(null, {
        owner: "core_tests",
        pseudo: false,
        hours: 1,
        perCommit: 1,
      })
    );
    const windows = renderer.root.findByType(ToggleButtonGroup);
    act(() => windows.props.onChange(null, 7));
    expect(writes).toEqual([
      { patch: { owner: "core_tests" }, defaults: DEFAULTS, push: true },
      { patch: { window: 7 }, defaults: DEFAULTS, push: false },
    ]);
  });

  test("the chips toggle the buckets drawn; the last one stays on", () => {
    const chip = (r: ReturnType<typeof create>, words: string) =>
      r.root
        .findAll((n) => n.type === "button" && n.props.role === "checkbox")
        .find((n) => text(n).includes(words));
    const { renderer, writes } = mounted();
    expect(chip(renderer, "Fixed")?.props["aria-checked"]).toBe(false);
    act(() => chip(renderer, "Fixed")?.props.onClick());
    const one = mounted({ buckets: ["elastic_gpu"] });
    act(() => chip(one.renderer, "Elastic GPU")?.props.onClick());
    expect(writes).toEqual([
      {
        patch: { buckets: ["elastic_cpu", "elastic_gpu", "fixed"] },
        defaults: DEFAULTS,
        push: false,
      },
    ]);
    expect(one.writes).toEqual([]);
  });

  test("Show writes the days shown", () => {
    const { renderer, writes } = mounted();
    const show = renderer.root
      .findAllByType(TextField)
      .find((n) => n.props.label === "Show");
    act(() => show?.props.onChange({ target: { value: "30" } }));
    expect(writes).toEqual([
      { patch: { range: 30 }, defaults: DEFAULTS, push: false },
    ]);
  });

  // Shown day k's middle: 56 px of axis, then 10.8 px a day (972 px, 90
  // days from Sep 23; the data from k = 36, Oct 29); y in the plot, or in
  // the tab lane above it.
  const at = (k: number, clientY = 200) => ({
    clientX: 56 + (k + 0.5) * 10.8,
    clientY,
    button: 0,
    pointerId: 1,
    pointerType: "mouse",
    currentTarget: { setPointerCapture: () => {} },
    preventDefault: () => {},
  });
  const chart = (r: ReturnType<typeof create>) =>
    r.root.find((n) => n.type === "svg" && n.props.role === "img");

  test("a drag on the chart sets the baseline, written once on release", () => {
    const { renderer, writes } = mounted();
    const svg = chart(renderer);
    act(() => svg.props.onPointerDown(at(73)));
    act(() => svg.props.onPointerMove(at(78)));
    act(() => svg.props.onPointerMove(at(85)));
    expect(writes).toEqual([]);
    // Shown while it moves: the date fields follow the drag.
    const dates = renderer.root
      .findAll((n) => n.type === "input" && n.props.type === "date")
      .map((n) => n.props.value);
    expect(dates).toEqual(["2026-12-05", "2026-12-17"]);
    act(() => svg.props.onPointerUp(at(85)));
    expect(writes).toEqual([
      {
        patch: { from: "2026-12-05", to: "2026-12-17" },
        defaults: DEFAULTS,
        push: false,
      },
    ]);
  });

  test("Esc drops a drag: nothing is written, the baseline is back", () => {
    const { renderer, writes } = mounted();
    const svg = chart(renderer);
    act(() => svg.props.onPointerDown(at(73)));
    act(() => svg.props.onPointerMove(at(85)));
    act(() =>
      chart(renderer).props.onKeyDown({
        key: "Escape",
        currentTarget: { removeAttribute: () => {} },
        preventDefault: () => {},
        stopPropagation: () => {},
      })
    );
    act(() => chart(renderer).props.onPointerUp(at(85)));
    expect(writes).toEqual([]);
    const dates = renderer.root
      .findAll((n) => n.type === "input" && n.props.type === "date")
      .map((n) => n.props.value);
    expect(dates).toEqual(["2026-10-29", "2026-11-25"]);
  });

  const DEC_5_17 = {
    patch: { from: "2026-12-05", to: "2026-12-17" },
    defaults: DEFAULTS,
    push: false,
  };
  const ESC = {
    key: "Escape",
    currentTarget: { removeAttribute: () => {} },
    preventDefault: () => {},
    stopPropagation: () => {},
  };

  test("a release in the last move's batch writes that move's range", () => {
    // A move drawn, then the last move and the release in one batch.
    const { renderer, writes } = mounted();
    act(() => chart(renderer).props.onPointerDown(at(73)));
    act(() => chart(renderer).props.onPointerMove(at(78)));
    const svg = chart(renderer);
    act(() => {
      svg.props.onPointerMove(at(85));
      svg.props.onPointerUp(at(85));
    });
    expect(writes).toEqual([DEC_5_17]);
    // The press, the move and the release in one batch.
    const fast = mounted();
    const fastSvg = chart(fast.renderer);
    act(() => {
      fastSvg.props.onPointerDown(at(73));
      fastSvg.props.onPointerMove(at(85));
      fastSvg.props.onPointerUp(at(85));
    });
    expect(fast.writes).toEqual([DEC_5_17]);
  });

  test("Esc in the last move's batch drops the drag", () => {
    const { renderer, writes } = mounted();
    act(() => chart(renderer).props.onPointerDown(at(73)));
    const svg = chart(renderer);
    act(() => {
      svg.props.onPointerMove(at(85));
      svg.props.onKeyDown(ESC);
      svg.props.onPointerUp(at(85));
    });
    expect(writes).toEqual([]);
    const dates = renderer.root
      .findAll((n) => n.type === "input" && n.props.type === "date")
      .map((n) => n.props.value);
    expect(dates).toEqual(["2026-10-29", "2026-11-25"]);
  });

  test("a click places a band of the baseline's length from that day", () => {
    const { renderer, writes } = mounted();
    const svg = chart(renderer);
    act(() => svg.props.onPointerDown(at(50)));
    act(() => svg.props.onPointerUp(at(50)));
    expect(writes).toEqual([
      {
        patch: { from: "2026-11-12", to: "2026-12-09" },
        defaults: DEFAULTS,
        push: false,
      },
    ]);
  });

  test("a click before the data places nothing", () => {
    const { renderer, writes } = mounted();
    const svg = chart(renderer);
    act(() => svg.props.onPointerDown(at(10)));
    act(() => svg.props.onPointerUp(at(10)));
    expect(writes).toEqual([]);
  });

  test("dragging the tab slides the band", () => {
    const { renderer, writes } = mounted();
    // The tab starts at the band's first day, Oct 29 (k = 36), in the lane.
    act(() => chart(renderer).props.onPointerDown(at(37, 12)));
    act(() => chart(renderer).props.onPointerMove(at(44, 12)));
    act(() => chart(renderer).props.onPointerUp(at(44, 12)));
    expect(writes).toEqual([
      {
        patch: { from: "2026-11-05", to: "2026-12-02" },
        defaults: DEFAULTS,
        push: false,
      },
    ]);
  });

  test("the pill widens Show to the smallest that holds the baseline", () => {
    const { renderer, writes } = mounted({
      range: 30,
      from: "2026-10-29",
      to: "2026-11-18",
    });
    const pill = renderer.root
      .findAll((n) => n.type === "button")
      .find((n) => text(n).startsWith("◂ Baseline"));
    act(() => pill?.props.onClick());
    // The defaults are the last 30 days': their first 28 with data.
    expect(writes).toEqual([
      {
        patch: { range: 90 },
        defaults: {
          owner: "inductor",
          baseline: { from: "2026-11-22", to: "2026-12-19" },
          bounds: BOUNDS,
        },
        push: false,
      },
    ]);
  });

  test("baseline days set on the default's stay set: Reset unpins them, Show keeps them", () => {
    const reset = (r: ReturnType<typeof create>) =>
      r.root.findAllByType(Button).find((n) => text(n) === "Reset");
    expect(reset(mounted().renderer)?.props.disabled).toBe(true);
    const { renderer, writes } = mounted({
      from: "2026-10-29",
      to: "2026-11-25",
    });
    expect(reset(renderer)?.props.disabled).toBe(false);
    const show = renderer.root
      .findAllByType(TextField)
      .find((n) => n.props.label === "Show");
    act(() => show?.props.onChange({ target: { value: "30" } }));
    act(() => reset(renderer)?.props.onClick());
    expect(writes).toEqual([
      { patch: { range: 30 }, defaults: DEFAULTS, push: false },
      { patch: { from: null, to: null }, defaults: DEFAULTS, push: false },
    ]);
  });

  // The baseline's date fields, and what a browser's date field reports as
  // it is typed in.
  const dateField = (r: ReturnType<typeof create>, end: "from" | "to") =>
    r.root
      .findAllByType(InputBase)
      .find((n) => n.props.inputProps?.["aria-label"] === `Baseline ${end}`)!;
  const type = (
    r: ReturnType<typeof create>,
    end: "from" | "to",
    days: string[]
  ) =>
    days.forEach((value) =>
      act(() => dateField(r, end).props.onChange({ target: { value } }))
    );
  const leave = (r: ReturnType<typeof create>, end: "from" | "to") =>
    act(() => dateField(r, end).props.onBlur());

  test("a day typed is written once, its end alone, when the field is left", () => {
    const { renderer, writes } = mounted();
    expect(dateField(renderer, "to").props.inputProps).toMatchObject({
      min: BOUNDS.from,
      max: BOUNDS.to,
    });
    // Chrome's reports for 11/15/2026 typed over Nov 25.
    type(renderer, "to", [
      "2026-01-25",
      "2026-11-25",
      "2026-11-01",
      "2026-11-15",
      "0002-11-15",
      "0020-11-15",
      "0202-11-15",
      "2026-11-15",
    ]);
    expect(writes).toEqual([]);
    expect(dateField(renderer, "to").props.value).toBe("2026-11-15");
    leave(renderer, "to");
    expect(writes).toEqual([
      { patch: { to: "2026-11-15" }, defaults: DEFAULTS, push: false },
    ]);
    // Left again with nothing typed: nothing more.
    leave(renderer, "to");
    expect(writes).toHaveLength(1);
  });

  test("Enter leaves the field; Esc, a part cleared or a day put back writes nothing", () => {
    const { renderer, writes } = mounted();
    const blur = jest.fn();
    act(() =>
      dateField(renderer, "from").props.onKeyDown({
        key: "Enter",
        target: { blur },
      })
    );
    expect(blur).toHaveBeenCalledTimes(1);
    type(renderer, "from", ["2026-11-05"]);
    act(() => dateField(renderer, "from").props.onKeyDown({ key: "Escape" }));
    expect(dateField(renderer, "from").props.value).toBe("2026-10-29");
    leave(renderer, "from");
    type(renderer, "from", [""]);
    expect(dateField(renderer, "from").props.value).toBe("");
    leave(renderer, "from");
    expect(dateField(renderer, "from").props.value).toBe("2026-10-29");
    type(renderer, "from", ["2026-11-05", "2026-10-29"]);
    leave(renderer, "from");
    expect(writes).toEqual([]);
  });

  test("a day beyond the bounds is written unless bounded to the day there", () => {
    const { renderer, writes } = mounted();
    type(renderer, "to", ["2027-01-05"]);
    leave(renderer, "to");
    expect(writes).toEqual([
      { patch: { to: "2027-01-05" }, defaults: DEFAULTS, push: false },
    ]);
    const atEnd = mounted({ from: "2026-10-29", to: "2026-12-21" });
    type(atEnd.renderer, "to", ["2027-01-05"]);
    leave(atEnd.renderer, "to");
    type(atEnd.renderer, "from", ["2026-12-30"]);
    leave(atEnd.renderer, "from");
    expect(atEnd.writes).toEqual([
      {
        patch: { from: "2026-12-30" },
        defaults: DEFAULTS,
        push: false,
      },
    ]);
  });

  test("while a kept answer for another Show is drawn, a typed day pairs with the URL's Show's default", () => {
    // Show 90 to 30 pending: the 90 days' answer still drawn.
    const { renderer, writes } = mountedWith({
      ...props({ range: 30 }),
      answerQuery: { ...DEFAULT_GROWTH_QUERY, range: 90 },
    });
    const thirty = { from: "2026-11-22", to: "2026-12-19" };
    expect(dateField(renderer, "from").props.value).toBe(thirty.from);
    type(renderer, "to", ["2026-12-10"]);
    leave(renderer, "to");
    expect(writes).toEqual([
      {
        patch: { to: "2026-12-10" },
        defaults: { ...DEFAULTS, baseline: thirty },
        push: false,
      },
    ]);
  });

  test("while a kept answer lacks the URL's Show's days, its baseline waits for them", () => {
    // Show 30 to 90 pending: the 30 days' answer can't say the 90's
    // default, so there's no baseline to type over yet.
    const { renderer, writes } = mountedWith({
      ...props({ range: 90 }),
      answer: lastDays(34),
      answerQuery: { ...DEFAULT_GROWTH_QUERY, range: 30 },
    });
    expect(dateField(renderer, "to").props.disabled).toBe(true);
    expect(dateField(renderer, "to").props.value).toBe("");
    type(renderer, "to", ["2026-11-15"]);
    leave(renderer, "to");
    expect(writes).toEqual([]);
    // Both days in the URL: nothing to wait for.
    const pinned = mountedWith({
      ...props({ range: 90, from: "2026-11-01", to: "2026-11-25" }),
      answer: lastDays(34),
      answerQuery: { ...DEFAULT_GROWTH_QUERY, range: 30 },
    });
    expect(dateField(pinned.renderer, "to").props.disabled).toBe(false);
    expect(dateField(pinned.renderer, "from").props.value).toBe("2026-11-01");
  });

  test("the picker keeps an owner without hours here, listed last", () => {
    const { renderer, writes } = mounted({
      owner: "nativert",
      range: 30,
      baselines: { elastic_cpu: 0.1 },
    });
    const picker = renderer.root.findByType(Autocomplete);
    expect(picker.props.value.owner).toBe("nativert");
    expect(picker.props.options.map((o: { owner: string }) => o.owner)).toEqual(
      ["inductor", "core_tests", "unattributed:no_test_reports", "nativert"]
    );
    expect(writes).toEqual([]);
  });

  test("while a kept answer is drawn, the controls follow the URL", () => {
    const { renderer } = mountedWith({
      ...props({ owner: "core_tests", range: 90 }),
      answer: lastDays(34),
      answerQuery: { ...DEFAULT_GROWTH_QUERY, owner: "core_tests", range: 30 },
    });
    const show = renderer.root
      .findAllByType(TextField)
      .find((n) => n.props.label === "Show");
    expect(show?.props.value).toBe(90);
  });

  test.each([
    ["pending", true],
    ["after an error", false],
  ])(
    "a kept inductor answer while the URL asks core_tests (%s): inert, no editor, no writes",
    (_, loading) => {
      // Codex's repro: inductor at Show 30 (34 days), then a longer request
      // for core_tests, pending or failed, while inductor's stays drawn.
      const answer = lastDays(34);
      const was: GrowthQuery = { ...DEFAULT_GROWTH_QUERY, range: 30 };
      const writes: unknown[] = [];
      const panel = (p: Partial<GrowthPanelProps> = {}) => (
        <GrowthPanel
          {...props({ range: 30 })}
          answer={answer}
          onChange={(patch, options) => writes.push({ patch, ...options })}
          {...p}
        />
      );
      let renderer!: ReturnType<typeof create>;
      act(() => {
        renderer = create(panel(), { createNodeMock: () => NODE });
      });
      panels.push(renderer);
      const cpuCell = () =>
        renderer.root.findAll(
          (n) => n.type === "button" && n.props["aria-haspopup"]
        )[0];
      const editors = () =>
        renderer.root.findAll((n) => n.props["data-popover"]);
      const dates = () =>
        renderer.root
          .findAll((n) => n.type === "input" && n.props.type === "date")
          .map((n) => n.props.value);
      // Current: the CPU editor open, a drag under way.
      const rest = dates();
      act(() => cpuCell().props.onClick({ currentTarget: NODE }));
      expect(editors()).toHaveLength(1);
      act(() => chart(renderer).props.onPointerDown(at(73)));
      act(() => chart(renderer).props.onPointerMove(at(85)));
      expect(dates()).not.toEqual(rest);

      act(() =>
        renderer.update(
          panel({
            query: { ...DEFAULT_GROWTH_QUERY, owner: "core_tests", range: 90 },
            answerQuery: was,
            loading,
          })
        )
      );
      expect(renderer.root.findByType(GrowthReadout).props.hours.owner).toBe(
        "inductor"
      );
      const region = renderer.root.find(
        (n) => n.type === "div" && n.props["aria-busy"] === true
      );
      expect(region.props.inert).toBe("");
      // The editor closed and opens no more.
      expect(editors()).toHaveLength(0);
      act(() => cpuCell().props.onClick({ currentTarget: NODE }));
      expect(editors()).toHaveLength(0);
      // The drag was dropped: its release writes nothing.
      act(() => chart(renderer).props.onPointerMove(at(80)));
      act(() => chart(renderer).props.onPointerUp(at(80)));
      // Nor does any callback the results make, forced.
      const r = renderer.root.findByType(GrowthReadout).props;
      const c = renderer.root.findByType(GrowthChart).props;
      act(() => {
        r.onEnter("elastic_cpu", 33);
        r.onReset("elastic_cpu");
        c.onBaseline({ from: "2026-12-01", to: "2026-12-10" });
        c.onBaselineDrag({ from: "2026-12-01", to: "2026-12-10" });
        c.onBaselineEnd(true);
        c.onWiden(180);
      });
      expect(writes).toEqual([]);
      // Current again: the dropped drag is not drawn, the editor stays shut.
      act(() => renderer.update(panel()));
      expect(dates()).toEqual(rest);
      expect(editors()).toHaveLength(0);
    }
  );

  test("the daily table mounts no rows folded; open, it keeps the committed baseline through a drag", () => {
    const folded = markup(props());
    expect(folded).toContain("Daily values as a table");
    expect(folded).not.toContain("Day (UTC)");
    expect(folded).not.toContain(" · baseline");

    const { renderer } = mounted();
    const details = () => renderer.root.find((n) => n.type === "details");
    const rows = () => details().findAll((n) => n.type === "tr");
    expect(rows()).toEqual([]);
    act(() => details().props.onToggle({ currentTarget: { open: true } }));
    // A row a day shown with data (Oct 29 – Dec 21), the header, the
    // baseline's and the open line's.
    expect(rows()).toHaveLength(54 + 3);
    const marked = () =>
      rows()
        .map(text)
        .filter((t) => t.includes(" · baseline"));
    expect(marked()).toHaveLength(28);
    // The table's props, each the same object through the drag: memo
    // skips it.
    const daily = () => {
      const found = renderer.root.findAll(
        (n) =>
          typeof n.type !== "string" &&
          n.props.first !== undefined &&
          n.props.calendar !== undefined
      );
      expect(found).toHaveLength(1);
      return found[0].props as Record<string, unknown>;
    };
    const before = { ...daily() };
    act(() => chart(renderer).props.onPointerDown(at(73)));
    act(() => chart(renderer).props.onPointerMove(at(85)));
    // The drag is drawn on the chart and the date fields.
    const dates = renderer.root
      .findAll((n) => n.type === "input" && n.props.type === "date")
      .map((n) => n.props.value);
    expect(dates).toEqual(["2026-12-05", "2026-12-17"]);
    const after = daily();
    expect(Object.keys(before).filter((k) => after[k] !== before[k])).toEqual(
      []
    );
    expect(marked()).toHaveLength(28);
    expect(marked()[0]).toContain("Nov 25");
    act(() => details().props.onToggle({ currentTarget: { open: false } }));
    expect(rows()).toEqual([]);
  });

  test("a baseline typed in the editor is written; ↺ drops it", () => {
    const { renderer, writes } = mounted();
    const cell = renderer.root
      .findAll((n) => n.type === "button" && n.props["aria-haspopup"])
      .find((n) => text(n).startsWith("34.61"));
    act(() => cell?.props.onClick({ currentTarget: NODE }));
    const editor = renderer.root.find((n) => n.props["data-popover"]);
    expect(text(editor)).toContain("Elastic CPU baseline");
    expect(text(editor)).toContain("Year to date");
    expect(text(editor)).toContain("Selected range");
    const field = editor.findByType(TextField);
    act(() => field.props.onChange({ target: { value: "33" } }));
    expect(text(editor)).toContain("Open line 41.25 (+8.25 h)");
    const apply = editor
      .findAll((n) => n.type === "button")
      .find((n) => text(n) === "Apply");
    act(() => apply?.props.onClick());
    expect(writes).toEqual([
      {
        patch: { baselines: { elastic_cpu: 33 } },
        defaults: DEFAULTS,
        push: false,
      },
    ]);
    const typed = mounted({ baselines: { elastic_cpu: 33, fixed: 20 } });
    const reset = typed.renderer.root
      .findAll((n) => n.type === "button")
      .find((n) => n.props["aria-label"]?.startsWith("Elastic CPU: back"));
    act(() => reset?.props.onClick());
    expect(typed.writes).toEqual([
      { patch: { baselines: { fixed: 20 } }, defaults: DEFAULTS, push: false },
    ]);
  });
});

// The panel in a 380 px column, laid out as a browser does: each element's
// box 380 px wide but the chart's svg, whose box is its width attribute's
// (the column's at "100%") by its height, its viewBox scaled into the box
// as SVG's default preserveAspectRatio (xMidYMid meet) does. A pointer is
// placed on screen where the chart draws its own (x, y).
describe("a chart narrower than its minimum width", () => {
  function narrow() {
    let renderer!: ReturnType<typeof create>;
    const writes: unknown[] = [];
    const svg = () =>
      renderer.root.find((n) => n.type === "svg" && n.props.role === "img");
    const layout = () => {
      const { width, height, viewBox } = svg().props;
      const bw = width === "100%" ? 380 : Number(width);
      const bh = Number(height);
      const [vw, vh] =
        viewBox === undefined
          ? [bw, bh]
          : String(viewBox).split(" ").slice(2).map(Number);
      const s = Math.min(bw / vw, bh / vh);
      return { bw, bh, vw, s, dx: (bw - vw * s) / 2, dy: (bh - vh * s) / 2 };
    };
    act(() => {
      renderer = create(
        <GrowthPanel
          {...props()}
          onChange={(patch, options) => writes.push({ patch, ...options })}
        />,
        {
          createNodeMock: (el) =>
            el.type === "svg"
              ? {
                  ...NODE,
                  getBoundingClientRect: () => {
                    const l = layout();
                    return { left: 0, top: 0, width: l.bw, height: l.bh };
                  },
                }
              : { ...NODE, clientWidth: 380 },
        }
      );
    });
    panels.push(renderer);
    // Shown day k's middle on the chart's own width: 56 px of axis, then a
    // 90th of the plot (172 px of labels on the right) a day.
    const at = (k: number, y: number) => {
      const l = layout();
      return {
        clientX: l.dx + (56 + ((k + 0.5) * (l.vw - 228)) / 90) * l.s,
        clientY: l.dy + y * l.s,
        button: 0,
        pointerId: 1,
        pointerType: "mouse",
        currentTarget: { setPointerCapture: () => {} },
        preventDefault: () => {},
      };
    };
    return { svg, layout, at, writes };
  }

  test("it keeps its minimum width, drawn at its own px", () => {
    const { layout } = narrow();
    expect(layout()).toMatchObject({ vw: 760, s: 1, dy: 0 });
  });

  test("dragging the tab seven days slides the band seven days", () => {
    const { svg, at, writes } = narrow();
    act(() => svg().props.onPointerDown(at(37, 12)));
    act(() => svg().props.onPointerMove(at(44, 12)));
    act(() => svg().props.onPointerUp(at(44, 12)));
    expect(writes).toEqual([
      {
        patch: { from: "2026-11-05", to: "2026-12-02" },
        defaults: DEFAULTS,
        push: false,
      },
    ]);
  });

  test("a click on the strip leaves the baseline", () => {
    // The first row's middle: 380 px down (the plot, the axis, the title).
    const { svg, at, writes } = narrow();
    act(() => svg().props.onPointerDown(at(50, 386)));
    act(() => svg().props.onPointerUp(at(50, 386)));
    expect(writes).toEqual([]);
  });
});
