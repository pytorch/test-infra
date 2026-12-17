import { EC2, IamInstanceProfileAssociation, Instance, ReplaceRootVolumeTask } from '@aws-sdk/client-ec2';
import { SSM } from '@aws-sdk/client-ssm';
import { SQSBatchItemFailure, SQSRecord } from 'aws-lambda';

import { redisLocked } from './cache';
import { Config } from './config';
import { Metrics } from './metrics';
import { RunnerInputParameters, RunnerType, addSSMParameterRunnerConfig } from './runners';
import { ActionRequestMessage, createRunnerConfigArgument } from './scale-up';
import { sqsSendMessage } from './sqs';
import { expBackOff, Repo } from './utils';

export const REUSE_TASK_ID_TAG = 'ReuseTaskId';
export const REUSE_FINALIZE_INITIAL_DELAY_S = 30;
const REUSE_FINALIZE_PENDING_DELAY_S = 15;
const LOCK_TIMEOUT_S = 60;
const LOCK_ACQUIRE_TIMEOUT_S = 20;
const PENDING_TASK_STATES = new Set(['pending', 'in-progress']);

export type ReuseActionRequest = Pick<
  ActionRequestMessage,
  'id' | 'eventType' | 'repositoryOwner' | 'repositoryName' | 'installationId'
>;

export interface ReuseFinalizeMessage {
  instanceId: string;
  awsRegion: string;
  replaceRootVolumeTaskId: string;
  jobAssociationId: string;
  runnerType: RunnerType;
  actionRequest: ReuseActionRequest;
  startedAt: number;
}

type ReuseFinalizeOutcome = 'success' | 'failure' | 'pending' | 'stale' | 'alreadyFinalized' | 'exception';

export class ReuseFinalizeMetrics extends Metrics {
  constructor() {
    super('reuseFinalize');
  }

  outcome(outcome: ReuseFinalizeOutcome) {
    this.countEntry(`run.reuseFinalize.${outcome}`, 1);
  }

  private ec2Call(api: string, result: 'success' | 'failure', awsRegion: string, ms: number) {
    this.countEntry('aws.calls.total', 1);
    this.countEntry('aws.ec2.calls.total', 1);
    this.countEntry(`aws.ec2.${api}.count`, 1);
    this.countEntry(`aws.ec2.${api}.${result}`, 1);
    this.addEntry(`aws.ec2.${api}.wallclock`, ms);

    const dimensions = new Map([['Region', awsRegion]]);
    this.countEntry('aws.calls.perRegion.total', 1, dimensions);
    this.countEntry('aws.ec2.calls.perRegion.total', 1, dimensions);
    this.countEntry(`aws.ec2.perRegion.${api}.count`, 1, dimensions);
    this.countEntry(`aws.ec2.perRegion.${api}.${result}`, 1, dimensions);
    this.addEntry(`aws.ec2.perRegion.${api}.wallclock`, ms, dimensions);
  }

  ec2DescribeReplaceRootVolumeTasksSuccess(awsRegion: string, ms: number) {
    this.ec2Call('describeReplaceRootVolumeTasks', 'success', awsRegion, ms);
  }

  ec2DescribeReplaceRootVolumeTasksFailure(awsRegion: string, ms: number) {
    this.ec2Call('describeReplaceRootVolumeTasks', 'failure', awsRegion, ms);
  }

  ec2DescribeIamInstanceProfileAssociationsSuccess(awsRegion: string, ms: number) {
    this.ec2Call('describeIamInstanceProfileAssociations', 'success', awsRegion, ms);
  }

  ec2DescribeIamInstanceProfileAssociationsFailure(awsRegion: string, ms: number) {
    this.ec2Call('describeIamInstanceProfileAssociations', 'failure', awsRegion, ms);
  }

  ec2ReplaceIamInstanceProfileAssociationSuccess(awsRegion: string, ms: number) {
    this.ec2Call('replaceIamInstanceProfileAssociation', 'success', awsRegion, ms);
  }

  ec2ReplaceIamInstanceProfileAssociationFailure(awsRegion: string, ms: number) {
    this.ec2Call('replaceIamInstanceProfileAssociation', 'failure', awsRegion, ms);
  }
}

export function awsErrorName(e: unknown): string | undefined {
  return (e as { name?: string } | null | undefined)?.name;
}

