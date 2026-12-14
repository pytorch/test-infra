import { execFileSync } from "child_process";
import { mkdtempSync, readFileSync, rmSync } from "fs";
import { tmpdir } from "os";
import * as path from "path";

import { listArtifacts } from "lib/api/releases/artifacts";
import { decodeArtifactCursor } from "lib/api/releases/cursor";
import { ArtifactQuerySchema } from "lib/api/releases/parameters";
import { queryClickhouse } from "lib/clickhouse";

jest.mock("lib/clickhouse", () => ({ queryClickhouse: jest.fn() }));

// Run the generated SQL on an isolated local database. Enable with
// CLICKHOUSE_LOCAL_BINARY=/path/to/clickhouse; no production credentials are used.
const binary = process.env.CLICKHOUSE_LOCAL_BINARY;
const integration = binary ? describe : describe.skip;
const schema = readFileSync(
  path.resolve(
    __dirname,
    "../../../../clickhouse_db_schema/misc.release_artifact_observation/schema.sql"
  ),
  "utf8"
).replace(
  /SharedReplacingMergeTree\([^\n]+\)/,
  "ReplacingMergeTree(observed_at)"
);

function row(extra: Record<string, unknown> = {}) {
  return {
    release: "2.16.0",
    channel: "test",
    rc: "rc1",
    source: "download.pytorch.org",
    package_type: "wheel",
    project: "torch",
    accelerator: "cpu",
    python: "3.11",
    os: "linux",
    arch: "x86_64",
    variant: "",
    verdict: "present",
    expected_url: "https://example.test/expected",
    observed_url: "https://example.test/wheel",
    http_status: 200,
    size_bytes: 100,
    vs_previous_pct: 1,
    run_id: "old",
    observed_at: "2026-12-01 10:00:00.000",
    ...extra,
  };
}

function literal(value: unknown): string {
  if (value === null) return "NULL";
  if (typeof value === "number") return String(value);
  return `'${String(value).replace(/\\/g, "\\\\").replace(/'/g, "\\'")}'`;
}

