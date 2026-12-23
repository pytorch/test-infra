// The cost page's header as the page wires it
// (pages/tests/[organization]/[repo]/cost.tsx): what the Workflows select
// and the facts band are told while the trend and the 7-day answer load,
// once they arrive and once they fail, and that a choice in the select is a
// new history entry through the page's writer. The page is mounted with a
// stub router, its two answers and its panels stubbed, the select real.

import { ListItemText, MenuItem } from "@mui/material";
import PageFacts from "components/tests/cost/PageFacts";
import WorkflowsSelect from "components/tests/cost/WorkflowsSelect";
import { HubSelectSkeleton } from "components/tests/HubSelect";
import type { RunnerHours } from "lib/api/tests/cost/types";
import Page from "pages/tests/[organization]/[repo]/cost";
import {
  act,
  create,
  type ReactTestInstance,
  type ReactTestRenderer,
} from "react-test-renderer";
import ANSWER from "./answer.json";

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

// The two answers, as each test sets them.
const mockAnswers: {
  trend: { trend: undefined; error: Error | undefined };
  hours: { runnerHours: RunnerHours | undefined; error: Error | undefined };
} = {
  trend: { trend: undefined, error: undefined },
  hours: { runnerHours: undefined, error: undefined },
};
jest.mock("lib/tests/cost/useCost", () => ({
  useCostTrend: () => ({
    ...mockAnswers.trend,
    isLoading: false,
    retry: () => {},
  }),
  useRunnerHours: () => ({
    ...mockAnswers.hours,
    isLoading: false,
    retry: () => {},
  }),
}));
jest.mock("lib/tests/useApiResource", () => ({
  useApiResource: () => ({ data: undefined }),
}));
jest.mock("components/tests/cost/drill/useDrill", () => ({
  useDrill: () => ({
    bars: { fromTrend: true, trail: [], by: "o" },
    trail: [],
    focus: () => {},
  }),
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
      facts: () => root.findByType(PageFacts).props,
      select: () => root.findByType(WorkflowsSelect),
    };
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
    const select = page.select();
    const key = select.find(
      (node: ReactTestInstance) =>
        typeof node.type !== "string" &&
        node.props["aria-haspopup"] === "menu" &&
        typeof node.props.onClick === "function"
    );
    act(() => key.props.onClick({ currentTarget: {} }));
    const item = select
      .findAllByType(MenuItem)
      .find(
        (each) =>
          each.findByType(ListItemText).props.primary === "PR Critical Path"
      );
    act(() => item!.props.onClick({}));
    await act(() => new Promise((resolve) => setTimeout(resolve, 0)));
    expect(mockRouter.replace).not.toHaveBeenCalled();
    expect(mockRouter.push).toHaveBeenCalledTimes(1);
    const [target] = mockRouter.push.mock.calls[0] as [{ query: object }];
    expect(target.query).toMatchObject({ workflow: ["pull", "trunk"] });
  });
});
