// The cost page's header as the page wires it
// (pages/tests/[organization]/[repo]/cost.tsx): what the Workflows select
// and the facts band are told while the trend and the 7-day answer load,
// once they arrive and once they fail, and that a choice in the select is a
// new history entry through the page's writer; and Split by, the row's first
// choice, which every request and panel follows, the last split's answers
// never shown meanwhile. The page is mounted with a stub router, its two
// answers and its panels stubbed, the selects real.

import { ListItemText, MenuItem } from "@mui/material";
import AttributionSelect from "components/tests/cost/AttributionSelect";
import CoverageBanner from "components/tests/cost/banner/CoverageBanner";
import OwnerBarsPanel from "components/tests/cost/owners/OwnerBarsPanel";
import PageFacts from "components/tests/cost/PageFacts";
import TrendsPanel from "components/tests/cost/trends/TrendsPanel";
import WorkflowsCard from "components/tests/cost/WorkflowsCard";
import WorkflowsSelect from "components/tests/cost/WorkflowsSelect";
import { HubSelectSkeleton } from "components/tests/HubSelect";
import LoadError from "components/tests/LoadError";
import {
  type CostTrend,
  CostTrendSchema,
  type RunnerHours,
} from "lib/api/tests/cost/types";
import Page from "pages/tests/[organization]/[repo]/cost";
import {
  act,
  create,
  type ReactTestInstance,
  type ReactTestRenderer,
} from "react-test-renderer";
import ANSWER from "./answer.json";
import TREND from "./trend.json";

