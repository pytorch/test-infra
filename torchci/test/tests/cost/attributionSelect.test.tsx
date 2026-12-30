// How the cost views split each test job's time among its files, in the
// hub's row: one named control (HubSelect), "Split by Occupancy". What it
// says, what its menu explains and marks on each view, where the keyboard
// starts, and the URL each choice writes through each view's writer:
// occupancy left off on Overview, test ratio on Growth.

import { ButtonBase, createTheme, ListItemText, MenuItem } from "@mui/material";
import AttributionSelect, {
  type AttributionSelectProps,
} from "components/tests/cost/AttributionSelect";
import { growthUrlWriter } from "lib/tests/cost/growthUrl";
import { type CostRouter, costUrlWriter } from "lib/tests/cost/urlState";
import { headerRuleColor } from "lib/tests/headerColors";
import { type ReactElement, type ReactNode } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import {
  act,
  create,
  type ReactTestInstance,
  type ReactTestRenderer,
} from "react-test-renderer";

// The menu without its popover, which wants a document: its items in MUI's
// own list while it is open, which still picks the item the keyboard starts
// on.
jest.mock("@mui/material", () => {
  const React = jest.requireActual("react");
  const actual = jest.requireActual("@mui/material");
  return {
    ...actual,
    Menu: function Menu({ open, children, slotProps }: Record<string, any>) {
      return open
        ? React.createElement(
            "menu-popover",
            null,
            React.createElement(
              actual.MenuList,
              {
                autoFocusItem: true,
                variant: "selectedMenu",
                ...slotProps.list,
              },
              children
            )
          )
        : null;
    },
  };
});

const OCCUPANCY =
  "Splits each test job's runner time among the test files running at each moment. Files running side by side share that time, a file running alone gets all of it, and setup and idle time follow the same split.";
const TEST_RATIO =
  "Splits each test job's runner time in proportion to each file's test time: the summed durations of its tests, executed and skipped. A file with 30% of the job's test time gets 30% of its runner time however the files overlapped, so shares are steadier day to day.";
const HINT = "Both divide the same job hours; only each file's share differs.";

const noop = () => {};
const STYLE = /<style\b[^>]*>([\s\S]*?)<\/style>/g;
const words = (markup: string) =>
  markup
    .replace(STYLE, "")
    .replace(/<[^>]+>/g, " ")
    .replace(/\s+/g, " ")
    .trim();

describe("AttributionSelect, as it is drawn", () => {
  test("says what it chooses and the choice, in one button that opens a menu", () => {
    const html = renderToStaticMarkup(
      <AttributionSelect view="overview" value="occupancy" onChange={noop} />
    );
    expect(words(html)).toBe("Split by Occupancy");
    expect(html.match(/<button\b/g)).toHaveLength(1);
    expect(html).toContain('aria-haspopup="menu"');
    expect(
      words(
        renderToStaticMarkup(
          <AttributionSelect view="growth" value="test_ratio" onChange={noop} />
        )
      )
    ).toBe("Split by Test ratio");
  });
});