export function maxReuseFinalizeWaitSeconds(): number {
  return Math.max(120, Math.min(8 * 60, (Config.Instance.minimumRunningTimeInMinutes + 2) * 60));
}

export async function getAssociatedInstanceProfiles(
  ec2: EC2,
  instanceId: string,
): Promise<Array<IamInstanceProfileAssociation>> {
  const response = await expBackOff(() => {
    return ec2.describeIamInstanceProfileAssociations({
      Filters: [
        { Name: 'instance-id', Values: [instanceId] },
        { Name: 'state', Values: ['associated'] },
      ],
    });
  });
  return response.IamInstanceProfileAssociations ?? [];
}

export async function sendReuseFinalizeMessage(metrics: Metrics, message: ReuseFinalizeMessage, delaySeconds: number) {
  if (!Config.Instance.reuseFinalizeQueueUrl) {
    throw new Error('REUSE_FINALIZE_QUEUE_URL is not set');
  }
  await sqsSendMessage(metrics, message, Config.Instance.reuseFinalizeQueueUrl, delaySeconds);
}

function nowSeconds(): number {
  return Math.floor(Date.now() / 1000);
}

function parseMessage(body: string): ReuseFinalizeMessage {
  const msg = JSON.parse(body) as ReuseFinalizeMessage;
  const valid =
    typeof msg?.instanceId === 'string' &&
    typeof msg.awsRegion === 'string' &&
    typeof msg.replaceRootVolumeTaskId === 'string' &&
    typeof msg.jobAssociationId === 'string' &&
    typeof msg.startedAt === 'number' &&
    typeof msg.runnerType?.runnerTypeName === 'string' &&
    typeof msg.actionRequest?.id === 'number' &&
    typeof msg.actionRequest.eventType === 'string' &&
    typeof msg.actionRequest.repositoryOwner === 'string' &&
    typeof msg.actionRequest.repositoryName === 'string';
  if (!valid) {
    throw new Error(`Malformed reuse finalize message: ${body}`);
  }
  return msg;
}

async function describeInstance(ec2: EC2, msg: ReuseFinalizeMessage, metrics: Metrics): Promise<Instance | undefined> {
  const instanceId = msg.instanceId;
  try {
    const response = await expBackOff(() => {
      return metrics.trackRequestRegion(
        msg.awsRegion,
        metrics.ec2DescribeInstancesAWSCallSuccess,
        metrics.ec2DescribeInstancesAWSCallFailure,
        () => ec2.describeInstances({ InstanceIds: [instanceId] }),
      );
    });
    return response.Reservations?.flatMap((r) => r.Instances ?? []).find((i) => i.InstanceId === instanceId);
  } catch (e) {
    if (awsErrorName(e) === 'InvalidInstanceID.NotFound') {
      return undefined;
    }
    throw e;
  }
}

function getStaleReason(instance: Instance | undefined, msg: ReuseFinalizeMessage): string | undefined {
  if (instance === undefined) return 'instance not found';
  const tag = (key: string) => instance.Tags?.find((t) => t.Key === key)?.Value;
  if (instance.State?.Name !== 'running') return `instance state is ${instance.State?.Name}`;
  if (tag('Environment') !== Config.Instance.environment) return `Environment tag is ${tag('Environment')}`;
  if (tag('Application') !== 'github-action-runner') return `Application tag is ${tag('Application')}`;
  if (tag(REUSE_TASK_ID_TAG) !== msg.replaceRootVolumeTaskId) return `${REUSE_TASK_ID_TAG} tag does not match`;
  if (tag('GithubRunnerID') !== undefined) return 'GithubRunnerID tag is set';
  return undefined;
}

async function describeReplaceTask(
  ec2: EC2,
  msg: ReuseFinalizeMessage,
  metrics: ReuseFinalizeMetrics,
): Promise<ReplaceRootVolumeTask | undefined> {
  const response = await expBackOff(() => {
    return metrics.trackRequestRegion(
      msg.awsRegion,
      metrics.ec2DescribeReplaceRootVolumeTasksSuccess,
      metrics.ec2DescribeReplaceRootVolumeTasksFailure,
      () => ec2.describeReplaceRootVolumeTasks({ ReplaceRootVolumeTaskIds: [msg.replaceRootVolumeTaskId] }),
    );
  });
  return response.ReplaceRootVolumeTasks?.find(
    (t) => t.ReplaceRootVolumeTaskId === msg.replaceRootVolumeTaskId && t.InstanceId === msg.instanceId,
  );
}

