import { fillTemplate } from "lib/api/releases/config";
import { isoFromClickhouse, StepStateRow } from "lib/api/releases/state";
import type {
  ReleaseBoard,
  ReleaseConfig,
  ReleaseIndex,
  ReleaseStep,
} from "lib/api/releases/types";
import { hudOrigin } from "lib/api/tests/pages/links";

// What the portal shows of a release is computed here from two things: the release's
// resolved config (its steps) and the current state rows from release_event. No I/O.

export interface FoundObject {
  number: number;
  title: string;
  url: string;
}
export interface DiscoveredLinks {
  milestone: FoundObject | null;
  tracker_issue: FoundObject | null;
  validation_issue: FoundObject | null;
}

type Status = ReleaseStep["status"];
type ConfigStep = ReleaseConfig["steps"][number];

const MILESTONES: [string, string][] = [
  ["branch_cut", "Branch cut"],
  ["final_rc", "Final RC"],
  ["ga", "GA"],
];

function rcNumber(rc: string): number {
  const match = /^rc(\d+)$/.exec(rc);
  return match ? Number(match[1]) : -1;
}

// The newest release candidate any step has a state for, or null.
export function currentRc(rows: StepStateRow[]): string | null {
  let newest: string | null = null;
  for (const row of rows) {
    if (row.rc === "") continue;
    if (newest === null || rcNumber(row.rc) > rcNumber(newest)) newest = row.rc;
  }
  return newest;
}

function addDays(date: string, days: number): string {
  const moved = new Date(`${date}T00:00:00Z`);
  moved.setUTCDate(moved.getUTCDate() + days);
  return moved.toISOString().slice(0, 10);
}

function dueDate(config: ReleaseConfig, step: ConfigStep): string | null {
  if (!step.due) return null;
  const date = config.dates[step.due.anchor];
  return date ? addDays(date, step.due.offset_days) : null;
}

export function nextMilestone(
  config: ReleaseConfig,
  now: Date
): { name: string; date: string } | null {
  const today = now.toISOString().slice(0, 10);
  const upcoming = MILESTONES.flatMap(([key, name]) => {
    const date = config.dates[key];
    return date && date >= today ? [{ name, date }] : [];
  });
  upcoming.sort((a, b) => (a.date < b.date ? -1 : a.date > b.date ? 1 : 0));
  return upcoming[0] ?? null;
}

interface StepView extends ReleaseStep {
  phase: number;
}

const STATUSES: Status[] = ["done", "blocked", "in_progress", "todo"];
const NO_LINKS: DiscoveredLinks = {
  milestone: null,
  tracker_issue: null,
  validation_issue: null,
};

// The steps that count: the ones for information only are on the board but are not work.
function counted(views: StepView[]): StepView[] {
  return views.filter((v) => !v.informational);
}

function rowsByKey(rows: StepStateRow[]): Map<string, StepStateRow> {
  return new Map(rows.map((row) => [`${row.step_id}\u0000${row.rc}`, row]));
}

// A step reported by its own workflow (release_pipeline) is recorded once per run, not
// scanned for every RC. Scoped to the RC, it is done for the RC the run was for, and
// once a newer RC is out it is in progress again until a run reports that RC.
interface StepState {
  row: StepStateRow | undefined;
  // the RC an earlier state was recorded for, when it stands in for the current RC's
  earlierRc: string | null;
}

function stepState(
  step: ConfigStep,
  rc: string | null,
  rows: StepStateRow[],
  byKey: Map<string, StepStateRow>
): StepState {
  const scopedRc = step.rc_scoped ? rc : null;
  const row = byKey.get(`${step.id}\u0000${scopedRc ?? ""}`);
  const check = step.check as Record<string, unknown>;
  if (row || scopedRc === null || check.type !== "release_pipeline") {
    return { row, earlierRc: null };
  }
  // A row without an RC was written before the step was scoped to the RC: it is the
  // state of the RC that was out when it was written.
  const firstSeen = rows
    .filter((r) => r.rc === scopedRc && r.first_checked)
    .map((r) => r.first_checked as string)
    .sort()[0];
  const unscoped = byKey.get(`${step.id}\u0000`);
  if (unscoped && (!firstSeen || unscoped.last_checked >= firstSeen)) {
    return { row: unscoped, earlierRc: null };
  }
  const earlier = rows
    .filter(
      (r) =>
        r.step_id === step.id &&
        r.rc !== "" &&
        rcNumber(r.rc) < rcNumber(scopedRc)
    )
    .sort((a, b) => rcNumber(b.rc) - rcNumber(a.rc))[0];
  if (earlier) return { row: earlier, earlierRc: earlier.rc };
  return unscoped
    ? { row: unscoped, earlierRc: "an earlier RC" }
    : { row: undefined, earlierRc: null };
}

