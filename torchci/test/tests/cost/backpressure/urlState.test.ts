// The backpressure page's URL: every detector setting and view choice
// round-trips with defaults left off (a bare URL is the default replay), dates
// stay resolved, bad values fall back to the defaults, what-ifs have a
// compact spelling, and the page's one writer merges a tick's patches.

import { DEFAULT_TREND_SPLIT } from "lib/api/tests/cost/windows";
import { DEFAULT_PARAMS } from "lib/tests/cost/backpressure/engine";
import {
  BACKPRESSURE_PAGE_PARAMETER_DEFINITIONS,
  DEFAULT_SPLIT,
} from "lib/tests/cost/backpressure/page";
import type { Injection } from "lib/tests/cost/backpressure/types";
import {
  applyBpPatch,
  type BpQuery,
  bpUrlParams,
  bpUrlWriter,
  decodeInjection,
  DEFAULT_BP_QUERY,
  encodeInjection,
  resolveBpQuery,
  DEFAULT_SPLIT as URL_DEFAULT_SPLIT,
} from "lib/tests/cost/backpressure/urlState";
import type { CostRouter } from "lib/tests/cost/urlState";

const written = (q: BpQuery) =>
  Object.fromEntries(
    Object.entries(bpUrlParams(q)).filter(([, v]) => v !== undefined)
  );
const roundTrip = (q: BpQuery) => resolveBpQuery(bpUrlParams(q) as never);

