// The What-if popover's body (components/tests/cost/backpressure/
// WhatIfMenu's WhatIfForm) on the golden fixture (./fixture.ts), with
// react-test-renderer: its words, and what Add, Approve growth and a
// scenario hand the page (a URL patch) before closing the popover. MUI's
// menus and tooltips want a browser: the keys are plain buttons here.
import { ThemeContext } from "@emotion/react";
import { createTheme } from "@mui/material/styles";
import { WhatIfForm } from "components/tests/cost/backpressure/WhatIfMenu";
import { prepare } from "lib/tests/cost/backpressure/data";
import { DEFAULT_PARAMS, run } from "lib/tests/cost/backpressure/engine";
import type { Capacity } from "lib/tests/cost/backpressure/types";
import type { BpQueryPatch } from "lib/tests/cost/backpressure/urlState";
import { scenarioPatch, SCENARIOS } from "lib/tests/cost/backpressure/whatif";
import { act, create, type ReactTestInstance } from "react-test-renderer";
import { FETCHED_AT, goldenTrend } from "./fixture";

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
jest.mock("components/tests/cost/KeyButton", () => ({
  __esModule: true,
  default: function KeyButton(props: {
    title: string;
    active?: boolean;
    disabled?: boolean;
    onClick: () => void;
    children: unknown;
  }) {
    return require("react").createElement(
      "button",
      {
        title: props.title,
        "aria-pressed": props.active,
        "aria-disabled": props.disabled || undefined,
        onClick: props.disabled ? undefined : props.onClick,
      },
      props.children
    );
  },
}));

const CAPACITY: Record<string, Capacity> = {
  "elastic-cpu-runners": { bucket: "elastic_cpu", source: "osdc", reason: "" },
  "elastic-gpu-runners": { bucket: "elastic_gpu", source: "osdc", reason: "" },
};
const prep = prepare(goldenTrend(), {
  capacity: (l) => CAPACITY[l],
  now: FETCHED_AT,
});
const R = run(prep, DEFAULT_PARAMS);
const rec = R.series.find((s) => s.key === "functorch|elastic_gpu")!;

function form() {
  const patches: BpQueryPatch[] = [];
  const done = jest.fn();
  let r!: ReturnType<typeof create>;
  act(() => {
    r = create(
      <ThemeContext.Provider value={createTheme()}>
        <WhatIfForm
          prep={prep}
          R={R}
          rec={rec}
          injections={[]}
          approvals={[]}
          onChange={(p) => patches.push(p)}
          onDone={done}
        />
      </ThemeContext.Provider>
    );
  });
  const textOf = (n: ReactTestInstance): string =>
    n.children.map((c) => (typeof c === "string" ? c : textOf(c))).join("");
  const button = (text: string | RegExp) =>
    r.root.find(
      (n) =>
        n.type === "button" &&
        (typeof text === "string" ? textOf(n) === text : text.test(textOf(n)))
    );
  const click = (text: string | RegExp) =>
    act(() => button(text).props.onClick?.({}));
  return { r, textOf, button, click, patches, done };
}

describe("WhatIfForm", () => {
  // The test renderer hands MUI's inputs no DOM refs: React warns, the
  // form doesn't care.
  const error = console.error;
  beforeAll(() =>
    jest.spyOn(console, "error").mockImplementation((...args) => {
      if (!String(args[0]).includes("cannot be given refs")) error(...args);
    })
  );
  afterAll(() => jest.restoreAllMocks());

  test("says the shape, change, day, target and scenarios", () => {
    const { r, textOf } = form();
    const words = textOf(r.root);
    expect(words).toContain("Add to functorch · elastic GPU");
    for (const w of [
      "Step",
      "Ramp",
      "One-day spike",
      "This series",
      "Every tracked owner · elastic GPU",
      "Add",
      "Approve growth on Dec 1",
      "Scenarios · replace the what-ifs",
      ...SCENARIOS.map((s) => s.label),
    ])
      expect(words).toContain(w);
    expect(words).toContain("Tue Dec 1");
  });

  test("Add hands the step on the series' owner and closes", () => {
    const { click, patches, done } = form();
    click("Add");
    expect(patches).toEqual([
      {
        injections: [
          {
            grain: "capacity",
            group: "elastic_gpu",
            owner: "functorch",
            kind: "step",
            pct: 0.4,
            start: "2026-12-01",
          },
        ],
      },
    ]);
    expect(done).toHaveBeenCalledTimes(1);
  });

  test("a spike on every tracked owner", () => {
    const { click, patches } = form();
    click("One-day spike");
    click(/^Every tracked owner/);
    click("Add");
    expect(patches[0].injections?.[0]).toMatchObject({
      kind: "spike",
      owner: "*tracked",
    });
  });

  test("Approve growth hands the approval and closes", () => {
    const { click, patches, done } = form();
    click("Approve growth on Dec 1");
    expect(patches).toEqual([
      {
        approvals: [
          { owner: "functorch", group: "elastic_gpu", day: "2026-12-01" },
        ],
      },
    ]);
    expect(done).toHaveBeenCalled();
  });

  test("a scenario replaces the what-ifs and closes", () => {
    const { r, patches, done, textOf } = form();
    const item = r.root.find(
      (n) => n.type === "li" && textOf(n).startsWith(SCENARIOS[1].label)
    );
    const press = item.find((n) => typeof n.props.onClick === "function");
    act(() => press.props.onClick({}));
    expect(patches).toEqual([scenarioPatch(prep, R, SCENARIOS[1])]);
    expect(done).toHaveBeenCalled();
  });
});