// The release's milestone, tracker issue and validation issue, as the collector recorded
// them: the evidence of the step that checks it links to it. The steps are found by what
// they check, not by id (a milestone_outstanding_items step checks "{milestone}", a
// github_issue_state step checks "{tracker_issue}"), and only a link of the right shape
// counts, so a step whose evidence links elsewhere is passed over. Nothing is asked of
// GitHub: a link the collector has not recorded yet is null.
const GITHUB_PYTORCH = "https://github\\.com/pytorch/pytorch";
const LINK_SOURCES: {
  link: keyof DiscoveredLinks;
  field: string;
  placeholder: string;
  url: RegExp;
}[] = [
  {
    link: "milestone",
    field: "milestone",
    placeholder: "{milestone}",
    url: new RegExp(`^${GITHUB_PYTORCH}/milestone/(\\d+)$`),
  },
  {
    link: "tracker_issue",
    field: "issue",
    placeholder: "{tracker_issue}",
    url: new RegExp(`^${GITHUB_PYTORCH}/issues/(\\d+)$`),
  },
  {
    link: "validation_issue",
    field: "issue",
    placeholder: "{validation_issue}",
    url: new RegExp(`^${GITHUB_PYTORCH}/issues/(\\d+)$`),
  },
];

export function linksFromRows(
  config: ReleaseConfig,
  rows: StepStateRow[]
): DiscoveredLinks {
  const rc = currentRc(rows);
  const byKey = rowsByKey(rows);
  const links: DiscoveredLinks = { ...NO_LINKS };
  for (const source of LINK_SOURCES) {
    for (const step of config.steps) {
      const check = step.check as Record<string, unknown>;
      if (check[source.field] !== source.placeholder) continue;
      const row = byKey.get(
        `${step.id}\u0000${step.rc_scoped ? rc ?? "" : ""}`
      );
      const match = source.url.exec(row?.evidence_url ?? "");
      if (match) {
        links[source.link] = {
          number: Number(match[1]),
          title: "",
          url: match[0],
        };
        break;
      }
    }
  }
  return links;
}

