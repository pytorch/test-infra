import { SQSRecord } from 'aws-lambda';
import nock from 'nock';

import { redisLocked } from './cache';
import { Config } from './config';
import {
  ReuseFinalizeMessage,
  ReuseFinalizeMetrics,
  maxReuseFinalizeWaitSeconds,
  reuseFinalize,
  sendReuseFinalizeMessage,
} from './reuse-finalize';
import { createRunnerConfigArgument } from './scale-up';
import { sqsSendMessage } from './sqs';

const mockEC2 = {
  createTags: jest.fn(),
  deleteTags: jest.fn(),
  describeIamInstanceProfileAssociations: jest.fn(),
  describeInstances: jest.fn(),
  describeReplaceRootVolumeTasks: jest.fn(),
  replaceIamInstanceProfileAssociation: jest.fn(),
};
const mockSSM = {
  putParameter: jest.fn(),
};

jest.mock('@aws-sdk/client-ec2', () => ({
  EC2: jest.fn().mockImplementation(() => mockEC2),
}));
jest.mock('@aws-sdk/client-ssm', () => ({
  SSM: jest.fn().mockImplementation(() => mockSSM),
}));
jest.mock('./sqs', () => ({
  sqsSendMessage: jest.fn(),
}));
jest.mock('./scale-up', () => ({
  /* eslint-disable-next-line @typescript-eslint/no-explicit-any */
  ...(jest.requireActual('./scale-up') as any),
  createRunnerConfigArgument: jest.fn(),
}));
jest.mock('./cache', () => ({
  /* eslint-disable-next-line @typescript-eslint/no-explicit-any */
  ...(jest.requireActual('./cache') as any),
  redisLocked: jest.fn(),
}));

const NOW_S = 1653609600;
const JOB_PROFILE = 'arn:aws:iam::123:instance-profile/job-profile';
const BOOTSTRAP_PROFILE = 'arn:aws:iam::123:instance-profile/bootstrap-profile';
const QUEUE_URL = 'https://sqs.us-east-1.amazonaws.com/123/gi-ci-reuse-finalize';
const RETRY_QUEUE_URL = 'https://sqs.us-east-1.amazonaws.com/123/gi-ci-retry';

const baseConfig = {
  environment: 'gi-ci',
  enableOrganizationRunners: false,
  minimumRunningTimeInMinutes: 10,
  reuseFinalizeQueueUrl: QUEUE_URL,
  retryScaleUpRecordQueueUrl: RETRY_QUEUE_URL,
  runnerBootstrapProfileArn: BOOTSTRAP_PROFILE,
  runnerJobProfileArn: JOB_PROFILE,
};

const baseMessage: ReuseFinalizeMessage = {
  instanceId: 'i-0113',
  awsRegion: 'us-east-1',
  replaceRootVolumeTaskId: 'replacevol-0113',
  jobAssociationId: 'iip-assoc-job',
  runnerType: {
    instance_type: 'c5.2xlarge',
    os: 'linux',
    disk_size: 100,
    runnerTypeName: 'linux.2xlarge',
    is_ephemeral: true,
  },
  actionRequest: {
    id: 7,
    eventType: 'workflow_job',
    repositoryOwner: 'pytorch',
    repositoryName: 'pytorch',
    installationId: 113,
  },
  startedAt: NOW_S - 60,
};

const awsError = (name: string) => Object.assign(new Error(`${name} happened`), { name });

function record(msg: object | string, messageId = 'msg-1'): SQSRecord {
  return { messageId, body: typeof msg === 'string' ? msg : JSON.stringify(msg) } as unknown as SQSRecord;
}

function instance(overrides: { state?: string; tags?: Record<string, string | undefined> } = {}) {
  const tags: Record<string, string | undefined> = {
    Environment: 'gi-ci',
    Application: 'github-action-runner',
    ReuseTaskId: 'replacevol-0113',
    ...overrides.tags,
  };
  return {
    Reservations: [
      {
        Instances: [
          {
            InstanceId: 'i-0113',
            State: { Name: overrides.state ?? 'running' },
            Tags: Object.entries(tags)
              .filter(([, v]) => v !== undefined)
              .map(([Key, Value]) => ({ Key, Value })),
          },
        ],
      },
    ],
  };
}

function taskInState(state: string, instanceId = 'i-0113') {
  return {
    ReplaceRootVolumeTasks: [{ ReplaceRootVolumeTaskId: 'replacevol-0113', InstanceId: instanceId, TaskState: state }],
  };
}

const reuseTaskTagDeletion = {
  Resources: ['i-0113'],
  Tags: [{ Key: 'ReuseTaskId', Value: 'replacevol-0113' }],
};

