import {
  ARTIFACT_SEEK_KEYS,
  buildArtifactsQuery,
  buildArtifactSummaryQuery,
  buildNewestRcQuery,
  listArtifacts,
} from "lib/api/releases/artifacts";
import {
  artifactCursorMatchesQuery,
  decodeArtifactCursor,
  encodeArtifactCursor,
} from "lib/api/releases/cursor";
import {
  ArtifactQuery,
  ArtifactQuerySchema,
} from "lib/api/releases/parameters";
import { ArtifactPageSchema } from "lib/api/releases/types";
import { queryClickhouse } from "lib/clickhouse";

jest.mock("lib/clickhouse", () => ({ queryClickhouse: jest.fn() }));
const query = queryClickhouse as jest.Mock;

function artifactQuery(extra: Partial<ArtifactQuery> = {}): ArtifactQuery {
  return ArtifactQuerySchema.parse({ version: "2.16.0", ...extra });
}

function dbRow(extra: Record<string, unknown> = {}) {
  return {
    channel: "test",
    rc: "rc1",
    package_type: "wheel",
    project: "torch",
    accelerator: "cu130",
    python: "3.14",
    os: "linux",
    arch: "x86_64",
    source: "download.pytorch.org",
    variant: "",
    verdict: "present",
    expected_url:
      "https://download.pytorch.org/whl/test/cu130/torch-2.16.0-cp314.whl",
    observed_url:
      "https://download.pytorch.org/whl/test/cu130/torch-2.16.0-cp314.whl",
    http_status: 200,
    size_bytes: "600000000",
    vs_previous_pct: 1.5,
    verdict_rank: 3,
    ...extra,
  };
}