function stepViews(
  config: ReleaseConfig,
  rows: StepStateRow[],
  links: DiscoveredLinks,
  now: Date
): { views: StepView[]; rc: string | null } {
  const rc = currentRc(rows);
  const byKey = rowsByKey(rows);
  const linkValues = {
    version: config.release,
    minor: config.release.split(".").slice(0, 2).join("."),
    branch: config.branch,
    rc,
    tracker_issue: links.tracker_issue?.number ?? null,
    validation_issue: links.validation_issue?.number ?? null,
    milestone: links.milestone?.number ?? null,
    tracker_issue_url: links.tracker_issue?.url ?? null,
    validation_issue_url: links.validation_issue?.url ?? null,
    triton_version: config.versions.triton,
  };
  const branchCut = branchIsCut(config, byKey);
  const views = config.steps.map((step): StepView => {
    const scopedRc = step.rc_scoped ? rc : null;
    const { row, earlierRc } = stepState(step, rc, rows, byKey);
    const status = earlierRc
      ? "in_progress"
      : STATUSES.find((s) => s === row?.status) ?? "todo";
    const check = step.check as Record<string, unknown>;
    const manualTemplateValues = { ...linkValues, rc: scopedRc };
    // Runbooks can target the release's current RC even on an unscoped step.
    const runbookEntry = step.runbook && Object.entries(step.runbook)[0];
    const runbookValue = runbookEntry
      ? fillTemplate(runbookEntry[1], linkValues)
      : null;
    return {
      phase: step.phase,
      id: step.id,
      name: step.name,
      tier: step.tier,
      owner: step.owner,
      rc: scopedRc,
      status,
      informational: step.informational === true,
      // a step that is done blocks nothing, whatever an old row said; nor does one that
      // is only for information, nor one that only matters until the branch is cut
      blocking:
        status !== "done" &&
        step.informational !== true &&
        !(step.blocks_until_branch_cut === true && branchCut) &&
        earlierRc === null &&
        Number(row?.blocking ?? 0) === 1,
      depends_on: step.depends_on ?? [],
      due: dueDate(config, step),
      runbook:
        runbookEntry && runbookValue !== null
          ? { [runbookEntry[0]]: runbookValue }
          : null,
      evidence: row
        ? {
            text: earlierRc
              ? `${earlierRc} (${row.status}): ${row.evidence_text}; not yet for ${scopedRc}`
              : row.evidence_text,
            url: row.evidence_url || null,
          }
        : null,
      manual:
        check.type === "manual_link"
          ? {
              what_to_check: String(check.what_to_check ?? ""),
              link: fillTemplate(
                String(check.link ?? ""),
                manualTemplateValues
              ),
            }
          : null,
      last_checked: row ? isoFromClickhouse(row.last_checked) : null,
    };
  });
  flagStepsOfCurrentPhase(config, views, rows, byKey, rc, now);
  return { views, rc };
}

// A step with blocks_in_phase is blocking once the release is in the step's phase (or a
// later one) and its collector has recorded it as not done, whatever blocking flag the
// collector wrote: in the final RC phase, an item still open in the milestone holds the
// release. A step its collector has not recorded (a manual_link step has no collector)
// is not flagged, so it does not stay red for good; a step its workflow recorded for an
// earlier RC is (it holds the release until the workflow reports the current RC).
function flagStepsOfCurrentPhase(
  config: ReleaseConfig,
  views: StepView[],
  rows: StepStateRow[],
  byKey: Map<string, StepStateRow>,
  rc: string | null,
  now: Date
): void {
  const current = currentPhaseIndex(config, views, now);
  if (current === null) return;
  for (const step of config.steps) {
    if (step.blocks_in_phase !== true || step.informational === true) continue;
    const phase = config.phases.findIndex((p) => p.id === step.phase);
    if (phase < 0 || phase > current) continue;
    if (!stepState(step, rc, rows, byKey).row) continue;
    const view = views.find((v) => v.id === step.id);
    if (view && view.status !== "done") view.blocking = true;
  }
}

// The release branch is cut once the step that checks the pytorch branch {branch} is done.
function branchIsCut(
  config: ReleaseConfig,
  byKey: Map<string, StepStateRow>
): boolean {
  return config.steps.some((step) => {
    const check = step.check as Record<string, unknown>;
    return (
      check.type === "github_ref_exists" &&
      check.kind === "branch" &&
      check.ref === "{branch}" &&
      Array.isArray(check.repos) &&
      check.repos.includes("pytorch/pytorch") &&
      byKey.get(`${step.id}\u0000`)?.status === "done"
    );
  });
}

// The release is out once its final tag exists (the step that checks the pytorch tag
// v{version}, not an RC tag or a branch, is done) and every step of the release day and
// after is done: the steps of the tag step's phase and of the later phases. Steps of the
// earlier phases left open, like a milestone item that was never moved, do not keep it in
// flight; nor do steps only for information, or steps whose window closes at GA, which
// nothing checks after it.
export function isReleased(config: ReleaseConfig, views: StepView[]): boolean {
  const tagStep = config.steps.find((step) => {
    const check = step.check as Record<string, unknown>;
    return (
      check.type === "github_ref_exists" &&
      check.kind === "tag" &&
      check.ref === "v{version}" &&
      views.some((v) => v.id === step.id && v.status === "done")
    );
  });
  if (!tagStep) return false;
  const phases = config.phases.map((phase) => phase.id);
  const releaseDay = new Set(phases.slice(phases.indexOf(tagStep.phase)));
  const closedAtGa = new Set(
    config.steps
      .filter((step) => step.window?.closes === "ga")
      .map((step) => step.id)
  );
  return views.every(
    (v) =>
      !releaseDay.has(v.phase) ||
      v.informational ||
      closedAtGa.has(v.id) ||
      v.status === "done"
  );
}