describe("backpressure page URL", () => {
  test("a bare URL is the default replay and writes back bare", () => {
    const q = resolveBpQuery({ organization: "pytorch", repo: "pytorch" });
    expect(q).toEqual(DEFAULT_BP_QUERY);
    expect(q.params).toEqual(DEFAULT_PARAMS);
    expect(q.params.ev1).toBeNull();
    expect(written(q)).toEqual({});
  });

  test("every choice round-trips, each under its own name", () => {
    const steps: Injection[] = [
      {
        grain: "capacity",
        group: "elastic_cpu",
        owner: "core_tests",
        kind: "step",
        pct: 0.4,
        start: "2026-12-01",
      },
      {
        grain: "machine",
        group: "m:NVIDIA L4",
        owner: "*tracked",
        kind: "ramp",
        pct: 0.3,
        start: "2026-11-24",
        rampDays: 28,
      },
    ];
    const q: BpQuery = {
      params: {
        ...DEFAULT_PARAMS,
        bw0: "2026-11-02",
        bw1: "2026-11-29",
        ev0: "2026-11-30",
        ev1: "2026-12-04",
        pct: 0.15,
        fc: 1,
        fg: 0.125,
        win: 7,
        close: 0.6,
        k: 2,
        n: 3,
        ck: 2,
        sk: 3,
        swd: false,
        sref: 14,
        sfrac: 0.75,
        smin: 40,
        cut: 0,
        clu: "display",
        hz: 4,
      },
      split: "test_ratio",
      grain: "machine",
      groups: ["m:NVIDIA L4", "m:Tesla T4"],
      rule: "surge",
      series: "inductor|m:NVIDIA L4",
      breakdown: "runner",
      settings: true,
      history: true,
      tail: false,
      individuals: true,
      grains: true,
      compare: true,
      injections: steps,
      approvals: [
        { day: "2026-12-02", group: "m:NVIDIA L4", owner: "clustered" },
      ],
      tab: "buckets",
      tree: "label",
      treeWindow: "last28",
      overrides: [
        {
          grain: "machine",
          group: "m:NVIDIA L4",
          owner: "meta tensors",
          params: { ck: 2, close: 0.6 },
        },
        {
          grain: "capacity",
          group: "elastic_cpu",
          owner: "clustered",
          params: { k: 2, n: 3 },
        },
      ],
      verdicts: [
        { verdict: "nuisance", group: "elastic_cpu", owner: "core_tests" },
        { verdict: "regression", group: "m:NVIDIA L4", owner: "clustered" },
      ],
      repeat: { count: 3, span: 14 },
      noise: { provisional: true, whatIfs: true, all: true },
    };
    expect(roundTrip(q)).toEqual(q);
    expect(written(q)).toMatchObject({
      bw0: "2026-11-02",
      ev1: "2026-12-04",
      pct: "0.15",
      swd: "0",
      clu: "display",
      split: "test_ratio",
      grain: "machine",
      group: ["m:NVIDIA L4", "m:Tesla T4"],
      rule: "surge",
      bd: "runner",
      settings: "1",
      tail: "0",
      ind: "1",
      cmp: "1",
      wi: [
        "step+40@2026-12-01|elastic_cpu|core_tests",
        "ramp+30@2026-11-24/28|m:NVIDIA L4|*tracked",
      ],
      ok: ["2026-12-02|m:NVIDIA L4|clustered"],
      tab: "buckets",
      tree: "label",
      twin: "last28",
      ov: "meta tensors|m:NVIDIA L4|machine:close=0.6,ck=2;clustered|elastic_cpu|capacity:k=2,n=3",
      vd: [
        "nuisance|elastic_cpu|core_tests",
        "regression|m:NVIDIA L4|clustered",
      ],
      nc: "3",
      ns: "14",
      np: "1",
      nw: "1",
      nall: "1",
    });
  });

  test("series overrides and verdicts read back; bad ones are dropped", () => {
    const read = (url: Record<string, string | string[]>) =>
      resolveBpQuery(url);
    expect(
      read({ ov: "functorch|elastic_gpu|capacity:ck=2" }).overrides
    ).toEqual([
      {
        grain: "capacity",
        group: "elastic_gpu",
        owner: "functorch",
        params: { ck: 2 },
      },
    ]);
    // A grain that disagrees with the group, an unknown setting, a value
    // out of range and a missing owner are left out.
    expect(
      read({
        ov: "nn|elastic_gpu|machine:ck=2;nn|elastic_gpu|capacity:bogus=1;nn|elastic_gpu|capacity:close=7;|elastic_gpu|capacity:ck=2",
      }).overrides
    ).toEqual([]);
    expect(
      read({ vd: ["nuisance|elastic_cpu|a|b", "maybe|x|y"] }).verdicts
    ).toEqual([{ verdict: "nuisance", group: "elastic_cpu", owner: "a|b" }]);
    expect(read({ nc: "0", ns: "99" }).repeat).toEqual({ count: 2, span: 7 });
  });

  test("the Noise view's opt-ins and repeat settings merge as patches", () => {
    const q = applyBpPatch(DEFAULT_BP_QUERY, {
      noise: { whatIfs: true },
      repeat: { span: 10 },
    });
    expect(q.noise).toEqual({ provisional: false, whatIfs: true, all: false });
    expect(q.repeat).toEqual({ count: 2, span: 10 });
    expect(written(q)).toEqual({ nw: "1", ns: "10" });
    expect(written(applyBpPatch(DEFAULT_BP_QUERY, { tab: "noise" }))).toEqual({
      tab: "noise",
    });
  });

  test("only what differs from the defaults is written", () => {
    const q = applyBpPatch(DEFAULT_BP_QUERY, {
      params: { pct: 0.35 },
      history: true,
    });
    expect(written(q)).toEqual({ pct: "0.35", history: "1" });
    // Float noise never reaches the URL.
    const noisy = applyBpPatch(DEFAULT_BP_QUERY, {
      params: { pct: 0.1 + 0.2 },
    });
    expect(written(noisy)).toEqual({ pct: "0.3" });
  });

  test("the hours' split is occupancy by default, left off; the test-time share is written and read back", () => {
    // One constant: the page's parameter, its URL state and the trend's.
    expect(DEFAULT_SPLIT).toBe(DEFAULT_TREND_SPLIT);
    expect(URL_DEFAULT_SPLIT).toBe(DEFAULT_SPLIT);
    expect(
      BACKPRESSURE_PAGE_PARAMETER_DEFINITIONS.split.schema.parse(undefined)
    ).toBe("occupancy");
    expect(DEFAULT_BP_QUERY.split).toBe("occupancy");
    expect(resolveBpQuery({}).split).toBe("occupancy");
    expect(written(DEFAULT_BP_QUERY)).toEqual({});
    const share = applyBpPatch(DEFAULT_BP_QUERY, { split: "test_ratio" });
    expect(written(share)).toEqual({ split: "test_ratio" });
    expect(roundTrip(share)).toEqual(share);
    expect(resolveBpQuery({ split: "test_ratio" }).split).toBe("test_ratio");
    // Asked for by name, occupancy is still the default: left off.
    expect(written(resolveBpQuery({ split: "occupancy" }))).toEqual({});
    for (const bad of ["time", "", "Occupancy", "test_time"])
      expect(resolveBpQuery({ split: bad }).split).toBe("occupancy");
  });

  test("the splits compared: closed by default and left off; cmp=1 opens it", () => {
    expect(DEFAULT_BP_QUERY.compare).toBe(false);
    expect(resolveBpQuery({}).compare).toBe(false);
    const open = applyBpPatch(DEFAULT_BP_QUERY, { compare: true });
    expect(written(open)).toEqual({ cmp: "1" });
    expect(roundTrip(open)).toEqual(open);
    expect(resolveBpQuery({ cmp: "1" }).compare).toBe(true);
    expect(written(applyBpPatch(open, { compare: false }))).toEqual({});
    for (const bad of ["0", "yes", ""])
      expect(resolveBpQuery({ cmp: bad }).compare).toBe(false);
    // With the other split shown, both stay in the URL.
    expect(written(applyBpPatch(open, { split: "test_ratio" }))).toEqual({
      split: "test_ratio",
      cmp: "1",
    });
  });

  test("no tracked group is spelled apart from the default groups", () => {
    const none = applyBpPatch(DEFAULT_BP_QUERY, { groups: [] });
    expect(written(none)).toEqual({ group: ["none"] });
    expect(roundTrip(none).groups).toEqual([]);
    expect(roundTrip(DEFAULT_BP_QUERY).groups).toBeNull();
  });

  test("a bad value falls back to its default; counts stay whole and k at most n", () => {
    const q = resolveBpQuery({
      bw0: "2026-02-30",
      ev1: "latest",
      pct: "lots",
      win: "2.5",
      k: "4",
      n: "2",
      swd: "maybe",
      clu: "sometimes",
      grain: "galaxy",
      rule: "loud",
      bd: "owner",
      wi: ["step+40@2026-12-01", "jump+40@2026-12-01|elastic_cpu|x"],
    });
    expect(q.params).toEqual({ ...DEFAULT_PARAMS, k: 2, n: 2 });
    expect(q.grain).toBe("capacity");
    expect(q.rule).toBe("sustained");
    expect(q.breakdown).toBe("none");
    expect(q.injections).toEqual([]);
  });

  test("a what-if's spelling keeps its grain in the group's prefix", () => {
    const spike = decodeInjection("spike+100@2026-12-02|l:linux.2xlarge|nn");
    expect(spike).toEqual({
      grain: "runner",
      group: "l:linux.2xlarge",
      owner: "nn",
      kind: "spike",
      pct: 1,
      start: "2026-12-02",
    });
    expect(encodeInjection(spike!)).toBe(
      "spike+100@2026-12-02|l:linux.2xlarge|nn"
    );
    expect(decodeInjection("step-20@2026-12-02|elastic_gpu|nn")?.pct).toBe(
      -0.2
    );
    expect(decodeInjection("step-100@2026-12-02|elastic_gpu|nn")).toBeNull();
  });
});

