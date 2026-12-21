import moment from 'moment';
import { Config } from './config';
import { resetSecretCache } from './gh-auth';
import {
  getRunnerOrg,
  getRunnerRepo,
  getRunnerTypes,
  GhRunner,
  listGithubRunnersOrg,
  listGithubRunnersRepo,
  removeGithubRunnerOrg,
  removeGithubRunnerRepo,
  resetGHRunnersCaches,
} from './gh-runners';
import { ScaleDownMetrics, sendMetricsAtTimeout, sendMetricsTimeoutVars } from './metrics';
import { listRunners, resetRunnersCaches, terminateRunner } from './runners';
import { getRepo, getRepoKey, groupBy, Repo, RunnerInfo, isGHRateLimitError, shuffleArrayInPlace } from './utils';
import { ParameterMetadata } from '@aws-sdk/client-ssm';

export async function scaleDown(): Promise<void> {
  const metrics = new ScaleDownMetrics();
  const sndMetricsTimout: sendMetricsTimeoutVars = {
    metrics: metrics,
  };
  sndMetricsTimout.setTimeout = setTimeout(
    sendMetricsAtTimeout(sndMetricsTimout),
    (Config.Instance.lambdaTimeout - 10) * 1000,
  );

  try {
    console.info('Scale down started');
    // Ensure a clean cache before attempting each scale down event
    resetRunnersCaches();
    await resetGHRunnersCaches();
    resetSecretCache();

    metrics.run();

    const ec2Runners = sortRunnersByLaunchTime(
      await listRunners(metrics, { environment: Config.Instance.environment }),
    );
    const runnersDict = groupBy(ec2Runners, (itm) => {
      if (Config.Instance.enableOrganizationRunners) return itm.runnerType;
      return `${itm.runnerType}#${itm.repo}`;
    });

    if (runnersDict.size === 0) {
      console.info(`No active runners found for environment: '${Config.Instance.environment}'`);
      return;
    }

    const foundOrgs = new Set<string>();
    const foundRepos = new Set<string>();

    for (const [runnerType, runners] of shuffleArrayInPlace(Array.from(runnersDict.entries()))) {
      if (runners.length < 1 || runners[0].runnerType === undefined || runnerType === undefined) continue;

      let removedRunners = 0;

      for (const ec2runner of runners) {
        // REPO assigned runners
        if (ec2runner.repo !== undefined) {
          foundRepos.add(ec2runner.repo);
          const ghRunner = await getGHRunnerRepo(ec2runner, metrics);
          // if configured to repo, don't mess with organization runners
          if (!Config.Instance.enableOrganizationRunners) {
            metrics.runnerFound(ec2runner);
            if (isRunnerRemovable(ghRunner, ec2runner, metrics)) {
              // Process removal immediately instead of adding to array
              if (await shouldSkipRemoval(ghRunner, ec2runner, removedRunners, runners.length, metrics)) {
                continue;
              }
              if (await removeRunner(ec2runner, ghRunner, metrics)) {
                removedRunners += 1;
              }
            }
          }
          // ORG assigned runners
        } else if (ec2runner.org !== undefined) {
          foundOrgs.add(ec2runner.org);
          const ghRunner = await getGHRunnerOrg(ec2runner, metrics);
          // if configured to org, don't mess with repo runners
          if (Config.Instance.enableOrganizationRunners) {
            metrics.runnerFound(ec2runner);
            if (isRunnerRemovable(ghRunner, ec2runner, metrics)) {
              // Process removal immediately instead of adding to array
              if (await shouldSkipRemoval(ghRunner, ec2runner, removedRunners, runners.length, metrics)) {
                continue;
              }
              if (await removeRunner(ec2runner, ghRunner, metrics)) {
                removedRunners += 1;
              }
            }
          }
        } else {
          // This is mostly designed to send metrics and statistics for pet instances that don't have clear
          // ownership.
          metrics.runnerFound(ec2runner);
        }
      }
    }

    // Pet instances register one-shot, so deregistering a live-but-offline pet orphans it permanently;
    // skip pets still backed by a live EC2 instance when sweeping offline runners.
    const petInstanceIds = new Set(
      ec2Runners
        .filter((runner) => runner.instanceManagement?.toLowerCase() === 'pet')
        .map((runner) => runner.instanceId),
    );
    // A reused instance boots a fresh root volume and registers again under the same name, so its previous
    // registration shows offline while the new boot is still configuring the runner.
    const bootstrappingInstanceIds = new Set(
      ec2Runners
        .filter((runner) => !runnerMinimumTimeExceeded(runner) && runner.ephemeralRunnerFinished === undefined)
        .map((runner) => runner.instanceId),
    );

    if (Config.Instance.enableOrganizationRunners) {
      for (const org of foundOrgs) {
        const offlineGhRunners = (await listGithubRunnersOrg(org, metrics)).filter(
          (r) => r.status.toLowerCase() === 'offline',
        );
        metrics.runnerGhOfflineFoundOrg(org, offlineGhRunners.length);

        for (const ghRunner of offlineGhRunners) {
          if (petInstanceIds.has(ghRunner.name)) {
            metrics.runnerGhOfflineSkippedPetOrg(org);
            continue;
          }
          if (bootstrappingInstanceIds.has(ghRunner.name)) {
            console.info(`Skipping offline runner ${ghRunner.id} (${ghRunner.name}) for org ${org}: still booting`);
            continue;
          }
          try {
            await removeGithubRunnerOrg(ghRunner.id, org, metrics);
            metrics.runnerGhOfflineRemovedOrg(org);
          } catch (e) {
            /* istanbul ignore next */
            console.warn(`Failed to remove offline runner ${ghRunner.id} for org ${org}`, e);
            /* istanbul ignore next */
            metrics.runnerGhOfflineRemovedFailureOrg(org);
          }
        }
      }
    } else {
      for (const repoString of foundRepos) {
        const repo = getRepo(repoString);
        const offlineGhRunners = (await listGithubRunnersRepo(repo, metrics)).filter(
          (r) => r.status.toLowerCase() === 'offline',
        );
        metrics.runnerGhOfflineFoundRepo(repo, offlineGhRunners.length);

        for (const ghRunner of offlineGhRunners) {
          if (petInstanceIds.has(ghRunner.name)) {
            metrics.runnerGhOfflineSkippedPetRepo(repo);
            continue;
          }
          if (bootstrappingInstanceIds.has(ghRunner.name)) {
            console.info(
              `Skipping offline runner ${ghRunner.id} (${ghRunner.name}) for repo ${getRepoKey(repo)}: still booting`,
            );
            continue;
          }
          try {
            await removeGithubRunnerRepo(ghRunner.id, repo, metrics);
            metrics.runnerGhOfflineRemovedRepo(repo);
          } catch (e) {
            /* istanbul ignore next */
            console.warn(`Failed to remove offline runner ${ghRunner.id} for repo ${repo}`, e);
            /* istanbul ignore next */
            metrics.runnerGhOfflineRemovedFailureRepo(repo);
          }
        }
      }
    }
    console.info('Scale down completed');
  } catch (e) {
    /* istanbul ignore next */
    metrics.exception();
    /* istanbul ignore next */
    throw e;
  } finally {
    clearTimeout(sndMetricsTimout.setTimeout);
    sndMetricsTimout.metrics = undefined;
    sndMetricsTimout.setTimeout = undefined;
    await metrics.sendMetrics();
  }
}

