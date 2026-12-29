// The facts band under the cost page's row
// (components/tests/cost/PageFacts), rendered on the server: its cells in
// order over the last 28 whole days of the root trend, each a name, a figure
// and a caption, a note under the band with that window and the signals'
// that says A/B moves neither, the places held while the answers load, $
// with a stub pricer and the FAKE weekly rates, and the PR signals of the
// 7-day answer.

import { createTheme, ThemeProvider } from "@mui/material/styles";
import PageFacts, {
  type PageFactsProps,
} from "components/tests/cost/PageFacts";
import {
  addDays,
  type Day,
  type PieceRate,
  type Pricer,
  type RateDayKind,
} from "lib/api/tests/cost/contracts";
import type { CostTrend, RunnerHours } from "lib/api/tests/cost/types";
import { amount } from "lib/tests/cost/drill";
import { hoursLabel } from "lib/tests/cost/query";
import { makePricer, parseRatesFiles } from "lib/tests/cost/ratePeriods";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { renderToStaticMarkup } from "react-dom/server";

const LF = "lf-l-x86iavx512-16-128";
// Oct 15 – Nov 19, Nov 19 still filling: 30K h a day on LF (2K of them on
// pushes to main) and 1.5K h on a label no rates file prices (none on
// pushes to main), 100 pushes a day; the owner cells 30 h of inductor to
// 10 h unattributed a day.
const DAYS = Array.from({ length: 36 }, (_, i) => addDays("2026-10-15", i));
function trendOf(
  first = 0,
  unpriced: { hours: number; main: number } = { hours: 1_500, main: 0 }
): CostTrend {
  const days = DAYS.slice(first);
  return {
    repo: "pytorch/pytorch",
    rollup: "day",
    workflows: [],
    attribution: "occupancy",
    start: DAYS[0],
    end: "2026-11-20",
    periods: DAYS,
    owners: ["inductor", "unattributed:no_test_reports"],
    labels: [LF, "zz-unpriced"],
    cells: days.flatMap(
      (d) =>
        [
          [DAYS.indexOf(d), 0, 0, 30, 0, 0],
          [DAYS.indexOf(d), 1, 0, 10, 0, 0],
        ] as CostTrend["cells"]
    ),
    daily: {
      start: "2026-01-01",
      days,
      filling: ["2026-11-19"],
      pushes: days.map(() => 100),
      active_prs: days.map(() => 0),
      pr_unclassified: [],
      cells: days.flatMap(
        (_, i) =>
          [
            [i, 0, 30_000, 2_000, 0],
            [i, 1, unpriced.hours, unpriced.main, 0],
          ] as CostTrend["daily"]["cells"]
      ),
    },
    query_duration_ms: 1,
  };
}

const runnerHours = {
  window: "7d",
  end: "2026-11-20T00:00:00.000Z",
  time_to_signal: [
    {
      value: "pr_update",
      label: "PR update signals",
      description: "",
      workflow: "pull",
      runs: 300,
      p50_seconds: 4320,
      p90_seconds: 7200,
    },
    {
      value: "pr_merge",
      label: "PR merge signals",
      description: "",
      workflow: "trunk",
      runs: 0,
      p50_seconds: null,
      p90_seconds: null,
    },
  ],
} as unknown as RunnerHours;

// $2/h on LF, nothing on other labels; days in gap have no rates.
function stubPricer(gap?: [Day, Day]): Pricer {
  const kind = (day: Day): RateDayKind =>
    gap && day >= gap[0] && day <= gap[1] ? "gap" : "final";
  const rate = (label: string, day: Day) =>
    kind(day) === "gap" || label !== LF ? null : 2;
  return {
    set: {
      file: "stub.json",
      metaFile: null,
      basis: null,
      generatedAt: null,
      legacy: false,
      periods: [],
    },
    rate,
    piece: (): PieceRate => ({
      rate: 2,
      priced: 1,
      exact: true,
    }),
    dayKind: kind,
    segments: () => [],
    coverageLine: () => null,
  };
}

function render(
  props: Partial<PageFactsProps>,
  mode: "light" | "dark" = "light"
) {
  return renderToStaticMarkup(
    <ThemeProvider theme={createTheme({ palette: { mode } })}>
      <PageFacts
        trend={trendOf()}
        loading={false}
        unit="hours"
        pricer={null}
        runnerHours={runnerHours}
        {...props}
      />
    </ThemeProvider>
  );
}

const STYLE = /<style\b[^>]*>([\s\S]*?)<\/style>/g;
const css = (markup: string) =>
  Array.from(markup.matchAll(STYLE), (m) => m[1]).join("\n");

