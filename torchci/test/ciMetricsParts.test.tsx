import { clearOf, placeMarks } from "components/ciMetrics/chart";
import { Column, DataTable } from "components/ciMetrics/DataTable";
import {
  HoverProvider,
  HoverStore,
  Readout,
  Tipped,
  usePlotPointer,
} from "components/ciMetrics/hover";
import { zonedLines } from "components/ciMetrics/MetricChart";
import { createRef, ReactElement } from "react";
import {
  act,
  create,
  ReactTestInstance,
  ReactTestRenderer,
} from "react-test-renderer";

const textOf = (node: ReactTestInstance | string): string =>
  typeof node === "string"
    ? node
    : node.props.hidden
    ? ""
    : node.children.map(textOf).join("");

function mount(element: ReactElement): ReactTestRenderer {
  let renderer!: ReactTestRenderer;
  act(() => {
    renderer = create(element);
  });
  return renderer;
}

describe("a table of every row", () => {
  interface Thing {
    name: string;
    n: number;
  }
  const columns: Column<Thing>[] = [
    {
      key: "name",
      label: "Name",
      text: true,
      sort: (row) => row.name,
      cell: (row) => row.name,
    },
    {
      key: "n",
      label: "Count",
      right: true,
      sort: (row) => row.n,
      cell: (row) => String(row.n),
    },
  ];
  const things = (count: number): Thing[] =>
    Array.from({ length: count }, (_, i) => ({
      name: `thing ${String(i).padStart(3, "0")}`,
      n: count - i,
    }));

  // 32px head + five 40px rows.
  const BOX = 232;
  const boxNode = (clientHeight = BOX) => ({
    scrollTop: 0,
    clientHeight,
    scrollTo: jest.fn(),
  });

  function table(rows: Thing[], node?: ReturnType<typeof boxNode>) {
    const element = (list: Thing[]) => (
      <DataTable
        columns={columns}
        rows={list}
        rowKey={(row) => row.name}
        fit={5}
        noun="things"
        own={{ column: "n", way: -1 }}
        rowHeight={40}
        empty="Nothing."
      />
    );
    let renderer!: ReactTestRenderer;
    act(() => {
      renderer = create(element(rows), {
        createNodeMock: () => node ?? null,
      });
    });
    const body = () => renderer.root.findByType("tbody").findAllByType("tr");
    const names = () =>
      body()
        .filter((row) => !row.props["aria-hidden"])
        .map((row) => textOf(row.findAllByType("td")[0]));
    const room = () =>
      body()
        .filter((row) => row.props["aria-hidden"])
        .map((row) => row.findByType("td").props.style.height);
    const buttons = () =>
      renderer.root.findAllByType("button").map((button) => textOf(button));
    const press = (words: string) => {
      const found = renderer.root
        .findAllByType("button")
        .filter((button) => textOf(button).startsWith(words));
      expect(found).toHaveLength(1);
      act(() => found[0].props.onClick());
    };
    const scroller = () =>
      renderer.root.find(
        (found) => found.type === "div" && found.props.onScroll !== undefined
      );
    const scroll = (scrollTop: number, clientHeight = BOX) =>
      act(() =>
        scroller().props.onScroll({
          currentTarget: { scrollTop, clientHeight },
        })
      );
    const pill = () =>
      renderer.root
        .findAllByType("button")
        .filter((button) => textOf(button).includes("more"));
    return {
      renderer,
      names,
      room,
      buttons,
      press,
      scroll,
      pill,
      update: (list: Thing[]) => act(() => renderer.update(element(list))),
    };
  }

  test("holds every row, and draws the ones in and near its box", () => {
    const { renderer, names, room, buttons, pill } = table(things(250));
    // 5 visible + 1 cut + 8 spare = 14 rows drawn; 236 held by bottom spacer.
    expect(names()).toHaveLength(14);
    expect(names()[0]).toBe("thing 000");
    expect(names()[13]).toBe("thing 013");
    expect(room()).toEqual([236 * 40]);
    const drawn = renderer.root.findByType("table");
    expect(drawn.props["aria-rowcount"]).toBe(251);
    expect(
      renderer.root.findByType("tbody").findAllByType("tr")[0].props[
        "aria-rowindex"
      ]
    ).toBe(2);
    expect(buttons()).toEqual(["Name", "Count", "245 more"]);
    expect(pill()[0].props["aria-label"]).toBe("245 more things: scroll down");
  });

  test("a scroll brings rows up, each at its place, and counts the pill down", () => {
    const { names, room, scroll, pill, buttons } = table(things(250));
    scroll(100 * 40);
    expect(names()[0]).toBe("thing 092");
    expect(names()).toHaveLength(22);
    expect(names()[21]).toBe("thing 113");
    expect(room()).toEqual([92 * 40, 136 * 40]);
    expect(textOf(pill()[0])).toBe("145 more");
    // Half a row further does not count the partially cut next row as seen.
    scroll(100 * 40 + 20);
    expect(names()[0]).toBe("thing 092");
    expect(textOf(pill()[0])).toBe("145 more");
    scroll(101 * 40);
    expect(names()[0]).toBe("thing 093");
    expect(textOf(pill()[0])).toBe("144 more");

    // Reaching the last row removes the pill and the bottom spacer.
    scroll(250 * 40 - 200 - 40);
    expect(textOf(pill()[0])).toBe("1 more");
    scroll(250 * 40 - 200);
    expect(pill()).toEqual([]);
    expect(buttons()).toEqual(["Name", "Count"]);
    expect(names()[names().length - 1]).toBe("thing 249");
    expect(room()).toEqual([237 * 40]);
  });

  test("a box that changes size is measured again", () => {
    const scope = globalThis as { ResizeObserver?: unknown };
    const had = scope.ResizeObserver;
    let resized: (() => void) | null = null;
    const disconnect = jest.fn();
    scope.ResizeObserver = class {
      constructor(heard: () => void) {
        resized = heard;
      }
      observe() {}
      disconnect = disconnect;
    };
    try {
      const node = boxNode();
      const { renderer, names, pill } = table(things(250), node);
      expect(textOf(pill()[0])).toBe("245 more");
      node.clientHeight = 32 + 10 * 40;
      act(() => resized!());
      expect(textOf(pill()[0])).toBe("240 more");
      expect(names()).toHaveLength(19);
      act(() => renderer.unmount());
      expect(disconnect).toHaveBeenCalledTimes(1);
    } finally {
      scope.ResizeObserver = had;
    }
  });

  test("a sort is of every row, and starts from the top", () => {
    const node = boxNode();
    const { names, room, press, scroll, pill } = table(things(250), node);
    scroll(100 * 40);
    expect(names()[0]).toBe("thing 092");
    press("Count");
    expect(names()[0]).toBe("thing 249");
    expect(names()).toHaveLength(14);
    expect(room()).toEqual([236 * 40]);
    expect(textOf(pill()[0])).toBe("245 more");
    expect(node.scrollTo.mock.calls).toEqual([[{ top: 0 }]]);
    press("Count");
    expect(names()[0]).toBe("thing 000");
  });

  test("rows that leave while the box stands far down do not leave it empty", () => {
    const { names, room, scroll, pill, update } = table(things(250));
    scroll(200 * 40);
    expect(names()[0]).toBe("thing 192");
    update(things(20));
    expect(names()[0]).toBe("thing 007");
    expect(names()[names().length - 1]).toBe("thing 019");
    expect(room()).toEqual([7 * 40]);
    expect(pill()).toEqual([]);
  });

  test("says so when it has no row", () => {
    const { renderer, names, buttons } = table([]);
    expect(names()).toEqual([]);
    expect(buttons()).toEqual(["Name", "Count"]);
    expect(textOf(renderer.root)).toContain("Nothing.");
  });
});