// The GithubRunnerID EC2 tag is writable from the runner host, but runners always register with the
// instance id as their name, so a runner fetched by that tag only belongs to this instance if the names match.
function discardIfNameMismatch(ghRunner: GhRunner | undefined, ec2runner: RunnerInfo): GhRunner | undefined {
  if (ghRunner !== undefined && ghRunner.name !== ec2runner.instanceId) {
    console.warn(
      `Runner '${ec2runner.instanceId}' [${ec2runner.runnerType}] GithubRunnerID tag '${ec2runner.ghRunnerId}' ` +
        `points to GitHub runner named '${ghRunner.name}', not this instance; ignoring it`,
    );
    return undefined;
  }
  return ghRunner;
}

export async function getGHRunnerOrg(ec2runner: RunnerInfo, metrics: ScaleDownMetrics): Promise<GhRunner | undefined> {
  const org = ec2runner.org as string;
  let ghRunner: GhRunner | undefined = undefined;

  try {
    const ghRunners = await listGithubRunnersOrg(org as string, metrics);
    ghRunner = ghRunners.find((runner) => runner.name === ec2runner.instanceId);
  } catch (e) {
    console.warn('Failed to list active gh runners', e);
    if (isGHRateLimitError(e)) {
      throw e;
    }
  }

  if (ghRunner === undefined && ec2runner.ghRunnerId !== undefined) {
    console.warn(
      `Runner '${ec2runner.instanceId}' [${ec2runner.runnerType}](${org}) not found in ` +
        `listGithubRunnersOrg call, attempting to grab directly`,
    );
    try {
      ghRunner = discardIfNameMismatch(
        await getRunnerOrg(ec2runner.org as string, ec2runner.ghRunnerId, metrics),
        ec2runner,
      );
    } catch (e) {
      console.warn(
        `Runner '${ec2runner.instanceId}' [${ec2runner.runnerType}](${org}) error when ` +
          `listGithubRunnersOrg call: ${e}`,
      );
      /* istanbul ignore next */
      if (isGHRateLimitError(e)) {
        throw e;
      }
    }
  }
  if (ghRunner) {
    if (ghRunner.busy) {
      metrics.runnerGhFoundBusyOrg(org, ec2runner);
    } else {
      metrics.runnerGhFoundNonBusyOrg(org, ec2runner);
    }
  } else {
    metrics.runnerGhNotFoundOrg(org, ec2runner);
  }
  return ghRunner;
}

