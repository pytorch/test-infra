// The cost page's rates control in the hub's row: a split button in the
// frame of the row's keys (hubKeyFrameSx), a link to download the internal
// rates file and "Add rates…", the file picker, which names the loaded
// rates.json once there is one, to replace it, with ✕ to clear it; the
// frame lit and the part saying "Drop rates files to load" while files are
// dragged over the page; Format beside it, opening the file format's help;
// and the alert that says what went wrong reading files (RatesError). Drawn
// on the server in both themes, and driven through react-test-renderer with
// MUI's popover set in place, which wants a document.

import { Button, ButtonBase, createTheme, ThemeProvider } from "@mui/material";
import RatesControl from "components/tests/cost/rates/RatesControl";
import RatesError from "components/tests/cost/rates/RatesError";
import RatesFormatPeriods from "components/tests/cost/rates/RatesFormatPeriods";
import HubSelect, {
  HUB_SELECT_DISPLAY_MAX_WIDTH,
  HUB_SELECT_HEIGHT,
} from "components/tests/HubSelect";
import type { RatesControlProps } from "lib/api/tests/cost/contracts";
import { parseRatesFiles, ratesChip } from "lib/tests/cost/ratePeriods";
import { RATES_FILE_URL } from "lib/tests/cost/rates";
import { accentTextColor, headerRuleColor } from "lib/tests/headerColors";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import type { ReactElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import {
  act,
  create,
  type ReactTestInstance,
  type ReactTestRenderer,
} from "react-test-renderer";

// The format's popover as its content while it is open.
jest.mock("@mui/material", () => {
  const React = jest.requireActual("react");
  const actual = jest.requireActual("@mui/material");
  return {
    ...actual,
    Popover: function Popover({
      open,
      children,
      anchorEl,
      anchorOrigin,
      onClose,
      slotProps,
    }: Record<string, any>) {
      return open
        ? React.createElement(
            "format-popover",
            {
              anchor: anchorEl,
              anchorOrigin,
              onClose,
              role: slotProps.paper.role,
              "aria-label": slotProps.paper["aria-label"],
            },
            children
          )
        : null;
    },
  };
});

const file = (name: string) => ({
  name,
  text: readFileSync(join(__dirname, name), "utf8"),
});
const WEEKLY = parseRatesFiles([
  file("rates_FAKE_weekly.json"),
  file("rates_FAKE_weekly.meta.json"),
]);
const LABEL = "mt-l-x86iavx512-16-128";
const PRIVACY = "This tab only · never sent · reload clears";
const noop = () => {};
const props: RatesControlProps = {
  rates: null,
  dragging: false,
  exampleLabels: [LABEL],
  onFiles: noop,
  onClear: noop,
};
const STYLE = /<style\b[^>]*>([\s\S]*?)<\/style>/g;
const MODES = ["light", "dark"] as const;

function rendered(element: ReactElement, mode: "light" | "dark" = "light") {
  const markup = renderToStaticMarkup(
    <ThemeProvider theme={createTheme({ palette: { mode } })}>
      {element}
    </ThemeProvider>
  );
  return {
    html: markup.replace(STYLE, ""),
    css: Array.from(markup.matchAll(STYLE), (match) => match[1]).join("\n"),
  };
}

function words(html: string): string {
  return html
    .replace(/<[^>]+>/g, " ")
    .replace(/&#x27;/g, "'")
    .replace(/&amp;/g, "&")
    .replace(/\s+/g, " ")
    .trim();
}

// What the keyboard stops on, in order: each link and button, and the name
// it is read out by, its aria-label or else its words.
function stops(html: string): string[] {
  return Array.from(
    html.matchAll(/<(a|button)\b([^>]*)>([\s\S]*?)<\/\1>/g),
    ([, tag, attributes, inner]) => {
      const label = /aria-label="([^"]*)"/.exec(attributes)?.[1];
      return `${tag} ${label ?? words(inner)}`;
    }
  );
}

// Every string under a node, in order.
function textOf(node: ReactTestInstance | string): string {
  return typeof node === "string" ? node : node.children.map(textOf).join("");
}

