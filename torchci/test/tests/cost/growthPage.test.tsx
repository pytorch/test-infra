// The Growth tab's page (pages/tests/[organization]/[repo]/cost/growth.tsx)
// with a stub router and trend hook on growth_trend.json, today 2026-12-22:
// only an answer for the request made now is drawn with the URL's choices;
// a kept one stays drawn with its own, through a failure too, and takes no
// input; and the editor's Year to date stretches the request to January 1.

import BaselineEditor from "components/tests/cost/growth/BaselineEditor";
import GrowthPanel from "components/tests/cost/growth/GrowthPanel";
import GrowthReadout from "components/tests/cost/growth/GrowthReadout";
import { addDays, type Day } from "lib/api/tests/cost/contracts";
import { type CostTrend, CostTrendSchema } from "lib/api/tests/cost/types";
import Page from "pages/tests/[organization]/[repo]/cost/growth";
import { act, create, type ReactTestRenderer } from "react-test-renderer";
import TREND_JSON from "./growth_trend.json";

const mockRouter = {
  pathname: "/tests/[organization]/[repo]/cost/growth",
  query: {} as Record<string, string | string[]>,
  push: jest.fn((_url: unknown) => Promise.resolve(true)),
  replace: jest.fn((_url: unknown) => Promise.resolve(true)),
};
jest.mock("next/router", () => ({
  __esModule: true,
  get default() {
    return mockRouter;
  },
  useRouter: () => mockRouter,
}));

// The trend hook as SWR with keepPreviousData: the answer set here, for
// whatever URL is asked; the URLs asked are recorded.
const mockTrend: {
  trend: CostTrend | undefined;
  error: Error | undefined;
  urls: (string | null)[];
} = { trend: undefined, error: undefined, urls: [] };
jest.mock("lib/tests/cost/useCost", () => ({
  useCostTrend: (url: string | null) => {
    mockTrend.urls.push(url);
    return {
      trend: mockTrend.trend,
      error: mockTrend.error,
      isLoading: false,
      retry: () => {},
    };
  },
}));
jest.mock("lib/api/tests/cost/contracts", () => ({
  ...jest.requireActual("lib/api/tests/cost/contracts"),
  todayUtc: () => "2026-12-22",
}));

function mockStub(name: string) {
  const Stub = () => null;
  Stub.displayName = name;
  return { __esModule: true, default: Stub };
}
function mockFrame() {
  return {
    __esModule: true,
    default: ({ children }: { children: unknown }) => children,
  };
}
jest.mock("components/tests/cost/CostTabs", () => mockStub("CostTabs"));
jest.mock("components/tests/LoadError", () => mockStub("LoadError"));
jest.mock("components/tests/HubTabs", () => mockFrame());
jest.mock("components/tests/PageColumn", () => mockFrame());
// As growthPanel.test.tsx: MUI's Slider, Popover and Select stubbed.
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
jest.mock("@mui/material/Select", () => {
  const Select = () => null;
  Select.muiName = "Select";
  return { __esModule: true, default: Select };
});

const TREND = CostTrendSchema.parse(TREND_JSON);
const PATH = { organization: "pytorch", repo: "pytorch" };

// The answer as asked for n days ending yesterday: periods cut, or empty
// ones put before it.
function asked(n: number): CostTrend {
  const t: CostTrend = JSON.parse(JSON.stringify(TREND));
  const shift = n - t.periods.length;
  const periods: Day[] = Array.from({ length: n }, (_, i) =>
    addDays(t.end, i - n)
  );
  t.periods = periods;
  t.start = periods[0];
  t.cells = t.cells
    .map(([p, ...rest]) => [p + shift, ...rest] as CostTrend["cells"][number])
    .filter((c) => c[0] >= 0);
  return t;
}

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

let renderer: ReactTestRenderer | null = null;
afterEach(() => {
  act(() => renderer?.unmount());
  renderer = null;
  mockTrend.trend = undefined;
  mockTrend.error = undefined;
  mockTrend.urls = [];
});

function show(query: Record<string, string>) {
  mockRouter.query = { ...PATH, ...query };
  act(() => {
    if (renderer === null) {
      renderer = create(<Page />, { createNodeMock: () => NODE });
    } else renderer.update(<Page />);
  });
  return renderer!;
}

const periods = () =>
  Number(/periods=(\d+)/.exec(mockTrend.urls.at(-1) ?? "")?.[1]);