export async function getGHRunnerRepo(ec2runner: RunnerInfo, metrics: ScaleDownMetrics): Promise<GhRunner | undefined> {
  const repo = getRepo(ec2runner.repo as string);
  let ghRunner: GhRunner | undefined = undefined;

  try {
    const ghRunners = await listGithubRunnersRepo(repo, metrics);
    ghRunner = ghRunners.find((runner) => runner.name === ec2runner.instanceId);
  } catch (e) {
    console.warn('Failed to list active gh runners', e);
    /* istanbul ignore next */
    if (isGHRateLimitError(e)) {
      throw e;
    }
  }

  if (ghRunner === undefined) {
    if (ec2runner.ghRunnerId === undefined) {
      console.warn(
        `Runner '${ec2runner.instanceId}' [${ec2runner.runnerType}](${repo}) was neither found in ` +
          `the list of runners returned by the listGithubRunnersRepo api call, nor did it have the ` +
          `GithubRunnerId EC2 tag set.  This can happen if there's no runner running on the instance.`,
      );
    } else {
      console.warn(
        `Runner '${ec2runner.instanceId}' [${ec2runner.runnerType}](${repo}) not found in ` +
          `listGithubRunnersRepo call, attempting to grab directly`,
      );
      try {
        ghRunner = discardIfNameMismatch(await getRunnerRepo(repo, ec2runner.ghRunnerId, metrics), ec2runner);
      } catch (e) {
        console.warn(
          `Runner '${ec2runner.instanceId}' [${ec2runner.runnerType}](${repo}) error when getRunnerRepo call: ${e}`,
        );
        /* istanbul ignore next */
        if (isGHRateLimitError(e)) {
          throw e;
        }
      }
    }
  }
  if (ghRunner !== undefined) {
    if (ghRunner.busy) {
      metrics.runnerGhFoundBusyRepo(repo, ec2runner);
    } else {
      metrics.runnerGhFoundNonBusyRepo(repo, ec2runner);
    }
  } else {
    metrics.runnerGhNotFoundRepo(repo, ec2runner);
  }
  return ghRunner;
}

export function backwardCompatibleGetRepoForgetRunnerTypes(ec2runner: RunnerInfo): Repo {
  if (Config.Instance.scaleConfigRepo) {
    if (Config.Instance.scaleConfigOrg) {
      return getRepo(Config.Instance.scaleConfigOrg, Config.Instance.scaleConfigRepo);
    }
    return getRepo(
      ec2runner.org !== undefined ? (ec2runner.org as string) : getRepo(ec2runner.repo as string).owner,
      Config.Instance.scaleConfigRepo,
    );
  }
  return getRepo(ec2runner.repo as string);
}

export function backwardCompatibleGetAuthRepoForGetRunnerTypes(ec2runner: RunnerInfo): Repo {
  if (Config.Instance.authGHOrg) {
    return getRepo(Config.Instance.authGHOrg, Config.Instance.authGHRepo);
  }
  return ec2runner.repo ? getRepo(ec2runner.repo as string) : { owner: ec2runner.org as string, repo: '' };
}

export async function isEphemeralRunner(ec2runner: RunnerInfo, metrics: ScaleDownMetrics): Promise<boolean> {
  if (ec2runner.runnerType === undefined) {
    return false;
  }

  const runnerTypes = await getRunnerTypes(
    backwardCompatibleGetRepoForgetRunnerTypes(ec2runner),
    backwardCompatibleGetAuthRepoForGetRunnerTypes(ec2runner),
    metrics,
  );
  return runnerTypes.get(ec2runner.runnerType)?.is_ephemeral ?? false;
}

