// The Growth tab's URL: a bare URL is the defaults, each choice round-trips
// with defaults left off, a named owner stays named (the default's too) and
// typed baselines are written with their owner, a baseline range set is
// written whole and kept until Reset, malformed values read as defaults,
// and the writer merges a tick's patches, starts each write from the one
// still in flight and clears typed baselines on a new owner or attribution.

import { type CostTrend, CostTrendSchema } from "lib/api/tests/cost/types";
import { decodePageQuery } from "lib/api/tests/pages/parameters";
import {
  defaultBaseline,
  defaultOwner,
  growthCalendar,
  growthFetchDays,
  growthOwners,
  resolveBaseline,
  resolveOwner,
  shownRange,
} from "lib/tests/cost/growth";
import {
  DEFAULT_GROWTH_QUERY,
  enteredBaselineValue,
  GROWTH_PAGE_PARAMETER_DEFINITIONS,
  type GrowthDefaults,
  growthPagePath,
  GrowthPageQuerySchema,
  type GrowthQuery,
  growthUrlParams,
  growthUrlWriter,
  resolveGrowthQuery,
  sameGrowthQuery,
  toggleBucket,
} from "lib/tests/cost/growthUrl";
import type { CostRouter } from "lib/tests/cost/urlState";
import TREND_JSON from "./growth_trend.json";

const PATH = { organization: "pytorch", repo: "pytorch" };
const DEFAULTS: GrowthDefaults = {
  owner: "inductor",
  baseline: { from: "2026-10-29", to: "2026-11-25" },
};
const written = (query: GrowthQuery, defaults?: GrowthDefaults) =>
  Object.fromEntries(
    Object.entries(growthUrlParams(query, defaults)).filter(
      ([, v]) => v !== undefined
    )
  );