// The declarations Emotion wrote for the class of the first tag the pattern
// finds, or for the rule with the suffix given.
function declarations(
  css: string,
  html: string,
  tag: RegExp,
  suffix = ""
): string {
  const className = /css-[\w-]+/.exec(tag.exec(html)?.[0] ?? "")?.[0];
  if (className === undefined) throw new Error(`No ${tag} in ${html}`);
  const escaped = suffix.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const rule = new RegExp(`\\.${className}${escaped}\\{([^}]*)\\}`).exec(css);
  if (rule === null) throw new Error(`No rule ${suffix} for ${className}`);
  return rule[1];
}

// A key's frame in a rule, its corners to its transition: what the rates
// control's frame shares with the row's other keys.
function frame(rule: string): string {
  return rule.slice(rule.lastIndexOf("border-radius:"));
}

const GROUP = /<div [^>]*role="group"[^>]*>/;
const LINK = /<a\b[^>]*>/;

// Drawn on the server and in the test renderer in one file, React warns of
// two renderers sharing the theme's context, though nothing here renders
// them at once; and the test renderer warns of the ref ButtonBase hands its
// root, as it does on the page's header test (costPageHeader.test.tsx).
const report = console.error;
beforeEach(() => {
  jest.spyOn(console, "error").mockImplementation((...args: unknown[]) => {
    const said = String(args[0]);
    if (
      !said.includes("multiple renderers concurrently") &&
      !said.includes("Function components cannot be given refs")
    ) {
      report(...args);
    }
  });
});
afterEach(() => jest.restoreAllMocks());