export async function minRunners(ec2runner: RunnerInfo, metrics: ScaleDownMetrics): Promise<number> {
  if (ec2runner.runnerType === undefined) {
    /* istanbul ignore next */
    return Config.Instance.minAvailableRunners;
  }

  const runnerTypes = await getRunnerTypes(
    backwardCompatibleGetRepoForgetRunnerTypes(ec2runner),
    ec2runner.repo ? getRepo(ec2runner.repo as string) : { owner: ec2runner.org as string, repo: '' },
    metrics,
  );
  return runnerTypes.get(ec2runner.runnerType)?.min_available ?? Config.Instance.minAvailableRunners;
}

export function isRunnerRemovable(
  ghRunner: GhRunner | undefined,
  ec2runner: RunnerInfo,
  metrics: ScaleDownMetrics,
): boolean {
  /* istanbul ignore next */
  if (ec2runner.instanceManagement?.toLowerCase() === 'pet') {
    console.info(`Runner ${ec2runner.instanceId} is a pet instance and cannot be removed.`);
    return false;
  }

  if (ghRunner !== undefined && ghRunner.busy) {
    console.info(`Runner ${ec2runner.instanceId} is busy and cannot be removed.`);
    return false;
  }

  if (!runnerMinimumTimeExceeded(ec2runner)) {
    console.info(`Runner ${ec2runner.instanceId} has not exceeded the minimum running time.`);
    metrics.runnerLessMinimumTime(ec2runner);
    return false;
  }

  if (ghRunner === undefined) {
    console.info(`Runner ${ec2runner.instanceId} was not found on GitHub. It might not be running an agent`);
  }

  console.info(`Runner ${ec2runner.instanceId} is removable.`);
  metrics.runnerIsRemovable(ec2runner);
  return true;
}

/**
 * Determines if the runner has been provisioned for at least the minimum running time configured.
 * This is used to allow runners to stay idle for a certain amount of time in case they pick up
 * extra jobs, and to avoid the case where a runner is provisioned and then immediately scaled down.
 * The limit gives us some buffer room while avoiding unnecessary costs.
 */
export function runnerMinimumTimeExceeded(runner: RunnerInfo): boolean {
  let baseTime: moment.Moment;
  let reason: string;
  if (runner.ebsVolumeReplacementRequestTimestamp !== undefined) {
    // When both `ebsVolumeReplacementRequestTimestamp` and `ephemeralRunnerFinished` are defined,
    // we want to use the more recent timestamp to ensure that we don't scale down a runner
    // that is still in the process of being refreshed.
    if (
      runner.ephemeralRunnerFinished !== undefined &&
      runner.ebsVolumeReplacementRequestTimestamp < runner.ephemeralRunnerFinished
    ) {
      baseTime = moment.unix(runner.ephemeralRunnerFinished);
      reason = `is an ephemeral runner that finished at ${baseTime}`;
    } else {
      // Add 5 minutes to the EBS volume replacement request timestamp to account
      // for the time it takes to replace the volume and start the runner.
      baseTime = moment.unix(runner.ebsVolumeReplacementRequestTimestamp).add(5, 'minutes');
      reason = `had an EBS volume replacement request started at ${baseTime}`;
    }
  } else if (runner.ephemeralRunnerFinished !== undefined) {
    baseTime = moment.unix(runner.ephemeralRunnerFinished);
    reason = `is an ephemeral runner that finished at ${baseTime}`;
  } else {
    baseTime = moment(runner.launchTime || new Date()).utc();
    reason = `was launched at ${baseTime}`;
  }

  const maxTime = moment(new Date()).subtract(Config.Instance.minimumRunningTimeInMinutes, 'minutes').utc();
  const minTimeExceeded = baseTime < maxTime;
  if (minTimeExceeded) {
    console.info(
      `[runnerMinimumTimeExceeded] Instance ${runner.instanceId} ${reason} and has ` +
        `exceeded the minimum running time of ${Config.Instance.minimumRunningTimeInMinutes} mins ` +
        `by ${maxTime.diff(baseTime, 'minutes')} mins.`,
    );
  }

  return minTimeExceeded;
}

export function sortRunnersByLaunchTime(runners: RunnerInfo[]): RunnerInfo[] {
  return runners.sort((a, b): number => {
    if (a.launchTime === undefined && b.launchTime === undefined) return 0;
    if (a.launchTime === undefined) return 1;
    if (b.launchTime === undefined) return -1;
    if (a.launchTime < b.launchTime) return -1;
    if (a.launchTime > b.launchTime) return 1;
    return 0;
  });
}