describe("bpUrlWriter", () => {
  const router = () => {
    const r: CostRouter & { calls: unknown[] } = {
      pathname: "/tests/[organization]/[repo]/cost/backpressure",
      query: { organization: "pytorch", repo: "pytorch", history: "1" },
      calls: [],
      push: jest.fn(),
      replace: jest.fn((url: unknown) => {
        r.calls.push(url);
        return Promise.resolve(true);
      }),
    };
    return r;
  };

  test("merges a tick's patches into one replace, keeping the path's parameters", async () => {
    const r = router();
    const write = bpUrlWriter(r);
    write({ params: { pct: 0.35 } });
    write({ params: { fc: 1 }, rule: "surge" });
    await Promise.resolve();
    expect(r.replace).toHaveBeenCalledTimes(1);
    expect(r.calls[0]).toEqual({
      pathname: r.pathname,
      query: {
        organization: "pytorch",
        repo: "pytorch",
        history: "1",
        pct: "0.35",
        fc: "1",
        rule: "surge",
      },
    });
  });

  test("a default drops its parameter", async () => {
    const r = router();
    bpUrlWriter(r)({ history: false });
    await Promise.resolve();
    expect(r.calls[0]).toEqual({
      pathname: r.pathname,
      query: { organization: "pytorch", repo: "pytorch" },
    });
  });
});
