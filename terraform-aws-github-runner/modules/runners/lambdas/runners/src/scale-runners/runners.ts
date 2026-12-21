import { EC2, DescribeImagesCommandOutput, Image, RunInstancesCommandInput } from '@aws-sdk/client-ec2';

import { SSM, ParameterMetadata, DescribeParametersRequest } from '@aws-sdk/client-ssm';
import { RunnerInfo, expBackOff, getRepo, shuffleArrayInPlace } from './utils';

import { Config } from './config';
import LRU from 'lru-cache';
import { Metrics, ScaleUpMetrics } from './metrics';
import { getJoinedStressTestExperiment, redisCached, redisLocked } from './cache';
import moment from 'moment';
import { RetryableScalingError } from './scale-up';
import {
  REUSE_FINALIZE_INITIAL_DELAY_S,
  REUSE_TASK_ID_TAG,
  ReuseActionRequest,
  awsErrorName,
  getAssociatedInstanceProfiles,
  sendReuseFinalizeMessage,
} from './reuse-finalize';

export class NoRunnersAvailable extends Error {
  constructor() {
    super('No runners available');
    this.name = 'NoRunnersAvailable';
  }
}

export interface ListRunnerFilters {
  applicationDeployDatetime?: string;
  containsTags?: Array<string>;
  environment?: string;
  instanceType?: string;
  orgName?: string;
  repoName?: string;
  runnerType?: string;
}

export interface RunnerInputParameters {
  runnerConfig: (awsRegion: string, experimentalRunner: boolean) => Promise<string>;
  environment: string;
  repoName?: string;
  orgName?: string;
  runnerType: RunnerType;
}

export interface AmiExpermient {
  ami: string;
  percentage: number;
}

export interface RunnerTypeOptional {
  ami_experiment?: AmiExpermient;
  ami?: string;
  disk_size?: number;
  instance_type?: string;
  is_ephemeral?: boolean;
  labels?: Array<string>;
  min_available?: number;
  max_available?: number;
  os?: string;
}

export interface RunnerType extends RunnerTypeOptional {
  disk_size: number;
  // This should be RunInstancesCommandInput["InstanceType"] but without undefined
  instance_type: string;
  is_ephemeral: boolean;
  os: string;
  runnerTypeName: string;
}

export interface RunnerTypeScaleConfig extends RunnerType {
  variants?: Map<string, RunnerTypeOptional>;
}

// Keep the cache as long as half of minimum time, this should reduce calls to AWS API
const ssmParametersCache = new LRU({ maxAge: (Config.Instance.minimumRunningTimeInMinutes * 60 * 1000) / 2 });

export function resetRunnersCaches() {
  ssmParametersCache.reset();
}

export async function findAmiID(metrics: Metrics, region: string, filter: string, owners = 'amazon'): Promise<string> {
  const ec2 = new EC2({ region: region });
  // Check if filter contains separator '|' and extract image name and account ID
  let imageName = filter;
  let actualOwners = owners;

  if (filter.includes('|')) {
    const parts = filter.split('|');
    if (parts.length === 2) {
      imageName = parts[0].trim();
      const extractedOwner = parts[1].trim();

      // Check if the extracted owner is only numbers (AWS account ID format)
      if (/^\d+$/.test(extractedOwner)) {
        actualOwners = extractedOwner;
      } else {
        console.error(
          `Invalid account ID format: '${extractedOwner}'. Account ID must` +
            ` contain only numbers. Using default value '${actualOwners}'`,
        );
      }
    }
  }

  const filters = [
    { Name: 'name', Values: [imageName] },
    { Name: 'state', Values: ['available'] },
  ];

  return redisCached('awsEC2', `findAmiID-${region}-${imageName}-${actualOwners}`, 10 * 60, 0.5, () => {
    return expBackOff(() => {
      return metrics.trackRequestRegion(
        region,
        metrics.ec2DescribeImagesSuccess,
        metrics.ec2DescribeImagesFailure,
        () => {
          return ec2
            .describeImages({ Owners: [actualOwners], Filters: filters })
            .then((data: DescribeImagesCommandOutput) => {
              /* istanbul ignore next */
              if (data.Images?.length === 0) {
                console.error(`No availabe images found for filter '${filter}'`);
                throw new Error(`No availabe images found for filter '${filter}'`);
              }
              sortByCreationDate(data);
              return data.Images?.shift()?.ImageId as string;
            });
        },
      );
    });
  });
}

// Shamelessly stolen from https://ajahne.github.io/blog/javascript/aws/2019/05/15/getting-an-ami-id-nodejs.html
function sortByCreationDate(data: DescribeImagesCommandOutput): void {
  const images = data.Images as Array<Image>;
  images.sort(function (a: Image, b: Image) {
    const dateA: string = a['CreationDate'] as string;
    const dateB: string = b['CreationDate'] as string;
    if (dateA < dateB) {
      return -1;
    }
    if (dateA > dateB) {
      return 1;
    }
    // dates are equal
    return 0;
  });

  // arrange the images by date in descending order
  images.reverse();
}

const EPHEMERAL_RUNNER_FINISHED_MAX_CLOCK_SKEW_SECONDS = 5 * 60;

