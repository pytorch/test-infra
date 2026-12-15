import { QueueWaitRow } from "lib/ciMetrics/data";
import { durationText, int } from "lib/ciMetrics/format";

// What the queue tables and the queue history cover: every repository of the
// listed orgs (repo = "" means all of them), so the summary, the job list it
// drills into and the history always cover the same repos. Keep in sync with
// scripts/updateQueueTimes.mjs, which snapshots the same scope.
export const QUEUED_JOBS_SCOPE = {
  orgs: ["pytorch", "meta-pytorch"],
  repo: "",
};

/* ── Queued Jobs by Machine Type ── */

// Classifier columns (live_*, stale_*) may be absent on older deploys.
export interface QueuedByLabelRow {
  machine_type: string;
  count: number;
  avg_queue_s: number;
  live_count?: number;
  live_max_queue_s?: number;
  stale_count?: number;
  oldest_stale_s?: number;
}

export interface MachineRow {
  machineType: string;
  count: number;
  queueSeconds: number;
}

export interface MachineQueue {
  rows: MachineRow[];
  // False when the payload lacks valid classifier columns (raw figures shown).
  canLeaveOutStuck: boolean;
  leftOut: boolean;
  stuckJobs: number;
  oldestStuckSeconds: number;
  hiddenTypes: string[];
}

// A payload without the classifier's columns (a mixed-version deploy, or a
// response cached from before they existed) must not be filtered against
// fields that are not there, which would put NaN in every cell. Number(null),
// Number("") and Number(false) are all a finite 0, so a presence test has to
// reject those shapes rather than coerce them. Every field checked with this
// is a COUNTIf or a DATE_DIFF in seconds, so a negative or fractional one is
// not a number this table can show.
const isCount = (value: unknown) =>
  (typeof value === "number" ||
    (typeof value === "string" && value.trim() !== "")) &&
  Number.isSafeInteger(Number(value)) &&
  Number(value) >= 0;

// "Queued Jobs by Machine Type", with the jobs whose workflow run looks
// abandoned by GitHub left out unless `countStuck`.
//
// Those jobs are real rows that in all likelihood no runner will pick up, and
// they can sit in the table for a week showing multi-day queue times for a
// pool that is healthy. Leaving them out is the default, because the number a
// reader wants is "how long is the wait right now". A machine type with
// nothing left once they are gone has no queue to report, so its row is
// dropped rather than shown as a zero.
//
// It is only a guess (see clickhouse_queries/queued_jobs_by_label/query.sql
// for what the classifier can and cannot establish), so it never acts
// unannounced: the caller says how many jobs were left out, how old, and
// names every machine type that left the table with them.
export function machineQueue(
  rows: QueuedByLabelRow[],
  countStuck: boolean
): MachineQueue {
  const canLeaveOutStuck =
    rows.length > 0 &&
    rows.every(
      (row) =>
        row != null &&
        typeof row === "object" &&
        (["count", "live_count", "live_max_queue_s", "stale_count"] as const)
          .map((field) => row[field])
          .every(isCount) &&
        // Only required where it will be read, but required there: the
        // promise is to say how many jobs were left out AND how old, and a
        // missing age would quietly read as zero.
        (Number(row.stale_count) === 0 || isCount(row.oldest_stale_s)) &&
        // The query defines these as COUNT(*), COUNTIf(NOT is_stale) and
        // COUNTIf(is_stale) over one population, so this always holds. If it
        // does not, the payload is not the one this was written for.
        Number(row.live_count) + Number(row.stale_count) === Number(row.count)
    );
  const leftOut = canLeaveOutStuck && !countStuck;
  const shown = rows
    .filter((row) => row != null && typeof row === "object")
    .map((row) => ({
      machineType: String(row.machine_type),
      count: leftOut ? Number(row.live_count) : Number(row.count),
      queueSeconds: leftOut
        ? Number(row.live_max_queue_s)
        : Number(row.avg_queue_s),
    }));
  return {
    rows: leftOut ? shown.filter((row) => row.count > 0) : shown,
    canLeaveOutStuck,
    leftOut,
    stuckJobs: canLeaveOutStuck
      ? rows.reduce((total, row) => total + Number(row.stale_count), 0)
      : 0,
    // Only rows that contribute a suspected job: a row with none of them is
    // the one whose oldest_stale_s the guard above does not require.
    oldestStuckSeconds: canLeaveOutStuck
      ? rows.reduce(
          (oldest, row) =>
            Number(row.stale_count) > 0
              ? Math.max(oldest, Number(row.oldest_stale_s))
              : oldest,
          0
        )
      : 0,
    hiddenTypes: leftOut
      ? shown.filter((row) => row.count === 0).map((row) => row.machineType)
      : [],
  };
}

