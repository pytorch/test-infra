import {
  jobSource,
  jobSourceText,
  machineQueue,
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