// Elastic CPU's row of the readout: its baseline and days above.
function cpu(r: ReactTestRenderer) {
  const g = r.root.findByType(GrowthReadout).props.growth[0];
  return {
    baseline: Number(g.baseline.toFixed(2)),
    above: `${g.daysAbove} of ${g.daysValued}`,
  };
}

describe("the answer drawn", () => {
  test("Show 30 → 90: the 34 days kept are never read as Show 90's", () => {
    mockTrend.trend = asked(34);
    let r = show({ owner: "core_tests", range: "30" });
    expect(periods()).toBe(34);
    expect(cpu(r)).toEqual({ baseline: 11.57, above: "0 of 30" });

    // Show 90 asks for 94 days; SWR still holds the 34.
    r = show({ owner: "core_tests", range: "90" });
    expect(periods()).toBe(94);
    expect(cpu(r)).toEqual({ baseline: 11.57, above: "0 of 30" });
    const panel = r.root.findByType(GrowthPanel);
    expect(panel.props.answerQuery).toMatchObject({ range: 30 });
    expect(panel.props.query).toMatchObject({ range: 90 });
    expect(panel.props.loading).toBe(true);

    // It fails: the error is shown, the kept answer still drawn as Show 30.
    mockTrend.error = new Error("trend failed");
    r = show({ owner: "core_tests", range: "90" });
    expect(r.root.findAll((n) => n.props.what === "the trend")).toHaveLength(1);
    expect(cpu(r)).toEqual({ baseline: 11.57, above: "0 of 30" });

    // Show 90's answer: its own numbers.
    mockTrend.error = undefined;
    mockTrend.trend = asked(94);
    r = show({ owner: "core_tests", range: "90" });
    expect(cpu(r)).toEqual({ baseline: 14.43, above: "6 of 50" });
    expect(r.root.findByType(GrowthPanel).props.answerQuery).toBeUndefined();
  });

  test("a kept inductor answer while the URL asks core_tests takes no input, pending or failed", async () => {
    mockTrend.trend = asked(34);
    let r = show({ range: "30" });
    expect(r.root.findByType(GrowthReadout).props.hours.owner).toBe("inductor");
    mockRouter.push.mockClear();
    mockRouter.replace.mockClear();
    for (const error of [undefined, new Error("trend failed")]) {
      mockTrend.error = error;
      r = show({ owner: "core_tests", range: "90" });
      const readout = r.root.findByType(GrowthReadout);
      expect(readout.props.hours.owner).toBe("inductor");
      expect(
        r.root.find((n) => n.type === "div" && n.props["aria-busy"] === true)
          .props.inert
      ).toBe("");
      // The dimmed CPU baseline cell opens no editor.
      const cell = r.root.findAll(
        (n) => n.type === "button" && n.props["aria-haspopup"]
      )[0];
      act(() => cell.props.onClick({ currentTarget: NODE }));
      expect(r.root.findAllByType(BaselineEditor)).toHaveLength(0);
      // Its Enter, forced, writes nothing: never core_tests with cpu:33.00.
      act(() => readout.props.onEnter("elastic_cpu", 33));
      await act(async () => {});
      expect(mockRouter.replace).not.toHaveBeenCalled();
      expect(mockRouter.push).not.toHaveBeenCalled();
    }
  });

  test("no answer for this request yet and none kept: nothing drawn", () => {
    mockTrend.trend = asked(34);
    const r = show({ owner: "core_tests" });
    expect(periods()).toBe(94);
    expect(r.root.findByType(GrowthPanel).props.answer).toBeUndefined();
    expect(r.root.findAllByType(GrowthReadout)).toHaveLength(0);
  });
});

describe("Year to date", () => {
  test("the editor stretches the request to January 1 of the last whole day's year", () => {
    mockTrend.trend = asked(94);
    const r = show({});
    expect(periods()).toBe(94);
    const cell = r.root
      .findAll((n) => n.type === "button" && n.props["aria-haspopup"])
      .at(0);
    act(() => cell?.props.onClick({ currentTarget: NODE }));
    // Jan 1 – Dec 21: 355 days, plus 4.
    expect(periods()).toBe(359);
    // The 94 days stay drawn with the same choices: not dimmed, the
    // editor open, its Year to date loading.
    expect(r.root.findByType(GrowthPanel).props.answerQuery).toBeDefined();
    const editor = r.root.findByType(BaselineEditor);
    expect(editor.props.shortcuts[0]).toMatchObject({
      kind: "ytd",
      complete: false,
    });
    mockTrend.trend = asked(359);
    show({});
    expect(r.root.findByType(BaselineEditor).props.shortcuts[0]).toMatchObject({
      kind: "ytd",
      complete: true,
    });
  });
});