describe("the artifact page query", () => {
  test("reads each source's latest collection before selecting artifact coordinates", () => {
    const { sql, params } = buildArtifactsQuery(artifactQuery(), null, 50);
    expect(sql).toContain("misc.release_artifact_observation");
    expect(sql).toContain("ORDER BY observed_at DESC");
    expect(sql).toContain(
      "LIMIT 1 BY channel, package_type, project, accelerator, python, os, arch, source, variant"
    );
    expect(params).toMatchObject({ release: "2.16.0", entries_limit: 51 });
    expect(sql).not.toContain("{channel");
    expect(sql).toContain(
      "max((observed_at, run_id)) OVER (PARTITION BY channel, rc, source)"
    );
    expect(sql).toContain("WHERE (observed_at, run_id) = latest_snapshot");
  });

  test("filters by channel, package and os, and by verdict outside the latest-row read", () => {
    const { sql, params } = buildArtifactsQuery(
      artifactQuery({
        channel: "test",
        package: "wheel",
        os: "linux",
        verdict: "missing",
      }),
      null,
      10
    );
    expect(sql).toContain("channel = {channel: String}");
    expect(sql).toContain("package_type = {package: String}");
    expect(sql).toContain("os = {os: String}");
    expect(sql).toContain("verdict = {verdict: String}");
    expect(params).toMatchObject({
      channel: "test",
      package: "wheel",
      os: "linux",
      verdict: "missing",
    });
    for (const filter of [
      "package_type = {package: String}",
      "os = {os: String}",
    ]) {
      expect(sql.indexOf(filter)).toBeGreaterThan(
        sql.indexOf("WHERE (observed_at, run_id) = latest_snapshot")
      );
    }
    // the verdict narrows the rows of the latest read, so it comes after it
    expect(sql.indexOf("verdict = {verdict: String}")).toBeGreaterThan(
      sql.indexOf("LIMIT 1 BY")
    );
  });

  test("reads one release candidate's observations, and every release-channel one", () => {
    const { sql, params } = buildArtifactsQuery(
      artifactQuery({ rc: "rc3" }),
      null,
      10
    );
    expect(sql).toContain("(rc = '' OR rc = {rc: String})");
    expect(params).toMatchObject({ rc: "rc3" });
    // the release candidate narrows the observations the latest one is chosen from
    expect(sql.indexOf("(rc = '' OR rc = {rc: String})")).toBeLessThan(
      sql.indexOf("LIMIT 1 BY")
    );
    const none = buildArtifactsQuery(artifactQuery(), null, 10);
    expect(none.sql).not.toContain("{rc");
    expect(
      buildArtifactSummaryQuery(artifactQuery({ rc: "rc3" })).sql
    ).toContain("rc = {rc: String}");
  });

  test("the newest release candidate is chosen by number, so rc10 follows rc9", () => {
    const { sql, params } = buildNewestRcQuery("2.16.0");
    expect(sql).toContain("rc != ''");
    expect(sql).toContain(
      "ORDER BY toUInt32OrZero(replaceRegexpOne(rc, '^rc', '')) DESC"
    );
    expect(params).toEqual({ release: "2.16.0" });
  });

  test("an rc that is not rcN is rejected", () => {
    expect(
      ArtifactQuerySchema.safeParse({ version: "2.16.0", rc: "latest" }).success
    ).toBe(false);
    expect(
      ArtifactQuerySchema.safeParse({ version: "2.16.0", rc: "rc10" }).success
    ).toBe(true);
  });

  test("lists problems first and breaks ties by the artifact's coordinates", () => {
    expect(ARTIFACT_SEEK_KEYS.map((k) => k.column)).toEqual([
      "verdict_rank",
      "channel",
      "package_type",
      "project",
      "accelerator",
      "python",
      "os",
      "arch",
      "source",
      "variant",
    ]);
    const { sql } = buildArtifactsQuery(artifactQuery(), null, 5);
    expect(sql).toContain(
      "multiIf(verdict = 'missing', 0, verdict = 'size_anomalous', 1, verdict = 'unexpected', 2, 3)"
    );
    expect(sql).toContain(
      "ORDER BY verdict_rank ASC, channel ASC, package_type ASC"
    );
  });

  test("seeks past the cursor's position, and reverses for a previous page", () => {
    const position = {
      values: [
        0,
        "test",
        "wheel",
        "torch",
        "cu130",
        "3.14",
        "linux",
        "x86_64",
        "download.pytorch.org",
        "",
      ] as any,
    };
    const base = {
      version: 1 as const,
      resource: "release-artifacts" as const,
      query: { version: "2.16.0" },
      position,
    };
    const next = buildArtifactsQuery(
      artifactQuery(),
      { ...base, direction: "next" } as any,
      5
    );
    expect(next.sql).toContain("verdict_rank > {cursor_0: UInt8}");
    expect(next.params).toMatchObject({
      cursor_0: 0,
      cursor_1: "test",
      cursor_7: "x86_64",
      cursor_8: "download.pytorch.org",
      cursor_9: "",
    });
    const previous = buildArtifactsQuery(
      artifactQuery(),
      { ...base, direction: "previous" } as any,
      5
    );
    expect(previous.sql).toContain("verdict_rank < {cursor_0: UInt8}");
    expect(previous.sql).toContain("ORDER BY verdict_rank DESC, channel DESC");
  });

  test("the summary counts the latest observation of every artifact that matches channel, package and os", () => {
    const { sql, params } = buildArtifactSummaryQuery(
      artifactQuery({ channel: "release", verdict: "missing", limit: 5 })
    );
    expect(sql).toContain("GROUP BY verdict");
    expect(sql).toContain("channel = {channel: String}");
    expect(sql).not.toContain("{verdict");
    expect(params).toEqual({ release: "2.16.0", channel: "release" });
  });
});

describe("cursors", () => {
  const cursor = {
    version: 1 as const,
    resource: "release-artifacts" as const,
    direction: "next" as const,
    query: { version: "2.16.0" },
    position: {
      values: [
        0,
        "test",
        "wheel",
        "torch",
        "cu130",
        "3.14",
        "linux",
        "x86_64",
        "download.pytorch.org",
        "",
      ] as any,
    },
  };

  test("round-trip and bind the query except the page size", () => {
    const decoded = decodeArtifactCursor(encodeArtifactCursor(cursor));
    expect(decoded).toEqual(cursor);
    expect(
      artifactCursorMatchesQuery(decoded!, artifactQuery({ limit: 7 }))
    ).toBe(true);
    expect(
      artifactCursorMatchesQuery(decoded!, artifactQuery({ channel: "test" }))
    ).toBe(false);
    expect(
      artifactCursorMatchesQuery(
        decoded!,
        ArtifactQuerySchema.parse({ version: "2.15.1" })
      )
    ).toBe(false);
  });

  test("a token that does not decode, or is not for this resource, is null", () => {
    expect(decodeArtifactCursor("not a token")).toBeNull();
    expect(
      decodeArtifactCursor(Buffer.from("{}").toString("base64url"))
    ).toBeNull();
    const other = Buffer.from(
      JSON.stringify({ ...cursor, resource: "commit-runs" })
    ).toString("base64url");
    expect(decodeArtifactCursor(other)).toBeNull();
    const short = Buffer.from(
      JSON.stringify({ ...cursor, position: { values: [0, "test"] } })
    ).toString("base64url");
    expect(decodeArtifactCursor(short)).toBeNull();
  });
});

