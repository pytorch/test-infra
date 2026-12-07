import { RELEASE_DATABASE } from "lib/api/releases/database";
import { isoFromClickhouse } from "lib/api/releases/state";
import type {
  CollectedRevert,
  PendingRevert,
  ReleaseReverts,
} from "lib/api/releases/types";
import { CollectedRevertsSchema } from "lib/api/releases/types";
import { queryClickhouse } from "lib/clickhouse";

const PYTORCH = "https://github.com/pytorch/pytorch";

interface RevertsDbRow {
  details: string;
  last_checked: string;
}

// Every reverts_missing_from_branch step of a collector run records the same details
// object. Read the newest one, as the milestone reader does.
async function latestRevertsRow(version: string): Promise<RevertsDbRow | null> {
  const rows: RevertsDbRow[] = await queryClickhouse(
    `
SELECT details, toString(observed_at) AS last_checked
FROM ${RELEASE_DATABASE}.release_event
WHERE release = {release: String}
  AND check_type = 'reverts_missing_from_branch'
  AND details != ''
ORDER BY observed_at DESC, step_id ASC
LIMIT 1`,
    { release: version },
    "api_release_reverts"
  );
  return rows[0] ?? null;
}

// pytorchmergebot titles a revert Revert "<title> (#N)".
const REVERT_TITLE = /^Revert "(.*?)(?: \(#(\d+)\))?"$/;

export function pendingRevert(collected: CollectedRevert): PendingRevert {
  const match = REVERT_TITLE.exec(collected.title);
  const fromTitle = match?.[2] === undefined ? null : Number(match[2]);
  const number = collected.reverted_pr ?? fromTitle;
  return {
    reverted_pr: number,
    reverted_pr_url: number === null ? null : `${PYTORCH}/pull/${number}`,
    title: match ? match[1] : collected.title,
    revert_commit: collected.commit,
    revert_commit_url: `${PYTORCH}/commit/${collected.commit}`,
    reverted_commit: collected.reverted_commit,
    rc_tags: collected.rc_tags,
    status: collected.status,
  };
}

export async function getReverts(
  version: string,
  configuredBranch: string
): Promise<ReleaseReverts> {
  const row = await latestRevertsRow(version);
  if (row === null) {
    return {
      version,
      branch: configuredBranch,
      reverts_on_main_not_on_branch: null,
      by_status: {},
      pending: [],
      last_checked: null,
    };
  }

  let collected: unknown;
  try {
    collected = JSON.parse(row.details);
  } catch {
    throw new Error("Release reverts observation has invalid JSON details");
  }
  const parsed = CollectedRevertsSchema.safeParse(collected);
  if (!parsed.success) {
    throw new Error("Release reverts observation has invalid details");
  }
  return {
    version,
    branch: parsed.data.branch,
    reverts_on_main_not_on_branch: parsed.data.reverts_on_main_not_on_branch,
    by_status: parsed.data.by_status,
    pending: parsed.data.reverts.map(pendingRevert),
    last_checked: isoFromClickhouse(row.last_checked),
  };
}