// The runner host writes this tag on its own instance, so a future or malformed value must not pin it forever.
function parseEphemeralRunnerFinished(value: string | undefined, instanceId: string | undefined): number | undefined {
  if (!value) return undefined;
  const latestAccepted = Math.floor(new Date().getTime() / 1000) + EPHEMERAL_RUNNER_FINISHED_MAX_CLOCK_SKEW_SECONDS;
  if (!/^\d+$/.test(value) || Number(value) > latestAccepted) {
    console.warn(`[listRunners]: Ignoring invalid EphemeralRunnerFinished tag '${value}' on ${instanceId}`);
    return undefined;
  }
  return Number(value);
}

export async function listRunners(
  metrics: Metrics,
  filters: ListRunnerFilters | undefined = undefined,
  regions: Set<string> | undefined = undefined,
): Promise<RunnerInfo[]> {
  try {
    const ec2Filters = [
      { Name: 'tag:Application', Values: ['github-action-runner'] },
      { Name: 'instance-state-name', Values: ['running', 'pending'] },
    ];
    if (filters) {
      if (filters.instanceType) {
        ec2Filters.push({
          Name: 'instance-type',
          Values: [filters.instanceType],
        });
      }

      const tags = {
        applicationDeployDatetime: 'tag:ApplicationDeployDatetime',
        environment: 'tag:Environment',
        orgName: 'tag:Org',
        repoName: 'tag:Repo',
        runnerType: 'tag:RunnerType',
      };
      (Object.keys(tags) as Array<keyof typeof filters>)
        .filter((attr) => filters[attr] !== undefined)
        .filter((attr) => attr in tags)
        .forEach((attr) =>
          ec2Filters.push({ Name: tags[attr as keyof typeof tags], Values: [filters[attr] as string] }),
        );
      (filters.containsTags ?? []).forEach((tag) => {
        ec2Filters.push({ Name: `tag:${tag}`, Values: ['*'] });
      });
    }
    const awsRegionsInstances = Config.Instance.shuffledAwsRegionInstances;
    console.debug(`[listRunners]: REGIONS ${awsRegionsInstances}`);
    const runningInstances = (
      await Promise.all(
        awsRegionsInstances
          .filter((r) => regions?.has(r) ?? true)
          .map((awsRegion) => {
            console.debug(`[listRunners]: Running for region ${awsRegion}`);
            return expBackOff(() => {
              return metrics.trackRequestRegion(
                awsRegion,
                metrics.ec2DescribeInstancesAWSCallSuccess,
                metrics.ec2DescribeInstancesAWSCallFailure,
                () => {
                  return new EC2({ region: awsRegion })
                    .describeInstances({ Filters: ec2Filters })
                    .then((describeInstanceResult) => {
                      (
                        describeInstanceResult?.Reservations?.flatMap((reservation) => {
                          return (
                            reservation.Instances?.map((instance) => {
                              return `${instance.InstanceId} - ${
                                instance.Tags?.find((e) => e.Key === 'RunnerType')?.Value
                              }`;
                            }) ?? []
                          );
                        }) ?? []
                      ).filter((desc): desc is string => desc !== undefined);
                      console.debug(
                        `[listRunners]: Result for EC2({ region: ${awsRegion} })` +
                          `.describeInstances({ Filters: ${JSON.stringify(ec2Filters)} }) = ` +
                          `${describeInstanceResult?.Reservations?.length ?? 'UNDEF'}`,
                      );
                      return { describeInstanceResult, awsRegion };
                    });
                },
              );
            });
          }),
      )
    ).flat();
    console.debug(`[listRunners]: runningInstances = ${runningInstances.length}`);
    /* istanbul ignore next */
    return runningInstances.flatMap((itm) => {
      return (
        itm.describeInstanceResult?.Reservations?.flatMap((reservation) => {
          /* istanbul ignore next */
          return (
            reservation.Instances?.map((instance) => {
              const ebsVolumeReplacementRequestTimestamp = instance.Tags?.find(
                (e) => e.Key === 'EBSVolumeReplacementRequestTm',
              )?.Value;
              const ephemeralRunnerFinished = instance.Tags?.find((e) => e.Key === 'EphemeralRunnerFinished')?.Value;
              return {
                applicationDeployDatetime: instance.Tags?.find((e) => e.Key === 'ApplicationDeployDatetime')?.Value,
                awsRegion: itm.awsRegion,
                az: instance.Placement?.AvailabilityZone?.toLocaleLowerCase(),
                ebsVolumeReplacementRequestTimestamp: ebsVolumeReplacementRequestTimestamp
                  ? parseInt(ebsVolumeReplacementRequestTimestamp)
                  : undefined,
                environment: instance.Tags?.find((e) => e.Key === 'Environment')?.Value,
                ephemeralRunnerFinished: parseEphemeralRunnerFinished(ephemeralRunnerFinished, instance.InstanceId),
                ghRunnerId: instance.Tags?.find((e) => e.Key === 'GithubRunnerID')?.Value,
                instanceId: instance.InstanceId as string,
                instanceManagement: instance.Tags?.find((e) => e.Key == 'InstanceManagement')?.Value,
                launchTime: instance.LaunchTime,
                org: instance.Tags?.find((e) => e.Key === 'Org')?.Value,
                repo: instance.Tags?.find((e) => e.Key === 'Repo')?.Value,
                runnerType: instance.Tags?.find((e) => e.Key === 'RunnerType')?.Value,
              };
            }) ?? []
          );
        }) ?? []
      );
    });
  } catch (e) {
    console.error(`[listRunners]: ${e}`);
    throw e;
  }
}

