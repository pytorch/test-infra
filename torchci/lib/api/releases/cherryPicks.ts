import { RELEASE_DATABASE } from "lib/api/releases/database";
import { isoFromClickhouse } from "lib/api/releases/state";
import type { ReleaseTrackerCherryPicks } from "lib/api/releases/types";
import { CollectedTrackerCherryPicksSchema } from "lib/api/releases/types";
import { queryClickhouse } from "lib/clickhouse";

interface CherryPicksDbRow {
  step_id: string;
  details: string;
  last_checked: string;
}

async function latestCherryPicksRows(
  version: string
): Promise<CherryPicksDbRow[]> {
  return queryClickhouse(
    `
SELECT step_id,
       argMax(details, observed_at) AS details,
       toString(max(observed_at)) AS last_checked
FROM ${RELEASE_DATABASE}.release_event
WHERE release = {release: String}
  AND check_type = 'release_tracker_cherry_picks'
  AND details != ''
GROUP BY step_id
ORDER BY step_id ASC`,
    { release: version },
    "api_release_tracker_cherry_picks"
  );
}

export async function getTrackerCherryPicks(
  version: string
): Promise<ReleaseTrackerCherryPicks> {
  const steps: ReleaseTrackerCherryPicks["steps"] = {};
  for (const row of await latestCherryPicksRows(version)) {
    let collected: unknown;
    try {
      collected = JSON.parse(row.details);
    } catch {
      throw new Error("Release tracker observation has invalid JSON details");
    }
    const parsed = CollectedTrackerCherryPicksSchema.safeParse(collected);
    if (!parsed.success) {
      throw new Error("Release tracker observation has invalid details");
    }
    steps[row.step_id] = {
      ...parsed.data,
      last_checked: isoFromClickhouse(row.last_checked),
    };
  }
  return { version, steps };
}
