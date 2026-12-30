// The Growth tab's page (pages/tests/[organization]/[repo]/cost/growth.tsx)
// with a stub router and trend hook on growth_trend.json, today 2026-12-22:
// only an answer for the request made now is drawn with the URL's choices;
// a kept one of the same split stays drawn with its own, through a failure
// too, and takes no input; the editor's Year to date stretches the request
// to January 1; and the row's Split by asks the trend in its attribution,
// test ratio unless the URL says occupancy, never drawing the last split's
// answer, and closes an open editor.

import { TextField } from "@mui/material";
import AttributionSelect from "components/tests/cost/AttributionSelect";
import BaselineEditor from "components/tests/cost/growth/BaselineEditor";
import BucketKeys from "components/tests/cost/growth/BucketKeys";
import GrowthPanel from "components/tests/cost/growth/GrowthPanel";
import GrowthReadout from "components/tests/cost/growth/GrowthReadout";
import {
  addDays,
  type Attribution,
  type Day,
} from "lib/api/tests/cost/contracts";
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
// As growthPanel.test.tsx: MUI's Slider, Popover and Select stubbed; and
// the Split by menu, whose popover wants a window.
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
  const Menu = Popover;
  return { ...actual, Slider, Popover, Menu };
});
jest.mock("@mui/material/Select", () => {
  const Select = () => null;
  Select.muiName = "Select";
  return { __esModule: true, default: Select };
});

const TREND = CostTrendSchema.parse(TREND_JSON);
const PATH = { organization: "pytorch", repo: "pytorch" };