export function getParameterNameForRunner(environment: string, instanceId: string): string {
  return `${environment}-${instanceId}`;
}

export async function listSSMParameters(metrics: Metrics, awsRegion: string): Promise<Map<string, ParameterMetadata>> {
  let parametersSet: Map<string, ParameterMetadata> = ssmParametersCache.get(awsRegion) as Map<
    string,
    ParameterMetadata
  >;

  if (parametersSet === undefined) {
    parametersSet = new Map<string, ParameterMetadata>();
    const ssm = new SSM({ region: awsRegion });
    let nextToken: string | undefined = undefined;

    do {
      const response = await expBackOff(() => {
        return metrics.trackRequestRegion(
          awsRegion,
          metrics.ssmDescribeParametersAWSCallSuccess,
          metrics.ssmDescribeParametersAWSCallFailure,
          () => {
            if (nextToken) {
              const reqParam: DescribeParametersRequest = { NextToken: nextToken };
              return ssm.describeParameters(reqParam);
            }
            return ssm.describeParameters();
          },
        );
      });
      nextToken = response.NextToken;
      /* istanbul ignore next */
      response.Parameters?.forEach((metadata) => {
        /* istanbul ignore next */
        if (metadata.Name !== undefined && metadata.Name.startsWith(`${Config.Instance.environment}-i`)) {
          parametersSet.set(metadata.Name, metadata);
        }
      });
    } while (nextToken);

    ssmParametersCache.set(awsRegion, parametersSet);
  }

  return parametersSet;
}

export async function doDeleteSSMParameter(paramName: string, metrics: Metrics, awsRegion: string): Promise<boolean> {
  try {
    const ssm = new SSM({ region: awsRegion });
    await expBackOff(() => {
      return metrics.trackRequestRegion(
        awsRegion,
        metrics.ssmdeleteParameterAWSCallSuccess,
        metrics.ssmdeleteParameterAWSCallFailure,
        () => {
          return ssm.deleteParameter({ Name: paramName });
        },
      );
    });
    console.debug(`[${awsRegion}] Parameter deleted: ${paramName}`);
    return true;
  } catch (e) {
    /* istanbul ignore next */
    console.error(
      `[terminateRunner - SSM.deleteParameter] [${awsRegion}] Failed ` + `deleting parameter ${paramName}: ${e}`,
    );
    /* istanbul ignore next */
    return false;
  }
}

export async function ensureDeleteOnTermination(
  ec2: EC2,
  instanceId: string,
  awsRegion: string,
  metrics: Metrics,
): Promise<void> {
  try {
    const attr = await expBackOff(() => {
      return metrics.trackRequestRegion(
        awsRegion,
        metrics.ec2DescribeInstanceAttributeAWSCallSuccess,
        metrics.ec2DescribeInstanceAttributeAWSCallFailure,
        () => {
          return ec2.describeInstanceAttribute({
            InstanceId: instanceId,
            Attribute: 'blockDeviceMapping',
          });
        },
      );
    });

    const devices = attr.BlockDeviceMappings ?? [];
    const needsFix = devices.filter((d) => d.Ebs && d.Ebs.DeleteOnTermination === false);

    if (needsFix.length === 0) return;

    const mappings = needsFix.map((d) => ({
      DeviceName: d.DeviceName,
      Ebs: { DeleteOnTermination: true },
    }));

    await expBackOff(() => {
      return metrics.trackRequestRegion(
        awsRegion,
        metrics.ec2ModifyInstanceAttributeAWSCallSuccess,
        metrics.ec2ModifyInstanceAttributeAWSCallFailure,
        () => {
          return ec2.modifyInstanceAttribute({
            InstanceId: instanceId,
            BlockDeviceMappings: mappings,
          });
        },
      );
    });

    console.info(`[${awsRegion}] Fixed DeleteOnTermination on ${needsFix.length} volume(s) for ${instanceId}`);
  } catch (e) {
    // Log but don't block termination — this is a best-effort fix.
    // If it fails, the next scale-down run or the cleanup script will catch it.
    console.warn(`[${awsRegion}] Failed to fix DeleteOnTermination for ${instanceId}: ${e}`);
  }
}

export async function terminateRunner(runner: RunnerInfo, metrics: Metrics): Promise<void> {
  try {
    const ec2 = new EC2({ region: runner.awsRegion });

    await ensureDeleteOnTermination(ec2, runner.instanceId, runner.awsRegion, metrics);

    await expBackOff(() => {
      return metrics.trackRequestRegion(
        runner.awsRegion,
        metrics.ec2TerminateInstancesAWSCallSuccess,
        metrics.ec2TerminateInstancesAWSCallFailure,
        () => {
          return ec2.terminateInstances({ InstanceIds: [runner.instanceId] });
        },
      );
    });
    console.info(`Runner terminated: ${runner.instanceId} ${runner.runnerType}`);
  } catch (e) {
    console.error(`[${runner.awsRegion}] [terminateRunner]: ${e}`);
    throw e;
  }
}

