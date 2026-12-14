// The cost page's workflow scope in the hub's row: one named control
// (HubSelect), "Workflows All", whose menu holds every workflow and the
// API's presets, and the URL's own set while it is no preset. What it says,
// the place it holds until the presets arrive, what its menu lists, and the
// URL each choice writes through the page's writer.

import { ButtonBase, ListItemText, MenuItem } from "@mui/material";
import WorkflowsSelect, {
  type WorkflowsSelectProps,
} from "components/tests/cost/WorkflowsSelect";
import {
  HUB_SELECT_DISPLAY_MAX_WIDTH,
  HUB_SELECT_HEIGHT,
} from "components/tests/HubSelect";
import type { WorkflowPreset } from "lib/api/tests/cost/types";
import { type CostRouter, costUrlWriter } from "lib/tests/cost/urlState";
import { renderToStaticMarkup } from "react-dom/server";
import {
  act,
  create,
  type ReactTestInstance,
  type ReactTestRenderer,
} from "react-test-renderer";

// The menu without its popover, which wants a document: its items in MUI's
// own list while it is open.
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

const PRESETS: WorkflowPreset[] = [
  {
    value: "pr_critical_path",
    label: "PR Critical Path",
    description: "what a PR runs on each update and must pass to merge",
    workflows: ["pull", "trunk"],
  },
];
const noop = () => {};
const props: WorkflowsSelectProps = {
  presets: PRESETS,
  scope: [],
  customLabel: "",
  onScopeChange: noop,
};

// The control's words, or its placeholder's size.
function said(state: Partial<WorkflowsSelectProps>): string {
  return renderToStaticMarkup(<WorkflowsSelect {...props} {...state} />)
    .replace(/<style\b[^>]*>[\s\S]*?<\/style>/g, "")
    .replace(/<[^>]+>/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

describe("WorkflowsSelect, as it is drawn", () => {
  test("says the scope: every workflow, a preset by name in any order, or the URL's own set", () => {
    expect(said({})).toBe("Workflows All");
    expect(said({ scope: ["trunk", "pull"] })).toBe(
      "Workflows PR Critical Path"
    );
    expect(
      said({ scope: ["pull", "inductor"], customLabel: "pull + inductor" })
    ).toBe("Workflows pull + inductor");
    // A preset's workflows and one more are no preset.
    expect(
      said({
        scope: ["pull", "trunk", "slow"],
        customLabel: "pull + trunk + slow",
      })
    ).toBe("Workflows pull + trunk + slow");
  });

  test("holds its place until the presets arrive, and works without them after a failure", () => {
    const held = renderToStaticMarkup(
      <WorkflowsSelect {...props} presets={undefined} />
    );
    expect(held).toMatch(
      /^(<style[^>]*>[^<]*<\/style>)*<span class="MuiSkeleton-root/
    );
    expect(held).toContain(`style="width:132px;height:${HUB_SELECT_HEIGHT}px"`);
    expect(held).not.toContain("<button");
    expect(said({ presets: null })).toBe("Workflows All");
    expect(
      said({
        presets: null,
        scope: ["pull", "trunk"],
        customLabel: "pull + trunk",
      })
    ).toBe("Workflows pull + trunk");
  });

  test("a long set ends in an ellipsis, as the rates control's file name does", () => {
    const markup = renderToStaticMarkup(
      <WorkflowsSelect
        {...props}
        scope={["inductor-perf-nightly-h100", "inductor-periodic", "a", "b"]}
        customLabel="inductor-perf-nightly-h100 + inductor-periodic + 2 more"
      />
    );
    const className = /<span class="[^"]*\b(css-[\w-]+)">inductor-perf/.exec(
      markup
    )?.[1];
    expect(className).toBeDefined();
    expect(markup).toContain(
      `.${className}{font-weight:500;max-width:${HUB_SELECT_DISPLAY_MAX_WIDTH}px;overflow:hidden;text-overflow:ellipsis;}`
    );
  });
});

