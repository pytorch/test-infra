import { PageChoices, usePageChoice } from "components/ciMetrics/usePageChoice";
import { act, create, ReactTestRenderer } from "react-test-renderer";

type MockQuery = Record<string, string | string[]>;
type MockEnd = "land" | "fail" | "giveUp";
let mockQuery: MockQuery = {};
let mockPending: Record<MockEnd, () => void>[] = [];
const mockReplace = jest.fn(
  (
    url: { pathname: string; query: MockQuery },
    _as?: unknown,
    _how?: unknown
  ) =>
    new Promise<boolean>((resolve, reject) => {
      mockPending.push({
        land: () => {
          mockQuery = url.query;
          resolve(true);
        },
        fail: () => reject(new Error("the route could not be loaded")),
        giveUp: () => resolve(false),
      });
    })
);
jest.mock("next/router", () => ({
  __esModule: true,
  useRouter: () => ({
    pathname: "/metrics",
    query: mockQuery,
    isReady: true,
    replace: mockReplace,
  }),
}));

const seen: { current: PageChoices | null } = { current: null };
function Probe() {
  seen.current = usePageChoice();
  return null;
}

let renderer: ReactTestRenderer;
const draw = () =>
  act(() => {
    if (renderer === undefined) renderer = create(<Probe />);
    else renderer.update(<Probe />);
  });
const settleWrites = async (how: MockEnd = "land", count = Infinity) => {
  await act(async () => {
    for (const write of mockPending.splice(0, count)) write[how]();
  });
  draw();
};
const queries = () => mockReplace.mock.calls.map((call) => call[0].query);

beforeEach(() => {
  mockQuery = {};
  mockPending = [];
  mockReplace.mockClear();
  renderer = undefined as unknown as ReactTestRenderer;
  seen.current = null;
});

describe("the /metrics page's choices and the router", () => {
  test("a choice replaces the URL's entry, shallowly, with its other parameters kept", () => {
    mockQuery = { other: "kept", percentile: "p99" };
    draw();
    seen.current!.choose({ days: 30, custom: null });
    expect(mockReplace.mock.calls).toEqual([
      [
        {
          pathname: "/metrics",
          query: { other: "kept", percentile: "p99", timeRange: "30" },
        },
        undefined,
        { shallow: true, scroll: false },
      ],
    ]);
  });

  test("a choice the URL already says writes nothing", async () => {
    mockQuery = { timeRange: "30" };
    draw();
    expect(seen.current!.choose({ days: 30, custom: null })).toBeNull();
    expect(seen.current!.choose({ stat: "avg" })).toBeNull();
    expect(mockReplace).not.toHaveBeenCalled();
    // Same when matching an in-flight write.
    const write = seen.current!.choose({ stat: "p90" });
    expect(seen.current!.choose({ stat: "p90" })).toBeNull();
    expect(queries()).toEqual([{ timeRange: "30", percentile: "p90" }]);
    await settleWrites();
    await expect(write).resolves.toBe(true);
  });

  test("a second write before the first has landed does not undo it", async () => {
    draw();
    const { choose } = seen.current!;
    choose({ stat: "p90" });
    expect(mockQuery).toEqual({});
    choose({ days: 30, custom: null });
    expect(queries()).toEqual([
      { percentile: "p90" },
      { percentile: "p90", timeRange: "30" },
    ]);
    await settleWrites();
    expect(seen.current!.choice).toEqual({
      days: 30,
      custom: null,
      stat: "p90",
    });
    expect(seen.current!.choose).toBe(choose);
    choose({ days: 14, custom: null });
    expect(queries().at(-1)).toEqual({ percentile: "p90", timeRange: "14" });
    await settleWrites();
    // After settling, a later write rebases on external navigation.
    mockQuery = { timeRange: "30" };
    draw();
    choose({ stat: "p50" });
    expect(queries().at(-1)).toEqual({ timeRange: "30", percentile: "p50" });
    await settleWrites();
  });

  test("a write that lands while a later one is on its way leaves that one be", async () => {
    draw();
    const { choose } = seen.current!;
    choose({ stat: "p90" });
    choose({ days: 30, custom: null });
    await settleWrites("land", 1);
    expect(mockQuery).toEqual({ percentile: "p90" });
    choose({ stat: "p99" });
    expect(queries().at(-1)).toEqual({ percentile: "p99", timeRange: "30" });
    await settleWrites();
    expect(seen.current!.choice).toEqual({
      days: 30,
      custom: null,
      stat: "p99",
    });
  });

  test("a write that did not land says so, and is not held against the next", async () => {
    draw();
    for (const how of ["fail", "giveUp"] as const) {
      const write = seen.current!.choose({ stat: "p90" });
      await settleWrites(how);
      await expect(write).resolves.toBe(false);
      expect(seen.current!.choice.stat).toBe("avg");
    }
    seen.current!.choose({ days: 30, custom: null });
    expect(queries().at(-1)).toEqual({ timeRange: "30" });
    await settleWrites();
  });
});