describe("a scale's labels", () => {
  test("the limit's value, the warning's and the statistic's word stand in the order of their lines", () => {
    // clearOf nudges a colliding label on its own side, or flips at 0/100 edges.
    expect(clearOf(50, null)).toBe(50);
    expect(clearOf(50, 80)).toBe(50);
    expect(clearOf(52, 50)).toBe(63.5);
    expect(clearOf(48, 50)).toBe(36.5);
    expect(clearOf(96, 95)).toBe(81.5);
    expect(clearOf(3, 5)).toBe(18.5);

    expect(placeMarks(null, null, 40)).toEqual({ near: null, stat: 40 });
    expect(placeMarks(60, null, 58)).toEqual({ near: null, stat: 46.5 });
    expect(placeMarks(60, 45, null)).toEqual({ near: 45, stat: null });
    expect(placeMarks(30, 22.5, null)).toEqual({ near: 16.5, stat: null });
    expect(placeMarks(10, 7.5, null)).toEqual({ near: null, stat: null });

    expect(placeMarks(50, 37.5, 45)).toEqual({ near: 23, stat: 36.5 });
    expect(placeMarks(50, 37.5, 30)).toEqual({ near: 36.5, stat: 23 });
    expect(placeMarks(50, 37.5, 70)).toEqual({ near: 36.5, stat: 70 });
    expect(placeMarks(80, 60, 20)).toEqual({ near: 60, stat: 20 });
    expect(placeMarks(95, 71.25, 96)).toEqual({ near: 68, stat: 81.5 });
    expect(placeMarks(20, 15, 12)).toEqual({ near: null, stat: 6.5 });
    expect(placeMarks(20, 15, 12).stat).toBe(clearOf(12, 20));
  });

  test("a bucket of one or two events is not drawn, and still counts in the trend", () => {
    // 1/4, 1/1, 0/2, 2/8 across a 2-bucket trend -> 1/4, 2/5, 1/3, 2/10.
    const lines = zonedLines([25, 100, 0, 25], [4, 1, 2, 8], true, 2);
    expect(lines.series).toEqual([25, null, null, 25]);
    expect(lines.trend).toEqual([25, 40, 100 / 3, 20]);
    expect(zonedLines([100, 0, 50], [1, 1, 4], true, 1).trend).toBeNull();
    expect(zonedLines([100, 0, 50, 50], [1, 1, 4, 4], true, 1).trend).toEqual([
      null,
      null,
      50,
      50,
    ]);
    const plain = zonedLines([10, 30], [1, 3], false, 2);
    expect(plain.series).toEqual([10, 30]);
    expect(plain.trend).toEqual([10, 25]);
    expect(plain.thin(0)).toBe(false);
    expect(zonedLines([10, 30], null, true, 2).trend).toEqual([10, 20]);
  });
});