describe("WorkflowsSelect, opened", () => {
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

  function mount(state: Partial<WorkflowsSelectProps> = {}) {
    const onScopeChange = jest.fn();
    act(() => {
      renderer = create(
        <WorkflowsSelect {...props} onScopeChange={onScopeChange} {...state} />
      );
    });
    const root = () => renderer!.root;
    const items = () => root().findAllByType(MenuItem);
    const text = (item: ReactTestInstance) =>
      item.findByType(ListItemText).props.primary as string;
    return {
      onScopeChange,
      open: () =>
        act(() =>
          root()
            .find(
              (node) =>
                node.type === ButtonBase &&
                node.props["aria-haspopup"] === "menu"
            )
            .props.onClick({ currentTarget: {} })
        ),
      isOpen: () => root().findAllByType("menu-popover" as any).length === 1,
      // Each item: its words, the line under them, and whether it is the
      // choice in force.
      items: () =>
        items().map((each) => [
          text(each),
          each.findByType(ListItemText).props.secondary,
          each.props["aria-checked"],
        ]),
      hint: () =>
        root().find(
          (node) => node.type === "li" && node.props.role === "presentation"
        ).children,
      focused: () =>
        items()
          .filter((each) => each.props.autoFocus === true)
          .map(text),
      press: (label: string) =>
        act(() =>
          items()
            .find((each) => text(each) === label)!
            .props.onClick()
        ),
    };
  }

  test("every workflow and each preset with its workflows, the scope in force marked", () => {
    const menu = mount();
    menu.open();
    expect(menu.items()).toEqual([
      ["All", undefined, true],
      ["PR Critical Path", "pull + trunk", false],
    ]);
    expect(menu.hint()).toEqual(["Tick others in the Workflows card"]);
    expect(menu.focused()).toEqual(["All"]);
  });

  test("the URL's own set listed last, marked, only while it is in force, every workflow under it; choosing it keeps it", () => {
    const menu = mount({
      scope: ["pull", "inductor"],
      customLabel: "pull + inductor",
    });
    menu.open();
    expect(menu.items()).toEqual([
      ["All", undefined, false],
      ["PR Critical Path", "pull + trunk", false],
      ["Custom", "pull + inductor", true],
    ]);
    // The keyboard starts on the choice in force.
    expect(menu.focused()).toEqual(["Custom"]);
    menu.press("Custom");
    expect(menu.onScopeChange).not.toHaveBeenCalled();
    expect(menu.isOpen()).toBe(false);
    act(() => renderer!.unmount());
    // A set the key shortens is listed whole in the menu.
    const five = mount({
      scope: ["pull", "trunk", "inductor", "slow", "periodic"],
      customLabel: "pull + trunk + 3 more",
    });
    five.open();
    expect(five.items()[2]).toEqual([
      "Custom",
      "pull + trunk + inductor + slow + periodic",
      true,
    ]);
  });

  test("after a failure: All and the URL's own set, and no word of a card that is not drawn", () => {
    const menu = mount({
      presets: null,
      scope: ["pull", "trunk"],
      customLabel: "pull + trunk",
    });
    menu.open();
    expect(menu.items()).toEqual([
      ["All", undefined, false],
      ["Custom", "pull + trunk", true],
    ]);
    expect(
      renderer!.root.findAll(
        (node) => node.type === "li" && node.props.role === "presentation"
      )
    ).toHaveLength(0);
    menu.press("All");
    expect(menu.onScopeChange.mock.calls).toEqual([[[]]]);
  });

  test("a preset hands back its workflows, every workflow none, and the menu closes", () => {
    const menu = mount();
    menu.open();
    menu.press("PR Critical Path");
    expect(menu.isOpen()).toBe(false);
    menu.open();
    menu.press("All");
    expect(menu.onScopeChange.mock.calls).toEqual([[["pull", "trunk"]], [[]]]);
  });

  test("each choice is a new history entry with the URL's workflows, as the card's keys write it", async () => {
    const router = {
      pathname: "/tests/[organization]/[repo]/cost",
      query: {
        organization: "pytorch",
        repo: "pytorch",
        cmp: "7v7",
      } as Record<string, string | string[]>,
      push: jest.fn(() => Promise.resolve(true)),
      replace: jest.fn(() => Promise.resolve(true)),
    };
    const write = costUrlWriter(router as unknown as CostRouter);
    // The page's handler (setWorkflows).
    const menu = mount({
      onScopeChange: (next) => write({ workflows: next }, "push"),
    });
    menu.open();
    menu.press("PR Critical Path");
    await act(() => new Promise((resolve) => setTimeout(resolve, 0)));
    expect(router.push).toHaveBeenCalledTimes(1);
    expect(router.replace).not.toHaveBeenCalled();
    const scoped = (
      router.push.mock.calls[0] as unknown as [{ query: object }]
    )[0].query as Record<string, unknown>;
    expect(scoped).toMatchObject({ cmp: "7v7", workflow: ["pull", "trunk"] });
    // Back to every workflow: the parameter leaves the URL.
    router.query = scoped as typeof router.query;
    act(() =>
      renderer!.update(
        <WorkflowsSelect
          {...props}
          scope={["pull", "trunk"]}
          onScopeChange={(next) => write({ workflows: next }, "push")}
        />
      )
    );
    menu.open();
    menu.press("All");
    await act(() => new Promise((resolve) => setTimeout(resolve, 0)));
    expect(router.push).toHaveBeenCalledTimes(2);
    const all = (router.push.mock.calls[1] as unknown as [{ query: object }])[0]
      .query as Record<string, unknown>;
    expect(all.workflow).toBeUndefined();
    expect(all).toMatchObject({ cmp: "7v7" });
  });
});
