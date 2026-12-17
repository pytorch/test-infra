import { Probot } from "probot";
import { queryClickhouseSaved } from "../clickhouse";
import { CachedConfigTracker, isPyTorchbotSupportedOrg } from "./utils";

const SUCCESS_CONCLUSIONS = ["success"];
const FAILURE_CONCLUSIONS = ["failure", "cancelled", "timed_out"];

// The no-op job-kind declaration step of test-infra's reusable job workflows
// ("torchci-job v1 kind=test", docs/job_kind.md). Its name can contain "test",
// but if it fails the shell never started, so it is an infra failure.
const JOB_KIND_STEP_PREFIX = "torchci-job ";

// If these jobs fail, they will always be retried
const ALWAYS_RETRY_JOBS = [
  // From @laithsakka, we want to retry this job in a different runner as it could
  // fail flakily sometimes
  "pr_time_benchmarks",
];

async function getFlakyJobsFromPreviousWorkflow(
  owner: string,
  repo: string,
  branch: string,
  workflowName: string,
  workflowId: number
): Promise<any> {
  const flakyJobs = await queryClickhouseSaved("flaky_workflows_jobs", {
    branches: [branch],
    maxAttempt: 1, // If the job was retried and still failed, it wasn't flaky
    nextWorkflowId: workflowId, // Query the flaky status of jobs from the previous workflow
    numHours: 24, // The default value
    repo: `${owner}/${repo}`,
    workflowId: 0,
    workflowNames: [workflowName],
  });

  if (flakyJobs === undefined || flakyJobs.length === 0) {
    return [];
  }

  // The query returns all the flaky jobs from the previous workflow
  return flakyJobs;
}

async function retryPreviousWorkflow(
  ctx: any,
  owner: string,
  repo: string,
  branch: string,
  workflowName: string,
  workflowId: number
) {
  const flakyJobs = await getFlakyJobsFromPreviousWorkflow(
    owner,
    repo,
    branch,
    workflowName,
    workflowId
  );

  if (flakyJobs === undefined || flakyJobs.length === 0) {
    return;
  }

  // If multiple jobs need to be rerun, rerun everything that failed
  return await ctx.octokit.rest.actions.reRunWorkflowFailedJobs({
    owner,
    repo,
    run_id: flakyJobs[0].workflow_id,
  });
}

async function retryCurrentWorkflow(
  ctx: any,
  owner: string,
  repo: string,
  defaultBranch: string,
  workflowName: string,
  workflowJobs: any[],
  runId: number,
  retryableStepNames: string[] = []
) {
  const failedJobs = workflowJobs.filter((job) =>
    FAILURE_CONCLUSIONS.includes(job.conclusion!)
  );
  if (failedJobs.length > 5) {
    // if you have more than 5 failing jobs, its probably either a real failure, a landrace,
    // or a widespread outage that wouldn't be helped by retries
    return;
  }

  const doesLookLikeUserFailure = (
    job: any,
    isCodeValiationStep: (_step: any) => boolean
  ) => {
    // Ensure if any of the steps that failed are not infra related steps (e.g. they're lint, build or test steps)
    return (
      job.steps?.filter(
        // @ts-expect-error
        (step) =>
          step.conclusion !== null &&
          FAILURE_CONCLUSIONS.includes(step.conclusion) &&
          !step.name?.startsWith(JOB_KIND_STEP_PREFIX) &&
          isCodeValiationStep(step)
      ).length > 0
    );
  };

  const retryJobs = failedJobs.filter((job) => {
    // If the job was cancelled on main, it was probably an infra error, so rerun.
    // On other branches, it could have been cancelled for valid reasons, so we won't rerun.
    // Would be good to fine tune this further for non-main branches to differentiate between.
    // retryable and nonretryable cancellations
    if (
      job.conclusion === "cancelled" &&
      ctx.payload.workflow_run.head_branch === defaultBranch
    ) {
      return true;
    }

    // for builds, don't rerun if it failed on the actual build step
    if (
      job.name.toLocaleLowerCase().startsWith("build") &&
      doesLookLikeUserFailure(job, (step) =>
        step.name.toLowerCase().startsWith("build")
      )
    ) {
      // we continue our retry checks even if this test passes in case this is a build-and-test job
      return false;
    }

    // don't rerun unstable jobs as this is not needed
    if (job.name.toLocaleLowerCase().includes("unstable")) {
      return false;
    }

    for (const flakyJobName of ALWAYS_RETRY_JOBS) {
      // if the job is a known flaky one, we want to retry it whenever if fails,
      // even if the failed step is a test step
      if (job.name.toLocaleLowerCase().includes(flakyJobName)) {
        return true;
      }
    }

    // If a retryable step name failed, always retry (e.g. CUDA Compute Check
    // indicates a bad runner, not a code problem)
    if (retryableStepNames.length > 0) {
      const hasRetryableStepFailure = job.steps?.some(
        (step: any) =>
          step.conclusion !== null &&
          FAILURE_CONCLUSIONS.includes(step.conclusion) &&
          retryableStepNames.some(
            (name) => step.name.toLowerCase() === name.toLowerCase()
          )
      );
      if (hasRetryableStepFailure) {
        return true;
      }
    }

    // if no test steps failed, can rerun
    return !doesLookLikeUserFailure(job, (step) =>
      step.name.toLowerCase().includes("test")
    );
  });

  if (retryJobs.length === 0) {
    return;
  }

  if (retryJobs.length === 1) {
    // if only one should be rerun, just rerun that job
    return await ctx.octokit.rest.actions.reRunJobForWorkflowRun({
      owner,
      repo,
      job_id: retryJobs[0].id,
    });
  }

  // if multiple jobs need to be rerun, rerun everything that failed
  return await ctx.octokit.rest.actions.reRunWorkflowFailedJobs({
    owner,
    repo,
    run_id: runId,
  });
}