// The answer as asked for n days ending yesterday, in an attribution (the
// tab's test ratio unless given): periods cut, or empty ones put before it.
function asked(n: number, attribution: Attribution = "test_ratio"): CostTrend {
  const t: CostTrend = JSON.parse(JSON.stringify(TREND));
  t.attribution = attribution;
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
// The select's key is handed a ref Emotion drops here, with no document;
// every other error still shows.
const report = console.error;
beforeEach(() => {
  jest.spyOn(console, "error").mockImplementation((...args: unknown[]) => {
    if (!String(args[0]).includes("Function components cannot be given refs"))
      report(...args);
  });
});
afterEach(() => {
  act(() => renderer?.unmount());
  renderer = null;
  mockTrend.trend = undefined;
  mockTrend.error = undefined;
  mockTrend.urls = [];
  mockRouter.push.mockClear();
  mockRouter.replace.mockClear();
  jest.restoreAllMocks();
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
      const cell = readout.findAll(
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
      .findByType(GrowthReadout)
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

describe("Split by", () => {
  const attributionAsked = () =>
    new URL(mockTrend.urls.at(-1) ?? "", "http://x").searchParams.get(
      "attribution"
    );

  test("the row's one choice, test ratio unless the URL says occupancy, and the trend asks for it", () => {
    mockTrend.trend = asked(94);
    let r = show({});
    expect(r.root.findByType(AttributionSelect).props).toMatchObject({
      view: "growth",
      value: "test_ratio",
    });
    expect(attributionAsked()).toBe("test_ratio");
    expect(r.root.findByType(GrowthPanel).props.answerQuery).toBeUndefined();
    // The read-only push:main key is gone; the band says the scope.
    expect(
      r.root.findAll(
        (n) =>
          typeof n.props.title === "string" &&
          /^Runner-hours of jobs triggered by pushes to main/.test(
            n.props.title
          )
      )
    ).toHaveLength(0);
    // Occupancy is the API's default: the request leaves it off.
    mockTrend.trend = asked(94, "occupancy");
    r = show({ attribution: "occupancy" });
    expect(r.root.findByType(AttributionSelect).props.value).toBe("occupancy");
    expect(attributionAsked()).toBeNull();
    expect(r.root.findByType(GrowthPanel).props.answerQuery).toBeUndefined();
  });

  test("a new split is a new history entry; the last split's answer is never drawn: the panel loads, or says it failed, until its own arrives", async () => {
    mockTrend.trend = asked(94);
    let r = show({ owner: "inductor" });
    expect(r.root.findByType(BucketKeys).props.hours).not.toBeNull();
    act(() => r.root.findByType(AttributionSelect).props.onChange("occupancy"));
    await act(() => new Promise((resolve) => setTimeout(resolve, 0)));
    expect(mockRouter.replace).not.toHaveBeenCalled();
    expect(mockRouter.push).toHaveBeenCalledTimes(1);
    const [target] = mockRouter.push.mock.calls[0] as [{ query: object }];
    expect(target.query).toEqual({
      ...PATH,
      owner: "inductor",
      attribution: "occupancy",
    });

    // The URL now asks occupancy; SWR still holds test ratio's answer,
    // pending and then failed: nothing of it drawn, the bucket keys' hours
    // (their tooltips' shares) included.
    for (const error of [undefined, new Error("trend failed")]) {
      mockTrend.error = error;
      r = show({ owner: "inductor", attribution: "occupancy" });
      expect(attributionAsked()).toBeNull();
      const panel = r.root.findByType(GrowthPanel);
      expect(panel.props).toMatchObject({
        answer: undefined,
        answerQuery: undefined,
        loading: error === undefined,
      });
      expect(r.root.findAllByType(GrowthReadout)).toHaveLength(0);
      expect(r.root.findByType(BucketKeys).props.hours).toBeNull();
      expect(r.root.findAll((n) => n.props.what === "the trend")).toHaveLength(
        error === undefined ? 0 : 1
      );
    }
    mockTrend.error = undefined;

    // Occupancy's answer: drawn as the URL's.
    mockTrend.trend = asked(94, "occupancy");
    r = show({ owner: "inductor", attribution: "occupancy" });
    expect(r.root.findByType(GrowthPanel).props.answerQuery).toBeUndefined();
  });

  test("Back to the other split's cached answer, or to another owner, closes an open baseline editor; its draft is never written", async () => {
    // Occupancy's CPU editor open, 123.45 typed, its Year to date in.
    mockTrend.trend = asked(94, "occupancy");
    let r = show({ owner: "inductor", attribution: "occupancy" });
    const open = () => {
      const cell = r.root
        .findByType(GrowthReadout)
        .findAll((n) => n.type === "button" && n.props["aria-haspopup"])[0];
      act(() => cell.props.onClick({ currentTarget: NODE }));
      mockTrend.trend = asked(periods(), mockTrend.trend!.attribution);
      r = show(mockRouter.query as Record<string, string>);
      act(() =>
        r.root
          .findByType(BaselineEditor)
          .findByType(TextField)
          .props.onChange({ target: { value: "123.45" } })
      );
    };
    // Enter in any editor still open, then whatever it wrote.
    const enter = async () => {
      for (const editor of r.root.findAllByType(BaselineEditor)) {
        act(() =>
          editor
            .findByType(TextField)
            .props.onKeyDown({ key: "Enter", preventDefault: () => {} })
        );
      }
      await act(() => new Promise((resolve) => setTimeout(resolve, 0)));
      return [...mockRouter.push.mock.calls, ...mockRouter.replace.mock.calls];
    };
    open();
    // Back: test ratio, its answer cached, so current at once.
    mockTrend.trend = asked(periods(), "test_ratio");
    r = show({ owner: "inductor" });
    expect(r.root.findByType(GrowthPanel).props.answerQuery).toBeUndefined();
    expect(r.root.findAllByType(BaselineEditor)).toHaveLength(0);
    expect(await enter()).toEqual([]);

    // The same with the owner: the answer holds every owner's hours.
    open();
    r = show({ owner: "core_tests" });
    expect(r.root.findByType(GrowthReadout).props.hours.owner).toBe(
      "core_tests"
    );
    expect(r.root.findAllByType(BaselineEditor)).toHaveLength(0);
    expect(await enter()).toEqual([]);
  });
});
