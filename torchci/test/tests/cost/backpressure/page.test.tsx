// The backpressure page's body (components/tests/cost/backpressure/
// BackpressureBody), rendered on the server in both themes from the golden
// fixture (./fixture.ts) on two runner labels the capacity map puts in
// elastic CPU and elastic GPU: the hub's row with Cost lit and the
// experimental chip, the facts line with the hours' split, the views
// (Alerts, Noise, Buckets, Baseline) with the detector's dates beside
// them, the alert history's counts, the splits compared (with both must
// agree), the folds (the
// rules' formula lines in the settings), the series with its What-if key,
// what-if chips, series override and Issue previews, the Noise view, a
// machine view waiting for the machines list, and the Issue preview drawer
// (IssueDrawer) on its own. The page itself, asking for the trend, is in
// pageTrend.test.tsx; the session state kept per split, in
// bodySplit.test.tsx.

import { createTheme, ThemeProvider } from "@mui/material/styles";
import BackpressureBody, {
  type BackpressureBodyProps,
  NO_COMPARE,
} from "components/tests/cost/backpressure/BackpressureBody";
import IssueDrawer from "components/tests/cost/backpressure/IssueDrawer";
import { capacityOf } from "lib/tests/cost/backpressure/capacity";
import { prepare } from "lib/tests/cost/backpressure/data";
import { DEFAULT_PARAMS, run } from "lib/tests/cost/backpressure/engine";
import type { PreviewTab } from "lib/tests/cost/backpressure/preview";
import {
  type BpQuery,
  DEFAULT_BP_QUERY,
} from "lib/tests/cost/backpressure/urlState";
import { renderToStaticMarkup } from "react-dom/server";
import { FETCHED_AT, goldenTrend, shareTrend } from "./fixture";

const CPU = "mt-l-x86iavx512-16-128";
const GPU = "mt-l-x86aavx2-11-41-l4";
const MODES = ["light", "dark"] as const;
const STYLE = /<style\b[^>]*>[\s\S]*?<\/style>/g;

