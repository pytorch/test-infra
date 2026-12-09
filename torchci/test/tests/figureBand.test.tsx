// The hub's band of figures (components/tests/FigureBand), shared by the
// tests page's starter queries (ViewBand) and the cost page's facts
// (PageFacts): the frame, a cell to read with its name, figure and caption,
// the places held while figures load, the cell's tooltip, the note under a
// band, set as the tests table's "Updated" is, in both themes; and that
// ViewBand's cells are drawn from the same pieces, so the two bands look
// alike by construction.

import { createTheme, ThemeProvider } from "@mui/material";
import { CaptionLine } from "components/tests/Caption";
import FigureBand, {
  FigureBandNote,
  FigureBandPlaceholder,
  FigureCaption,
  FigureCell,
  FigureCellPlaceholder,
  figureCellSx,
  FigureName,
} from "components/tests/FigureBand";
import Updated from "components/tests/Updated";
import ViewBand from "components/tests/ViewBand";
import { testOptionsFrom } from "lib/api/tests/options/options";
import { MONOSPACE_FONT_FAMILY } from "lib/tests/header";
import { accentTextColor } from "lib/tests/headerColors";
import type { ReactElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { CATALOG_VALUES } from "test/api/tests/fixtures";

const MODES = ["light", "dark"] as const;
type Mode = (typeof MODES)[number];
const STYLE = /<style\b[^>]*>([\s\S]*?)<\/style>/g;

function rendered(element: ReactElement, mode: Mode = "light") {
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
    .replace(/\s+/g, " ")
    .trim();
}

// The class Emotion gave the first tag the pattern finds; the pattern
// captures it.
function classOf(html: string, pattern: RegExp): string {
  const match = pattern.exec(html);
  if (match === null) throw new Error(`No ${pattern} in ${html}`);
  return match[1];
}
const CLASS = "(css-[\\w-]+)";

// The declarations Emotion wrote for a class, or for it with a suffix.
function declarations(css: string, name: string): string {
  return new RegExp(`\\.${name}\\{([^}]*)\\}`).exec(css)?.[1] ?? "";
}

const cell = (props: Partial<Parameters<typeof FigureCell>[0]> = {}) => (
  <FigureCell
    name="Per day"
    figure={{ value: "41.6K", none: false }}
    loading={false}
    caption="runner-hours a day"
    {...props}
  />
);

describe("FigureBand", () => {
  test("a frame of cells side by side, named for assistive technology, two and three across on narrow windows", () => {
    const { html, css } = rendered(
      <FigureBand label="Page facts" cells={4}>
        {cell()}
        {cell()}
        {cell()}
        {cell()}
      </FigureBand>
    );
    expect(html).toMatch(
      /^<div class="MuiBox-root css-[\w-]+" role="group" aria-label="Page facts">/
    );
    const frame = classOf(
      html,
      new RegExp(`^<div class="MuiBox-root ${CLASS}"`)
    );
    expect(declarations(css, frame)).toBe(
      "display:grid;gap:1px;border:1px solid var(--table-border-color);border-radius:4px;overflow:hidden;margin-bottom:12px;"
    );
    for (const columns of [
      "repeat(2, minmax(0, 1fr))",
      "repeat(3, minmax(0, 1fr))",
      "repeat(4, minmax(0, 1fr))",
    ]) {
      expect(css).toContain(`.${frame}{grid-template-columns:${columns};}`);
    }
  });

  test.each(MODES)(
    "a cell to read: its name muted over the figure and a caption beside it, its hairlines in the divider (%s)",
    (mode) => {
      const theme = createTheme({ palette: { mode } });
      const { html, css } = rendered(
        cell({
          title: "Daily mean of Oct 22 – Nov 18 (28 days)\nweekends included",
        }),
        mode
      );
      expect(words(html)).toBe("Per day 41.6K runner-hours a day");
      // Read, not pressed: no button, nothing to focus; its tooltip
      // describes it.
      expect(html).not.toMatch(/<button|tabindex|role=/);
      expect(html).toMatch(
        /^<div class="MuiBox-root css-[\w-]+" title="Daily mean of Oct 22 – Nov 18 \(28 days\)\nweekends included"/
      );
      const own = declarations(
        css,
        classOf(html, new RegExp(`^<div class="MuiBox-root ${CLASS}"`))
      );
      expect(own).toContain("display:grid;");
      expect(own).toContain("grid-template-columns:auto minmax(0, 1fr);");
      expect(own).toContain("grid-template-rows:18px 26px;");
      expect(own).toContain("padding:9px 12px 8px 14px;");
      expect(own).toContain(`color:${theme.palette.text.primary};`);
      const line = theme.palette.divider;
      expect(own).toContain(
        `box-shadow:1px 0 0 0 ${line},0 1px 0 0 ${line},1px 1px 0 0 ${line};`
      );
      const name = declarations(
        css,
        classOf(html, new RegExp(`<span class="MuiBox-root ${CLASS}"><span`))
      );
      expect(name).toContain("font-size:12.5px;font-weight:500;");
      expect(name).toContain(`color:${theme.palette.text.secondary};`);
      const figure = declarations(
        css,
        classOf(html, new RegExp(`<span class="MuiBox-root ${CLASS}">41.6K`))
      );
      expect(figure).toContain("font-size:19px;font-weight:700;");
      expect(figure).toContain("color:inherit;");
      const caption = declarations(
        css,
        classOf(
          html,
          new RegExp(`<span class="MuiBox-root ${CLASS}">runner-hours a day`)
        )
      );
      expect(caption).toContain("font-size:12px;");
      expect(caption).toContain(`color:${theme.palette.text.secondary};`);
      expect(caption).toContain("text-overflow:ellipsis;");
    }
  );

  test("no title, no tooltip", () => {
    expect(rendered(cell()).html).not.toContain("title=");
  });

  test.each(MODES)(
    "a unit set small beside its figure, and a figure of none muted (%s)",
    (mode) => {
      const theme = createTheme({ palette: { mode } });
      const unit = rendered(
        cell({ figure: { value: "1.2", unit: "h", none: false } }),
        mode
      );
      expect(words(unit.html)).toBe("Per day 1.2 h runner-hours a day");
      expect(
        declarations(
          unit.css,
          classOf(
            unit.html,
            new RegExp(`<span class="MuiBox-root ${CLASS}"> h<`)
          )
        )
      ).toContain(`font-size:12px;font-weight:400;`);
      const none = rendered(cell({ figure: { value: "0", none: true } }), mode);
      expect(
        declarations(
          none.css,
          classOf(
            none.html,
            new RegExp(`<span class="MuiBox-root ${CLASS}">0<`)
          )
        )
      ).toContain(`color:${theme.palette.text.disabled};`);
    }
  );

  test("a skeleton holds a figure's place while it is on its way; a dash stands for one that is not there", () => {
    const loading = rendered(cell({ figure: null, loading: true })).html;
    expect(words(loading)).toBe("Per day runner-hours a day");
    expect(loading.match(/class="MuiSkeleton-root/g)).toHaveLength(1);
    const missing = rendered(cell({ figure: null })).html;
    expect(words(missing)).toBe("Per day — runner-hours a day");
    expect(missing).toContain('<span aria-hidden="true">—</span>');
    expect(missing).not.toContain("MuiSkeleton-root");
  });

  test("a band's and a cell's places before they are known, with nothing to read out", () => {
    const band = rendered(<FigureBandPlaceholder cells={6} />).html;
    expect(band).toMatch(
      /^<div class="MuiBox-root css-[\w-]+" aria-hidden="true">/
    );
    expect(band).not.toContain('role="group"');
    expect(band.match(/class="MuiSkeleton-root/g)).toHaveLength(18);
    const one = rendered(<FigureCellPlaceholder />).html;
    expect(words(one)).toBe("");
    expect(one.match(/class="MuiSkeleton-root/g)).toHaveLength(3);
  });

  test.each(MODES)(
    "a chosen cell names itself in the accent; a name from the code is monospace (%s)",
    (mode) => {
      const theme = createTheme({ palette: { mode } });
      const active = rendered(<FigureName active>Unhealthy</FigureName>, mode);
      expect(
        declarations(
          active.css,
          classOf(
            active.html,
            new RegExp(`^<span class="MuiBox-root ${CLASS}"`)
          )
        )
      ).toContain(`color:${accentTextColor(theme)};`);
      const mono = rendered(<FigureCaption mono>test_add</FigureCaption>, mode);
      const own = declarations(
        mono.css,
        classOf(mono.html, new RegExp(`^<span class="MuiBox-root ${CLASS}"`))
      );
      expect(own).toContain("font-size:11px;");
      // Emotion drops the spaces after the stack's commas.
      expect(own).toContain(
        `font-family:${MONOSPACE_FONT_FAMILY.replace(/, /g, ",")};`
      );
    }
  );

  test("a cell that is a button leaves a column for what a click does", () => {
    const theme = createTheme();
    expect(figureCellSx(theme).gridTemplateColumns).toBe("auto minmax(0, 1fr)");
    expect(figureCellSx(theme, true).gridTemplateColumns).toBe(
      "auto minmax(0, 1fr) auto"
    );
  });

  test.each(MODES)(
    "the note under a band: at its right end, in body2 and the secondary color, set as the tests table's Updated is (%s)",
    (mode) => {
      const theme = createTheme({ palette: { mode } });
      const { html, css } = rendered(
        <FigureBandNote title="Whole days only">Last 28 days</FigureBandNote>,
        mode
      );
      expect(words(html)).toBe("Last 28 days");
      expect(html).toMatch(
        /<p class="MuiTypography-root MuiTypography-body2 [^"]*" title="Whole days only"/
      );
      const line = declarations(
        css,
        classOf(html, new RegExp(`^<div class="MuiBox-root ${CLASS}"`))
      );
      expect(line).toContain("justify-content:flex-end;min-height:26px;");
      const text = classOf(
        html,
        /<p class="MuiTypography-root MuiTypography-body2 (css-[\w-]+)/
      );
      expect(css).toContain(`color:${theme.palette.text.secondary};`);
      expect(declarations(css, text)).toContain("text-align:right;");
      // The same caption pieces as Updated on the tests table's line: the
      // line's class is that line's, and the words differ only in being
      // set right where Updated keeps to one line.
      const updated = rendered(
        <CaptionLine mb={1.5}>
          <Updated refreshedAt={null} />
        </CaptionLine>,
        mode
      );
      const updatedText = classOf(
        updated.html,
        /<p class="MuiTypography-root MuiTypography-body2 (css-[\w-]+)/
      );
      expect(declarations(css, text).replace("text-align:right;", "")).toBe(
        declarations(updated.css, updatedText).replace(
          "white-space:nowrap;",
          ""
        )
      );
      expect(
        declarations(
          updated.css,
          classOf(
            updated.html,
            new RegExp(`^<div class="MuiBox-root ${CLASS}"`)
          )
        )
      ).toBe(`${line}margin-bottom:12px;`);
      // No title, no tooltip's words on the note.
      expect(rendered(<FigureBandNote>x</FigureBandNote>).html).not.toContain(
        "title="
      );
    }
  );

  test("the tests page's band is drawn from the same pieces: one frame, one name, figure and caption", () => {
    const options = testOptionsFrom(CATALOG_VALUES);
    const views = rendered(
      <ViewBand
        views={options.views}
        activeIds={[]}
        clearableIds={[]}
        summary={undefined}
        figuresLoading={false}
        options={options}
        onChoose={() => {}}
        onClear={() => {}}
      />
    ).html;
    const facts = rendered(
      <FigureBand label="Page facts" cells={options.views.length}>
        {options.views.map((view) => (
          <FigureCell
            key={view.id}
            name={view.label}
            figure={null}
            loading={false}
            caption={view.figure?.caption ?? ""}
          />
        ))}
      </FigureBand>
    ).html;
    const frame = new RegExp(`^<div class="MuiBox-root ${CLASS}"`);
    expect(classOf(views, frame)).toBe(classOf(facts, frame));
    // A cell's name (one without status dots), a dash and a caption.
    const first = options.views[options.views.length - 1];
    for (const part of [
      new RegExp(
        `<span class="MuiBox-root ${CLASS}"><span class="MuiBox-root css-[\\w-]+">${first.label}<`
      ),
      new RegExp(
        `<span class="MuiBox-root ${CLASS}"><span aria-hidden="true">—`
      ),
      new RegExp(
        `<span class="MuiBox-root ${CLASS}">${first.figure!.caption}<`
      ),
    ]) {
      expect(classOf(views, part)).toBe(classOf(facts, part));
    }
    // And the same places held before the views arrive.
    expect(
      rendered(
        <ViewBand
          views={undefined}
          activeIds={[]}
          clearableIds={[]}
          summary={undefined}
          figuresLoading
          options={undefined}
          onChoose={() => {}}
          onClear={() => {}}
        />
      ).html
    ).toBe(rendered(<FigureBandPlaceholder cells={6} />).html);
  });
});