async function deleteReuseTaskTag(ec2: EC2, msg: ReuseFinalizeMessage, metrics: Metrics) {
  await expBackOff(() => {
    return metrics.trackRequestRegion(
      msg.awsRegion,
      metrics.ec2DeleteTagsAWSCallSuccess,
      metrics.ec2DeleteTagsAWSCallFailure,
      () => {
        return ec2.deleteTags({
          Resources: [msg.instanceId],
          Tags: [{ Key: REUSE_TASK_ID_TAG, Value: msg.replaceRootVolumeTaskId }],
        });
      },
    );
  });
}

async function terminalFailure(ec2: EC2, msg: ReuseFinalizeMessage, metrics: ReuseFinalizeMetrics, reason: string) {
  console.error(
    `[reuseFinalize] Root volume replacement ${msg.replaceRootVolumeTaskId} of ${msg.instanceId} will not be ` +
      `finalized: ${reason}`,
  );
  const retryQueueUrl = Config.Instance.retryScaleUpRecordQueueUrl;
  if (retryQueueUrl) {
    const fallback: ActionRequestMessage = {
      id: msg.actionRequest.id,
      eventType: msg.actionRequest.eventType,
      repositoryOwner: msg.actionRequest.repositoryOwner,
      repositoryName: msg.actionRequest.repositoryName,
      installationId: msg.actionRequest.installationId,
      runnerLabels: [msg.runnerType.runnerTypeName],
    };
    await sqsSendMessage(metrics, fallback, retryQueueUrl, 0);
    try {
      await deleteReuseTaskTag(ec2, msg, metrics);
    } catch (e) {
      console.error(
        `[reuseFinalize] Requeued the request but failed to remove ${REUSE_TASK_ID_TAG} from ${msg.instanceId}; ` +
          `scale-down reclaims the instance after its grace period`,
        e,
      );
    }
  } else {
    console.error(`[reuseFinalize] RETRY_SCALE_UP_CHRON_RECORD_QUEUE_URL is not set, cannot requeue the request`);
    await deleteReuseTaskTag(ec2, msg, metrics);
  }
  metrics.outcome('failure');
}

async function writeRunnerConfig(msg: ReuseFinalizeMessage, metrics: ReuseFinalizeMetrics) {
  const repo: Repo = { owner: msg.actionRequest.repositoryOwner, repo: msg.actionRequest.repositoryName };
  const runnerParameters: RunnerInputParameters = {
    environment: Config.Instance.environment,
    runnerType: msg.runnerType,
    runnerConfig: (awsRegion: string, experimentalRunner: boolean) => {
      return createRunnerConfigArgument(
        msg.runnerType,
        repo,
        msg.actionRequest.installationId,
        metrics,
        awsRegion,
        experimentalRunner,
      );
    },
  };
  try {
    const ssm = new SSM({ region: msg.awsRegion });
    await addSSMParameterRunnerConfig([msg.instanceId], runnerParameters, false, ssm, metrics, msg.awsRegion);
  } catch (e) {
    if (awsErrorName(e) !== 'ParameterAlreadyExists') throw e;
    console.info(`[reuseFinalize] Runner config for ${msg.instanceId} was already written, keeping it`);
  }
}