describe("the rates control, as it is drawn", () => {
  test("one split button that says what to do: download the rates or add them, then Format", () => {
    const say = (state: Partial<RatesControlProps>) =>
      words(rendered(<RatesControl {...props} {...state} />).html);
    expect(say({})).toBe("Download rates Add rates… Format");
    // Loaded: the file's name and what it holds, then ✕, which has no words.
    expect(say({ rates: WEEKLY })).toBe(
      "Download rates rates_FAKE_weekly.json 4 weekly periods Format"
    );
    expect(say({ dragging: true })).toBe(
      "Download rates Drop rates files to load Format"
    );
    expect(say({ rates: WEEKLY, dragging: true })).toBe(
      "Download rates Drop rates files to load Format"
    );
    // The two parts are one group, by name; Format is beside it.
    const { html } = rendered(<RatesControl {...props} />);
    const group = html.split(GROUP)[1].split(/<button [^>]*aria-haspopup/)[0];
    expect(words(group)).toBe("Download rates Add rates…");
    expect(html).toMatch(/<div [^>]*role="group" aria-label="Rates file"/);
  });

  test("every part a real link or button with a name, in the keyboard's order", () => {
    const at = (state: Partial<RatesControlProps>) =>
      stops(rendered(<RatesControl {...props} {...state} />).html);
    expect(at({})).toEqual([
      "a Download rates",
      "button Add rates…",
      "button Rates file format",
    ]);
    expect(at({ rates: WEEKLY })).toEqual([
      "a Download rates",
      "button Replace rates_FAKE_weekly.json",
      "button Clear the rates",
      "button Rates file format",
    ]);
    // While files are dragged over the page the drop is the page's: the
    // part is words, not a button.
    expect(at({ dragging: true })).toEqual([
      "a Download rates",
      "button Rates file format",
    ]);
    const { html } = rendered(<RatesControl {...props} />);
    // Each takes the focus in turn, as a button does, and a button presses
    // nothing but itself.
    expect(html.match(/tabindex="0"/g)).toHaveLength(3);
    expect(html.match(/<button\b[^>]*type="button"/g)).toHaveLength(2);
    // Format says it opens a dialog, and is closed.
    expect(html).toMatch(
      /<button [^>]*aria-haspopup="dialog" aria-expanded="false" aria-label="Rates file format">/
    );
    // The icons are for the eye.
    for (const icon of html.match(/<svg\b[^>]*>/g) ?? []) {
      expect(icon).toContain('aria-hidden="true"');
    }
  });

  test("the download is a plain link out, in a new tab; HUD never fetches the file", () => {
    const { html } = rendered(<RatesControl {...props} />);
    const link = LINK.exec(html)![0];
    expect(link).toContain(`href="${RATES_FILE_URL}"`);
    expect(link).toContain('target="_blank"');
    expect(link).toContain('rel="noopener noreferrer"');
    // What each part does, for a first visit, in its tooltip.
    expect(link).toContain(
      'title="Needs access to the internal rates file. Opens in a new tab."'
    );
    expect(html).toContain(
      `title="Price runner-hours: rates.json + optional rates.meta.json · ${PRIVACY.replace(
        /'/g,
        "&#x27;"
      )}"`
    );
    // The picker takes a rates.json and its meta at once, out of sight.
    expect(html).toMatch(
      /<input type="file" accept="application\/json,.json" multiple="" hidden=""\/>/
    );
  });

  test.each(MODES)(
    "in the frame of the row's other keys: edge, corners, fill, lift, font, hover (%s)",
    (mode) => {
      const theme = createTheme({ palette: { mode } });
      const rest = rendered(<RatesControl {...props} />, mode);
      const restFrame = declarations(rest.css, rest.html, GROUP);
      expect(restFrame).toContain(`height:${HUB_SELECT_HEIGHT}px;`);
      expect(restFrame).toContain("box-sizing:border-box;");
      // The very declarations a choice's key has, from its corners on.
      const key = rendered(
        <HubSelect
          label="Window"
          display="12 hours"
          options={[{ value: "12h", label: "12 hours" }]}
          value="12h"
          onChange={noop}
        />,
        mode
      );
      const keyRule = declarations(key.css, key.html, /<button\b[^>]*>/);
      expect(frame(restFrame)).toBe(frame(keyRule));
      expect(restFrame).toContain(
        `border:1px solid ${headerRuleColor(theme)};background-color:${
          theme.palette.background.default
        };`
      );
      expect(restFrame).not.toContain("0 0 0 3px");
      expect(declarations(rest.css, rest.html, GROUP, ":hover")).toBe(
        declarations(key.css, key.html, /<button\b[^>]*>/, ":hover")
      );
      // The words a step heavier, as a key's choice is; the icons as its
      // chevron is.
      expect(
        declarations(rest.css, rest.html, /<span class="[^"]*">Download rates</)
      ).toBe("font-weight:500;");
      expect(
        declarations(key.css, key.html, /<span class="[^"]*">12 hours</)
      ).toBe("font-weight:500;");
      const icon = /<svg\b[^>]*>/;
      expect(
        declarations(rest.css, rest.html.split(LINK)[1], icon).endsWith(
          `font-size:18px;color:${theme.palette.text.secondary};`
        )
      ).toBe(true);
      // The rule between the parts is the frame's edge, whatever it is.
      expect(rest.html).toMatch(/<div class="[^"]*" aria-hidden="true">/);
      expect(
        declarations(
          rest.css,
          rest.html,
          /<div class="[^"]*" aria-hidden="true">/
        )
      ).toMatch(
        /(^|;)flex:none;border-left:1px solid;border-left-color:inherit;$/
      );
    }
  );

  test.each(MODES)(
    "each part is pressed on its own: a wash under the pointer and the keys' focus ring (%s)",
    (mode) => {
      const theme = createTheme({ palette: { mode } });
      for (const state of [{}, { rates: WEEKLY }]) {
        const { html, css } = rendered(
          <RatesControl {...props} {...state} />,
          mode
        );
        const parts = [LINK, /<button\b[^>]*>/];
        for (const part of parts) {
          expect(declarations(css, html, part, ":hover")).toContain(
            `background-color:${theme.palette.action.hover};`
          );
          expect(declarations(css, html, part, ".Mui-focusVisible")).toBe(
            `outline:2px solid ${theme.palette.primary.main};outline-offset:2px;z-index:1;`
          );
        }
        // The parts' room is a key's: 12px before the words, 6px between.
        expect(declarations(css, html, LINK)).toContain(
          "gap:6px;min-width:0;font:inherit;"
        );
        expect(declarations(css, html, LINK)).toContain(
          "padding-left:12px;padding-right:12px;"
        );
      }
    }
  );

  test.each(MODES)(
    "lit while files are dragged over the page, as a key with its menu open (%s)",
    (mode) => {
      const theme = createTheme({ palette: { mode } });
      const accent = theme.palette.primary.main;
      const lit = rendered(<RatesControl {...props} dragging />, mode);
      const litFrame = declarations(lit.css, lit.html, GROUP);
      expect(litFrame).toContain(`border:1px solid ${accent};`);
      expect(litFrame).toContain("box-shadow:0 0 0 3px ");
      expect(
        declarations(lit.css, lit.html, /<div class="[^"]*"><svg\b/)
      ).toContain(`font-weight:500;`);
      expect(
        declarations(lit.css, lit.html, /<div class="[^"]*"><svg\b/)
      ).toContain(`color:${accentTextColor(theme)};`);
    }
  );

  test.each(MODES)(
    "loaded: the file's name a step heavier, cut past 240px, what it holds muted (%s)",
    (mode) => {
      const theme = createTheme({ palette: { mode } });
      const loaded = rendered(<RatesControl {...props} rates={WEEKLY} />, mode);
      expect(
        declarations(
          loaded.css,
          loaded.html,
          /<span class="[^"]*">rates_FAKE_weekly.json</
        )
      ).toBe(
        `font-weight:500;max-width:${HUB_SELECT_DISPLAY_MAX_WIDTH}px;overflow:hidden;text-overflow:ellipsis;`
      );
      expect(
        declarations(
          loaded.css,
          loaded.html,
          /<span class="[^"]*">4 weekly periods</
        )
      ).toBe(`color:${theme.palette.text.secondary};`);
      // The set in full in the replace part's tooltip.
      expect(loaded.html).toContain(`title="${ratesChip(WEEKLY)}`);
    }
  );

  test("nothing opens by itself: no format help in the first render", () => {
    const text = words(rendered(<RatesControl {...props} />).html);
    expect(text).not.toMatch(
      /rate sets by period|Download the internal|stay in this tab/
    );
  });
});