export async function addSSMParameterRunnerConfig(
  instancesId: string[],
  runnerParameters: RunnerInputParameters,
  customAmiExperiment: boolean,
  ssm: SSM,
  metrics: Metrics,
  awsRegion: string,
): Promise<void> {
  /* istanbul ignore next */
  if (instancesId.length == 0) {
    console.debug(`[${awsRegion}] No SSM parameter to be created, empty list of instances`);
    return;
  }

  let runnerConfig = await runnerParameters.runnerConfig(awsRegion, customAmiExperiment);
  if (customAmiExperiment) {
    runnerConfig = `${runnerConfig} #ON_AMI_EXPERIMENT`;
  }

  const createdSSMParams = await Promise.all(
    /* istanbul ignore next */
    instancesId.map(async (instanceId) => {
      const parameterName = getParameterNameForRunner(runnerParameters.environment, instanceId);
      return await expBackOff(() => {
        return metrics.trackRequestRegion(
          awsRegion,
          metrics.ssmPutParameterAWSCallSuccess,
          metrics.ssmPutParameterAWSCallFailure,
          async () => {
            await ssm.putParameter({
              Name: parameterName,
              Value: runnerConfig,
              Type: 'SecureString',
              // NOTE: This does need to be an stringified JSON array of objects, check docs at:
              // https://docs.aws.amazon.com/systems-manager/latest/userguide/example_ssm_PutParameter_section.html
              Policies: JSON.stringify([
                {
                  Type: 'Expiration',
                  Version: '1.0',
                  Attributes: {
                    //  Expire after 30 minutes from present time
                    Timestamp: new Date(Date.now() + 1000 * 60 * 30).toISOString(),
                  },
                },
              ]),
              Tags: [{ Key: 'RunnerInstanceId', Value: instanceId }],
            });
            return parameterName;
          },
        );
      });
    }) ?? [],
  );
  console.debug(`[${awsRegion}] Created SSM Parameters(s): ${createdSSMParams.join(',')}`);
}

function getLaunchTemplateName(runnerParameters: RunnerInputParameters): Array<string | undefined> {
  if (runnerParameters.runnerType.os === 'linux') {
    /* istanbul ignore next */
    if (runnerParameters.runnerType.runnerTypeName.includes('.arm64')) {
      return [Config.Instance.launchTemplateNameLinuxARM64, Config.Instance.launchTemplateVersionLinuxARM64];
    } else if (runnerParameters.runnerType.runnerTypeName.includes('.nvidia.gpu')) {
      return [Config.Instance.launchTemplateNameLinuxNvidia, Config.Instance.launchTemplateVersionLinuxNvidia];
    } else {
      return [Config.Instance.launchTemplateNameLinux, Config.Instance.launchTemplateVersionLinux];
    }
  } else {
    return [Config.Instance.launchTemplateNameWindows, Config.Instance.launchTemplateVersionWindows];
  }
}

async function getCreateRunnerSubnetSequence(
  runnerParameters: RunnerInputParameters,
  region: string,
  metrics: Metrics,
): Promise<Array<string>> {
  const azs = Array.from(new Set(Config.Instance.subnetIdToAZ.values()).values());
  const azCounts: Map<string, number> = new Map(azs.map((az) => [az, 0]));

  try {
    const filters: ListRunnerFilters = {
      environment: runnerParameters.environment,
      instanceType: runnerParameters.runnerType.instance_type,
    };
    (await listRunners(metrics, filters, new Set([region]))).forEach((runner) => {
      if (runner.az !== undefined && azCounts.has(runner.az)) {
        azCounts.set(runner.az, (azCounts.get(runner.az) ?? 0) + 1);
      }
    });
  } catch (e) {
    /* istanbul ignore next */
    console.error(`[getCreateRunnerSubnetSequence] Failed to list runners: ${e}`);
  }

  const vpcGroupedByCounts: Map<number, Array<string>> = new Map();
  azCounts.forEach((count, az) => {
    if (!vpcGroupedByCounts.has(count)) {
      vpcGroupedByCounts.set(count, []);
    }
    Config.Instance.azToSubnetIds.get(az)?.forEach((subnetId) => {
      vpcGroupedByCounts.get(count)?.push(subnetId);
    });
  });

  return Array.from(vpcGroupedByCounts.keys())
    .sort((a, b) => a - b)
    .map((count) => {
      return shuffleArrayInPlace(vpcGroupedByCounts.get(count) ?? []);
    })
    .flat();
}

