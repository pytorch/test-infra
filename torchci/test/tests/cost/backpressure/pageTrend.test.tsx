// The backpressure page itself (pages/tests/[organization]/[repo]/cost/
// backpressure), mounted with a stub router and a fetch stub answered by
// hand, its body a stub that records what it is handed: the trend it asks
// for on each hours' split (occupancy by default, with no split in the
// request; the test-time share when the URL says so), the other split's
// trend only while the Alerts view compares the splits, and that an answer
// kept while another loads is never handed on under the other split.
import type { BackpressureBodyProps } from "components/tests/cost/backpressure/BackpressureBody";
import { costTrendDaysUrl, todayUtc } from "lib/api/tests/cost/contracts";
import { trendPeriods } from "lib/tests/cost/backpressure/view";
import Page from "pages/tests/[organization]/[repo]/cost/backpressure";
import { act, create, type ReactTestRenderer } from "react-test-renderer";
import { SWRConfig } from "swr";
import { goldenTrend } from "./fixture";

// The router the page reads and its URL writer writes through: a write
// becomes the query the next render reads.
const mockRouter = {
  pathname: "/tests/[organization]/[repo]/cost/backpressure",
  query: { organization: "pytorch", repo: "pytorch" } as Record<
    string,
    string | string[] | undefined
  >,
  push: jest.fn(async () => true),
  replace: jest.fn(
    async (url: { query: Record<string, string | string[] | undefined> }) => {
      mockRouter.query = url.query;
      return true;
    }
  ),
};
jest.mock("next/router", () => ({
  __esModule: true,
  get default() {
    return mockRouter;
  },
  useRouter: () => mockRouter,
}));

// Every render's props, the last one last.
const mockBodies: BackpressureBodyProps[] = [];
jest.mock("components/tests/cost/backpressure/BackpressureBody", () => ({
  __esModule: true,
  default: (props: BackpressureBodyProps) => {
    mockBodies.push(props);
    return null;
  },
}));

interface Asked {
  url: string;
  answer: (_body: unknown) => Promise<void>;
}

// A fetch that records each request and lets the test answer it.
function stubFetch(): Asked[] {
  const asked: Asked[] = [];
  global.fetch = jest.fn(
    (input: string | URL | Request) =>
      new Promise<Response>((resolve) => {
        asked.push({
          url: String(input),
          answer: async (body) => {
            await act(async () => {
              resolve(Response.json(body));
            });
          },
        });
      })
  ) as unknown as typeof fetch;
  return asked;
}

const REPO = "pytorch/pytorch";
const last = () => mockBodies[mockBodies.length - 1];
const splitOf = (url: string) =>
  new URL(url, "https://hud.pytorch.org").searchParams.get("split");

