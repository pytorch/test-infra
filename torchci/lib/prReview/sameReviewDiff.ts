import type { Octokit } from "octokit";
import { isArrayBuffer } from "util/types";

type Snapshot = { base_sha: string; head_sha: string };

// A cut-off hunk can still end in a newline. Check both ranges, counting
// context on both sides and not counting Git's missing-newline marker.
function completeHunk(hunk: string): boolean {
  const [header, ...lines] = hunk.split("\n");
  const ranges = /^-\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@/.exec(header);
  if (!ranges) {
    return false;
  }
  let oldLines = Number(ranges[1] ?? 1);
  let newLines = Number(ranges[2] ?? 1);
  for (const line of lines) {
    if (line.startsWith(" ")) {
      oldLines--;
      newLines--;
    } else if (line.startsWith("-")) {
      oldLines--;
    } else if (line.startsWith("+")) {
      newLines--;
    } else if (line !== "\\ No newline at end of file") {
      return false;
    }
  }
  return oldLines === 0 && newLines === 0;
}

function reviewPatch(data: unknown): string | null {
  // Octokit returns text or an ArrayBuffer depending on the content type.
  const diff = isArrayBuffer(data) ? Buffer.from(data).toString() : data;
  if (
    typeof diff !== "string" ||
    !diff.startsWith("diff --git ") ||
    !diff.endsWith("\n") ||
    /[\0\uFFFD]/.test(diff) ||
    Buffer.byteLength(diff) >= 500_000
  ) {
    return null;
  }

  // Stay below GitHub's diff limits. Require text hunks for every file
  // except explicit mode-only changes (no binary or omitted patches).
  const files = diff.slice(0, -1).split("\ndiff --git ");
  if (files.length >= 300 || diff.split("\n").length > 20_000) {
    return null;
  }
  for (const file of files) {
    const [header, ...hunks] = file.split("\n@@ ");
    if (/^[^\n]+\nold mode \d{6}\nnew mode \d{6}$/.test(file)) {
      continue;
    }
    if (
      !/\n--- [^\n]+\n\+\+\+ [^\n]+$/.test(header) ||
      !hunks.length ||
      !hunks.every(completeHunk)
    ) {
      return null;
    }
  }

  // Unrelated edits elsewhere in the same file change both blob IDs on
  // rebase. Keep everything else, including modes, context and positions.
  return diff.replace(/\nindex [0-9a-f]+\.\.[0-9a-f]+(?= |\n)/g, "\nindex");
}

export async function sameReviewDiff(
  reader: Octokit,
  owner: string,
  repo: string,
  reviewed: Snapshot,
  current: Snapshot
): Promise<boolean> {
  async function patch({ base_sha, head_sha }: Snapshot) {
    if (!base_sha || !head_sha) {
      return null;
    }
    try {
      // Compare each head against its own merge base, not the two heads.
      const { status, data, headers } = await reader.rest.repos.compareCommits({
        owner,
        repo,
        base: base_sha,
        head: head_sha,
        headers: { accept: "application/vnd.github.diff" },
      });
      if (
        status !== 200 ||
        headers["content-range"] ||
        headers.link?.includes('rel="next"') ||
        headers["x-github-truncated"] === "true"
      ) {
        return null;
      }
      return reviewPatch(data);
    } catch (error) {
      // Unreachable commits, oversized diffs or uncomparable histories.
      // Let rate limits, network failures and server errors reach the cron.
      const { status } = error as { status: number };
      if ([404, 406, 409, 413, 422].includes(status)) {
        return null;
      }
      throw error;
    }
  }

  const previous = await patch(reviewed);
  return previous !== null && previous === (await patch(current));
}