export async function tryReuseRunner(
  runnerParameters: RunnerInputParameters,
  metrics: ScaleUpMetrics,
  actionRequest: ReuseActionRequest,
): Promise<RunnerInfo> {
  if (!Config.Instance.reuseFinalizeQueueUrl || !Config.Instance.runnerJobProfileArn) {
    console.info(
      '[tryReuseRunner]: REUSE_FINALIZE_QUEUE_URL or RUNNER_JOB_PROFILE_ARN is not set, not reusing runners',
    );
    throw new NoRunnersAvailable();
  }

  const filters: ListRunnerFilters = {
    applicationDeployDatetime: Config.Instance.datetimeDeploy,
    containsTags: ['GithubRunnerID', 'EphemeralRunnerFinished'],
    environment: runnerParameters.environment,
    instanceType: runnerParameters.runnerType.instance_type,
    orgName: runnerParameters.orgName,
    repoName: runnerParameters.repoName,
    runnerType: runnerParameters.runnerType.runnerTypeName,
  };
  if (await getJoinedStressTestExperiment('stresstest_awsfail', runnerParameters.runnerType.runnerTypeName)) {
    console.warn(
      `Joining stress test stresstest_awsfail, failing AWS reuse for ${runnerParameters.runnerType.runnerTypeName}`,
    );
    throw new RetryableScalingError('Stress test stockout');
  }

  const runners = shuffleArrayInPlace(await listRunners(metrics, filters));

  /* istanbul ignore next */
  if (runnerParameters.orgName !== undefined) {
    metrics.runnersReuseFoundOrg(runners.length, runnerParameters.orgName, runnerParameters.runnerType.runnerTypeName);
  } else if (runnerParameters.repoName !== undefined) {
    metrics.runnersReuseFoundRepo(
      runners.length,
      getRepo(runnerParameters.repoName),
      runnerParameters.runnerType.runnerTypeName,
    );
  }

  const ec2M: Map<string, EC2> = new Map();
  const ssmM: Map<string, SSM> = new Map();

  for (const runner of runners) {
    if (runner.ghRunnerId === undefined) {
      console.debug(`[tryReuseRunner]: Runner ${runner.instanceId} does not have a GithubRunnerID tag`);
      continue;
    }
    if (runner.awsRegion === undefined) {
      console.debug(`[tryReuseRunner]: Runner ${runner.instanceId} does not have a region`);
      continue;
    }
    if (runner.org === undefined && runner.repo === undefined) {
      console.debug(`[tryReuseRunner]: Runner ${runner.instanceId} does not have org or repo`);
      continue;
    }
    if (runner.ephemeralRunnerFinished !== undefined) {
      const finishedAt = moment.unix(runner.ephemeralRunnerFinished);

      if (finishedAt > moment(new Date()).subtract(1, 'minutes').utc()) {
        console.debug(`[tryReuseRunner]: Runner ${runner.instanceId} finished a job less than a minute ago`);
        continue;
      }

      if (finishedAt.add(Config.Instance.minimumRunningTimeInMinutes, 'minutes') < moment(new Date()).utc()) {
        console.debug(
          `[tryReuseRunner]: Runner ${runner.instanceId} has been idle for over minimumRunningTimeInMinutes time of ` +
            `${Config.Instance.minimumRunningTimeInMinutes} mins, so it's likely to be reclaimed soon and should ` +
            `not be reused. It's been idle since ${finishedAt.format()}`,
        );
        continue;
      }
    }

    try {
      if (runnerParameters.orgName !== undefined) {
        metrics.runnersReuseTryOrg(1, runnerParameters.orgName, runnerParameters.runnerType.runnerTypeName);
      } else if (runnerParameters.repoName !== undefined) {
        metrics.runnersReuseTryRepo(1, getRepo(runnerParameters.repoName), runnerParameters.runnerType.runnerTypeName);
      }

      await redisLocked(
        `tryReuseRunner`,
        runner.instanceId,
        async () => {
          // I suspect it will be too many requests against GH API to check if runner is really offline

          if (ssmM.has(runner.awsRegion) === false) {
            ssmM.set(runner.awsRegion, new SSM({ region: runner.awsRegion }));
          }
          const ssm = ssmM.get(runner.awsRegion) as SSM;
          if (ec2M.has(runner.awsRegion) === false) {
            ec2M.set(runner.awsRegion, new EC2({ region: runner.awsRegion }));
          }
          const ec2 = ec2M.get(runner.awsRegion) as EC2;

          const current = await expBackOff(() => {
            return metrics.trackRequestRegion(
              runner.awsRegion,
              metrics.ec2DescribeInstancesAWSCallSuccess,
              metrics.ec2DescribeInstancesAWSCallFailure,
              () => {
                return ec2.describeInstances({ InstanceIds: [runner.instanceId] });
              },
            );
          });
          const currentTags =
            current.Reservations?.flatMap((r) => r.Instances ?? []).find((i) => i.InstanceId === runner.instanceId)
              ?.Tags ?? [];
          const currentFinished = currentTags.find((t) => t.Key === 'EphemeralRunnerFinished')?.Value;
          if (
            currentTags.some((t) => t.Key === REUSE_TASK_ID_TAG) ||
            currentFinished === undefined ||
            (runner.ephemeralRunnerFinished !== undefined && currentFinished !== `${runner.ephemeralRunnerFinished}`)
          ) {
            throw new Error(`Runner ${runner.instanceId} is no longer available for reuse`);
          }

          const associations = await getAssociatedInstanceProfiles(ec2, runner.instanceId);
          const jobAssociationId = associations[0]?.AssociationId;
          if (
            associations.length !== 1 ||
            associations[0].IamInstanceProfile?.Arn !== Config.Instance.runnerJobProfileArn ||
            jobAssociationId === undefined
          ) {
            throw new Error(`Runner ${runner.instanceId} is not associated with the job instance profile`);
          }

          // should come before removing other tags, this is useful so
          // there is always a tag present for scaleDown to know that
          // it can/will be reused and avoid deleting it
          await expBackOff(() => {
            return metrics.trackRequestRegion(
              runner.awsRegion,
              metrics.ec2CreateTagsAWSCallSuccess,
              metrics.ec2CreateTagsAWSCallFailure,
              () => {
                return ec2.createTags({
                  Resources: [runner.instanceId],
                  Tags: [{ Key: 'EBSVolumeReplacementRequestTm', Value: `${Math.floor(Date.now() / 1000)}` }],
                });
              },
            );
          });
          console.debug(`[tryReuseRunner]: Reuse of runner ${runner.instanceId}: Created reuse tag`);

          await expBackOff(() => {
            return metrics.trackRequestRegion(
              runner.awsRegion,
              metrics.ec2DeleteTagsAWSCallSuccess,
              metrics.ec2DeleteTagsAWSCallFailure,
              () => {
                return ec2.deleteTags({
                  Resources: [runner.instanceId],
                  Tags: [{ Key: 'GithubRunnerID' }, { Key: 'EphemeralRunnerFinished' }],
                });
              },
            );
          });
          console.debug(`[tryReuseRunner]: Reuse of runner ${runner.instanceId}: Tags deleted`);

          const parameterName = getParameterNameForRunner(runnerParameters.environment, runner.instanceId);
          try {
            await expBackOff(() => {
              return metrics.trackRequestRegion(
                runner.awsRegion,
                metrics.ssmdeleteParameterAWSCallSuccess,
                metrics.ssmdeleteParameterAWSCallFailure,
                () => {
                  return ssm.deleteParameter({ Name: parameterName });
                },
              );
            });
          } catch (e) {
            if (awsErrorName(e) !== 'ParameterNotFound') throw e;
          }

          const replaceTask = await expBackOff(() => {
            return metrics.trackRequestRegion(
              runner.awsRegion,
              metrics.ec2CreateReplaceRootVolumeTaskSuccess,
              metrics.ec2CreateReplaceRootVolumeTaskFailure,
              () => {
                return ec2.createReplaceRootVolumeTask({
                  InstanceId: runner.instanceId,
                  DeleteReplacedRootVolume: true,
                });
              },
            );
          });
          const replaceRootVolumeTaskId = replaceTask.ReplaceRootVolumeTask?.ReplaceRootVolumeTaskId;
          if (!replaceRootVolumeTaskId) {
            throw new Error(`createReplaceRootVolumeTask for ${runner.instanceId} returned no task id`);
          }
          const startedAt = Math.floor(Date.now() / 1000);
          console.debug(`[tryReuseRunner]: Reuse of runner ${runner.instanceId}: Replace volume task created`);

          await expBackOff(() => {
            return metrics.trackRequestRegion(
              runner.awsRegion,
              metrics.ec2CreateTagsAWSCallSuccess,
              metrics.ec2CreateTagsAWSCallFailure,
              () => {
                return ec2.createTags({
                  Resources: [runner.instanceId],
                  Tags: [{ Key: REUSE_TASK_ID_TAG, Value: replaceRootVolumeTaskId }],
                });
              },
            );
          });

          await sendReuseFinalizeMessage(
            metrics,
            {
              instanceId: runner.instanceId,
              awsRegion: runner.awsRegion,
              replaceRootVolumeTaskId,
              jobAssociationId,
              runnerType: runnerParameters.runnerType,
              actionRequest: {
                id: actionRequest.id,
                eventType: actionRequest.eventType,
                repositoryOwner: actionRequest.repositoryOwner,
                repositoryName: actionRequest.repositoryName,
                installationId: actionRequest.installationId,
              },
              startedAt,
            },
            REUSE_FINALIZE_INITIAL_DELAY_S,
          );
          console.debug(`[tryReuseRunner]: Reuse of runner ${runner.instanceId}: Finalize message sent`);
        },
        undefined,
        180,
        0.05,
      );

      if (runnerParameters.orgName !== undefined) {
        metrics.runnersReuseSuccessOrg(
          runners.length,
          runnerParameters.orgName,
          runnerParameters.runnerType.runnerTypeName,
        );
      } else if (runnerParameters.repoName !== undefined) {
        metrics.runnersReuseSuccessRepo(
          runners.length,
          getRepo(runnerParameters.repoName),
          runnerParameters.runnerType.runnerTypeName,
        );
      }

      return runner;
    } catch (e) {
      console.debug(
        `[tryReuseRunner]: something happened preventing to reuse runnerid ` +
          `${runner.instanceId}, either an error or it is already locked to be reused ${e}`,
      );

      if (runnerParameters.orgName !== undefined) {
        metrics.runnersReuseFailureOrg(
          runners.length,
          runnerParameters.orgName,
          runnerParameters.runnerType.runnerTypeName,
        );
      } else if (runnerParameters.repoName !== undefined) {
        metrics.runnersReuseFailureRepo(
          runners.length,
          getRepo(runnerParameters.repoName),
          runnerParameters.runnerType.runnerTypeName,
        );
      }
    }
  }

  if (runnerParameters.orgName !== undefined) {
    metrics.runnersReuseGiveUpOrg(runners.length, runnerParameters.orgName, runnerParameters.runnerType.runnerTypeName);
  } else if (runnerParameters.repoName !== undefined) {
    metrics.runnersReuseGiveUpRepo(
      runners.length,
      getRepo(runnerParameters.repoName),
      runnerParameters.runnerType.runnerTypeName,
    );
  }

  throw new NoRunnersAvailable();
}

