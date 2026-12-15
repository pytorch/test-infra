import { QueueWaitRow } from "lib/ciMetrics/data";
import {
  jobSource,
  jobSourceText,
  machineQueue,
  QUEUE_CELL_HEAD,
  queueCellTable,
  QueuedJobRow,
  splitJobName,
} from "lib/ciMetrics/queue";

const row = (
  machine_type: string,
  live: number,
  stale: number,
  values = {}
) => ({
  machine_type,
  count: live + stale,
  avg_queue_s: stale ? 90000 : 600,
  live_count: live,
  live_max_queue_s: live ? 600 : 0,
  stale_count: stale,
  oldest_stale_s: stale ? 90000 : 0,
  ...values,
});

describe("Queued Jobs by Machine Type", () => {
  test("jobs that look stuck are left out, and the table says what it hid", () => {
    const queue = machineQueue(
      [row("a", 5, 0), row("b", 2, 3), row("only-stuck", 0, 4)],
      false
    );
    expect(queue.canLeaveOutStuck).toBe(true);
    expect(queue.leftOut).toBe(true);
    expect(queue.stuckJobs).toBe(7);
    expect(queue.oldestStuckSeconds).toBe(90000);
    // A machine type with nothing left is dropped rather than shown as 0.
    expect(queue.rows).toEqual([
      { machineType: "a", count: 5, queueSeconds: 600 },
      { machineType: "b", count: 2, queueSeconds: 600 },
    ]);
    expect(queue.hiddenTypes).toEqual(["only-stuck"]);
  });

  test("one click counts them again", () => {
    const queue = machineQueue([row("b", 2, 3), row("only-stuck", 0, 4)], true);
    expect(queue.leftOut).toBe(false);
    expect(queue.stuckJobs).toBe(7);
    expect(queue.rows).toEqual([
      { machineType: "b", count: 5, queueSeconds: 90000 },
      { machineType: "only-stuck", count: 4, queueSeconds: 90000 },
    ]);
    expect(queue.hiddenTypes).toEqual([]);
  });

  test("a payload without the classifier's columns is shown as it is", () => {
    const old = [{ machine_type: "a", count: 5, avg_queue_s: 700 }];
    const queue = machineQueue(old, false);
    expect(queue.canLeaveOutStuck).toBe(false);
    expect(queue.leftOut).toBe(false);
    expect(queue.stuckJobs).toBe(0);
    expect(queue.rows).toEqual([
      { machineType: "a", count: 5, queueSeconds: 700 },
    ]);

    for (const bad of [
      row("a", 5, 1, { count: 99 }),
      row("a", 5, 1, { live_count: null }),
      row("a", 5, 1, { stale_count: -1 }),
      row("a", 5, 1, { oldest_stale_s: "" }),
    ]) {
      expect(machineQueue([bad as never], false).canLeaveOutStuck).toBe(false);
    }
    expect(machineQueue([], false).canLeaveOutStuck).toBe(false);
  });
});