describe("listArtifacts", () => {
  beforeEach(() => query.mockReset());

  function answer(rows: any[], summary: any[] = [], newest: any[] = []) {
    query.mockImplementation(async (sql: string) =>
      sql.includes("toUInt32OrZero")
        ? newest
        : sql.includes("GROUP BY verdict")
        ? summary
        : rows
    );
  }

  test("preserves publication sources at the same coordinates across a page boundary", async () => {
    answer([
      dbRow({ source: "download.pytorch.org" }),
      dbRow({ source: "pypi" }),
    ]);
    const first = await listArtifacts({
      query: artifactQuery({ limit: 1 }),
      cursor: null,
    });
    expect(first.rows[0].source).toBe("download.pytorch.org");
    const cursor = decodeArtifactCursor(first.next_cursor!);
    expect(cursor?.position.values.slice(-2)).toEqual([
      "download.pytorch.org",
      "",
    ]);
    const next = buildArtifactsQuery(artifactQuery(), cursor, 1);
    expect(next.sql).toContain("source > {cursor_8: String}");
    expect(next.params.cursor_8).toBe("download.pytorch.org");
  });

  test("preserves Docker variants and excludes unexpected publications from the expected total", async () => {
    answer(
      [
        dbRow({ source: "dockerhub", variant: "cudnn9-devel" }),
        dbRow({ source: "dockerhub", variant: "cudnn9-runtime" }),
      ],
      [
        { verdict: "present", artifacts: "2" },
        { verdict: "unexpected", artifacts: "1" },
      ]
    );
    const page = await listArtifacts({ query: artifactQuery(), cursor: null });
    expect(page.rows.map((row) => row.variant)).toEqual([
      "cudnn9-devel",
      "cudnn9-runtime",
    ]);
    expect(page.summary.expected).toBe(2);
    expect(page.summary.unexpected).toBe(1);
  });

  test("answers the counts and the rows in the response schema", async () => {
    answer(
      [
        dbRow({
          verdict: "missing",
          verdict_rank: 0,
          http_status: 404,
          size_bytes: null,
          vs_previous_pct: null,
          observed_url: "",
        }),
        dbRow({ accelerator: "cpu" }),
      ],
      [
        { verdict: "present", artifacts: "81" },
        { verdict: "missing", artifacts: "2" },
        { verdict: "size_anomalous", artifacts: "1" },
      ]
    );
    const page = await listArtifacts({ query: artifactQuery(), cursor: null });
    const { next_cursor, previous_cursor, ...body } = page;
    expect(next_cursor).toBeNull();
    expect(previous_cursor).toBeNull();
    expect(
      ArtifactPageSchema.parse({
        ...body,
        pagination: { next: null, previous: null },
      })
    ).toBeTruthy();
    expect(body.summary).toEqual({
      expected: 84,
      present: 81,
      missing: 2,
      size_anomalous: 1,
      unexpected: 0,
    });
    expect(body.rows[0]).toEqual({
      package: "wheel",
      project: "torch",
      channel: "test",
      rc: "rc1",
      accelerator: "cu130",
      python: "3.14",
      os: "linux",
      arch: "x86_64",
      source: "download.pytorch.org",
      variant: "",
      verdict: "missing",
      size_bytes: null,
      vs_previous_pct: null,
      // a missing artifact is evidenced by where it was expected
      evidence: {
        url: "https://download.pytorch.org/whl/test/cu130/torch-2.16.0-cp314.whl",
        http_status: 404,
      },
    });
    expect(body.rows[1]).toMatchObject({
      size_bytes: 600000000,
      vs_previous_pct: 1.5,
      verdict: "present",
    });
  });

  test("lists the newest release candidate when none is asked for, and says which", async () => {
    answer([dbRow()], [], [{ rc: "rc3" }]);
    const page = await listArtifacts({ query: artifactQuery(), cursor: null });
    expect(page.rc).toBe("rc3");
    // the rows and the counts are both read for it
    const reads = query.mock.calls.filter(
      ([sql]) => !sql.includes("toUInt32OrZero")
    );
    expect(reads).toHaveLength(2);
    for (const [, params] of reads) expect(params).toMatchObject({ rc: "rc3" });
  });

  test("a release candidate that is asked for is used without looking for the newest", async () => {
    answer([dbRow({ rc: "rc2" })], [], [{ rc: "rc3" }]);
    const page = await listArtifacts({
      query: artifactQuery({ rc: "rc2" }),
      cursor: null,
    });
    expect(page.rc).toBe("rc2");
    expect(
      query.mock.calls.some(([sql]) => sql.includes("toUInt32OrZero"))
    ).toBe(false);
  });

  test("a release with no release candidate has a null rc and an unscoped read", async () => {
    answer([dbRow({ channel: "release", rc: "" })]);
    const page = await listArtifacts({ query: artifactQuery(), cursor: null });
    expect(page.rc).toBeNull();
    expect(page.rows[0].rc).toBeNull();
    for (const [sql] of query.mock.calls) expect(sql).not.toContain("{rc");
  });

  test("rounds the change against the previous release to two decimals", async () => {
    // Float32 values as they reach the handler from ClickHouse
    answer([
      dbRow({ vs_previous_pct: 7.7799997 }),
      dbRow({ vs_previous_pct: 5.7200003 }),
      dbRow({ vs_previous_pct: -3.6300001 }),
      dbRow({ vs_previous_pct: 24.27 }),
      dbRow({ vs_previous_pct: 0 }),
      dbRow({ vs_previous_pct: null }),
    ]);
    const page = await listArtifacts({ query: artifactQuery(), cursor: null });
    expect(page.rows.map((row) => row.vs_previous_pct)).toEqual([
      7.78,
      5.72,
      -3.63,
      24.27,
      0,
      null,
    ]);
  });

  test("an empty release answers zero counts and no rows", async () => {
    answer([], []);
    const page = await listArtifacts({ query: artifactQuery(), cursor: null });
    expect(page.summary).toEqual({
      expected: 0,
      present: 0,
      missing: 0,
      size_anomalous: 0,
      unexpected: 0,
    });
    expect(page.rows).toEqual([]);
    expect(page.next_cursor).toBeNull();
  });

  test("a full page has a next cursor at its last row, and none before the first page", async () => {
    const rows = [
      dbRow({ accelerator: "cpu", verdict_rank: 3 }),
      dbRow({ accelerator: "cu130", verdict_rank: 3 }),
      dbRow({ accelerator: "cu132", verdict_rank: 3 }),
    ];
    answer(rows);
    const page = await listArtifacts({
      query: artifactQuery({ limit: 2 }),
      cursor: null,
    });
    expect(page.rows).toHaveLength(2);
    expect(page.previous_cursor).toBeNull();
    const next = decodeArtifactCursor(page.next_cursor!);
    expect(next).toMatchObject({
      direction: "next",
      resource: "release-artifacts",
      query: { version: "2.16.0" },
      position: {
        values: [
          3,
          "test",
          "wheel",
          "torch",
          "cu130",
          "3.14",
          "linux",
          "x86_64",
          "download.pytorch.org",
          "",
        ],
      },
    });
  });

  test("a later page probes the other direction for a previous cursor", async () => {
    const cursor = decodeArtifactCursor(
      encodeArtifactCursor({
        version: 1,
        resource: "release-artifacts",
        direction: "next",
        query: { version: "2.16.0" },
        position: {
          values: [
            3,
            "test",
            "wheel",
            "torch",
            "cu130",
            "3.14",
            "linux",
            "x86_64",
            "download.pytorch.org",
            "",
          ],
        },
      })
    );
    answer([dbRow({ accelerator: "cu132" })]);
    const page = await listArtifacts({
      query: artifactQuery({ limit: 2 }),
      cursor,
    });
    expect(page.next_cursor).toBeNull();
    expect(decodeArtifactCursor(page.previous_cursor!)).toMatchObject({
      direction: "previous",
    });
  });
});
