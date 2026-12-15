import fs from "fs";
import path from "path";

const queryPath = path.join(
  __dirname,
  "..",
  "clickhouse_queries",
  "crcr_release_summary",
  "query.sql"
);

describe("crcr_release_summary query", () => {
  const query = fs.readFileSync(queryPath, "utf8");

  it("scopes results to the newest recorded release candidate event streams", () => {
    expect(query).toContain("event_type = 'release'");
    expect(query).toContain("WITH recent_releases AS");
    expect(query).toContain("LIMIT 5");
    expect(query).toContain("release IN (SELECT release FROM recent_releases)");
    expect(query).toContain("rc != ''");
    expect(query).toContain("status = 'completed'");
    expect(query).not.toContain("now()");
  });

  it("uses each downstream repository's newest completed run per release candidate", () => {
    expect(query).toContain("WITH completed_runs AS");
    expect(query).toContain("latest_runs AS");
    expect(query).toContain("argMax(run_id, tuple(last_started_at, run_id))");
    expect(query).toContain("GROUP BY downstream_repo, release, rc");
    expect(query).toContain("(downstream_repo, release, rc, run_id) IN");
  });

  it("retains only the final attempt for each job in that run", () => {
    expect(query).toContain("latest_attempts AS");
    expect(query).toContain("max(run_attempt) AS max_attempt");
    expect(query).toContain(
      "(downstream_repo, release, rc, run_id, job_name, run_attempt) IN"
    );
  });
});