// Inline tags join their words; the rest part them.
const wordsOf = (html: string) =>
  html
    .replace(/<\/?(span|b|code)\b[^>]*>/g, "")
    .replace(/<[^>]+>/g, " ")
    .replace(/&amp;/g, "&")
    .replace(/&gt;/g, ">")
    .replace(/&lt;/g, "<")
    .replace(/&#x27;/g, "'")
    .replace(/\s+/g, " ")
    .trim();

function rendered(
  query: Partial<BpQuery> = {},
  mode: "light" | "dark" = "light",
  props: Partial<BackpressureBodyProps> = {}
) {
  const markup = renderToStaticMarkup(
    <ThemeProvider theme={createTheme({ palette: { mode } })}>
      <BackpressureBody
        repo="pytorch/pytorch"
        trend={goldenTrend([CPU, GPU])}
        trendLoading={false}
        trendError={undefined}
        onRetryTrend={() => {}}
        machines={{ status: "idle", input: null, retry: () => {} }}
        compare={NO_COMPARE}
        query={{ ...DEFAULT_BP_QUERY, ...query }}
        onChange={() => {}}
        {...props}
      />
    </ThemeProvider>
  );
  const html = markup.replace(STYLE, "");
  return { html, words: wordsOf(html) };
}

describe("BackpressureBody", () => {
  // Provisional days are read off the clock: the fixture's fetch time.
  beforeAll(() => jest.spyOn(Date, "now").mockReturnValue(FETCHED_AT));
  afterAll(() => jest.restoreAllMocks());

  test("the fixture's labels are elastic CPU and elastic GPU", () => {
    expect([capacityOf(CPU).bucket, capacityOf(GPU).bucket]).toEqual([
      "elastic_cpu",
      "elastic_gpu",
    ]);
  });

  test.each(MODES)("renders the default replay in %s mode", (mode) => {
    const { html, words } = rendered({}, mode);
    expect(words).toMatch(/Backpressure ?Experimental · simulation/);
    expect(html).toMatch(/aria-current="page"[^>]*>[\s\S]*?Cost/);
    expect(words).toContain(
      "Data Oct 29 – Dec 4 · Dec 5 filling, excluded · provisional from Dec 3 · Simulation: nothing is posted."
    );
    // The views, then the detector's dates on the same row; the rules'
    // formula lines wait in the settings.
    expect(words).toContain(
      "Alerts Noise Buckets Baseline Baseline Nov 9 – 15, 2026 · Evaluate Nov 16 – Dec 4 · UTC"
    );
    expect(words).not.toContain("↺ Defaults");
    expect(words).not.toContain("pooled h/commit > B + max");
    // The fleet's counts once, on the alert history's band.
    expect(words).toContain(
      "3 sustained · 2 surge Issues · 50 series · Nov 16 – Dec 4"
    );
    expect(words).not.toContain("eligible series");
    // Folded: the band and its chips, no strip; the settings a rail.
    expect(html).not.toContain('aria-label="Legend"');
    expect(words).toContain("functorch · elastic GPU");
    expect(html).toContain('aria-label="Show detector settings"');
    // The series card: pickers, the sentence, Try it, the chart and its
    // events.
    expect(words).toContain("Owner functorch Capacity elastic GPU");
    expect(words).toContain(
      "▬ Sustained B = 1.10 h (Nov 9 – 15) · A = 25% × B = 0.27 h (floor 0.25) · opens when the 5-day pooled value > 1.37 · closes below 1.32"
    );
    expect(words).toContain("Break down by None Machine Runner label");
    expect(html).toContain('aria-label="Chart legend"');
    expect(html).toContain('aria-label="Sustained rule chart');
    expect(words).toContain("opened Nov 25");
    expect(words).toContain(
      "5-day pooled on Nov 25: 264 h ÷ 191 pushes = 1.38"
    );
    // The opening explained first, then Try it.
    expect(words).toMatch(
      /Wed Nov 25 ▲ Sustained Issue opened 5-day 1\.38 > 1\.37 Preview Issue ▶ Try it/
    );
    // The views above the content they switch, Alerts pressed; the What-if
    // key on the series.
    expect(html).toMatch(
      /<nav[^>]*aria-label="Simulator views"[\s\S]*?aria-pressed="true"[^>]*>Alerts</
    );
    expect(html).toMatch(/aria-haspopup="dialog"[^>]*>What-if</);
    expect(words).not.toContain("Fires twice a week");
    expect(words).not.toMatch(/NaN|undefined/);
  });

  test.each(MODES)(
    "the hours' split: occupancy pressed by default, named over the chart, in %s mode",
    (mode) => {
      const { html, words } = rendered({}, mode);
      expect(words).toContain(
        "Simulation: nothing is posted. Hours split Occupancy Test-time share"
      );
      expect(html).toMatch(
        /role="group" aria-label="Hours split"[\s\S]*?aria-pressed="true"[^>]*>Occupancy</
      );
      expect(html).toMatch(/aria-pressed="false"[^>]*>Test-time share</);
      expect(words).toContain(
        "push:main runner-hours per commit · split by occupancy"
      );
      expect(words).not.toContain("h/commit: push:main");
      expect(html).toContain(
        "Occupancy: each moment of a job&#x27;s runner time is divided among the test files running then (today&#x27;s split)."
      );
      expect(html).toContain(
        "Test-time share: each job&#x27;s runner time is divided among its test files by their share of the job&#x27;s test time. It is not raw test time, and it does not depend on the order tests run in."
      );
      expect(html).toContain(
        "Both add up to the same runner-hours per job and runner label."
      );
      expect(words).not.toMatch(/Test time\b/);
    }
  );

  test("the test-time share, asked for, is pressed and named over the chart", () => {
    const { html, words } = rendered({ split: "test_ratio" }, "light", {
      trend: shareTrend([CPU, GPU]),
    });
    expect(html).toMatch(/aria-pressed="true"[^>]*>Test-time share</);
    expect(html).toMatch(/aria-pressed="false"[^>]*>Occupancy</);
    expect(words).toContain(
      "push:main runner-hours per commit · split by test-time share"
    );
  });

  test.each(MODES)(
    "the splits compared: folded by default, it asks for nothing, in %s mode",
    (mode) => {
      const { html, words } = rendered({}, mode);
      expect(words).toContain(
        "▸Compare splits Occupancy vs test-time share · open to load"
      );
      expect(html).toMatch(
        /aria-expanded="false"[^>]*>[\s\S]{0,200}Compare splits/
      );
      expect(html).not.toContain('aria-label="Issues by hours split"');
    }
  );

  test.each(MODES)(
    "the splits compared, open: counts per split, then a row per series with an Issue under either, in %s mode",
    (mode) => {
      const { html, words } = rendered({ compare: true }, mode, {
        compare: { ...NO_COMPARE, trend: shareTrend([CPU, GPU]) },
      });
      expect(words).toContain(
        "▾Compare splits Occupancy vs test-time share · same settings · Nov 16 – Dec 4"
      );
      expect(words).toContain(
        "Occupancy: 3 sustained · 2 surge Issues · 50 series Test-time share: 2 sustained · 2 surge Issues · 50 series " +
          "Both must agree: 2 sustained · 2 surge Issues · 50 series (occupancy's tracked owners)"
      );
      // The splits track different series, and both must agree reads
      // differently from the test-time share alone.
      expect(words).toContain(
        "Both must agree uses occupancy's tracked owners and long tail, so it can differ from test-time share alone when the long tail differs."
      );
      // The alert history counts the shown split the same way.
      expect(words).toContain(
        "3 sustained · 2 surge Issues · 50 series · Nov 16 – Dec 4"
      );
      expect(words).toContain(
        "≠ marks the 3 of 5 series whose Issues differ (listed first)."
      );
      expect(html).toContain('aria-label="Issues by hours split"');
      expect(words).toContain(
        "Series Occupancy shown Test-time share Both must agree"
      );
      expect(html).toContain(
        'aria-label="Opens only when occupancy and test-time share are both over their own lines on the same check. Shown numbers are occupancy. Growth that only occupancy shows (for example setup time) never opens under this rule."'
      );
      // Where occupancy opens and both must agree does not: why, on the
      // first check.
      expect(words).toContain(
        "≠ clustered long tail · elastic CPU Surge Nov 17 → Sustained Nov 19, closed Nov 24 Surge Nov 19 Surge Nov 17 → Sustained Nov 19, closed Nov 24 " +
          "≠ meta tensors · elastic CPU not tracked Sustained Nov 17 not tracked " +
          "≠ functorch · elastic GPU Sustained Nov 25 — Not opened: test-time share 1.17 vs its line 1.37 (Nov 25) " +
          "inductor · elastic GPU Surge Nov 18 Surge Nov 18 Surge Nov 18 " +
          "nn · elastic GPU Sustained Nov 28 Sustained Nov 28 Sustained Nov 28"
      );
      // Each name shows its series; the one shown is marked.
      expect(html).toContain('aria-label="Show meta tensors · elastic CPU"');
      expect(html).toMatch(/<tr class="differs selected">/);
      expect(words).toContain(
        "Series tracked under only one split are marked “not tracked” under the other (the cutoff applies to each split's own hours): 2 under occupancy only, 2 under test-time share only."
      );
      expect(words).not.toMatch(/NaN|undefined/);
    }
  );

  test("the splits compared on the test-time share: the same rows, the other split shown", () => {
    const { words } = rendered(
      { compare: true, split: "test_ratio" },
      "light",
      {
        trend: shareTrend([CPU, GPU]),
        compare: { ...NO_COMPARE, trend: goldenTrend([CPU, GPU]) },
      }
    );
    expect(words).toContain("Series Occupancy Test-time share shown");
    expect(words).toContain(
      "≠ meta tensors · elastic CPU not tracked Sustained Nov 17"
    );
    expect(words).toContain(
      "2 sustained · 2 surge Issues · 50 series · Nov 16 – Dec 4"
    );
  });

  test("the splits compared: loading, an error with its retry, an answer of the wrong split", () => {
    const loading = rendered({ compare: true }, "light", {
      compare: { ...NO_COMPARE, loading: true },
    }).words;
    expect(loading).toContain(
      "▾Compare splits Occupancy vs test-time share · same settings · Nov 16 – Dec 4 Loading…"
    );
    const failed = rendered({ compare: true }, "light", {
      compare: { ...NO_COMPARE, error: new Error("boom") },
    }).words;
    expect(failed).toContain(
      "Could not load the test-time share trend: boom Retry"
    );
    // An occupancy answer is never compared with occupancy.
    const same = rendered({ compare: true }, "light", {
      compare: { ...NO_COMPARE, trend: goldenTrend([CPU, GPU]) },
    }).words;
    expect(same).not.toContain("Test-time share: ");
    expect(same).toContain(
      "▾Compare splits Occupancy vs test-time share · same settings · Nov 16 – Dec 4 Loading…"
    );
  });

  test.each(MODES)("renders the surge card in %s mode", (mode) => {
    const { html, words } = rendered(
      { rule: "surge", series: "inductor|elastic_gpu" },
      mode
    );
    expect(words).toContain(
      "◆ Surge fires when the last 2 weekdays (UTC), pooled, exceed the 7-day reference by more than 1.47 h"
    );
    expect(words).toContain(
      "Surge Issue open since Nov 18 · no automatic close"
    );
    expect(html).toContain('aria-label="Surge rule chart');
    expect(words).toContain("Last 2 UTC weekdays, pooled");
    expect(words).toContain("room before it fires");
    expect(words).toMatch(
      /Nov 18: last 2 weekdays [\d.]+ vs [\d.]+ \(\+1\.54 > 1\.47\)/
    );
    expect(words).toContain(
      "Repeated breaches add no new Issue while one is open; a sustained Issue can replace it."
    );
    expect(words).not.toMatch(/NaN|undefined/);
  });

  test("a what-if is a chip with its Undo, its events tagged", () => {
    const { words } = rendered({
      series: "core_tests|elastic_cpu",
      params: { ...DEFAULT_BP_QUERY.params, hz: 4 },
      injections: [
        {
          grain: "capacity",
          group: "elastic_cpu",
          owner: "core_tests",
          kind: "ramp",
          pct: 0.3,
          start: "2026-11-24",
          rampDays: 28,
        },
      ],
    });
    expect(words).toMatch(/What-if: \+30% ramp over 28 days from Nov 24 ?×/);
    expect(words).toContain("What-if · 1");
    expect(words).toContain("last observed Dec 4");
    expect(words).toContain(
      "Days after Dec 4 are synthetic: each repeats the latest observed day on the same weekday."
    );
    expect(words).toMatch(
      /▲ Sustained Issue opened 5-day [\d.]+ > 14\.98 what-if ?synthetic/
    );
  });

  test("an approved growth is a chip; the Issue closes as approved", () => {
    const { words } = rendered({
      approvals: [
        { day: "2026-11-27", group: "elastic_gpu", owner: "functorch" },
      ],
    });
    expect(words).toMatch(/What-if: approved growth on Nov 27 ?×/);
    expect(words).toMatch(
      /Sat Nov 28 ▼ Sustained Issue closed approved baseline change what-if/
    );
    expect(words).toMatch(/Sat Nov 28 Baseline approved B [\d.]+ what-if/);
  });

  test("an owner under the cutoff has no Issue preview", () => {
    const { words } = rendered({
      rule: "surge",
      series: "meta tensors|elastic_cpu",
      individuals: true,
    });
    expect(words).toContain("◇ Would open if tracked");
    expect(words).not.toContain("Preview Issue");
  });

  test.each(MODES)("renders the buckets view in %s mode", (mode) => {
    const { html, words } = rendered({ tab: "buckets", tree: "label" }, mode);
    expect(html).toMatch(/aria-pressed="true"[^>]*>Buckets</);
    expect(words).toContain("push:main h/commit · Nov 9 – 15");
    expect(words).toMatch(/elastic CPU ?[\d.]+ h\/commit/);
    expect(words).toMatch(/Unattributed ?[\d.]+% of elastic GPU/);
    expect(words).toMatch(/Unmapped labels ?0/);
    expect(words).toContain("Capacity → Label → Owner");
    // Buckets open on their labels; a label says where its bucket came from.
    expect(words).toContain(CPU);
    expect(words).toMatch(/OSDC runner: /);
    expect(html).not.toContain('aria-label="Sustained rule chart');
    expect(words).not.toContain("Track by");
    expect(words).not.toMatch(/NaN|undefined/);
  });

  test("the buckets' machine tree waits for the machines list", () => {
    const { words } = rendered({ tab: "buckets" }, "light", {
      machines: { status: "loading", input: null, retry: () => {} },
    });
    expect(words).toContain("Loading machines…");
    expect(words).toMatch(/elastic GPU ?[\d.]+ h\/commit/);
  });

  test.each(MODES)("renders the baseline freeze preview in %s mode", (mode) => {
    const { html, words } = rendered({ tab: "baseline" }, mode);
    expect(html).toContain('aria-label="Baseline freeze preview"');
    expect(words).toContain(
      "Freezes would be stored per owner × capacity; nothing is saved here."
    );
    expect(words).toContain("elastic CPU elastic GPU");
    expect(words).toContain(
      "Owner B Allowed rise Opens above Rise set by B Allowed rise Opens above Rise set by"
    );
    // functorch's elastic GPU line as the replay draws it.
    expect(words).toMatch(/functorch [\s\S]*?1\.10 0\.27 1\.37 25% × B/);
    expect(words).toMatch(/clustered long tail · \d+ owners/);
    expect(words).not.toContain("Export");
    expect(words).not.toMatch(/NaN|undefined/);
  });

  test("a runner-label breakdown stacks the series' parts", () => {
    const { html, words } = rendered({ breakdown: "runner" });
    expect(html).toContain('aria-label="Breakdown"');
    expect(words).toContain(
      "Parts share the same push denominator, so they add up to the 5-day pooled line."
    );
  });

  test.each(MODES)("renders the folds open in %s mode", (mode) => {
    const { html, words } = rendered(
      {
        settings: true,
        history: true,
        individuals: true,
        params: { ...DEFAULT_BP_QUERY.params, k: 2, n: 3 },
      },
      mode
    );
    expect(html).toContain('aria-label="Detector settings"');
    expect(words).toContain("‹ Hide");
    expect(html).toContain(">optional</span>");
    expect(html).toContain('aria-label="Legend"');
    expect(html).toContain("<svg");
    expect(words).toContain("Would breach if tracked individually");
    expect(words).toMatch(/\d+ shown of \d+/);
    expect(words).toContain("on 2 of 3 checks");
    expect(words).toContain("↺ Defaults");
    // The reset leaves the page's hours split alone.
    expect(html).toMatch(
      /aria-label="Reset the settings, tracked groups, what-ifs and series overrides to the defaults; keeps the hours split"[^>]*>↺ Defaults</
    );
    expect(words).toContain("Minimum opens");
    // The rules' formula lines, the baseline presets and repeat activity
    // live in the settings.
    expect(words).toContain(
      "5-day pooled h/commit > B + max(25% × B, 0.50 h CPU · 0.25 h GPU)"
    );
    expect(words).toContain("Latest 4-week baseline · Dec 9");
    expect(words).toContain("Repeat activity");
    expect(words).not.toMatch(/NaN|undefined/);
  });

  test("a machine view waits for the machines list; the capacity views don't", () => {
    const { words } = rendered({ grain: "machine" }, "light", {
      machines: { status: "loading", input: null, retry: () => {} },
    });
    expect(words).toContain("Loading machines…");
    expect(words).not.toContain("eligible series");
  });

  test("an unattributed owner's series is shown, never alerted", () => {
    const { words } = rendered({
      series: "unattributed:no_test_reports|elastic_cpu",
    });
    expect(words).toContain("unattributed · never alerted");
    expect(words).toContain(
      "None: unattributed owners are shown, never evaluated."
    );
    expect(words).not.toMatch(/NaN|undefined/);
  });

  test("a baseline outside the data replays nothing and says why", () => {
    const { html, words } = rendered({
      params: {
        ...DEFAULT_BP_QUERY.params,
        bw0: "2026-10-01",
        bw1: "2026-10-07",
      },
    });
    expect(words).toContain(
      "Insufficient history: baseline 2026-10-01..2026-10-07 is outside the data (2026-10-29..2026-12-04)"
    );
    expect(words).not.toContain("eligible series");
    expect(html).not.toContain('aria-label="Sustained rule chart');
    expect(words).not.toMatch(/NaN|undefined/);
  });

  test("before the trend arrives the detector still shows, its last day to come", () => {
    const { words } = rendered({}, "light", {
      trend: undefined,
      trendLoading: true,
    });
    expect(words).toContain("Loading the cost trend…");
    expect(words).toContain(
      "Baseline Nov 9 – 15, 2026 · Evaluate Nov 16 – … · UTC"
    );
    // A last day asked for is known already.
    const asked = rendered(
      { params: { ...DEFAULT_BP_QUERY.params, ev1: "2026-11-30" } },
      "light",
      { trend: undefined, trendLoading: true }
    ).words;
    expect(asked).toContain("Evaluate Nov 16 – 30 · UTC");
  });

  test.each(MODES)("renders the Noise view in %s mode", (mode) => {
    const { html, words } = rendered({ tab: "noise" }, mode);
    expect(html).toMatch(/aria-pressed="true"[^>]*>Noise</);
    expect(words).toContain(
      "Noise repeat activity · Nov 16 – Dec 2 · split by occupancy"
    );
    expect(words).toMatch(/Fires twice a week: \d+ series/);
    expect(words).toMatch(
      /replay fit · not validated \(\d+ of 28 settled days\)/
    );
    expect(words).toContain("Settled observed days + provisional + what-ifs");
    expect(html).toContain('aria-label="Fleet options"');
    expect(words).toContain("Current settings");
    expect(words).toContain("Try as default");
    expect(words).toMatch(
      /Breaker \(statistic only, not applied to the replay\) · most openings/
    );
    // The series shown is listed with its verdict keys and actions.
    expect(words).toContain("functorch · elastic GPU");
    expect(words).toContain("Unreviewed Nuisance Expected growth Regression");
    expect(words).toContain("Copy agent brief");
    expect(words).toContain("Paste finding");
    expect(words).not.toMatch(/NaN|undefined/);
  });

  test("a nuisance verdict ranks experiments to apply as series overrides", () => {
    const { html, words } = rendered({
      tab: "noise",
      verdicts: [
        { verdict: "nuisance", group: "elastic_gpu", owner: "functorch" },
      ],
    });
    expect(html).toMatch(/aria-pressed="true"[^>]*>Nuisance</);
    expect(html).toContain('aria-label="Experiments"');
    expect(words).toContain("Apply series override");
    expect(words).not.toContain("Paste finding");
  });

  test("a series override is one chip on the series band; its lines follow it", () => {
    const { words } = rendered({
      overrides: [
        {
          grain: "capacity",
          group: "elastic_gpu",
          owner: "functorch",
          params: { close: 0.6, ck: 2 },
        },
        {
          grain: "machine",
          group: "m:NVIDIA L4",
          owner: "functorch",
          params: { ck: 3 },
        },
      ],
    });
    expect(words).toContain(
      "Series override: closes below B + 60% of the rise · closes after 2 days below ▾"
    );
    expect(words).toContain("1 inactive override ▾");
    // B + 60% × A (1.10 + 0.6 × 0.27), held 2 days.
    expect(words).toContain("closes below 1.26 for 2 days");
    expect(words).toContain("↺ Defaults");
  });
});

describe("IssueDrawer", () => {
  const prep = prepare(goldenTrend([CPU, GPU]), {
    now: FETCHED_AT,
  });
  const R = run(prep, DEFAULT_PARAMS);
  const series = (key: string) => R.series.find((s) => s.key === key)!;
  const drawn = (
    key: string,
    clicked: { type: string; day: string },
    tab: PreviewTab,
    mode: "light" | "dark" = "light"
  ) =>
    wordsOf(
      renderToStaticMarkup(
        <ThemeProvider theme={createTheme({ palette: { mode } })}>
          <IssueDrawer
            prep={prep}
            R={R}
            rec={series(key)}
            clicked={clicked}
            tab={tab}
            onTab={() => {}}
            isWhatIf={() => false}
            onClose={() => {}}
          />
        </ThemeProvider>
      ).replace(STYLE, "")
    );

  test.each(MODES)("previews a sustained Issue in %s mode", (mode) => {
    const words = drawn(
      "functorch|elastic_gpu",
      { type: "open", day: "2026-11-25" },
      "sustained",
      mode
    );
    expect(words).toContain("SIMULATION");
    expect(words).toContain("Issue preview · simulation, nothing is posted");
    // The golden fixture is an occupancy answer.
    expect(words).toContain("Hours split by occupancy (today's split)");
    expect(words).toContain("Sustained Issue Surge Issue");
    expect(words).toContain(
      "[CI cost] functorch: elastic GPU runner-hours per commit up"
    );
    expect(words).toContain("Open Open since Wed Nov 25 · still open on Dec 4");
    expect(words).toContain(
      "The 5-day pooled h/commit (Σ runner-hours ÷ Σ main pushes) over Nov 21 – 25 exceeded the open line."
    );
    expect(words).toContain(
      "5-day pooled · Nov 21 – 25 1.38 264 h ÷ 191 pushes"
    );
    // What changed: the windows, per-day rates and signed contributions.
    expect(words).toContain(
      "What changed Window Days Σ h Σ pushes h/day pushes/day h/commit"
    );
    expect(words).toMatch(
      /Baseline Nov 9 – 15 7 [\d,]+ [\d,]+ [\d.]+ [\d.]+ 1\.10/
    );
    expect(words).toMatch(
      /5-day pooled Nov 21 – 25 5 264 191 [\d.]+ [\d.]+ 1\.38/
    );
    expect(words).toContain("Runner label (h/commit) Before After Change");
    expect(words).toMatch(/Sum = the change 1\.10 1\.38 \+0\.28/);
    expect(words).toMatch(/Shape (step|spike|ramp|mixed|pending|unknown)/);
    expect(words).toContain("Copy agent brief");
    expect(words).not.toContain("Largest changes by runner label");
    expect(words).toContain(GPU);
    expect(words).toContain("What closes it");
    expect(words).toContain("Would route to a label for functorch.");
    expect(words).not.toMatch(/@\w|NaN|undefined/);
  });

  test("previews a surge Issue replaced by the sustained one, routed to Dev Infra", () => {
    const words = drawn(
      "clustered|elastic_cpu",
      { type: "surge", day: "2026-11-17" },
      "surge"
    );
    expect(words).toContain(
      "[CI cost surge] clustered long tail: elastic CPU runner-hours per commit jumped"
    );
    expect(words).toMatch(
      /Closed Opened Tue Nov 17 · replaced by the sustained Issue Thu Nov 19/
    );
    expect(words).toContain("No automatic close");
    expect(words).toContain(
      "Would route to Dev Infra: the clustered long tail has no single owner."
    );
  });

  test("a series without a surge Issue says so on its tab", () => {
    const words = drawn(
      "functorch|elastic_gpu",
      { type: "open", day: "2026-11-25" },
      "surge"
    );
    expect(words).toContain(
      "No surge Issue for this series with these settings."
    );
  });

  test.each(MODES)(
    "on the test-time share, the preview says so, in %s mode",
    (mode) => {
      const share = prepare(shareTrend([CPU, GPU]), { now: FETCHED_AT });
      const S = run(share, DEFAULT_PARAMS);
      const words = wordsOf(
        renderToStaticMarkup(
          <ThemeProvider theme={createTheme({ palette: { mode } })}>
            <IssueDrawer
              prep={share}
              R={S}
              rec={S.series.find((s) => s.key === "nn|elastic_gpu")!}
              clicked={{ type: "open", day: "2026-11-28" }}
              tab="sustained"
              onTab={() => {}}
              isWhatIf={() => false}
              onClose={() => {}}
            />
          </ThemeProvider>
        ).replace(STYLE, "")
      );
      expect(words).toContain(
        "Issue preview · simulation, nothing is posted Hours split by test-time share (comparison)"
      );
      expect(words).not.toContain("occupancy");
      expect(words).toContain("Open Open since Sat Nov 28");
      expect(words).not.toMatch(/NaN|undefined/);
    }
  );

  test("the What changed slot draws what it is given", () => {
    const markup = renderToStaticMarkup(
      <ThemeProvider theme={createTheme()}>
        <IssueDrawer
          prep={prep}
          R={R}
          rec={series("nn|elastic_gpu")}
          clicked={{ type: "open", day: "2026-11-28" }}
          tab="sustained"
          onTab={() => {}}
          isWhatIf={() => false}
          onClose={() => {}}
          whatChanged={({ kind, event }) => (
            <p>
              evidence for {kind} on {event.day}
            </p>
          )}
        />
      </ThemeProvider>
    );
    expect(wordsOf(markup.replace(STYLE, ""))).toContain(
      "What changed evidence for sustained on 2026-11-28"
    );
  });
});