describe("growth URL", () => {
  test("a bare URL is the defaults and writes back bare", () => {
    const query = resolveGrowthQuery(PATH);
    expect(query).toEqual({
      owner: null,
      attribution: "test_ratio",
      window: 5,
      from: null,
      to: null,
      growth: 25,
      range: 90,
      buckets: ["elastic_cpu", "elastic_gpu"],
      baselines: {},
    });
    expect(query).toEqual(DEFAULT_GROWTH_QUERY);
    expect(written(query)).toEqual({});
    expect(growthPagePath("pytorch/pytorch")).toBe(
      "/tests/pytorch/pytorch/cost/growth"
    );
  });

  test("choices round-trip; defaults are left off", () => {
    const query: GrowthQuery = {
      owner: "core_tests",
      attribution: "occupancy",
      window: 7,
      from: "2026-11-01",
      to: "2026-11-25",
      growth: 40,
      range: 30,
      buckets: ["elastic_cpu", "fixed"],
      baselines: { elastic_cpu: 33, elastic_gpu: 13.49 },
    };
    expect(written(query, DEFAULTS)).toEqual({
      owner: "core_tests",
      attribution: "occupancy",
      window: "7d",
      // to equals the default's, but a baseline is written whole: it stays
      // put when Show moves the default.
      from: "2026-11-01",
      to: "2026-11-25",
      growth: "40",
      range: "30",
      buckets: "cpu,fixed",
      baseline: "cpu:33.00,gpu:13.49",
    });
    expect(resolveGrowthQuery(written(query, DEFAULTS))).toEqual(query);
    // Without the answer's defaults, every chosen value is written.
    expect(written(query)).toMatchObject({ to: "2026-11-25" });
    // The defaults leave the URL: no owner named, test ratio, window, X, no
    // baseline days, Show 90, the elastic buckets in any order, no typed
    // baselines.
    expect(
      written(
        {
          ...query,
          owner: null,
          attribution: "test_ratio",
          window: 5,
          growth: 25,
          from: null,
          to: null,
          range: 90,
          buckets: ["elastic_gpu", "elastic_cpu"],
          baselines: {},
        },
        DEFAULTS
      )
    ).toEqual({});
    // An owner named stays, even the default's: Show and the window move it.
    expect(
      written({ ...DEFAULT_GROWTH_QUERY, owner: "inductor" }, DEFAULTS)
    ).toEqual({ owner: "inductor" });
    // Typed baselines with no owner named are written with the default's,
    // the one they were typed for.
    const typed = { ...DEFAULT_GROWTH_QUERY, baselines: { elastic_cpu: 1 } };
    expect(written(typed, DEFAULTS)).toEqual({
      owner: "inductor",
      baseline: "cpu:1.00",
    });
    expect(written(typed)).toEqual({ baseline: "cpu:1.00" });
    // Days set stay set, even the default's: Reset (null) unpins them.
    expect(
      written({ ...DEFAULT_GROWTH_QUERY, ...DEFAULTS.baseline }, DEFAULTS)
    ).toEqual({ from: "2026-10-29", to: "2026-11-25" });
    // One day given is written with the default's other.
    expect(
      written({ ...DEFAULT_GROWTH_QUERY, from: "2026-10-29" }, DEFAULTS)
    ).toEqual({ from: "2026-10-29", to: "2026-11-25" });
    // Days given backwards are written in order.
    expect(
      written(
        { ...DEFAULT_GROWTH_QUERY, from: "2026-11-25", to: "2026-11-01" },
        DEFAULTS
      )
    ).toEqual({ from: "2026-11-01", to: "2026-11-25" });
    // Every value written satisfies the documented schema.
    expect(
      GrowthPageQuerySchema.safeParse(
        decodePageQuery(
          written(query, DEFAULTS),
          GROWTH_PAGE_PARAMETER_DEFINITIONS
        )
      ).success
    ).toBe(true);
    expect(Object.keys(GROWTH_PAGE_PARAMETER_DEFINITIONS)).toEqual([
      "owner",
      "attribution",
      "window",
      "from",
      "to",
      "growth",
      "range",
      "buckets",
      "baseline",
    ]);
  });

  test("malformed values read as defaults", () => {
    expect(
      resolveGrowthQuery({
        ...PATH,
        owner: "",
        attribution: "Occupancy",
        window: "4d",
        from: "2026-02-30",
        to: "yesterday",
        growth: "301",
        range: "45",
        buckets: "cpus,ram",
        baseline: "cpu:0,gpu:abc,ram:3,fixed:-1",
      })
    ).toEqual(DEFAULT_GROWTH_QUERY);
    expect(
      resolveGrowthQuery({ window: "3", growth: "0", owner: ["a", "b"] })
    ).toEqual({ ...DEFAULT_GROWTH_QUERY, window: 3, growth: 0 });
    expect(resolveGrowthQuery({ growth: "12.5" }).growth).toBe(25);
    // Valid parts are kept: a range as 365d, a known bucket, the last value
    // of a bucket named twice, rounded to two decimals.
    expect(
      resolveGrowthQuery({
        owner: "inductor",
        range: "365d",
        buckets: "fixed,bogus,gpu",
        baseline: "cpu:1,cpu:2.345,ram:3",
      })
    ).toEqual({
      ...DEFAULT_GROWTH_QUERY,
      owner: "inductor",
      range: 365,
      buckets: ["elastic_gpu", "fixed"],
      baselines: { elastic_cpu: 2.35 },
    });
    expect(resolveGrowthQuery({ buckets: "" }).buckets).toEqual([
      "elastic_cpu",
      "elastic_gpu",
    ]);
  });

  test("with bounds, only baseline days within them are written", () => {
    const bounded = {
      ...DEFAULTS,
      bounds: { from: "2025-12-22", to: "2026-12-21" },
    };
    const query = resolveGrowthQuery(PATH);
    // A day set out of them: brought to them, the other end kept.
    expect(written({ ...query, from: "0026-10-05" }, bounded)).toEqual({
      from: "2025-12-22",
      to: "2026-11-25",
    });
    expect(written({ ...query, to: "2027-01-05" }, bounded)).toEqual({
      from: "2026-10-29",
      to: "2026-12-21",
    });
    // Wholly outside: dropped, so the default's; days within stay pinned.
    expect(
      written({ ...query, from: "0026-10-05", to: "0026-11-25" }, bounded)
    ).toEqual({});
    expect(
      written({ ...query, from: "2026-11-05", to: "2026-11-15" }, bounded)
    ).toEqual({ from: "2026-11-05", to: "2026-11-15" });
    // One day set before an answer is in (no default): brought within them.
    expect(
      written(
        { ...query, from: "0026-10-05" },
        { ...bounded, owner: null, baseline: null }
      )
    ).toEqual({ from: "2025-12-22" });
    // Without bounds (sameGrowthQuery), as they are.
    expect(written({ ...query, from: "0026-10-05" }, DEFAULTS)).toEqual({
      from: "0026-10-05",
      to: "2026-11-25",
    });
  });

  test("two states are the same choices when their URLs are", () => {
    const a = resolveGrowthQuery({ range: "30", baseline: "gpu:2,cpu:1" });
    expect(
      sameGrowthQuery(
        a,
        resolveGrowthQuery({ range: "30d", baseline: "cpu:1,gpu:2" })
      )
    ).toBe(true);
    expect(sameGrowthQuery(a, { ...a, range: 90 })).toBe(false);
    expect(sameGrowthQuery(a, { ...a, owner: "inductor" })).toBe(false);
    expect(sameGrowthQuery(a, { ...a, attribution: "occupancy" })).toBe(false);
  });

  test("a typed baseline is a number above 0, to two decimals", () => {
    expect(enteredBaselineValue("33")).toBe(33);
    expect(enteredBaselineValue(" 12.5 ")).toBe(12.5);
    expect(enteredBaselineValue(".5")).toBe(0.5);
    expect(enteredBaselineValue("33.")).toBe(33);
    expect(enteredBaselineValue("13.494")).toBe(13.49);
    for (const bad of ["", "0", "0.004", "-1", "1e3", "abc", "1.2.3"]) {
      expect(enteredBaselineValue(bad)).toBeNull();
    }
  });

  test("bucket chips toggle, the last one on stays on", () => {
    expect(toggleBucket(["elastic_cpu", "elastic_gpu"], "fixed")).toEqual([
      "elastic_cpu",
      "elastic_gpu",
      "fixed",
    ]);
    expect(toggleBucket(["fixed", "elastic_cpu"], "elastic_gpu")).toEqual([
      "elastic_cpu",
      "elastic_gpu",
      "fixed",
    ]);
    expect(toggleBucket(["elastic_cpu", "elastic_gpu"], "elastic_cpu")).toEqual(
      ["elastic_gpu"]
    );
    expect(toggleBucket(["elastic_gpu"], "elastic_gpu")).toEqual([
      "elastic_gpu",
    ]);
  });

  function stubRouter(query: Record<string, string> = {}) {
    let finish: () => void = () => {};
    const router = {
      pathname: "/tests/[organization]/[repo]/cost/growth",
      query: { ...PATH, ...query } as Record<string, string | string[]>,
      push: jest.fn(),
      // Each write stays in flight until finish(): the router's query keeps
      // its old value meanwhile, as Next's does.
      replace: jest.fn(
        (
          url: { query: Record<string, string | string[]> },
          _as?: unknown,
          _options?: unknown
        ) =>
          new Promise<boolean>((resolve) => {
            finish = () => {
              router.query = url.query;
              resolve(true);
            };
          })
      ),
    };
    return { router, finish: () => finish() };
  }
  const tick = () => new Promise<void>((resolve) => setTimeout(resolve, 0));
  const lastQuery = (fn: jest.Mock) =>
    (fn.mock.calls[fn.mock.calls.length - 1][0] as { query: object }).query;

  test("two patches in one tick write once, with both", async () => {
    const { router } = stubRouter({ other: "kept" });
    const write = growthUrlWriter(router as unknown as CostRouter);
    write({ owner: "core_tests" }, { defaults: DEFAULTS });
    write({ growth: 30 });
    expect(router.replace).not.toHaveBeenCalled();
    await tick();
    expect(router.replace).toHaveBeenCalledTimes(1);
    expect(router.push).not.toHaveBeenCalled();
    expect(lastQuery(router.replace)).toEqual({
      ...PATH,
      other: "kept",
      owner: "core_tests",
      growth: "30",
    });
    expect(router.replace.mock.calls[0][2]).toEqual({
      shallow: true,
      scroll: false,
    });
  });

  test("a write starts from the one in flight; the default owner named stays", async () => {
    const { router, finish } = stubRouter({ owner: "core_tests" });
    const write = growthUrlWriter(router as unknown as CostRouter);
    write({ window: 3 });
    await tick();
    // The router still reads the old query: the next write keeps window=3d.
    write({ growth: 10 });
    await tick();
    expect(lastQuery(router.replace)).toEqual({
      ...PATH,
      owner: "core_tests",
      window: "3d",
      growth: "10",
    });
    finish();
    await tick();
    write({ owner: "inductor" }, { defaults: DEFAULTS });
    await tick();
    expect(lastQuery(router.replace)).toEqual({
      ...PATH,
      owner: "inductor",
      window: "3d",
      growth: "10",
    });
  });

  test("a baselines CLI link round-trips, its occupancy kept", () => {
    const bare = {
      ...PATH,
      owner: "inductor",
      from: "2026-10-29",
      to: "2026-11-25",
      growth: "30",
      baseline: "cpu:33.00,gpu:13.49",
    };
    const link = { ...bare, attribution: "occupancy" };
    const query = resolveGrowthQuery(link);
    expect(query).toMatchObject({
      owner: "inductor",
      attribution: "occupancy",
      baselines: { elastic_cpu: 33, elastic_gpu: 13.49 },
    });
    expect({ ...PATH, ...written(query, DEFAULTS) }).toEqual(link);
    // Without attribution= the same link means test ratio.
    expect(resolveGrowthQuery(bare).attribution).toBe("test_ratio");
  });

  test("a new attribution drops the typed baselines, as a new owner does", async () => {
    const { router } = stubRouter({
      owner: "inductor",
      attribution: "occupancy",
      baseline: "cpu:33.00",
    });
    router.push.mockResolvedValue(true);
    const write = growthUrlWriter(router as unknown as CostRouter);
    write({ attribution: "test_ratio" }, { push: true });
    await tick();
    expect(router.replace).not.toHaveBeenCalled();
    expect(lastQuery(router.push)).toEqual({ ...PATH, owner: "inductor" });
    // The same attribution again keeps them.
    const same = stubRouter({
      owner: "inductor",
      attribution: "occupancy",
      baseline: "cpu:1",
    });
    const again = growthUrlWriter(same.router as unknown as CostRouter);
    again({ attribution: "occupancy", growth: 30 });
    await tick();
    expect(lastQuery(same.router.replace)).toMatchObject({
      attribution: "occupancy",
      baseline: "cpu:1.00",
    });
  });

  test("a patch may push a history entry", async () => {
    const { router } = stubRouter();
    router.push.mockResolvedValue(true);
    const write = growthUrlWriter(router as unknown as CostRouter);
    write({ owner: "core_tests" }, { push: true });
    await tick();
    expect(router.push).toHaveBeenCalledTimes(1);
    expect(router.replace).not.toHaveBeenCalled();
  });

  test("one baseline end written while the other's write is in flight keeps both", async () => {
    // Codex's repro: from typed, then to before the router settles.
    const { router, finish } = stubRouter();
    const write = growthUrlWriter(router as unknown as CostRouter);
    write({ from: "2026-11-05" }, { defaults: DEFAULTS });
    await tick();
    write({ to: "2026-11-15" }, { defaults: DEFAULTS });
    await tick();
    expect(lastQuery(router.replace)).toEqual({
      ...PATH,
      from: "2026-11-05",
      to: "2026-11-15",
    });
    // A day before the other end: the two put in order.
    finish();
    await tick();
    write({ to: "2026-11-01" }, { defaults: DEFAULTS });
    await tick();
    expect(lastQuery(router.replace)).toEqual({
      ...PATH,
      from: "2026-11-01",
      to: "2026-11-05",
    });
  });

  test("one baseline end written lands on the baseline drawn, not the URL's raw days", async () => {
    // Codex's repro: days given backwards, drawn Oct 29 – Nov 25; To set
    // to Nov 15 keeps Oct 29.
    const bounded = {
      ...DEFAULTS,
      bounds: { from: "2025-12-22", to: "2026-12-21" },
    };
    const backwards = stubRouter({ from: "2026-11-25", to: "2026-10-29" });
    let write = growthUrlWriter(backwards.router as unknown as CostRouter);
    write({ to: "2026-11-15" }, { defaults: bounded });
    await tick();
    expect(lastQuery(backwards.router.replace)).toEqual({
      ...PATH,
      from: "2026-10-29",
      to: "2026-11-15",
    });
    // Wholly outside, drawn as the default: From is the default's.
    const outside = stubRouter({ from: "0026-10-05", to: "0026-11-25" });
    write = growthUrlWriter(outside.router as unknown as CostRouter);
    write({ to: "2026-11-15" }, { defaults: bounded });
    await tick();
    expect(lastQuery(outside.router.replace)).toEqual({
      ...PATH,
      from: "2026-10-29",
      to: "2026-11-15",
    });
  });

  test("baseline days on the default's stay put when Show moves it, until Reset", async () => {
    // Writer to resolver on growth_trend.json (today 2026-12-22): Oct 29 –
    // Nov 25 set by hand is the 90 days' default, then Show 30, whose
    // default is Nov 22 – Dec 19.
    const calendar = growthCalendar(CostTrendSchema.parse(TREND_JSON));
    const defaultsFor = (range: number): GrowthDefaults => ({
      owner: "inductor",
      baseline: defaultBaseline(calendar, shownRange("2026-12-22", range)),
    });
    expect(defaultsFor(90).baseline).toEqual(DEFAULTS.baseline);
    const baselineOf = (q: Record<string, string | string[]>) => {
      const query = resolveGrowthQuery(q);
      return resolveBaseline(query, defaultsFor(query.range).baseline);
    };
    const { router, finish } = stubRouter();
    const write = growthUrlWriter(router as unknown as CostRouter);
    write(
      { from: "2026-10-29", to: "2026-11-25" },
      { defaults: defaultsFor(90) }
    );
    await tick();
    finish();
    await tick();
    expect(router.query).toMatchObject({
      from: "2026-10-29",
      to: "2026-11-25",
    });
    write({ range: 30 }, { defaults: defaultsFor(90) });
    await tick();
    finish();
    await tick();
    expect(router.query).toEqual({
      ...PATH,
      from: "2026-10-29",
      to: "2026-11-25",
      range: "30",
    });
    expect(baselineOf(router.query)).toEqual(DEFAULTS.baseline);
    // Reset: the default again, which moves with Show.
    write({ from: null, to: null }, { defaults: defaultsFor(30) });
    await tick();
    finish();
    await tick();
    expect(router.query).toEqual({ ...PATH, range: "30" });
    expect(baselineOf(router.query)).toEqual({
      from: "2026-11-22",
      to: "2026-12-19",
    });
  });

  test("a new owner clears the typed baselines unless the patch sets them", async () => {
    const { router, finish } = stubRouter({
      owner: "inductor",
      baseline: "cpu:33.00",
    });
    const write = growthUrlWriter(router as unknown as CostRouter);
    // The same owner, named again: they stay, with it.
    write({ owner: "inductor", growth: 30 }, { defaults: DEFAULTS });
    await tick();
    expect(lastQuery(router.replace)).toEqual({
      ...PATH,
      owner: "inductor",
      baseline: "cpu:33.00",
      growth: "30",
    });
    finish();
    await tick();
    write({ owner: "core_tests" }, { defaults: DEFAULTS });
    await tick();
    expect(lastQuery(router.replace)).toEqual({
      ...PATH,
      owner: "core_tests",
      growth: "30",
    });
    finish();
    await tick();
    write(
      { owner: "inductor", baselines: { elastic_gpu: 3.3 } },
      { defaults: DEFAULTS }
    );
    await tick();
    expect(lastQuery(router.replace)).toEqual({
      ...PATH,
      owner: "inductor",
      growth: "30",
      baseline: "gpu:3.30",
    });
  });

  // Codex's repro on a synthetic answer: core_tests' hours over the last 34
  // days times four, so it leads Show 30's request (34 days) while inductor
  // leads Show 90's (all 58 days).
  function answerFor(range: number): CostTrend {
    const t = CostTrendSchema.parse(TREND_JSON);
    const b = t.owners.indexOf("core_tests");
    const swap = t.periods.length - 34;
    const drop = Math.max(
      0,
      t.periods.length - growthFetchDays("2026-12-22", { range, window: 5 })
    );
    t.periods = t.periods.slice(drop);
    t.start = t.periods[0];
    t.cells = t.cells
      .filter((c) => c[0] >= drop)
      .map(([p, o, l, ...h]) => [
        p - drop,
        o,
        l,
        ...h.map((v) => (o === b && p >= swap ? v * 4 : v)),
      ]) as CostTrend["cells"];
    return t;
  }
  function defaultsFor(range: number): GrowthDefaults {
    const answer = answerFor(range);
    const calendar = growthCalendar(answer);
    return {
      owner: defaultOwner(growthOwners(answer, calendar)),
      baseline: defaultBaseline(calendar, shownRange("2026-12-22", range)),
    };
  }
  // The owner a URL draws and the baselines it types in for it.
  function drawn(q: Record<string, string | string[]>) {
    const query = resolveGrowthQuery(q);
    const answer = answerFor(query.range);
    const owners = growthOwners(answer, growthCalendar(answer));
    return {
      owner: resolveOwner(query.owner, owners),
      baselines: query.baselines,
    };
  }
  async function written90(
    from: Record<string, string>,
    ...patches: Parameters<ReturnType<typeof growthUrlWriter>>[0][]
  ) {
    const { router, finish } = stubRouter(from);
    const write = growthUrlWriter(router as unknown as CostRouter);
    for (const patch of patches) {
      write(patch, { defaults: defaultsFor(90) });
      await tick();
      finish();
      await tick();
    }
    return router.query;
  }

  test("typed baselines keep their owner when Show moves the default", async () => {
    expect(defaultsFor(90).owner).toBe("inductor");
    expect(defaultsFor(30).owner).toBe("core_tests");
    const inductors = { owner: "inductor", baselines: { elastic_cpu: 1 } };
    // ?owner=inductor&baseline=cpu:1.00, then Show 30: still inductor's,
    // never core_tests', the default there.
    let url = await written90(
      { owner: "inductor", baseline: "cpu:1.00" },
      { range: 30 }
    );
    expect(url).toEqual({
      ...PATH,
      owner: "inductor",
      baseline: "cpu:1.00",
      range: "30",
    });
    expect(drawn(url)).toEqual(inductors);
    // Typed with no owner named: written with the one drawn, which Show 30
    // keeps.
    url = await written90({}, { baselines: { elastic_cpu: 1 } });
    expect(url).toEqual({ ...PATH, owner: "inductor", baseline: "cpu:1.00" });
    url = await written90(url as Record<string, string>, { range: 30 });
    expect(drawn(url)).toEqual(inductors);
    // A link with baselines and no owner: they can't say whose they are,
    // so they count for no one, and a fetch that moves the default (Show,
    // the editor's Year to date) carries nothing over.
    expect(resolveGrowthQuery({ baseline: "cpu:1.00" }).baselines).toEqual({});
    url = await written90({ baseline: "cpu:1.00" }, { range: 30 });
    expect(url).toEqual({ ...PATH, range: "30" });
    expect(drawn(url)).toEqual({ owner: "core_tests", baselines: {} });
  });

  test("a URL naming no owner and no baselines stays ownerless as Show moves", async () => {
    const url = await written90({}, { range: 30 });
    expect(url).toEqual({ ...PATH, range: "30" });
    expect(drawn(url)).toEqual({ owner: "core_tests", baselines: {} });
  });
});