describe("AttributionSelect, opened", () => {
  let renderer: ReactTestRenderer | undefined;
  const report = console.error;
  beforeEach(() => {
    jest.spyOn(console, "error").mockImplementation((...args: unknown[]) => {
      if (!String(args[0]).startsWith("MUI: Unable to set focus to a Menu")) {
        report(...args);
      }
    });
  });
  afterEach(() => {
    act(() => renderer?.unmount());
    renderer = undefined;
    jest.restoreAllMocks();
  });

  function mount(props: AttributionSelectProps) {
    act(() => {
      renderer = create(<AttributionSelect {...props} />);
    });
    const root = () => renderer!.root;
    const items = () => root().findAllByType(MenuItem);
    // An item's label, and its tag, the pill beside it.
    const primary = (item: ReactTestInstance) => {
      const p = item.findByType(ListItemText).props.primary as ReactElement<{
        children: ReactNode[];
      }>;
      const [label, , tag] = p.props.children;
      return {
        label: label as string,
        tag: (tag as ReactElement<{ children: string }>).props.children,
      };
    };
    const key = () =>
      root().find(
        (node) =>
          node.type === ButtonBase && node.props["aria-haspopup"] === "menu"
      );
    return {
      key,
      open: () => act(() => key().props.onClick({ currentTarget: {} })),
      isOpen: () => root().findAllByType("menu-popover" as any).length === 1,
      // Each item: its label, its tag, the detail under them, its role and
      // whether it is the choice in force.
      items: () =>
        items().map((each) => [
          primary(each).label,
          primary(each).tag,
          each.findByType(ListItemText).props.secondary,
          each.props.role,
          each.props["aria-checked"],
        ]),
      hint: () =>
        root().findAll(
          (node) => node.type === "li" && node.props.role === "presentation"
        ),
      list: () => root().findByType("ul" as any),
      focused: () =>
        items()
          .filter((each) => each.props.autoFocus === true)
          .map((each) => primary(each).label),
      press: (label: string) =>
        act(() =>
          items()
            .find((each) => primary(each).label === label)!
            .props.onClick()
        ),
    };
  }

  test("on Overview: occupancy first, each explained and marked with the view it is the default of", () => {
    const menu = mount({
      view: "overview",
      value: "occupancy",
      onChange: noop,
    });
    expect(menu.key().props["aria-expanded"]).toBe(false);
    menu.open();
    expect(menu.key().props["aria-expanded"]).toBe(true);
    expect(menu.items()).toEqual([
      ["Occupancy", "default on Overview", OCCUPANCY, "menuitemradio", true],
      ["Test ratio", "default on Growth", TEST_RATIO, "menuitemradio", false],
    ]);
    // The footer line describes the menu and is no item: the arrows skip it.
    const hint = menu.hint();
    expect(hint).toHaveLength(1);
    expect(hint[0].props.children).toBe(HINT);
    expect(menu.list().props["aria-describedby"]).toBe(hint[0].props.id);
    // The keyboard starts on the choice in force.
    expect(menu.focused()).toEqual(["Occupancy"]);
    // A tag is a muted pill edged as the keys are, in either theme.
    const pill = renderer!.root.find(
      (node) =>
        node.props.children === "default on Overview" &&
        typeof node.props.sx === "function"
    );
    for (const mode of ["light", "dark"] as const) {
      const theme = createTheme({ palette: { mode } });
      expect(pill.props.sx(theme)).toMatchObject({
        border: `1px solid ${headerRuleColor(theme)}`,
        color: "text.secondary",
      });
    }
  });

  test("on Growth: test ratio first; a URL's occupancy is marked and the keyboard starts on it", () => {
    const menu = mount({ view: "growth", value: "occupancy", onChange: noop });
    menu.open();
    expect(
      menu.items().map(([label, tag, , , on]) => [label, tag, on])
    ).toEqual([
      ["Test ratio", "default on Growth", false],
      ["Occupancy", "default on Overview", true],
    ]);
    expect(menu.focused()).toEqual(["Occupancy"]);
  });

  test("a choice is handed back and closes the menu", () => {
    const onChange = jest.fn();
    const menu = mount({ view: "overview", value: "occupancy", onChange });
    menu.open();
    menu.press("Test ratio");
    expect(onChange.mock.calls).toEqual([["test_ratio"]]);
    expect(menu.isOpen()).toBe(false);
  });

  const tick = () =>
    act(() => new Promise<void>((resolve) => setTimeout(resolve, 0)));
  function stubRouter(pathname: string, query: Record<string, string>) {
    const router = {
      pathname,
      query: { organization: "pytorch", repo: "pytorch", ...query } as Record<
        string,
        string | string[]
      >,
      push: jest.fn((url: { query: Record<string, string | string[]> }) => {
        router.query = url.query;
        return Promise.resolve(true);
      }),
      replace: jest.fn(() => Promise.resolve(true)),
    };
    return router;
  }

  test("on Overview, a new history entry: test ratio written, occupancy left off", async () => {
    const router = stubRouter("/tests/[organization]/[repo]/cost", {
      cmp: "7v7",
    });
    const write = costUrlWriter(router as unknown as CostRouter);
    // The page's handler.
    const onChange = (next: "occupancy" | "test_ratio") =>
      write({ attribution: next }, "push");
    let menu = mount({ view: "overview", value: "occupancy", onChange });
    menu.open();
    menu.press("Test ratio");
    await tick();
    expect(router.replace).not.toHaveBeenCalled();
    expect(router.query).toEqual({
      organization: "pytorch",
      repo: "pytorch",
      cmp: "7v7",
      attribution: "test_ratio",
    });
    act(() => renderer!.unmount());
    menu = mount({ view: "overview", value: "test_ratio", onChange });
    menu.open();
    menu.press("Occupancy");
    await tick();
    expect(router.push).toHaveBeenCalledTimes(2);
    expect(router.query).toEqual({
      organization: "pytorch",
      repo: "pytorch",
      cmp: "7v7",
    });
  });

  test("on Growth, a new history entry: occupancy written, test ratio left off", async () => {
    const router = stubRouter("/tests/[organization]/[repo]/cost/growth", {
      owner: "inductor",
      window: "7d",
    });
    const write = growthUrlWriter(router as unknown as CostRouter);
    const onChange = (next: "occupancy" | "test_ratio") =>
      write({ attribution: next }, { push: true });
    let menu = mount({ view: "growth", value: "test_ratio", onChange });
    menu.open();
    menu.press("Occupancy");
    await tick();
    expect(router.replace).not.toHaveBeenCalled();
    expect(router.query).toEqual({
      organization: "pytorch",
      repo: "pytorch",
      owner: "inductor",
      window: "7d",
      attribution: "occupancy",
    });
    act(() => renderer!.unmount());
    menu = mount({ view: "growth", value: "occupancy", onChange });
    menu.open();
    menu.press("Test ratio");
    await tick();
    expect(router.push).toHaveBeenCalledTimes(2);
    expect(router.query).toEqual({
      organization: "pytorch",
      repo: "pytorch",
      owner: "inductor",
      window: "7d",
    });
  });
});