describe("what the page says under the pointer", () => {
  const box = { left: 0, top: 0, width: 100, height: 50 };
  const content = () => ({ rows: [] });

  test("what a plot put up comes down when the plot leaves the page", () => {
    const store = new HoverStore();
    const root = createRef<HTMLDivElement>();
    function Plot({ id }: { id: string }) {
      const pointer = usePlotPointer(id, 10, content);
      return <div {...pointer} />;
    }
    const page = (ids: string[]) => (
      <HoverProvider store={store} root={root}>
        {ids.map((id) => (
          <Plot key={id} id={id} />
        ))}
        <Readout />
      </HoverProvider>
    );
    const renderer = mount(page(["a", "b"]));
    act(() =>
      renderer.root.findAllByType("div")[0].props.onPointerMove({
        stopPropagation: () => {},
        currentTarget: { getBoundingClientRect: () => box },
        clientX: 35,
        clientY: 10,
      })
    );
    expect([store.plot, store.index]).toEqual(["a", 3]);
    act(() => renderer.update(page(["a"])));
    expect(store.plot).toBe("a");
    act(() => renderer.update(page([])));
    expect([store.plot, store.index, store.shown]).toEqual([null, null, null]);
  });

  test("a name explains itself in focus, and keeps its words while the pointer is on it", () => {
    const store = new HoverStore();
    const root = createRef<HTMLDivElement>();
    const renderer = mount(
      <HoverProvider store={store} root={root}>
        <Tipped title="Last main push" words="Time since the newest commit.">
          Last main push
        </Tipped>
        <Readout />
      </HoverProvider>
    );
    const name = renderer.root.findByProps({ tabIndex: 0 });
    const described = renderer.root.findByProps({
      id: name.props["aria-describedby"],
    });
    expect(described.props.hidden).toBe(true);
    expect(described.children).toEqual(["Time since the newest commit."]);
    expect(textOf(name)).toBe("Last main push");
    const target = { getBoundingClientRect: () => box };
    act(() => name.props.onFocus({ currentTarget: target }));
    expect(store.shown).toMatchObject({
      kind: "words",
      title: "Last main push",
      words: "Time since the newest commit.",
    });
    expect(textOf(renderer.root.findByProps({ role: "status" }))).toBe(
      "Last main pushTime since the newest commit."
    );
    act(() => name.props.onBlur());
    expect(store.shown).toBeNull();

    // Moving over the title must stopPropagation so a parent card's hover
    // handler cannot overwrite the definition.
    act(() => name.props.onPointerEnter({ currentTarget: target }));
    const stopPropagation = jest.fn();
    act(() => name.props.onPointerMove({ stopPropagation }));
    expect(stopPropagation).toHaveBeenCalledTimes(1);
    expect(store.shown).toMatchObject({ kind: "words" });
    act(() => renderer.unmount());
    expect(store.shown).toBeNull();
  });
});