describe("the rates control, pressed", () => {
  let renderer: ReactTestRenderer | undefined;
  afterEach(() => {
    act(() => renderer?.unmount());
    renderer = undefined;
  });

  function mount(state: Partial<RatesControlProps> = {}) {
    const onFiles = jest.fn();
    const onClear = jest.fn();
    const click = jest.fn();
    const all = { ...props, onFiles, onClear, ...state };
    act(() => {
      renderer = create(<RatesControl {...all} />, {
        // The picker, which Add and Replace click.
        createNodeMock: (element) =>
          element.type === "input" ? { click } : null,
      });
    });
    const root = () => renderer!.root;
    const parts = () => root().findAllByType(ButtonBase);
    const nameOf = (part: ReactTestInstance) =>
      (part.props["aria-label"] as string | undefined) ?? textOf(part);
    const part = (name: string) => {
      const found = parts().find((each) => nameOf(each) === name);
      if (found === undefined) throw new Error(`No part ${name}`);
      return found;
    };
    const anchor = { id: "format" };
    return {
      onFiles,
      onClear,
      click,
      update: (next: Partial<RatesControlProps>) =>
        act(() => renderer!.update(<RatesControl {...all} {...next} />)),
      names: () => parts().map(nameOf),
      part,
      press: (name: string) =>
        act(() => part(name).props.onClick({ currentTarget: anchor })),
      input: () => root().findByType("input" as any),
      format: () => root().findAllByType("format-popover" as any),
      anchor,
    };
  }

  test("Add rates… opens the file picker, and the files picked are handed on, the picker cleared", () => {
    const control = mount();
    control.press("Add rates…");
    expect(control.click).toHaveBeenCalledTimes(1);
    const files = [{ name: "rates.json" }, { name: "rates.meta.json" }];
    const target = { files, value: "C:\\fakepath\\rates.json" };
    act(() => control.input().props.onChange({ target }));
    expect(control.onFiles.mock.calls).toEqual([[files]]);
    // Cleared, so the same files can be picked again.
    expect(target.value).toBe("");
    // A picker closed without a choice hands on nothing.
    act(() =>
      control.input().props.onChange({ target: { files: [], value: "" } })
    );
    expect(control.onFiles).toHaveBeenCalledTimes(1);
  });

  test("Download rates is a link and nothing else: no handler of HUD's own", () => {
    const control = mount();
    const link = control.part("Download rates");
    expect(link.props.href).toBe(RATES_FILE_URL);
    expect(link.props.target).toBe("_blank");
    expect(link.props.rel).toBe("noopener noreferrer");
    expect(link.props.onClick).toBeUndefined();
  });

  test("loaded: the named file replaces through the picker, ✕ clears, and the download stays", () => {
    const control = mount({ rates: WEEKLY });
    expect(control.names()).toEqual([
      "Download rates",
      "Replace rates_FAKE_weekly.json",
      "Clear the rates",
      "Rates file format",
    ]);
    control.press("Replace rates_FAKE_weekly.json");
    expect(control.click).toHaveBeenCalledTimes(1);
    expect(control.onClear).not.toHaveBeenCalled();
    control.press("Clear the rates");
    expect(control.onClear).toHaveBeenCalledTimes(1);
    expect(control.click).toHaveBeenCalledTimes(1);
    // Cleared by the page, the part asks for files again.
    control.update({ rates: null });
    expect(control.names()).toEqual([
      "Download rates",
      "Add rates…",
      "Rates file format",
    ]);
  });

  test("while files are dragged over the page the part says to drop them, then comes back", () => {
    const control = mount({ rates: WEEKLY });
    control.update({ dragging: true });
    expect(control.names()).toEqual(["Download rates", "Rates file format"]);
    expect(textOf(renderer!.root.findByProps({ role: "group" }))).toBe(
      "Download ratesDrop rates files to load"
    );
    control.update({ dragging: false });
    expect(control.names()).toContain("Replace rates_FAKE_weekly.json");
  });

  test("Format opens the file format's help, a dialog hung from it, and closes it", () => {
    const control = mount();
    expect(control.format()).toHaveLength(0);
    expect(control.part("Rates file format").props["aria-expanded"]).toBe(
      false
    );
    control.press("Rates file format");
    const [format] = control.format();
    // A dialog by role and by name, as the button that opens it says.
    expect(format.props.role).toBe("dialog");
    expect(format.props["aria-label"]).toBe("Rates file format");
    expect(format.props.anchor).toBe(control.anchor);
    expect(format.props.anchorOrigin).toEqual({
      vertical: "bottom",
      horizontal: "right",
    });
    expect(control.part("Rates file format").props["aria-expanded"]).toBe(true);
    // The examples, keyed by the window's labels; how to load the files,
    // where they stay, and the internal file again.
    expect(format.findByType(RatesFormatPeriods).props.exampleLabels).toEqual([
      LABEL,
    ]);
    expect(textOf(format)).toContain(
      `Choose or drop both files · ${PRIVACY} · Download the internal rates file (Meta employees).`
    );
    expect(
      format.find((node) => node.props.href === RATES_FILE_URL).props.target
    ).toBe("_blank");
    // Pressed again, or dismissed, it closes.
    control.press("Rates file format");
    expect(control.format()).toHaveLength(0);
    control.press("Rates file format");
    act(() => control.format()[0].props.onClose());
    expect(control.format()).toHaveLength(0);
  });
});

describe("the rates error", () => {
  test("says the files could not be read, or that the loaded rates are kept, with a Dismiss", () => {
    const fresh = rendered(
      <RatesError rates={null} error="Bad." onDismiss={noop} />
    ).html;
    expect(fresh).toContain('role="alert"');
    expect(words(fresh)).toBe("Couldn't read the rates files. Bad. Dismiss");
    expect(
      words(
        rendered(<RatesError rates={WEEKLY} error="Bad." onDismiss={noop} />)
          .html
      )
    ).toBe("Kept rates_FAKE_weekly.json. Bad. Dismiss");
    const onDismiss = jest.fn();
    let r!: ReactTestRenderer;
    act(() => {
      r = create(
        <RatesError rates={null} error="Bad." onDismiss={onDismiss} />
      );
    });
    act(() => r.root.findByType(Button).props.onClick());
    expect(onDismiss).toHaveBeenCalledTimes(1);
    act(() => r.unmount());
  });
});