export function hiddenTypesText(types: string[]): string {
  return types.length <= 3
    ? types.join(", ")
    : `${types.slice(0, 3).join(", ")} and ${types.length - 3} more`;
}

export const STUCK_TIP =
  "A queued job is called stuck when its workflow run is over 6h old and has never been updated, the job itself never reached a runner, and some other job asking for exactly the same labels did reach one in the last hour. Labels are not the whole of what a job is scheduled against, so this can be wrong in either direction.";

/* ── Queue times historical ── */

// What a cell of the grid tables under its machine type's longest wait: the
// bucket's jobs in three groups, by where each stood when the bucket ended.
// Every cell has the same rows and columns, zeros included. Count and Queue
// time are the live table's: a group's jobs and the longest any of them had
// waited; Repo is that job's repository.
export const QUEUE_CELL_HEAD = [
  { label: "" },
  { label: "Count" },
  { label: "Queue time" },
  { label: "Repo", text: true },
];

export function queueCellTable(
  cell: QueueWaitRow | null
): { cells: string[]; faint: boolean }[] {
  const group = (
    name: string,
    jobs: number | undefined,
    seconds: number | undefined,
    repo: string | undefined
  ) => {
    const count = Number(jobs ?? 0);
    return {
      cells: [
        name,
        int(count),
        count > 0 ? durationText(Number(seconds)) : "—",
        (count > 0 && repoText(repo)) || "—",
      ],
      faint: count === 0,
    };
  };
  return [
    group("Started", cell?.started, cell?.started_s, cell?.started_repo),
    group(
      "Never started",
      cell?.never_started,
      cell?.never_started_s,
      cell?.never_started_repo
    ),
    group("Queued", cell?.queued, cell?.queued_s, cell?.queued_repo),
  ];
}

/* ── Jobs in Queue ── */

export interface QueuedJobRow {
  queue_s: number;
  repo: string;
  name: string;
  html_url: string;
  machine_type: string;
  head_sha: string;
  head_branch: string;
  event: string;
  source_type: string;
  ciflow_id: string | null;
  is_stale: number | boolean;
}

export function splitJobName(name: string): { workflow: string; job: string } {
  const at = name.indexOf(" / ");
  return at < 0
    ? { workflow: "", job: name }
    : { workflow: name.slice(0, at), job: name.slice(at + 3) };
}

// A repository as the table names it: the owner dropped for pytorch's own,
// so that meta-pytorch's stay told apart ("vision", "meta-pytorch/monarch").
export function repoText(repo: string | null | undefined): string {
  if (!repo) return "";
  return repo.startsWith("pytorch/") ? repo.substring(8) : repo;
}

interface JobSource {
  // Prefix before the link, if any: "ciflow", "main push", "main schedule".
  words: string;
  text: string;
  href: string;
}

export function jobSource(row: QueuedJobRow): JobSource {
  const fullSha = row.head_sha || "";
  const sha = fullSha.substring(0, 7);
  const repo = row.repo || "pytorch/pytorch";
  const commit = `https://hud.pytorch.org/${repo}/commit/${fullSha}`;
  if (row.source_type === "autorevert") {
    return { words: "autorevert restart", text: sha, href: commit };
  }
  if (row.source_type === "ciflow" && row.ciflow_id) {
    // ciflow_id is the pull request's number for ciflow/trunk/* tags. Some
    // repositories tag a commit instead (ciflow/trunk/<sha>), and a sha is
    // no pull request to link to.
    return /^\d+$/.test(row.ciflow_id)
      ? {
          words: "ciflow",
          text: `#${row.ciflow_id}`,
          href: `https://github.com/${repo}/pull/${row.ciflow_id}`,
        }
      : { words: "ciflow", text: sha, href: commit };
  }
  if (row.source_type === "main") {
    // The query's "main" covers runs on main or triggered by push (schedules,
    // release pushes, etc.), so use the row's own branch and event.
    const words = [row.head_branch, row.event].filter(Boolean).join(" ");
    return { words, text: sha, href: commit };
  }
  return { words: "", text: sha, href: commit };
}

export function jobSourceText(row: QueuedJobRow): string {
  const source = jobSource(row);
  return source.words ? `${source.words} ${source.text}` : source.text;
}