export async function createRunner(runnerParameters: RunnerInputParameters, metrics: Metrics): Promise<string> {
  try {
    console.debug('Runner configuration: ' + JSON.stringify(runnerParameters));

    if (await getJoinedStressTestExperiment('stresstest_awsfail', runnerParameters.runnerType.runnerTypeName)) {
      console.warn(
        `Joining stress test stresstest_awsfail, failing instance creation` +
          ` for ${runnerParameters.runnerType.runnerTypeName}`,
      );
      throw new RetryableScalingError('Stress test stresstest_awsfail');
    }
    if (await getJoinedStressTestExperiment('stresstest_stockout', runnerParameters.runnerType.runnerTypeName)) {
      console.warn(
        `Joining stress test stresstest_stockout, failing instance ` +
          `creation for ${runnerParameters.runnerType.runnerTypeName}`,
      );
      throw new RetryableScalingError('Stress test stresstest_stockout');
    }

    const storageDeviceName = runnerParameters.runnerType.os === 'linux' ? '/dev/xvda' : '/dev/sda1';
    const tags = [
      { Key: 'Application', Value: 'github-action-runner' },
      { Key: 'RunnerType', Value: runnerParameters.runnerType.runnerTypeName },
    ];
    /* istanbul ignore next */
    if (Config.Instance.datetimeDeploy) {
      tags.push({ Key: 'ApplicationDeployDatetime', Value: Config.Instance.datetimeDeploy });
    }
    if (runnerParameters.repoName !== undefined) {
      tags.push({
        Key: 'Repo',
        Value: runnerParameters.repoName,
      });
    }
    if (runnerParameters.orgName !== undefined) {
      tags.push({
        Key: 'Org',
        Value: runnerParameters.orgName,
      });
    }
    let customAmi = runnerParameters.runnerType.ami;
    let customAmiExperiment = false;
    if (runnerParameters.runnerType.ami_experiment) {
      console.info(`[createRunner]: Using AMI experiment for ${runnerParameters.runnerType.runnerTypeName}`);
      if (runnerParameters.runnerType.ami_experiment.percentage < 1) {
        const random = Math.random();
        if (random < runnerParameters.runnerType.ami_experiment.percentage) {
          console.info(
            `[createRunner]: Joined AMI experiment for ${runnerParameters.runnerType.runnerTypeName} ` +
              `(${random} > ${runnerParameters.runnerType.ami_experiment.percentage}) ` +
              `using AMI: ${runnerParameters.runnerType.ami_experiment.ami}`,
          );
          customAmi = runnerParameters.runnerType.ami_experiment.ami;
          customAmiExperiment = true;
        } else {
          /* istanbul ignore next */
          console.debug(
            `[createRunner]: Skipped AMI experiment for ${runnerParameters.runnerType.runnerTypeName} ` +
              `(${random} > ${runnerParameters.runnerType.ami_experiment.percentage}) `,
          );
        }
      }
    }
    const [launchTemplateName, launchTemplateVersion] = getLaunchTemplateName(runnerParameters);
    const errors: Array<[string, unknown, string]> = [];

    const labelsStrLog = `${
      runnerParameters.runnerType.labels ? ' [' + runnerParameters.runnerType.labels.join(',') + ']' : ''
    }`;

    const awsRegionsInstances = Config.Instance.shuffledAwsRegionInstances;
    for (const [awsRegionIdx, awsRegion] of awsRegionsInstances.entries()) {
      const runnerSubnetSequence = await getCreateRunnerSubnetSequence(runnerParameters, awsRegion, metrics);

      const ec2 = new EC2({ region: awsRegion });
      const ssm = new SSM({ region: awsRegion });

      const validSubnets = new Set(
        Config.Instance.awsRegionsToVpcIds
          .get(awsRegion)
          ?.map((vpcId) => Config.Instance.vpcIdToSubnetIds.get(vpcId) ?? [])
          .flat() ?? [],
      );

      const subnets = runnerSubnetSequence.filter((subnet) => validSubnets.has(subnet));
      for (const [subnetIdx, subnet] of subnets.entries()) {
        const vpcId = Config.Instance.subnetIdToVpcId.get(subnet) ?? '!UNDEF!';
        try {
          console.debug(
            `[${awsRegion}] [${vpcId}] [${subnet}] Attempting to create ` +
              `instance ${runnerParameters.runnerType.instance_type}${labelsStrLog}`,
          );

          const runInstancesResponse = await expBackOff(() => {
            return metrics.trackRequestRegion(
              awsRegion,
              metrics.ec2RunInstancesAWSCallSuccess,
              metrics.ec2RunInstancesAWSCallFailure,
              async () => {
                const params: RunInstancesCommandInput = {
                  MaxCount: 1,
                  MinCount: 1,
                  LaunchTemplate: {
                    LaunchTemplateName: launchTemplateName,
                    Version: launchTemplateVersion,
                  },
                  InstanceType: runnerParameters.runnerType.instance_type as RunInstancesCommandInput['InstanceType'],
                  BlockDeviceMappings: [
                    {
                      DeviceName: storageDeviceName,
                      Ebs: {
                        VolumeSize: runnerParameters.runnerType.disk_size,
                        VolumeType: 'gp3',
                        Encrypted: true,
                        DeleteOnTermination: true,
                      },
                    },
                  ],
                  NetworkInterfaces: [
                    {
                      Ipv6AddressCount: 1,
                      AssociatePublicIpAddress: true,
                      SubnetId: subnet,
                      Groups: Config.Instance.vpcIdToSecurityGroupIds.get(vpcId) ?? [],
                      DeviceIndex: 0,
                    },
                  ],
                  TagSpecifications: [
                    {
                      ResourceType: 'instance',
                      Tags: tags,
                    },
                  ],
                };
                if (customAmi) {
                  params.ImageId = await findAmiID(metrics, awsRegion, customAmi);
                }
                return await ec2.runInstances(params);
              },
            );
          });

          if (runInstancesResponse.Instances && runInstancesResponse.Instances.length > 0) {
            console.info(
              `Created instance(s) [${awsRegion}] [${vpcId}] [${subnet}]`,
              ` [${runnerParameters.runnerType.runnerTypeName}] [AMI?:${customAmi}] ${labelsStrLog}: `,
              runInstancesResponse.Instances.map((i) => i.InstanceId).join(','),
            );
            await addSSMParameterRunnerConfig(
              runInstancesResponse.Instances.filter((i) => i.InstanceId !== undefined).map(
                (i) => i.InstanceId as string,
              ),
              runnerParameters,
              customAmiExperiment,
              ssm,
              metrics,
              awsRegion,
            );

            // breaks
            return awsRegion;
          } else {
            const msg =
              `[${awsRegion}] [${vpcId}] [${subnet}] [${runnerParameters.runnerType.instance_type}] ` +
              `[${runnerParameters.runnerType.runnerTypeName}]${labelsStrLog} ec2.runInstances returned ` +
              `empty list of instaces created, but exit without throwing any exception (?!?!?!)`;
            errors.push([msg, undefined, awsRegion]);
            console.warn(msg);
          }
        } catch (e) {
          const msg =
            `[${subnetIdx}/${subnets.length} - ${subnet}] ` +
            `[${vpcId}] ` +
            `[${awsRegionIdx}/${awsRegionsInstances.length} - ${awsRegion}] Issue creating instance ` +
            `${runnerParameters.runnerType.instance_type}${labelsStrLog}: ${e}`;
          errors.push([msg, e, awsRegion]);
          console.warn(msg);
        }
      }
    }
    if (errors.length) {
      const errsCount: Map<string, number> = new Map();
      /* istanbul ignore next */
      errors.forEach((err) => {
        let key = 'undefined';
        try {
          // eslint-disable-next-line @typescript-eslint/no-explicit-any
          key = (err[1] as any).name;
        } catch (e) {
          try {
            // eslint-disable-next-line @typescript-eslint/no-explicit-any
            key = (err[1] as any).code;
          } catch (e) {
            try {
              // eslint-disable-next-line @typescript-eslint/no-explicit-any
              key = (err[1] as any).constructor.name;
            } catch (e) {
              try {
                key = typeof err[1];
              } catch (e) {
                console.debug(`could not get a type for ${err[1]}`);
              }
            }
          }
        }
        errsCount.set(key, (errsCount.get(key) ?? 0) + 1);
        metrics.ec2RunInstancesAWSCallException(runnerParameters.runnerType.instance_type, err[2], key);
      });
      let excSumm = '';
      errsCount.forEach((count, excep) => {
        excSumm += ` "${excep}": ${count},`;
      });
      throw new Error(
        `[${runnerParameters.runnerType.instance_type}]${labelsStrLog} Giving up creating instance, all regions, ` +
          `availability zones and subnets failed. Total exceptions: ${errors.length}; Exceptions count:${excSumm}`,
      );
    } else {
      /* istanbul ignore next */
      throw new Error(
        `[${runnerParameters.runnerType.instance_type}]${labelsStrLog} Failed to runInstances ` +
          `without any exception captured! Check AWS_REGIONS_TO_VPC_IDS, ` +
          `VPC_ID_TO_SECURITY_GROUP_IDS and VPC_ID_TO_SUBNET_IDS environment variables!`,
      );
    }
  } catch (e) {
    /* istanbul ignore next */
    if (e instanceof Error) {
      console.error(`[createRunner]: ${e} - ${e.stack}`);
    } else {
      console.error(`[createRunner]: ${e}`);
    }
    throw e;
  }
}