describe("the backpressure page, mounted", () => {
  let renderer: ReactTestRenderer | undefined;
  const page = () => (
    <SWRConfig value={{ provider: () => new Map(), dedupingInterval: 0 }}>
      <Page />
    </SWRConfig>
  );
  // Lets the fetch stub's answers and the URL writer run their course.
  async function settle(milliseconds = 30) {
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, milliseconds));
    });
  }

  afterEach(() => {
    act(() => renderer?.unmount());
    renderer = undefined;
    mockBodies.length = 0;
    mockRouter.query = { organization: "pytorch", repo: "pytorch" };
    jest.restoreAllMocks();
  });

  test("asks for occupancy by default, then the test-time share after a switch, never replaying the other split's answer", async () => {
    const asked = stubFetch();
    act(() => {
      renderer = create(page());
    });
    await settle();
    const days = trendPeriods(todayUtc());
    // The cost page's own URL: no split.
    expect(asked.map((a) => a.url)).toEqual([costTrendDaysUrl(REPO, [], days)]);
    expect(splitOf(asked[0].url)).toBeNull();
    expect(last().query.split).toBe("occupancy");
    expect([last().trend, last().trendLoading]).toEqual([undefined, true]);

    await asked[0].answer(goldenTrend());
    await settle();
    expect(last().trend?.split).toBe("occupancy");
    expect(last().trendLoading).toBe(false);
    // Nothing is compared: the other split is not asked for.
    expect(asked).toHaveLength(1);
    expect(last().compare.trend).toBeUndefined();
    expect(last().compare.loading).toBe(false);

    // The switch, as the Hours split keys make it: the URL gains
    // split=test_ratio and the page asks for it.
    act(() => last().onChange({ split: "test_ratio" }));
    await settle();
    expect(mockRouter.replace).toHaveBeenCalled();
    expect(mockRouter.query.split).toBe("test_ratio");
    act(() => renderer?.update(page()));
    await settle();
    expect(asked.map((a) => a.url)).toEqual([
      costTrendDaysUrl(REPO, [], days),
      costTrendDaysUrl(REPO, [], days, "test_ratio"),
    ]);
    expect(splitOf(asked[1].url)).toBe("test_ratio");
    // While it loads, the occupancy answer SWR keeps is not handed on.
    expect(last().query.split).toBe("test_ratio");
    expect([last().trend, last().trendLoading]).toEqual([undefined, true]);

    await asked[1].answer({ ...goldenTrend(), split: "test_ratio" });
    await settle();
    expect(last().trend?.split).toBe("test_ratio");
    expect(last().trendLoading).toBe(false);
  });

  test("asks for the test-time share when the URL says so", async () => {
    mockRouter.query = { ...mockRouter.query, split: "test_ratio" };
    const asked = stubFetch();
    act(() => {
      renderer = create(page());
    });
    await settle();
    expect(asked.map((a) => splitOf(a.url))).toEqual(["test_ratio"]);
    expect(last().query.split).toBe("test_ratio");
  });

  test("the splits compared: the other split is asked for only once opened, and handed on only under its own split", async () => {
    const asked = stubFetch();
    act(() => {
      renderer = create(page());
    });
    await settle();
    const days = trendPeriods(todayUtc());
    await asked[0].answer(goldenTrend());
    await settle();
    expect(asked).toHaveLength(1);

    // Opening the comparison: cmp=1, and the test-time share is asked for.
    act(() => last().onChange({ compare: true }));
    await settle();
    expect(mockRouter.query.cmp).toBe("1");
    act(() => renderer?.update(page()));
    await settle();
    expect(asked.map((a) => a.url)).toEqual([
      costTrendDaysUrl(REPO, [], days),
      costTrendDaysUrl(REPO, [], days, "test_ratio"),
    ]);
    expect(last().query.compare).toBe(true);
    expect(last().trend?.split).toBe("occupancy");
    expect([last().compare.trend, last().compare.loading]).toEqual([
      undefined,
      true,
    ]);

    await asked[1].answer({ ...goldenTrend(), split: "test_ratio" });
    await settle();
    expect(last().compare.trend?.split).toBe("test_ratio");
    expect(last().compare.loading).toBe(false);
    expect(last().trend?.split).toBe("occupancy");

    // Switching the shown split swaps the two, each answer already known
    // under its URL, and each handed on only under its own split.
    act(() => last().onChange({ split: "test_ratio" }));
    await settle();
    act(() => renderer?.update(page()));
    await settle();
    const from = mockBodies.findIndex((b) => b.query.split === "test_ratio");
    expect(from).toBeGreaterThan(0);
    for (const b of mockBodies.slice(from)) {
      expect(b.trend?.split ?? "test_ratio").toBe("test_ratio");
      expect(b.compare.trend?.split ?? "occupancy").toBe("occupancy");
    }
    expect(last().trend?.split).toBe("test_ratio");
    expect(last().compare.trend?.split).toBe("occupancy");
    for (const a of asked.slice(2))
      expect([
        costTrendDaysUrl(REPO, [], days),
        costTrendDaysUrl(REPO, [], days, "test_ratio"),
      ]).toContain(a.url);
  });

  test("the splits compared, open in the URL, ask for nothing more outside the Alerts view", async () => {
    mockRouter.query = { ...mockRouter.query, cmp: "1", tab: "noise" };
    const asked = stubFetch();
    act(() => {
      renderer = create(page());
    });
    await settle();
    expect(asked.map((a) => splitOf(a.url))).toEqual([null]);
    expect(last().query.compare).toBe(true);
    expect(last().compare.loading).toBe(false);

    // On Alerts, it is asked for at once.
    mockRouter.query = { ...mockRouter.query, tab: "alerts" };
    act(() => renderer?.update(page()));
    await settle();
    expect(asked.map((a) => splitOf(a.url))).toEqual([null, "test_ratio"]);
  });
});