// The router the page reads and its writer writes through.
const mockRouter = {
  pathname: "/tests/[organization]/[repo]/cost",
  query: { organization: "pytorch", repo: "pytorch" } as Record<
    string,
    string | string[]
  >,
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

// The two answers, as each test sets them, and every URL and drill input
// the page asks with.
const mockAnswers: {
  trend: { trend: CostTrend | undefined; error: Error | undefined };
  hours: { runnerHours: RunnerHours | undefined; error: Error | undefined };
  urls: (string | null)[];
  drill: { attribution?: string }[];
} = {
  trend: { trend: undefined, error: undefined },
  hours: { runnerHours: undefined, error: undefined },
  urls: [],
  drill: [],
};
jest.mock("lib/tests/cost/useCost", () => ({
  useCostTrend: (url: string | null) => {
    mockAnswers.urls.push(url);
    return { ...mockAnswers.trend, isLoading: false, retry: () => {} };
  },
  useRunnerHours: (url: string | null) => {
    mockAnswers.urls.push(url);
    return { ...mockAnswers.hours, isLoading: false, retry: () => {} };
  },
}));
jest.mock("lib/tests/useApiResource", () => ({
  useApiResource: (url: string | null) => {
    mockAnswers.urls.push(url);
    return { data: undefined };
  },
}));
jest.mock("components/tests/cost/drill/useDrill", () => ({
  useDrill: (input: { attribution?: string }) => {
    mockAnswers.drill.push(input);
    return {
      bars: { fromTrend: false, trail: [], by: "m" },
      trail: [],
      focus: () => {},
    };
  },
}));

// The panels below the header, and the facts band, whose props are read.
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
jest.mock("components/tests/cost/PageFacts", () => mockStub("PageFacts"));
jest.mock("components/tests/cost/banner/CoverageBanner", () =>
  mockStub("CoverageBanner")
);
jest.mock("components/tests/cost/drill/DrillTable", () =>
  mockStub("DrillTable")
);
jest.mock("components/tests/cost/drill/ScopeHead", () => mockStub("ScopeHead"));
jest.mock("components/tests/cost/drill/ScopeTrail", () =>
  mockStub("ScopeTrail")
);
jest.mock("components/tests/cost/owners/OwnerBarsPanel", () =>
  mockStub("OwnerBarsPanel")
);
jest.mock("components/tests/cost/rates/RatesControl", () =>
  mockStub("RatesControl")
);
jest.mock("components/tests/cost/rates/RateStrip", () => mockStub("RateStrip"));
jest.mock("components/tests/cost/trends/TrendsPanel", () =>
  mockStub("TrendsPanel")
);
jest.mock("components/tests/cost/WorkflowsCard", () =>
  mockStub("WorkflowsCard")
);
jest.mock("components/tests/LoadError", () => mockStub("LoadError"));
jest.mock("components/tests/HubTabs", () => mockFrame());
jest.mock("components/tests/PageColumn", () => mockFrame());

// The select's menu without its popover, which wants a document.
jest.mock("@mui/material", () => {
  const React = jest.requireActual("react");
  const actual = jest.requireActual("@mui/material");
  return {
    ...actual,
    Menu: function Menu({ open, children, slotProps }: Record<string, any>) {
      return open
        ? React.createElement(
            actual.MenuList,
            { variant: "selectedMenu", ...slotProps.list },
            children
          )
        : null;
    },
  };
});

const answer = ANSWER as unknown as RunnerHours;

describe("the cost page's header, as the page wires it", () => {
  let renderer: ReactTestRenderer | undefined;
  const window0 = (globalThis as { window?: unknown }).window;
  const report = console.error;
  beforeEach(() => {
    // The page's drop target, which the node environment has no window for.
    (globalThis as { window?: unknown }).window = {
      addEventListener: () => {},
      removeEventListener: () => {},
    };
    jest.spyOn(console, "error").mockImplementation((...args: unknown[]) => {
      const said = String(args[0]);
      if (
        !said.startsWith("MUI: Unable to set focus to a Menu") &&
        !said.includes("Function components cannot be given refs") &&
        !said.includes("multiple renderers concurrently")
      ) {
        report(...args);
      }
    });
    mockRouter.query = { organization: "pytorch", repo: "pytorch" };
    mockRouter.push.mockClear();
    mockRouter.replace.mockClear();
    mockAnswers.trend = { trend: undefined, error: undefined };
    mockAnswers.hours = { runnerHours: undefined, error: undefined };
    mockAnswers.urls = [];
    mockAnswers.drill = [];
  });
  afterEach(() => {
    act(() => renderer?.unmount());
    renderer = undefined;
    (globalThis as { window?: unknown }).window = window0;
    jest.restoreAllMocks();
  });

  function mount() {
    act(() => {
      renderer = create(<Page />);
    });
    const root = renderer!.root;
    return {
      root,
      facts: () => root.findByType(PageFacts).props,
      select: () => root.findByType(WorkflowsSelect),
      split: () => root.findByType(AttributionSelect),
    };
  }

  // Each item of an open select's menu by its label, pressed.
  function press(select: ReactTestInstance, label: string) {
    const key = select.find(
      (node: ReactTestInstance) =>
        typeof node.type !== "string" &&
        node.props["aria-haspopup"] === "menu" &&
        typeof node.props.onClick === "function"
    );
    act(() => key.props.onClick({ currentTarget: {} }));
    const item = select.findAllByType(MenuItem).find((each) => {
      const primary = each.findByType(ListItemText).props.primary;
      return (
        primary === label ||
        (typeof primary === "object" && primary.props.children[0] === label)
      );
    });
    act(() => item!.props.onClick({}));
  }

  test("while both answers load: the select's place held, every fact and signal held", () => {
    const page = mount();
    expect(page.select().props.presets).toBeUndefined();
    expect(page.select().findAllByType(HubSelectSkeleton)).toHaveLength(1);
    expect(page.facts()).toMatchObject({
      trend: undefined,
      loading: true,
      runnerHours: undefined,
      signalsLoading: true,
    });
  });

  test("once both fail: no presets and no card to point at, and the facts read as dashes, not skeletons", () => {
    mockAnswers.trend = { trend: undefined, error: new Error("trend") };
    mockAnswers.hours = { runnerHours: undefined, error: new Error("hours") };
    mockRouter.query = {
      organization: "pytorch",
      repo: "pytorch",
      workflow: ["pull", "trunk", "inductor", "slow"],
    };
    const page = mount();
    // The set in words as everywhere else: the first two and how many more.
    expect(page.select().props).toMatchObject({
      presets: null,
      customLabel: "pull + trunk + 2 more",
    });
    expect(page.facts()).toMatchObject({
      loading: false,
      signalsLoading: false,
    });
  });

  test("once the 7-day answer arrives: its presets and its signals", () => {
    mockAnswers.hours = { runnerHours: answer, error: undefined };
    const page = mount();
    expect(page.select().props.presets).toEqual(answer.workflow_presets);
    expect(page.facts().runnerHours).toBe(answer);
  });

  test("a preset chosen in the select is a new history entry with its workflows", async () => {
    mockAnswers.hours = { runnerHours: answer, error: undefined };
    const page = mount();
    press(page.select(), "PR Critical Path");
    await act(() => new Promise((resolve) => setTimeout(resolve, 0)));
    expect(mockRouter.replace).not.toHaveBeenCalled();
    expect(mockRouter.push).toHaveBeenCalledTimes(1);
    const [target] = mockRouter.push.mock.calls[0] as [{ query: object }];
    expect(target.query).toMatchObject({ workflow: ["pull", "trunk"] });
  });

  test("Split by comes first in the row, occupancy here, and no request names it", () => {
    const trend = CostTrendSchema.parse(TREND);
    mockAnswers.trend = { trend, error: undefined };
    const page = mount();
    // An occupancy answer is this page's: the facts read it.
    expect(page.facts().trend).toBe(trend);
    expect(
      page.root
        .findAll(
          (node) =>
            node.type === AttributionSelect || node.type === WorkflowsSelect
        )
        .map((node) => node.type)
    ).toEqual([AttributionSelect, WorkflowsSelect]);
    expect(page.split().props).toMatchObject({
      view: "overview",
      value: "occupancy",
    });
    const asked = mockAnswers.urls.filter((url) => url !== null);
    expect(asked.length).toBeGreaterThan(0);
    for (const url of asked) expect(url).not.toContain("attribution");
  });

  test("Test ratio is a new history entry; then every request, panel and the drill carry it", async () => {
    const page = mount();
    press(page.split(), "Test ratio");
    await act(() => new Promise((resolve) => setTimeout(resolve, 0)));
    expect(mockRouter.replace).not.toHaveBeenCalled();
    expect(mockRouter.push).toHaveBeenCalledTimes(1);
    const [target] = mockRouter.push.mock.calls[0] as [{ query: object }];
    expect(target.query).toEqual({
      organization: "pytorch",
      repo: "pytorch",
      attribution: "test_ratio",
    });

    act(() => renderer?.unmount());
    mockAnswers.urls = [];
    mockAnswers.drill = [];
    mockAnswers.trend = {
      trend: CostTrendSchema.parse(TREND),
      error: undefined,
    };
    mockRouter.query = target.query as typeof mockRouter.query;
    const ratio = mount();
    expect(ratio.split().props.value).toBe("test_ratio");
    const asked = mockAnswers.urls.filter((url): url is string => url !== null);
    // The trend, the 7-day answer and, with a trend in, the bars' series.
    expect(asked.some((url) => url.startsWith("/api/tests/cost/trend?"))).toBe(
      true
    );
    expect(asked.some((url) => url.startsWith("/api/tests/cost?"))).toBe(true);
    expect(asked.some((url) => url.startsWith("/api/tests/cost/series?"))).toBe(
      true
    );
    for (const url of asked) expect(url).toContain("attribution=test_ratio");
    expect(ratio.root.findByType(CoverageBanner).props.attribution).toBe(
      "test_ratio"
    );
    expect(ratio.root.findByType(OwnerBarsPanel).props.attribution).toBe(
      "test_ratio"
    );
    expect(mockAnswers.drill.at(-1)?.attribution).toBe("test_ratio");
    // An occupancy answer is no answer for these facts.
    expect(ratio.facts().trend).toBeUndefined();
  });

  test("the last split's answers are never shown under a new one: they load, or say they failed; the same split keeps them", () => {
    const trend = CostTrendSchema.parse(TREND);
    // SWR still holds occupancy's two answers; test ratio's 7-day one failed.
    mockAnswers.trend = { trend, error: undefined };
    mockAnswers.hours = { runnerHours: answer, error: new Error("hours") };
    mockRouter.query = {
      organization: "pytorch",
      repo: "pytorch",
      attribution: "test_ratio",
    };
    const ratio = mount();
    expect(ratio.root.findAllByType(WorkflowsCard)).toHaveLength(0);
    expect(
      ratio.root.findAllByType(LoadError).map((each) => each.props.what)
    ).toContain("the runner-hours");
    // The presets are the same under either split: the held answer's stay.
    expect(ratio.select().props.presets).toBe(answer.workflow_presets);
    expect(ratio.facts()).toMatchObject({
      trend: undefined,
      runnerHours: undefined,
    });
    expect(ratio.root.findByType(TrendsPanel).props).toMatchObject({
      answer: undefined,
      runnerHours: undefined,
      loading: true,
    });
    // Still loading: no card, and the select keeps its presets.
    mockAnswers.hours = { runnerHours: answer, error: undefined };
    act(() => renderer?.update(<Page />));
    expect(ratio.root.findAllByType(WorkflowsCard)).toHaveLength(0);
    expect(ratio.select().props.presets).toBe(answer.workflow_presets);

    // Occupancy's own URL: kept through a failure, as for a new window.
    act(() => renderer?.unmount());
    mockAnswers.hours = { runnerHours: answer, error: new Error("hours") };
    mockRouter.query = { organization: "pytorch", repo: "pytorch" };
    const same = mount();
    expect(same.root.findAllByType(WorkflowsCard)).toHaveLength(1);
    expect(same.facts().runnerHours).toBe(answer);
    expect(same.root.findByType(TrendsPanel).props.answer).toBe(trend);
  });
});
