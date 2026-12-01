import fs from "fs";
import path from "path";

function readSql(queryName: string): string {
  const file = path.resolve(
    __dirname,
    "..",
    "clickhouse_queries",
    queryName,
    "query.sql"
  );
  // Comments are dropped so that only the SQL itself can satisfy the checks.
  return fs.readFileSync(file, "utf8").replace(/--.*$/gm, "");
}

describe.each([
  ["crcr_repo_tenure", 2],
  ["crcr_repo_tenure_summary", 1],
  ["crcr_level_history", 1],
])("%s query", (queryName, tableReads) => {
  it("leaves release runs out of every read of the job table", () => {
    // One piece per read: the text from that FROM up to the next one.
    const reads = readSql(queryName)
      .split(/FROM\s+default\.crcr_workflow_job/)
      .slice(1);

    expect(reads).toHaveLength(tableReads);
    for (const read of reads) {
      expect(read).toMatch(/WHERE[^)]*AND event_type != 'release'/);
    }
  });
});