// A patch release is cancelled once the step that says so is done (the dev-discuss post
// that there will be no release): it is over, though its tag will never exist and its
// other steps will never be done.
export function isCancelled(config: ReleaseConfig, views: StepView[]): boolean {
  return config.steps.some(
    (step) =>
      step.cancels_release === true &&
      views.some((v) => v.id === step.id && v.status === "done")
  );
}

function releaseStatus(config: ReleaseConfig, all: StepView[]): Status {
  const views = counted(all);
  if (isCancelled(config, all)) return "done";
  if (isReleased(config, views)) return "done";
  if (views.length > 0 && views.every((v) => v.status === "done"))
    return "done";
  if (views.some((v) => v.blocking)) return "blocked";
  if (views.some((v) => v.status === "in_progress" || v.status === "done")) {
    return "in_progress";
  }
  return "todo";
}

// A phase is over once its steps are done, once a step of it that ends the phase is done
// (the branch cut announcement ends the preparation, whatever is still open in the
// milestone), or once the date a later phase starts on has come (on the final RC date the
// release is in the final RC phase, whatever is still open in RC build and validation);
// the steps still open stay on the board as they are.
function phaseOver(
  config: ReleaseConfig,
  all: StepView[],
  index: number,
  today: string
): boolean {
  const phase = config.phases[index].id;
  const ended = config.steps.some(
    (step) =>
      step.phase === phase &&
      step.ends_phase === true &&
      all.some((v) => v.id === step.id && v.status === "done")
  );
  const laterStarted = config.phases.slice(index + 1).some((later) => {
    const date = later.starts ? config.dates[later.starts] : null;
    return !!date && date <= today;
  });
  return (
    ended ||
    laterStarted ||
    counted(all).every((v) => v.phase !== phase || v.status === "done")
  );
}

// The index in config.phases of the phase the release is in, or null once it is over
// (cancelled, released, or every phase is over).
function currentPhaseIndex(
  config: ReleaseConfig,
  all: StepView[],
  now: Date
): number | null {
  if (isCancelled(config, all)) return null;
  if (isReleased(config, counted(all))) return null;
  const today = now.toISOString().slice(0, 10);
  const open = config.phases.findIndex(
    (_phase, index) => !phaseOver(config, all, index, today)
  );
  return open < 0 ? null : open;
}

function currentPhase(
  config: ReleaseConfig,
  all: StepView[],
  now: Date
): string {
  if (isCancelled(config, all)) return "Cancelled";
  const index = currentPhaseIndex(config, all, now);
  return index === null ? "Released" : config.phases[index].name;
}

// What the release file sets by hand wins over what the rows say: a number names the
// issue or milestone, a URL is used as it is; any other value is ignored.
function chosen(
  override: string | number | null | undefined,
  numberedUrl: (_n: number) => string,
  found: FoundObject | null
): FoundObject | null {
  if (typeof override === "number") {
    return { number: override, title: "", url: numberedUrl(override) };
  }
  if (typeof override === "string" && override.startsWith("https://")) {
    return {
      number: Number(override.split("/").pop()) || 0,
      title: "",
      url: override,
    };
  }
  return found;
}

export function effectiveLinks(
  config: ReleaseConfig,
  found: DiscoveredLinks
): DiscoveredLinks {
  const issue = (n: number) => `https://github.com/pytorch/pytorch/issues/${n}`;
  const milestone = (n: number) =>
    `https://github.com/pytorch/pytorch/milestone/${n}`;
  return {
    milestone: chosen(config.links.milestone, milestone, found.milestone),
    tracker_issue: chosen(
      config.links.tracker_issue,
      issue,
      found.tracker_issue
    ),
    validation_issue: chosen(
      config.links.validation_issue,
      issue,
      found.validation_issue
    ),
  };
}