function retryBot(app: Probot): void {
  const tracker = new CachedConfigTracker(app);

  app.on("workflow_run.completed", async (ctx) => {
    const owner = ctx.payload.repository.owner.login;
    if (!isPyTorchbotSupportedOrg(owner)) {
      ctx.log(`${__filename} isn't enabled on ${owner}'s repos`);
      return;
    }

    const workflowName = ctx.payload.workflow_run.name;
    const attemptNumber = ctx.payload.workflow_run.run_attempt;
    const defaultBranch = ctx.payload.repository.default_branch;
    const repo = ctx.payload.repository.name;
    const runId = ctx.payload.workflow_run.id;

    const config: any = await tracker.loadConfig(ctx);
    const allowedWorkflowPrefixes: string[] | undefined =
      config != null ? config["retryable_workflows"] : undefined;
    const retryableStepNames: string[] =
      config != null ? config["retryable_step_names"] ?? [] : [];

    if (allowedWorkflowPrefixes === undefined) {
      return;
    }

    if (
      (ctx.payload.workflow_run.conclusion === "cancelled" &&
        ctx.payload.workflow_run.head_branch !== defaultBranch) ||
      attemptNumber > 1 ||
      allowedWorkflowPrefixes.every(
        (allowedWorkflow) =>
          !workflowName.toLowerCase().includes(allowedWorkflow.toLowerCase())
      )
    ) {
      return;
    }

    if (ctx.payload.workflow_run.conclusion !== "success") {
      let workflowJobs = [];
      let total_count = 1;
      const jobs_per_page = 100;
      for (let i = 0; i * jobs_per_page < total_count; i++) {
        const data = (
          await ctx.octokit.rest.actions.listJobsForWorkflowRunAttempt({
            owner,
            repo,
            run_id: runId,
            attempt_number: attemptNumber,
            page: i + 1,
            per_page: jobs_per_page,
          })
        ).data;
        total_count = data.total_count;
        workflowJobs.push(...data.jobs);
      }

      // Retry jobs from the current workflow only when it fails
      await retryCurrentWorkflow(
        ctx,
        owner,
        repo,
        defaultBranch,
        workflowName,
        workflowJobs,
        runId,
        retryableStepNames
      );
    }

    // Check if we need to retry flaky jobs from the previous workflow. This is
    // only supported in trunk. Note that this is run whether the workflow fail
    // or not as it's about the previous workflow
    if (ctx.payload.workflow_run.head_branch === defaultBranch) {
      await retryPreviousWorkflow(
        ctx,
        owner,
        repo,
        defaultBranch,
        workflowName,
        runId
      );
    }
  });
}
export default retryBot;