async function deliverRunnerConfig(ec2: EC2, msg: ReuseFinalizeMessage, metrics: ReuseFinalizeMetrics) {
  const associations = await metrics.trackRequestRegion(
    msg.awsRegion,
    metrics.ec2DescribeIamInstanceProfileAssociationsSuccess,
    metrics.ec2DescribeIamInstanceProfileAssociationsFailure,
    () => getAssociatedInstanceProfiles(ec2, msg.instanceId),
  );
  if (associations.length === 0) {
    throw new Error(`${msg.instanceId} has no associated instance profile`);
  }
  if (!associations.some((a) => a.AssociationId === msg.jobAssociationId)) {
    console.info(`[reuseFinalize] ${msg.instanceId} no longer has association ${msg.jobAssociationId}`);
    await deleteReuseTaskTag(ec2, msg, metrics);
    metrics.outcome('alreadyFinalized');
    return;
  }

  await expBackOff(() => {
    return metrics.trackRequestRegion(
      msg.awsRegion,
      metrics.ec2CreateTagsAWSCallSuccess,
      metrics.ec2CreateTagsAWSCallFailure,
      () => {
        return ec2.createTags({
          Resources: [msg.instanceId],
          Tags: [{ Key: 'EBSVolumeReplacementRequestTm', Value: `${nowSeconds()}` }],
        });
      },
    );
  });

  await writeRunnerConfig(msg, metrics);

  try {
    await expBackOff(() => {
      return metrics.trackRequestRegion(
        msg.awsRegion,
        metrics.ec2ReplaceIamInstanceProfileAssociationSuccess,
        metrics.ec2ReplaceIamInstanceProfileAssociationFailure,
        () => {
          return ec2.replaceIamInstanceProfileAssociation({
            AssociationId: msg.jobAssociationId,
            IamInstanceProfile: { Arn: Config.Instance.runnerBootstrapProfileArn },
          });
        },
      );
    });
  } catch (e) {
    if (awsErrorName(e) !== 'InvalidAssociationID.NotFound') throw e;
    console.info(`[reuseFinalize] Association ${msg.jobAssociationId} of ${msg.instanceId} was already replaced: ${e}`);
    await deleteReuseTaskTag(ec2, msg, metrics);
    metrics.outcome('alreadyFinalized');
    return;
  }

  await deleteReuseTaskTag(ec2, msg, metrics);
  metrics.outcome('success');
  console.info(`[reuseFinalize] Runner config delivered to ${msg.instanceId}`);
}

async function finalizeInstance(msg: ReuseFinalizeMessage, metrics: ReuseFinalizeMetrics) {
  const ec2 = new EC2({ region: msg.awsRegion });

  const staleReason = getStaleReason(await describeInstance(ec2, msg, metrics), msg);
  if (staleReason !== undefined) {
    console.info(`[reuseFinalize] Skipping ${msg.instanceId} (${msg.replaceRootVolumeTaskId}): ${staleReason}`);
    metrics.outcome('stale');
    return;
  }

  if (!Config.Instance.runnerBootstrapProfileArn) {
    return terminalFailure(ec2, msg, metrics, 'RUNNER_BOOTSTRAP_PROFILE_ARN is not set');
  }

  const taskState = (await describeReplaceTask(ec2, msg, metrics))?.TaskState;
  if (taskState !== undefined && PENDING_TASK_STATES.has(taskState)) {
    const waitedS = nowSeconds() - msg.startedAt;
    if (waitedS >= maxReuseFinalizeWaitSeconds()) {
      return terminalFailure(ec2, msg, metrics, `still ${taskState} after ${waitedS}s`);
    }
    if (!Config.Instance.reuseFinalizeQueueUrl) {
      return terminalFailure(ec2, msg, metrics, `still ${taskState} and REUSE_FINALIZE_QUEUE_URL is not set`);
    }
    await sendReuseFinalizeMessage(metrics, msg, REUSE_FINALIZE_PENDING_DELAY_S);
    metrics.outcome('pending');
    return;
  }
  if (taskState !== 'succeeded') {
    return terminalFailure(ec2, msg, metrics, `task state is ${taskState ?? 'unknown (task not found)'}`);
  }

  await deliverRunnerConfig(ec2, msg, metrics);
}

export async function reuseFinalize(
  records: Array<SQSRecord>,
  metrics: ReuseFinalizeMetrics,
): Promise<Array<SQSBatchItemFailure>> {
  const failures: Array<SQSBatchItemFailure> = [];
  await Promise.all(
    records.map(async (record) => {
      try {
        const msg = parseMessage(record.body);
        await redisLocked(
          'reuseFinalize',
          msg.instanceId,
          () => finalizeInstance(msg, metrics),
          undefined,
          LOCK_TIMEOUT_S,
          LOCK_ACQUIRE_TIMEOUT_S,
        );
      } catch (e) {
        console.error(`[reuseFinalize] Failed to process message ${record.messageId}`, e);
        metrics.outcome('exception');
        failures.push({ itemIdentifier: record.messageId });
      }
    }),
  );
  return failures;
}