const expectedFallback = {
  id: 7,
  eventType: 'workflow_job',
  repositoryOwner: 'pytorch',
  repositoryName: 'pytorch',
  installationId: 113,
  runnerLabels: ['linux.2xlarge'],
};

let metrics: ReuseFinalizeMetrics;

function setConfig(overrides: object = {}) {
  jest
    .spyOn(Config, 'Instance', 'get')
    .mockImplementation(() => ({ ...baseConfig, ...overrides } as unknown as Config));
}

function expectNoDelivery() {
  expect(mockSSM.putParameter).not.toBeCalled();
  expect(mockEC2.replaceIamInstanceProfileAssociation).not.toBeCalled();
  expect(createRunnerConfigArgument).not.toBeCalled();
}

function expectTerminalFailure() {
  expectNoDelivery();
  expect(sqsSendMessage).toBeCalledTimes(1);
  expect(sqsSendMessage).toBeCalledWith(metrics, expectedFallback, RETRY_QUEUE_URL, 0);
  expect(mockEC2.deleteTags).toBeCalledTimes(1);
  expect(mockEC2.deleteTags).toBeCalledWith(reuseTaskTagDeletion);
  expect((sqsSendMessage as jest.Mock).mock.invocationCallOrder[0]).toBeLessThan(
    mockEC2.deleteTags.mock.invocationCallOrder[0],
  );
}

beforeEach(() => {
  jest.clearAllMocks();
  jest.restoreAllMocks();
  nock.disableNetConnect();
  setConfig();
  Date.now = jest.fn(() => NOW_S * 1000);

  metrics = new ReuseFinalizeMetrics();
  jest.spyOn(metrics, 'sendMetrics').mockResolvedValue(undefined);

  (redisLocked as jest.Mock).mockImplementation(async (ns: string, key: string, cb: () => Promise<unknown>) => cb());
  (createRunnerConfigArgument as jest.Mock).mockResolvedValue('--url https://github.com/pytorch/pytorch --token X');
  (sqsSendMessage as jest.Mock).mockResolvedValue(undefined);
  mockEC2.createTags.mockResolvedValue({});
  mockEC2.deleteTags.mockResolvedValue({});
  mockEC2.describeInstances.mockResolvedValue(instance());
  mockEC2.describeReplaceRootVolumeTasks.mockResolvedValue(taskInState('succeeded'));
  mockEC2.describeIamInstanceProfileAssociations.mockResolvedValue({
    IamInstanceProfileAssociations: [{ AssociationId: 'iip-assoc-job', IamInstanceProfile: { Arn: JOB_PROFILE } }],
  });
  mockEC2.replaceIamInstanceProfileAssociation.mockResolvedValue({});
  mockSSM.putParameter.mockResolvedValue({});
});

describe('maxReuseFinalizeWaitSeconds', () => {
  it.each([
    [1, 180],
    [5, 420],
    [10, 480],
    [60, 480],
  ])('minimumRunningTimeInMinutes %d waits up to %d seconds', (minutes, expected) => {
    setConfig({ minimumRunningTimeInMinutes: minutes });
    expect(maxReuseFinalizeWaitSeconds()).toEqual(expected);
  });
});

describe('sendReuseFinalizeMessage', () => {
  it('fails when the queue is not configured', async () => {
    setConfig({ reuseFinalizeQueueUrl: undefined });
    await expect(sendReuseFinalizeMessage(metrics, baseMessage, 30)).rejects.toThrow('REUSE_FINALIZE_QUEUE_URL');
    expect(sqsSendMessage).not.toBeCalled();
  });
});