describe("Queue times historical", () => {
  const cell = (values: Partial<QueueWaitRow>): QueueWaitRow => ({
    bucket: "2026-12-13T20:00:00Z",
    machine_type: "nv-l-arm64grace-16-200-gb300",
    started: 0,
    started_s: 0,
    started_repo: "",
    never_started: 0,
    never_started_s: 0,
    never_started_repo: "",
    queued: 0,
    queued_s: 0,
    queued_repo: "",
    ...values,
  });
  const none = (name: string) => ({
    cells: [name, "0", "—", "—"],
    faint: true,
  });

  test("a cell tables its jobs in the same three rows, whatever they did", () => {
    // A pool that started its jobs in seconds while another repository's job
    // sat for a day.
    expect(
      queueCellTable(
        cell({
          started: 19,
          started_s: 15,
          started_repo: "pytorch/pytorch",
          queued: 1,
          queued_s: 82440,
          queued_repo: "pytorch/helion",
        })
      )
    ).toEqual([
      { cells: ["Started", "19", "15.0s", "pytorch"], faint: false },
      none("Never started"),
      { cells: ["Queued", "1", "22.9h", "helion"], faint: false },
    ]);
    // Every group filled: counts by the thousand, another org's repository
    // by its full name.
    expect(
      queueCellTable(
        cell({
          started: 1204,
          started_s: 7200,
          started_repo: "pytorch/pytorch",
          never_started: 1,
          never_started_s: 86401,
          never_started_repo: "meta-pytorch/data",
          queued: 2,
          queued_s: 600,
          queued_repo: "pytorch/vision",
        })
      )
    ).toEqual([
      { cells: ["Started", "1,204", "2.0h", "pytorch"], faint: false },
      {
        cells: ["Never started", "1", "1.0d", "meta-pytorch/data"],
        faint: false,
      },
      { cells: ["Queued", "2", "10.0m", "vision"], faint: false },
    ]);
    // The heads the rows are read under.
    expect(QUEUE_CELL_HEAD.map((column) => column.label)).toEqual([
      "",
      "Count",
      "Queue time",
      "Repo",
    ]);
  });

  test("a bucket without jobs is the same table of zeros", () => {
    const empty = [none("Started"), none("Never started"), none("Queued")];
    expect(queueCellTable(null)).toEqual(empty);
    expect(queueCellTable(cell({}))).toEqual(empty);
    // A group without a job says nothing of a wait or a repository, even if
    // the row carries them.
    expect(
      queueCellTable(cell({ queued: 0, queued_s: 900, queued_repo: "x/y" }))
    ).toEqual(empty);
    // Figures that arrive as text read the same.
    expect(
      queueCellTable(
        cell({
          queued: "3" as never,
          queued_s: "5400" as never,
          queued_repo: "pytorch/vision",
        })
      )[2]
    ).toEqual({ cells: ["Queued", "3", "1.5h", "vision"], faint: false });
  });
});

describe("Jobs in Queue", () => {
  const job = (values: Partial<QueuedJobRow>): QueuedJobRow => ({
    queue_s: 60,
    repo: "pytorch/pytorch",
    name: "pull / linux-jammy / build",
    html_url: "https://github.com/pytorch/pytorch/actions/runs/1/job/2",
    machine_type: "linux.2xlarge",
    head_sha: "0123456789abcdef",
    head_branch: "main",
    event: "push",
    source_type: "other",
    ciflow_id: null,
    is_stale: 0,
    ...values,
  });

  test("a job's name is its workflow and the rest", () => {
    expect(splitJobName("pull / linux-jammy / build")).toEqual({
      workflow: "pull",
      job: "linux-jammy / build",
    });
    expect(splitJobName("lonely")).toEqual({ workflow: "", job: "lonely" });
  });

  test("where a job came from, and where its link leads", () => {
    expect(
      jobSource(job({ source_type: "ciflow", ciflow_id: "12345" }))
    ).toEqual({
      words: "ciflow",
      text: "#12345",
      href: "https://github.com/pytorch/pytorch/pull/12345",
    });
    expect(jobSource(job({ source_type: "main" }))).toEqual({
      words: "main push",
      text: "0123456",
      href: "https://hud.pytorch.org/pytorch/pytorch/commit/0123456789abcdef",
    });
    // The query tags any main or push run as "main", so the label uses branch + event.
    expect(jobSourceText(job({ source_type: "main", event: "schedule" }))).toBe(
      "main schedule 0123456"
    );
    expect(
      jobSourceText(job({ source_type: "main", head_branch: "nightly" }))
    ).toBe("nightly push 0123456");
    // A ciflow tag on a commit SHA links to the commit, not a PR.
    expect(
      jobSource(job({ source_type: "ciflow", ciflow_id: "0123456789abcdef" }))
    ).toEqual({
      words: "ciflow",
      text: "0123456",
      href: "https://hud.pytorch.org/pytorch/pytorch/commit/0123456789abcdef",
    });
    expect(jobSourceText(job({ source_type: "autorevert" }))).toBe(
      "autorevert restart 0123456"
    );
    expect(jobSourceText(job({ source_type: "ciflow" }))).toBe("0123456");
    expect(
      jobSource(job({ repo: "meta-pytorch/monarch", source_type: "other" }))
        .href
    ).toBe(
      "https://hud.pytorch.org/meta-pytorch/monarch/commit/0123456789abcdef"
    );
  });
});