integration("artifact collection snapshots in ClickHouse", () => {
  let rows: ReturnType<typeof row>[];

  beforeEach(() => {
    rows = [];
    (queryClickhouse as jest.Mock).mockImplementation(async (sql, params) => {
      const directory = mkdtempSync(path.join(tmpdir(), "artifact-snapshot-"));
      const columns = Object.keys(row());
      const values = rows
        .map(
          (value) =>
            `(${columns
              .map((column) =>
                literal((value as Record<string, unknown>)[column])
              )
              .join(",")})`
        )
        .join(",\n");
      const settings = Object.entries(params)
        .map(([key, value]) => `SET param_${key} = ${literal(value)};`)
        .join("\n");
      try {
        const output = execFileSync(
          binary!,
          [
            "local",
            "--path",
            directory,
            "--multiquery",
            "--max_threads",
            "2",
            "--background_schedule_pool_size",
            "2",
            "--output_format_json_quote_64bit_integers",
            "0",
          ],
          {
            input: `CREATE DATABASE misc ENGINE = Atomic;\n${schema};\nINSERT INTO misc.release_artifact_observation (${columns.join(
              ","
            )}) VALUES ${values};\n${settings}\n${sql} FORMAT JSONEachRow;`,
            encoding: "utf8",
            timeout: 20_000,
            killSignal: "SIGKILL",
          }
        );
        return output.trim()
          ? output
              .trim()
              .split("\n")
              .map((line) => JSON.parse(line))
          : [];
      } finally {
        rmSync(directory, { recursive: true, force: true });
      }
    });
  });

  async function page(extra: Record<string, unknown> = {}) {
    return listArtifacts({
      query: ArtifactQuerySchema.parse({
        version: "2.16.0",
        rc: "rc1",
        ...extra,
      }),
      cursor: null,
    });
  }

  const current = { run_id: "current", observed_at: "2026-12-02 10:00:00.000" };

  test("removed unexpected files disappear from rows, counts and page boundaries", async () => {
    rows = [
      row({ variant: "torch-2.16.0-py3-none-any.whl", verdict: "unexpected" }),
      row(current),
      row({ ...current, python: "3.12" }),
    ];
    const first = await page({ limit: 1 });
    expect(first.rows).toHaveLength(1);
    expect(first.rows[0].variant).toBe("");
    expect(first.summary.expected).toBe(2);
    expect(first.summary.unexpected).toBe(0);
    expect(first.next_cursor).not.toBeNull();
    const next = await listArtifacts({
      query: ArtifactQuerySchema.parse({
        version: "2.16.0",
        rc: "rc1",
        limit: 1,
      }),
      cursor: decodeArtifactCursor(first.next_cursor!),
    });
    expect(next.rows).toHaveLength(1);
    expect(next.rows[0].python).not.toBe(first.rows[0].python);
    expect(next.next_cursor).toBeNull();
    expect(next.summary).toEqual(first.summary);
  }, 30_000);

  test("removed expectations cannot return through OS, package or verdict filters", async () => {
    rows = [
      row({ os: "windows", accelerator: "cu130", verdict: "missing" }),
      row({
        package_type: "libtorch",
        project: "libtorch",
        python: "",
        variant: "shared-with-deps",
      }),
      row(current),
    ];
    expect((await page({ os: "windows" })).rows).toEqual([]);
    expect((await page({ os: "windows" })).summary.expected).toBe(0);
    expect((await page({ package: "libtorch" })).rows).toEqual([]);
    const missing = await page({ verdict: "missing" });
    expect(missing.rows).toEqual([]);
    expect(missing.summary.expected).toBe(1);
    expect(missing.summary.missing).toBe(0);
  }, 30_000);

  test("sources, channels and RCs select their snapshots independently", async () => {
    rows = [
      row({ source: "pypi", variant: "removed", verdict: "unexpected" }),
      row({
        source: "pypi",
        observed_at: "2026-12-01 11:00:00.000",
        run_id: "pypi",
      }),
      row(current),
      row({
        ...current,
        rc: "rc2",
        observed_at: "2026-12-02 11:00:00.000",
        variant: "other-rc",
      }),
      row({ channel: "release", rc: "", run_id: "ga" }),
    ];
    const result = await page();
    expect(result.rows).toHaveLength(3);
    expect(result.rows.map((value) => value.variant)).toEqual(["", "", ""]);
    expect(result.rows.some((value) => value.source === "pypi")).toBe(true);
    expect(result.rows.some((value) => value.channel === "release")).toBe(true);
    expect(result.summary.expected).toBe(3);
    const newer = await page({ rc: "rc2", channel: "test" });
    expect(newer.rows.map((value) => value.variant)).toEqual(["other-rc"]);
  }, 30_000);

  test("a new collection replaces migration-derived variants and preserves NULLs", async () => {
    const library = {
      package_type: "libtorch",
      project: "libtorch",
      python: "",
    };
    const latest = row({
      ...current,
      ...library,
      variant: "shared-with-deps",
      verdict: "missing",
      observed_url: "",
      http_status: 404,
      size_bytes: null,
      vs_previous_pct: null,
    });
    rows = [
      row({ ...library, variant: "migration-derived", run_id: "backfill" }),
      latest,
      latest,
    ];
    const result = await page();
    expect(result.rows).toHaveLength(1);
    expect(result.rows[0]).toMatchObject({
      variant: "shared-with-deps",
      verdict: "missing",
      size_bytes: null,
      vs_previous_pct: null,
    });
    expect(result.summary.expected).toBe(1);
  }, 30_000);

  test("reusing a workflow run ID does not retain rows from its earlier collection", async () => {
    rows = [
      row({ variant: "removed", verdict: "unexpected", run_id: "same-run" }),
      row({ ...current, run_id: "same-run" }),
    ];
    const result = await page();
    expect(result.rows).toHaveLength(1);
    expect(result.rows[0].variant).toBe("");
    expect(result.summary.unexpected).toBe(0);
  }, 30_000);
});
