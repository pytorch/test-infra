// The backpressure body's session state per hours split
// (components/tests/cost/backpressure/BackpressureBody), mounted with the
// Noise view a stub that records what it is handed and the advisor
// watched: a finding pasted and the episodes a verdict confirmed on one
// split's replay never carry into the other split's; switching back finds
// them again.
import BackpressureBody, {
  type BackpressureBodyProps,
  NO_COMPARE,
} from "components/tests/cost/backpressure/BackpressureBody";
import type { NoiseViewProps } from "components/tests/cost/backpressure/NoiseView";
import type { CostTrend } from "lib/api/tests/cost/types";
import { advise } from "lib/tests/cost/backpressure/advisor";
import type { Finding } from "lib/tests/cost/backpressure/brief";
import {
  type BpQuery,
  DEFAULT_BP_QUERY,
} from "lib/tests/cost/backpressure/urlState";
import { act, create, type ReactTestRenderer } from "react-test-renderer";
import { FETCHED_AT, goldenTrend, shareTrend } from "./fixture";

jest.mock("lib/tests/cost/backpressure/advisor", () => {
  const actual = jest.requireActual("lib/tests/cost/backpressure/advisor");
  return { ...actual, advise: jest.fn(actual.advise) };
});

// Every render's props, the last one last.
const mockNoise: NoiseViewProps[] = [];
jest.mock("components/tests/cost/backpressure/NoiseView", () => ({
  __esModule: true,
  default: (props: NoiseViewProps) => {
    mockNoise.push(props);
    return null;
  },
}));

const CPU = "mt-l-x86iavx512-16-128";
const GPU = "mt-l-x86aavx2-11-41-l4";
const FUNCTORCH = "functorch|elastic_gpu";
const NN = "nn|elastic_gpu";

const FINDING: Finding = {
  trigger: {
    series: NN,
    rule: "sustained",
    opened: "2026-11-28",
    window: { from: "2026-11-24", to: "2026-11-28" },
  },
  verdict: "unknown",
  confidence: "low",
  summary: "Pasted on the occupancy replay.",
  facts: [],
  hypotheses: [],
  open_questions: [],
  next_evidence: [],
};

const last = () => mockNoise[mockNoise.length - 1];
// The episodes the Noise view's advice was last given as confirmed.
const confirmed = () => {
  const calls = (advise as jest.Mock).mock.calls.filter(
    ([, , opts]) => opts?.candidates !== false
  );
  return calls[calls.length - 1][2].confirmed;
};

describe("BackpressureBody, per hours split", () => {
  let renderer: ReactTestRenderer | undefined;
  // The test renderer hands MUI's buttons no DOM refs: React warns, the
  // page doesn't care.
  const error = console.error;
  beforeAll(() => {
    jest.spyOn(Date, "now").mockReturnValue(FETCHED_AT);
    jest.spyOn(console, "error").mockImplementation((...args) => {
      if (!String(args[0]).includes("cannot be given refs")) error(...args);
    });
    // Next's link (the hub's tabs) schedules its prefetch check through
    // `self`, which the browser has and this environment does not.
    (globalThis as { self?: unknown }).self = globalThis;
  });
  afterAll(() => jest.restoreAllMocks());
  afterEach(() => {
    act(() => renderer?.unmount());
    renderer = undefined;
  });

  // A regression verdict on functorch's elastic GPU series, in the URL.
  const body = (split: BpQuery["split"], trend: CostTrend) => {
    const props: BackpressureBodyProps = {
      repo: "pytorch/pytorch",
      trend,
      trendLoading: false,
      trendError: undefined,
      onRetryTrend: () => {},
      machines: { status: "idle", input: null, retry: () => {} },
      compare: NO_COMPARE,
      query: {
        ...DEFAULT_BP_QUERY,
        split,
        tab: "noise",
        verdicts: [
          { verdict: "regression", group: "elastic_gpu", owner: "functorch" },
        ],
      },
      onChange: () => {},
    };
    // MUI's default theme: its ThemeProvider reaches for the document.
    return <BackpressureBody {...props} />;
  };

  test("findings and confirmed episodes stay with the split they came from", () => {
    const occupancy = goldenTrend([CPU, GPU]);
    const share = shareTrend([CPU, GPU]);
    act(() => {
      renderer = create(body("occupancy", occupancy));
    });
    // The verdict confirms functorch's sustained Issue on occupancy.
    expect(confirmed()).toEqual([
      { key: FUNCTORCH, rule: "sustained", day: "2026-11-25" },
    ]);
    act(() => last().onFinding(NN, FINDING));
    expect([...last().findings.keys()]).toEqual([NN]);

    // On the test-time share functorch opens nothing: no episode is
    // confirmed, and the finding pasted on occupancy is not shown.
    act(() => renderer!.update(body("test_ratio", share)));
    expect(confirmed()).toEqual([]);
    expect(last().findings.size).toBe(0);
    expect(last().prep.split).toBe("test_ratio");

    // Back on occupancy, its own session state is there again.
    act(() => renderer!.update(body("occupancy", occupancy)));
    expect(confirmed()).toEqual([
      { key: FUNCTORCH, rule: "sustained", day: "2026-11-25" },
    ]);
    expect(last().findings.get(NN)?.summary).toBe(
      "Pasted on the occupancy replay."
    );
  });
});
