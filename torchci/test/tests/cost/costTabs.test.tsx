// The cost page's sub-tabs (components/tests/cost/CostTabs.tsx): a link to
// each view without parameters (each opens on its own default split), the
// current one marked, in both themes, and places held until the repository
// is known.

import { createTheme, ThemeProvider } from "@mui/material/styles";
import CostTabs from "components/tests/cost/CostTabs";
import { renderToStaticMarkup } from "react-dom/server";

describe("sub-tabs", () => {
  test.each(["light", "dark"] as const)(
    "lead to Overview and Growth, the current one marked (%s)",
    (mode) => {
      const html = renderToStaticMarkup(
        <ThemeProvider theme={createTheme({ palette: { mode } })}>
          <CostTabs repo="pytorch/pytorch" current="growth" />
        </ThemeProvider>
      );
      const links = Array.from(
        html.matchAll(/<a\b([^>]*)>([^<]*)<\/a>/g),
        (m) => ({
          href: /href="([^"]*)"/.exec(m[1])?.[1],
          current: /aria-current="page"/.test(m[1]),
          words: m[2],
        })
      );
      expect(links).toEqual([
        {
          href: "/tests/pytorch/pytorch/cost",
          current: false,
          words: "Overview",
        },
        {
          href: "/tests/pytorch/pytorch/cost/growth",
          current: true,
          words: "Growth",
        },
      ]);
    }
  );

  test("hold their places until the repository is known", () => {
    const html = renderToStaticMarkup(
      <CostTabs repo={undefined} current="overview" />
    );
    expect(html).not.toContain("<a");
    expect(html).toContain("Overview");
    expect(html).toContain("Growth");
  });
});
