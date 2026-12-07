import { RELEASE_DATABASE } from "lib/api/releases/database";
import { isoFromClickhouse } from "lib/api/releases/state";
import type { ReleaseTrackerCherryPicks } from "lib/api/releases/types";
import { CollectedTrackerCherryPicksSchema } from "lib/api/releases/types";
import { queryClickhouse } from "lib/clickhouse";

interface CherryPicksDbRow {
  details: string;
  last_checked: string;
}

async function latestCherryPicksRow(
  version: string
): Promise<CherryPicksDbRow | null> {
  const rows: CherryPicksDbRow[] = await queryClickhouse(
    `
SELECT details, toString(observed_at) AS last_checked
FROM ${RELEASE_DATABASE}.release_event
WHERE release = {release: String}
  AND check_type = 'release_tracker_cherry_picks'
  AND details != ''
ORDER BY observed_at DESC, step_id ASC
LIMIT 1`,
    { release: version },
    "api_release_tracker_cherry_picks"
  );
  return rows[0] ?? null;
}

export async function getTrackerCherryPicks(
  version: string,
  configuredBranch: string
): Promise<ReleaseTrackerCherryPicks> {
  const row = await latestCherryPicksRow(version);
  if (row === null) {
    return {
      version,
      branch: configuredBranch,
      tracker: null,
      open: [],
      last_checked: null,
    };
  }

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
  return {
    version,
    ...parsed.data,
    last_checked: isoFromClickhouse(row.last_checked),
  };
}