export function sortSSMParametersByUpdateTime(ssmParams: Array<ParameterMetadata>): Array<ParameterMetadata> {
  return ssmParams.sort((a, b): number => {
    if (a.LastModifiedDate === undefined && b.LastModifiedDate === undefined) return 0;
    if (a.LastModifiedDate === undefined) return 1;
    if (b.LastModifiedDate === undefined) return -1;
    if (a.LastModifiedDate < b.LastModifiedDate) return -1;
    if (a.LastModifiedDate > b.LastModifiedDate) return 1;
    return 0;
  });
}

async function shouldSkipRemoval(
  ghRunner: GhRunner | undefined,
  ec2runner: RunnerInfo,
  removedRunners: number,
  totalRunners: number,
  metrics: ScaleDownMetrics,
): Promise<boolean> {
  return (
    totalRunners - removedRunners <= (await minRunners(ec2runner, metrics)) &&
    ghRunner !== undefined &&
    ec2runner.applicationDeployDatetime == Config.Instance.datetimeDeploy
  );
}

async function removeRunner(
  ec2runner: RunnerInfo,
  ghRunner: GhRunner | undefined,
  metrics: ScaleDownMetrics,
): Promise<boolean> {
  let shouldRemoveEC2 = true;

  if (ghRunner !== undefined) {
    if (Config.Instance.enableOrganizationRunners) {
      console.info(
        `GH Runner instance '${ghRunner.id}'[${ec2runner.org}] for EC2 '${ec2runner.instanceId}' ` +
          `[${ec2runner.runnerType}] will be removed.`,
      );
      try {
        await removeGithubRunnerOrg(ghRunner.id, ec2runner.org as string, metrics);
        metrics.runnerGhTerminateSuccessOrg(ec2runner.org as string, ec2runner);
        console.info(
          `GH Runner instance '${ghRunner.id}'[${ec2runner.org}] for EC2 '${ec2runner.instanceId}' ` +
            `[${ec2runner.runnerType}] successfuly removed.`,
        );
      } catch (e) {
        /* istanbul ignore next */
        console.warn(
          `GH Runner instance '${ghRunner.id}'[${ec2runner.org}] for EC2 '${ec2runner.instanceId}' ` +
            `[${ec2runner.runnerType}] failed to be removed. ${e}`,
        );
        /* istanbul ignore next */
        metrics.runnerGhTerminateFailureOrg(ec2runner.org as string, ec2runner);
        /* istanbul ignore next */
        shouldRemoveEC2 = false;
      }
    } else {
      const repo = getRepo(ec2runner.repo as string);
      console.info(
        `GH Runner instance '${ghRunner.id}'[${ec2runner.repo}] for EC2 '${ec2runner.instanceId}' ` +
          `[${ec2runner.runnerType}] will be removed.`,
      );
      try {
        await removeGithubRunnerRepo(ghRunner.id, repo, metrics);
        metrics.runnerGhTerminateSuccessRepo(repo, ec2runner);
        console.info(
          `GH Runner instance '${ghRunner.id}'[${ec2runner.repo}] for EC2 '${ec2runner.instanceId}' ` +
            `[${ec2runner.runnerType}] successfuly removed.`,
        );
      } catch (e) {
        /* istanbul ignore next */
        console.warn(
          `GH Runner instance '${ghRunner.id}'[${ec2runner.repo}] for EC2 '${ec2runner.instanceId}' ` +
            `[${ec2runner.runnerType}] failed to be removed. ${e}`,
        );
        /* istanbul ignore next */
        metrics.runnerGhTerminateFailureRepo(repo, ec2runner);
        /* istanbul ignore next */
        shouldRemoveEC2 = false;
      }
    }
  } else {
    if (Config.Instance.enableOrganizationRunners) {
      metrics.runnerGhTerminateNotFoundOrg(ec2runner.org as string, ec2runner);
    } else {
      metrics.runnerGhTerminateFailureRepo(getRepo(ec2runner.repo as string), ec2runner);
    }
  }

  if (shouldRemoveEC2) {
    console.info(`Runner '${ec2runner.instanceId}' [${ec2runner.runnerType}] will be removed.`);
    try {
      await terminateRunner(ec2runner, metrics);
      metrics.runnerTerminateSuccess(ec2runner);
      return true;
    } catch (e) {
      /* istanbul ignore next */
      metrics.runnerTerminateFailure(ec2runner);
      /* istanbul ignore next */
      console.error(`Runner '${ec2runner.instanceId}' [${ec2runner.runnerType}] cannot be removed: ${e}`);
    }
  } else {
    /* istanbul ignore next */
    metrics.runnerTerminateSkipped(ec2runner);
  }

  return false;
}