describe('reuseFinalize', () => {
  it('writes the runner config and swaps to the bootstrap profile once the replacement succeeded', async () => {
    expect(await reuseFinalize([record(baseMessage)], metrics)).toEqual([]);

    expect(redisLocked).toBeCalledWith('reuseFinalize', 'i-0113', expect.any(Function), undefined, 60, 20);
    expect(mockEC2.describeInstances).toBeCalledWith({ InstanceIds: ['i-0113'] });
    expect(mockEC2.describeReplaceRootVolumeTasks).toBeCalledWith({ ReplaceRootVolumeTaskIds: ['replacevol-0113'] });
    expect(mockEC2.describeIamInstanceProfileAssociations).toBeCalledWith({
      Filters: [
        { Name: 'instance-id', Values: ['i-0113'] },
        { Name: 'state', Values: ['associated'] },
      ],
    });
    expect(mockEC2.createTags).toBeCalledWith({
      Resources: ['i-0113'],
      Tags: [{ Key: 'EBSVolumeReplacementRequestTm', Value: `${NOW_S}` }],
    });
    expect(createRunnerConfigArgument).toBeCalledWith(
      baseMessage.runnerType,
      { owner: 'pytorch', repo: 'pytorch' },
      113,
      metrics,
      'us-east-1',
      false,
    );
    expect(mockSSM.putParameter).toBeCalledTimes(1);
    expect(mockSSM.putParameter).toBeCalledWith({
      Name: 'gi-ci-i-0113',
      Value: '--url https://github.com/pytorch/pytorch --token X',
      Type: 'SecureString',
      Policies: expect.any(String),
      Tags: [{ Key: 'RunnerInstanceId', Value: 'i-0113' }],
    });
    expect(mockEC2.replaceIamInstanceProfileAssociation).toBeCalledWith({
      AssociationId: 'iip-assoc-job',
      IamInstanceProfile: { Arn: BOOTSTRAP_PROFILE },
    });
    expect(mockSSM.putParameter.mock.invocationCallOrder[0]).toBeLessThan(
      mockEC2.replaceIamInstanceProfileAssociation.mock.invocationCallOrder[0],
    );
    expect(mockEC2.deleteTags).toBeCalledWith(reuseTaskTagDeletion);
    expect(sqsSendMessage).not.toBeCalled();
  });

  it('re-enqueues the message while the replacement is pending', async () => {
    mockEC2.describeReplaceRootVolumeTasks.mockResolvedValue(taskInState('pending'));

    expect(await reuseFinalize([record(baseMessage)], metrics)).toEqual([]);

    expect(sqsSendMessage).toBeCalledTimes(1);
    expect(sqsSendMessage).toBeCalledWith(metrics, baseMessage, QUEUE_URL, 15);
    expectNoDelivery();
    expect(mockEC2.deleteTags).not.toBeCalled();
  });

  it.each([
    [5, 419, false],
    [5, 420, true],
    [10, 479, false],
    [10, 480, true],
  ])(
    'with minimumRunningTimeInMinutes %d an in-progress task after %ds times out: %s',
    async (minutes, waitedS, timesOut) => {
      setConfig({ minimumRunningTimeInMinutes: minutes });
      mockEC2.describeReplaceRootVolumeTasks.mockResolvedValue(taskInState('in-progress'));

      expect(await reuseFinalize([record({ ...baseMessage, startedAt: NOW_S - waitedS })], metrics)).toEqual([]);

      if (timesOut) {
        expectTerminalFailure();
      } else {
        expect(sqsSendMessage).toBeCalledWith(metrics, { ...baseMessage, startedAt: NOW_S - waitedS }, QUEUE_URL, 15);
        expect(mockEC2.deleteTags).not.toBeCalled();
      }
    },
  );

  it('treats a pending task as a failure when the finalize queue is not configured', async () => {
    setConfig({ reuseFinalizeQueueUrl: undefined });
    mockEC2.describeReplaceRootVolumeTasks.mockResolvedValue(taskInState('pending'));

    expect(await reuseFinalize([record(baseMessage)], metrics)).toEqual([]);

    expectTerminalFailure();
  });

  it.each(['failed', 'failing', 'failing-detached', 'failed-detached', 'something-new'])(
    'falls back to a new scale-up request when the task state is %s',
    async (state) => {
      mockEC2.describeReplaceRootVolumeTasks.mockResolvedValue(taskInState(state));

      expect(await reuseFinalize([record(baseMessage)], metrics)).toEqual([]);

      expectTerminalFailure();
    },
  );

  it.each([
    ['missing', { ReplaceRootVolumeTasks: [] }],
    ['for another instance', taskInState('succeeded', 'i-other')],
  ])('falls back to a new scale-up request when the task is %s', async (_name, response) => {
    mockEC2.describeReplaceRootVolumeTasks.mockResolvedValue(response);

    expect(await reuseFinalize([record(baseMessage)], metrics)).toEqual([]);

    expectTerminalFailure();
  });

  it('cannot requeue the request when the retry queue is not configured', async () => {
    setConfig({ retryScaleUpRecordQueueUrl: undefined });
    mockEC2.describeReplaceRootVolumeTasks.mockResolvedValue(taskInState('failed'));
    const consoleError = jest.spyOn(console, 'error');

    expect(await reuseFinalize([record(baseMessage)], metrics)).toEqual([]);

    expectNoDelivery();
    expect(mockEC2.deleteTags).toBeCalledWith(reuseTaskTagDeletion);
    expect(sqsSendMessage).not.toBeCalled();
    const notSetCall = consoleError.mock.calls.findIndex((args) =>
      String(args[0]).includes('RETRY_SCALE_UP_CHRON_RECORD_QUEUE_URL is not set'),
    );
    expect(notSetCall).toBeGreaterThanOrEqual(0);
    expect(consoleError.mock.invocationCallOrder[notSetCall]).toBeLessThan(
      mockEC2.deleteTags.mock.invocationCallOrder[0],
    );
  });

  it('reports the record for retry and keeps the reuse tag when the fallback request cannot be sent', async () => {
    mockEC2.describeReplaceRootVolumeTasks.mockResolvedValue(taskInState('failed'));
    (sqsSendMessage as jest.Mock).mockRejectedValue(new Error('Failed to send message to retry queue'));

    expect(await reuseFinalize([record(baseMessage)], metrics)).toEqual([{ itemIdentifier: 'msg-1' }]);

    expect(sqsSendMessage).toBeCalledWith(metrics, expectedFallback, RETRY_QUEUE_URL, 0);
    expect(mockEC2.deleteTags).not.toBeCalled();
    expectNoDelivery();
  });

  it('acknowledges the record once the fallback request was sent even if removing the reuse tag fails', async () => {
    mockEC2.describeReplaceRootVolumeTasks.mockResolvedValue(taskInState('failed'));
    mockEC2.deleteTags.mockRejectedValue(new Error('EC2 unavailable'));

    expect(await reuseFinalize([record(baseMessage)], metrics)).toEqual([]);

    expect(sqsSendMessage).toBeCalledTimes(1);
    expect(sqsSendMessage).toBeCalledWith(metrics, expectedFallback, RETRY_QUEUE_URL, 0);
    expect(mockEC2.deleteTags).toBeCalledWith(reuseTaskTagDeletion);
    expectNoDelivery();
  });

  it.each([
    ['is not set', { runnerBootstrapProfileArn: undefined }],
    ['is empty', { runnerBootstrapProfileArn: '' }],
  ])('fails closed when RUNNER_BOOTSTRAP_PROFILE_ARN %s', async (_name, override) => {
    setConfig(override);

    expect(await reuseFinalize([record(baseMessage)], metrics)).toEqual([]);

    expect(mockEC2.describeReplaceRootVolumeTasks).not.toBeCalled();
    expectTerminalFailure();
  });

  it('does not require RUNNER_JOB_PROFILE_ARN', async () => {
    setConfig({ runnerJobProfileArn: undefined });

    expect(await reuseFinalize([record(baseMessage)], metrics)).toEqual([]);

    expect(mockEC2.replaceIamInstanceProfileAssociation).toBeCalledWith({
      AssociationId: 'iip-assoc-job',
      IamInstanceProfile: { Arn: BOOTSTRAP_PROFILE },
    });
  });

  it.each([
    ['the instance is gone', { Reservations: [] }],
    ['the instance is stopped', instance({ state: 'stopped' })],
    ['the environment differs', instance({ tags: { Environment: 'other-env' } })],
    ['the application differs', instance({ tags: { Application: 'something-else' } })],
    ['the reuse task differs', instance({ tags: { ReuseTaskId: 'replacevol-other' } })],
    ['the reuse task tag was removed', instance({ tags: { ReuseTaskId: undefined } })],
    ['a runner already registered', instance({ tags: { GithubRunnerID: '1234' } })],
  ])('does nothing when %s', async (_name, response) => {
    mockEC2.describeInstances.mockResolvedValue(response);

    expect(await reuseFinalize([record(baseMessage)], metrics)).toEqual([]);

    expect(mockEC2.describeReplaceRootVolumeTasks).not.toBeCalled();
    expect(mockEC2.createTags).not.toBeCalled();
    expect(mockEC2.deleteTags).not.toBeCalled();
    expectNoDelivery();
    expect(sqsSendMessage).not.toBeCalled();
  });

  it('does nothing when the instance id is unknown to EC2', async () => {
    mockEC2.describeInstances.mockRejectedValue(awsError('InvalidInstanceID.NotFound'));

    expect(await reuseFinalize([record(baseMessage)], metrics)).toEqual([]);

    expect(mockEC2.describeReplaceRootVolumeTasks).not.toBeCalled();
    expectNoDelivery();
  });

  it('does not write the config or swap again when the association was already replaced', async () => {
    mockEC2.describeIamInstanceProfileAssociations.mockResolvedValue({
      IamInstanceProfileAssociations: [
        { AssociationId: 'iip-assoc-new', IamInstanceProfile: { Arn: BOOTSTRAP_PROFILE } },
      ],
    });

    expect(await reuseFinalize([record(baseMessage)], metrics)).toEqual([]);

    expectNoDelivery();
    expect(mockEC2.createTags).not.toBeCalled();
    expect(mockEC2.deleteTags).toBeCalledWith(reuseTaskTagDeletion);
    expect(sqsSendMessage).not.toBeCalled();
  });

  it('reports the record for retry when the instance has no associated profile', async () => {
    mockEC2.describeIamInstanceProfileAssociations.mockResolvedValue({ IamInstanceProfileAssociations: [] });

    expect(await reuseFinalize([record(baseMessage)], metrics)).toEqual([{ itemIdentifier: 'msg-1' }]);

    expectNoDelivery();
    expect(mockEC2.createTags).not.toBeCalled();
    expect(mockEC2.deleteTags).not.toBeCalled();
    expect(sqsSendMessage).not.toBeCalled();
  });

  it('keeps an already written runner config and still swaps the profile', async () => {
    mockSSM.putParameter.mockRejectedValue(awsError('ParameterAlreadyExists'));

    expect(await reuseFinalize([record(baseMessage)], metrics)).toEqual([]);

    expect(mockSSM.putParameter).toBeCalledTimes(1);
    expect(mockSSM.putParameter).toBeCalledWith(expect.not.objectContaining({ Overwrite: expect.anything() }));
    expect(createRunnerConfigArgument).toBeCalledTimes(1);
    expect(mockEC2.replaceIamInstanceProfileAssociation).toBeCalledTimes(1);
    expect(mockEC2.deleteTags).toBeCalledWith(reuseTaskTagDeletion);
  });

  it('returns cleanly when the profile swap is rejected with InvalidAssociationID.NotFound', async () => {
    mockEC2.replaceIamInstanceProfileAssociation.mockRejectedValue(awsError('InvalidAssociationID.NotFound'));

    expect(await reuseFinalize([record(baseMessage)], metrics)).toEqual([]);

    expect(mockEC2.replaceIamInstanceProfileAssociation).toBeCalledTimes(1);
    expect(mockEC2.deleteTags).toBeCalledWith(reuseTaskTagDeletion);
    expect(sqsSendMessage).not.toBeCalled();
  });

  it('reports the record for retry when the profile swap is rejected with IncorrectState', async () => {
    mockEC2.replaceIamInstanceProfileAssociation.mockRejectedValue(awsError('IncorrectState'));

    expect(await reuseFinalize([record(baseMessage)], metrics)).toEqual([{ itemIdentifier: 'msg-1' }]);

    expect(mockEC2.replaceIamInstanceProfileAssociation).toBeCalledTimes(1);
    expect(mockEC2.deleteTags).not.toBeCalled();
  });

  it('reports the record for retry when the profile swap fails unexpectedly', async () => {
    mockEC2.replaceIamInstanceProfileAssociation.mockRejectedValue(awsError('UnauthorizedOperation'));

    expect(await reuseFinalize([record(baseMessage)], metrics)).toEqual([{ itemIdentifier: 'msg-1' }]);

    expect(mockEC2.deleteTags).not.toBeCalled();
  });

  it('reports the record for retry when writing the runner config fails unexpectedly', async () => {
    mockSSM.putParameter.mockRejectedValue(awsError('AccessDeniedException'));

    expect(await reuseFinalize([record(baseMessage)], metrics)).toEqual([{ itemIdentifier: 'msg-1' }]);

    expect(mockEC2.replaceIamInstanceProfileAssociation).not.toBeCalled();
  });

  it('reports only the failing records of a batch', async () => {
    mockEC2.describeInstances.mockImplementation(async ({ InstanceIds }: { InstanceIds: string[] }) => {
      if (InstanceIds[0] === 'i-broken') throw awsError('InternalError');
      return instance();
    });

    const failures = await reuseFinalize(
      [record({ ...baseMessage, instanceId: 'i-broken' }, 'msg-broken'), record(baseMessage, 'msg-ok')],
      metrics,
    );

    expect(failures).toEqual([{ itemIdentifier: 'msg-broken' }]);
    expect(mockEC2.replaceIamInstanceProfileAssociation).toBeCalledTimes(1);
  });

  it.each([
    ['not json', 'not json'],
    ['missing fields', JSON.stringify({ instanceId: 'i-0113' })],
    ['missing action request', JSON.stringify({ ...baseMessage, actionRequest: undefined })],
  ])('reports a malformed message (%s) for retry', async (_name, body) => {
    expect(await reuseFinalize([record(body)], metrics)).toEqual([{ itemIdentifier: 'msg-1' }]);

    expect(redisLocked).not.toBeCalled();
    expect(mockEC2.describeInstances).not.toBeCalled();
  });
});