function resourceLinks(
  config: ReleaseConfig,
  done: boolean
): Record<string, string | null> {
  const values = {
    version: config.release,
    minor: config.release.split(".").slice(0, 2).join("."),
    branch: config.branch,
  };
  return Object.fromEntries(
    Object.entries(config.resources).map(([name, resource]) => {
      const template =
        typeof resource === "string"
          ? resource
          : ((resource as { test: string; release: string })[
              done ? "release" : "test"
            ] as string);
      return [name, fillTemplate(template, values)];
    })
  );
}

export function buildBoard(
  config: ReleaseConfig,
  rows: StepStateRow[],
  now: Date
): ReleaseBoard {
  const found = effectiveLinks(config, linksFromRows(config, rows));
  const { views, rc } = stepViews(config, rows, found, now);
  const checked = views.flatMap((v) =>
    v.last_checked ? [v.last_checked] : []
  );
  const done = counted(views).filter((v) => v.status === "done").length;
  const out =
    releaseStatus(config, views) === "done" && !isCancelled(config, views);
  return {
    version: config.release,
    type: config.type,
    branch: config.branch,
    phase: currentPhase(config, views, now),
    current_rc: rc,
    links: {
      tracker_issue: found.tracker_issue?.url ?? null,
      validation_issue: found.validation_issue?.url ?? null,
      milestone: found.milestone?.url ?? null,
      ...resourceLinks(config, out),
      // absolute, like the tests API's hud_url, so a program can hand it on as it is
      hud: `${hudOrigin()}/hud/pytorch/pytorch/${encodeURIComponent(
        config.branch
      )}/1?per_page=50`,
      artifacts: `${hudOrigin()}/release/${config.release}/artifacts`,
      crcr: `${hudOrigin()}/release/${config.release}/crcr`,
    },
    stats: {
      done,
      total: counted(views).length,
      blocking: views.filter((v) => v.blocking).length,
      next_milestone: nextMilestone(config, now),
      last_checked: checked.length
        ? checked.reduce((a, b) => (b > a ? b : a))
        : null,
    },
    phases: config.phases.map((phase) => {
      const steps = views
        .filter((v) => v.phase === phase.id)
        .map(({ phase: _phase, ...step }) => step);
      return {
        id: phase.id,
        name: phase.name,
        collapsed:
          steps.some((s) => !s.informational) &&
          steps.every((s) => s.informational || s.status === "done"),
        steps,
      };
    }),
  };
}

function compareVersions(a: string, b: string): number {
  const pa = a.split(".").map(Number);
  const pb = b.split(".").map(Number);
  for (let i = 0; i < 3; i++) {
    if (pa[i] !== pb[i]) return pa[i] - pb[i];
  }
  return 0;
}

export function buildIndex(
  releases: { config: ReleaseConfig; rows: StepStateRow[] }[],
  now: Date
): ReleaseIndex {
  const entries = releases
    .map(({ config, rows }) => {
      const { views } = stepViews(config, rows, NO_LINKS, now);
      return {
        config,
        views,
        status: releaseStatus(config, views),
        phase: currentPhase(config, views, now),
      };
    })
    .sort((a, b) => compareVersions(b.config.release, a.config.release));
  return {
    active: entries
      .filter((e) => e.status !== "done")
      .map((e) => ({
        version: e.config.release,
        phase: e.phase,
        blocking: e.views.filter((v) => v.blocking).length,
        next_milestone: nextMilestone(e.config, now),
      })),
    releases: entries.map((e) => ({
      version: e.config.release,
      type: e.config.type,
      branch: e.config.branch,
      ga_date: e.config.dates.ga ?? null,
      ga_planned: e.status !== "done",
      progress: {
        done: counted(e.views).filter((v) => v.status === "done").length,
        total: counted(e.views).length,
      },
      phase: e.phase,
      status: e.status,
    })),
    pagination: { next: null, previous: null },
  };
}