function words(markup: string): string {
  return markup
    .replace(/<style\b[^>]*>[\s\S]*?<\/style>/g, "")
    .replace(/<[^>]+>/g, " ")
    .replace(/&quot;/g, '"')
    .replace(/&#x27;/g, "'")
    .replace(/&amp;/g, "&")
    .replace(/\s+/g, " ")
    .trim();
}
// The note's words: the paragraph under the band.
function note(markup: string): string {
  const m = markup.match(/<p class="MuiTypography-root[^>]*>([\s\S]*?)<\/p>/);
  return m === null ? "" : words(`<x>${m[1]}</x>`);
}
// The band's cells, each its words, or "(placeholder)" for a cell held
// for a signal: the band's child divs, found by their depth.
function cells(markup: string): string[] {
  const band = markup
    .replace(STYLE, "")
    .split('role="group" aria-label="Page facts">')[1];
  const found: string[] = [];
  let depth = 0;
  let start = 0;
  for (const m of band.matchAll(/<(\/?)div\b[^>]*>/g)) {
    if (m[1] === "") {
      if (depth === 0) start = m.index!;
      depth += 1;
    } else if (depth === 0) {
      break;
    } else {
      depth -= 1;
      if (depth === 0) found.push(band.slice(start, m.index! + m[0].length));
    }
  }
  return found.map((cell) =>
    words(cell) === "" && cell.includes("MuiSkeleton-root")
      ? "(placeholder)"
      : words(cell)
  );
}
// Every title attribute, unescaped.
function titles(markup: string): string[] {
  return [...markup.matchAll(/title="([^"]*)"/g)].map((m) =>
    m[1]
      .replace(/&#x27;/g, "'")
      .replace(/&lt;/g, "<")
      .replace(/&gt;/g, ">")
      .replace(/&amp;/g, "&")
  );
}

const PER_DAY = 31_500;
const WINDOW = "Last 28 days";

describe("page facts band", () => {
  test("the cells in order over the last 28 days, then the PR signals, each a name, a figure and a caption", () => {
    for (const mode of ["light", "dark"] as const) {
      const html = render({}, mode);
      expect(cells(html)).toEqual([
        `Annualized ${hoursLabel(PER_DAY * 365)} runner-hours a year`,
        `Per day ${hoursLabel(PER_DAY)} runner-hours a day`,
        // A commit's runner-hours to a tenth (amount), the unit captioned.
        `Per commit ${amount("hours", 20).replace(
          / h$/,
          ""
        )} runner-hours a commit`,
        "Attributed to owners 75% of runner-hours",
        // A duration's unit set small beside its number, as the tests
        // page's band sets one; no runs, a dash, said in the caption.
        "PR update signals 1.2 h median pull run",
        "PR merge signals — no runs",
      ]);
      expect(note(html)).toBe(
        `${WINDOW} · signals last 7 days · A/B picks don't apply`
      );
      // One band of six across at full width, named for assistive
      // technology; the workflow scope is the row's, not a cell.
      expect(html).toMatch(/role="group" aria-label="Page facts"/);
      expect(css(html)).toContain(
        "grid-template-columns:repeat(6, minmax(0, 1fr));"
      );
      expect(words(html)).not.toMatch(/Across|workflows/);
    }
    expect(hoursLabel(PER_DAY * 365)).toBe("11.5M");
    expect(amount("hours", 20)).toBe("20 h");
  });

  test("the note: the figures' window and the signals', A/B picks don't apply, kept whole when it wraps", () => {
    const html = render({});
    expect(note(html)).toBe(
      `${WINDOW} · signals last 7 days · A/B picks don't apply`
    );
    // Under the band at its right end, in the type of the tests page's
    // "Updated": body2 in the secondary color; each part one unbroken run.
    expect(html).toMatch(
      /<p class="MuiTypography-root MuiTypography-body2 [^"]*" title="Whole days only; the A\/B picks below don&#x27;t change these"/
    );
    expect(html).toContain(
      `<span class="MuiBox-root css-epvm6">${WINDOW}</span> · <span class="MuiBox-root css-epvm6">signals last 7 days · A/B picks don&#x27;t apply</span>`
    );
    expect(css(html)).toMatch(/\.css-epvm6\{white-space:nowrap;\}/);
    const line = css(html).match(
      /\{display:-webkit-box;[^}]*justify-content:flex-end;min-height:26px;\}/
    );
    expect(line?.[0]).toContain("align-items:flex-end;");
    // A 1-day signals window is "day", not "1 days".
    const oneDay = render({
      runnerHours: { ...runnerHours, window: "1d" } as RunnerHours,
    });
    expect(note(oneDay)).toBe(
      `${WINDOW} · signals last day · A/B picks don't apply`
    );
    expect(titles(oneDay)).toContain(
      "Last day, Nov 19\nMedian pull run time on pushes to main, queue included\np90 2.0 h · 300 runs"
    );
    expect(titles(oneDay).join("\n")).not.toContain("1 days");
    // Without the signals, the window alone.
    expect(note(render({ runnerHours: undefined }))).toBe(
      `${WINDOW} · A/B picks don't apply`
    );
  });

  test("each cell's title says how it is counted, in at most three lines", () => {
    const html = render({});
    const t = titles(html);
    // The band has no title of its own: the note says the window.
    expect(html).not.toMatch(/aria-label="Page facts" title=/);
    expect(t).toContain(
      `Per day × 365; ${hoursLabel((PER_DAY * 365) / 12)} runner-hours a month`
    );
    expect(t).toContain(
      "Daily mean of Oct 22 – Nov 18 (28 days), weekends included"
    );
    expect(t).toContain("Runner-hours of pushes to main ÷ 2,800 pushes");
    expect(t).toContain(
      "Share of runner-hours in test files with an owner in today's owners list"
    );
    for (const title of t)
      expect(title.split("\n").length).toBeLessThanOrEqual(3);
    // The PR signals say their own 7 days.
    expect(t).toContain(
      "Last 7 days, Nov 13–19\nMedian pull run time on pushes to main, queue included\np90 2.0 h · 300 runs"
    );
    expect(t).toContain(
      "Last 7 days, Nov 13–19\nMedian trunk run time on pushes to main, queue included"
    );
  });

  test("fewer days while the data holds fewer", () => {
    const late = render({ trend: trendOf(14) });
    expect(note(late)).toBe(
      "Last 21 days · signals last 7 days · A/B picks don't apply"
    );
    expect(titles(late)).toContain(
      "Daily mean of Oct 29 – Nov 18 (21 days), weekends included"
    );
    expect(cells(late)[1]).toBe(
      `Per day ${hoursLabel(PER_DAY)} runner-hours a day`
    );
  });

  test("the places held while the answers load, so the band does not move; dashes once they fail", () => {
    // The trend on its way: each fact's name and caption, a skeleton for
    // its figure, and none of the titles that need its days; the 7-day
    // answer on its way: its two signals' cells held whole; the note's
    // place held.
    const loading = render({
      trend: undefined,
      loading: true,
      runnerHours: undefined,
      signalsLoading: true,
    });
    expect(cells(loading)).toEqual([
      "Annualized runner-hours a year",
      "Per day runner-hours a day",
      "Per commit runner-hours a commit",
      "Attributed to owners of runner-hours",
      "(placeholder)",
      "(placeholder)",
    ]);
    expect(
      loading.replace(STYLE, "").match(/class="MuiSkeleton-root/g)
    ).toHaveLength(4 + 2 * 3 + 1);
    expect(css(loading)).toContain(
      "grid-template-columns:repeat(6, minmax(0, 1fr));"
    );
    expect(titles(loading)).toEqual([
      "Share of runner-hours in test files with an owner in today's owners list",
    ]);
    // The note's place is held at about its width on the defaults.
    expect(note(loading)).toBe("");
    const held =
      /<p class="MuiTypography-root[^>]*><span class="MuiSkeleton-root[^"]*\b(css-[\w-]+)"/.exec(
        loading.replace(STYLE, "")
      )?.[1];
    expect(held).toBeDefined();
    expect(css(loading)).toMatch(
      new RegExp(`\\.${held}\\{[^}]*width:45\\.5ch;`)
    );
    // The trend failed and the 7-day answer too: a dash for each fact, and
    // no signals to hold places for.
    const failed = render({
      trend: undefined,
      loading: false,
      runnerHours: undefined,
      signalsLoading: false,
    });
    expect(cells(failed)).toEqual([
      "Annualized — runner-hours a year",
      "Per day — runner-hours a day",
      "Per commit — runner-hours a commit",
      "Attributed to owners — of runner-hours",
    ]);
    expect(failed).not.toContain("MuiSkeleton-root");
    // The signals arrive after the facts: the facts are read meanwhile.
    expect(
      cells(render({ runnerHours: undefined, signalsLoading: true }))
    ).toEqual([
      `Annualized ${hoursLabel(PER_DAY * 365)} runner-hours a year`,
      `Per day ${hoursLabel(PER_DAY)} runner-hours a day`,
      `Per commit 20 runner-hours a commit`,
      "Attributed to owners 75% of runner-hours",
      "(placeholder)",
      "(placeholder)",
    ]);
  });

  test("days without data: a dash, and the caption says why", () => {
    const empty = trendOf(36);
    expect(cells(render({ trend: empty })).slice(0, 3)).toEqual([
      "Annualized — no data",
      "Per day — no data",
      "Per commit — no data",
    ]);
  });

  test("$ with a stub pricer: each figure in $, ≈ and priced days for a gap, no rates for none", () => {
    const full = render({ unit: "usd", pricer: stubPricer() });
    expect(cells(full).slice(0, 4)).toEqual([
      `Annualized ${amount("usd", 60_000 * 365)} a year`,
      `Per day ${amount("usd", 60_000)} a day`,
      `Per commit ${amount("usd", 40)} a commit`,
      "Attributed to owners 75% of runner-hours",
    ]);
    // 1.5K of 31.5K hours a day have no rate; none of the pushes' hours.
    expect(titles(full)).toContain(
      `Per day × 365; ${amount(
        "usd",
        (60_000 * 365) / 12
      )} a month\n5% of hours unpriced ($0)`
    );
    expect(titles(full)).toContain(
      "Daily mean of Oct 22 – Nov 18 (28 days), weekends included\n5% of hours unpriced ($0)"
    );
    expect(titles(full)).toContain("$ of pushes to main ÷ 2,800 pushes");
    // No rates from Nov 16: Oct 22 – Nov 15 priced, 25 of 28 days.
    const gap = render({
      unit: "usd",
      pricer: stubPricer(["2026-11-16", "2026-11-30"]),
    });
    expect(cells(gap).slice(0, 3)).toEqual([
      `Annualized ≈${amount("usd", 60_000 * 365)} a year`,
      `Per day ≈${amount("usd", 60_000)} a day`,
      `Per commit ≈${amount("usd", 40)} a commit`,
    ]);
    expect(titles(gap)).toContain(
      `Per day × 365; ≈${amount(
        "usd",
        (60_000 * 365) / 12
      )} a month\n25 of 28 days priced\n5% of priced days' hours unpriced ($0)`
    );
    const none = render({
      unit: "usd",
      pricer: stubPricer(["2026-10-01", "2026-11-30"]),
    });
    expect(cells(none).slice(0, 4)).toEqual([
      "Annualized — no rates",
      "Per day — no rates",
      "Per commit — no rates",
      "Attributed to owners 75% of runner-hours",
    ]);
  });

  test("$: hours without a rate said from 0.5% of the window's, per commit by the pushes' hours", () => {
    const say = (unpriced: { hours: number; main: number }) =>
      titles(
        render({
          trend: trendOf(0, unpriced),
          unit: "usd",
          pricer: stubPricer(),
        })
      ).join("\n");
    // 150 of 30,150 h: under 0.5%, unsaid.
    expect(say({ hours: 150, main: 0 })).not.toContain("unpriced");
    // 200 of 30,200 h: said, under 1%.
    expect(say({ hours: 200, main: 0 })).toContain(
      "<1% of hours unpriced ($0)"
    );
    // 500 of the pushes' 2,500 h: per commit's own share.
    const t = say({ hours: 500, main: 500 });
    expect(t).toContain(
      "$ of pushes to main ÷ 2,800 pushes\n20% of hours unpriced ($0)"
    );
    expect(t).toContain("weekends included\n2% of hours unpriced ($0)");
    // Hours price nothing.
    expect(
      titles(render({ trend: trendOf(0, { hours: 500, main: 500 }) })).join(
        "\n"
      )
    ).not.toContain("unpriced");
  });

  test("$ with the FAKE weekly rates: the days after its last week are unpriced (≈, 25 of 28 days priced)", () => {
    const file = (name: string) => ({
      name,
      text: readFileSync(join(__dirname, name), "utf8"),
    });
    const pricer = makePricer(
      parseRatesFiles([
        file("rates_FAKE_weekly.json"),
        file("rates_FAKE_weekly.meta.json"),
      ])
    );
    const html = render({ unit: "usd", pricer });
    expect(cells(html).slice(0, 3).join(" | ")).toMatch(
      /^Annualized ≈\$[\d.]+[KM] a year \| Per day ≈\$[\d.]+K a day \| Per commit ≈\$[\d.]+ a commit$/
    );
    // Oct 22 – Nov 15 priced; Nov 16–18, after the file, are not.
    expect(
      titles(html).some((t) =>
        t.includes("25 of 28 days priced · Provisional: rates from Nov 9–13")
      )
    ).toBe(true);
    expect(titles(html).join("\n")).not.toMatch(/priced with|last period/);
    for (const t of titles(html)) {
      expect(t.split("\n").length).toBeLessThanOrEqual(3);
    }
  });
});
