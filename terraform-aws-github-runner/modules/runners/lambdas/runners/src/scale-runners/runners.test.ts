import {
  RunnerInputParameters,
  createRunner,
  ensureDeleteOnTermination,
  findAmiID,
  listRunners,
  listSSMParameters,
  resetRunnersCaches,
  terminateRunner,
  tryReuseRunner,
  NoRunnersAvailable,
} from './runners';
import { RunnerInfo } from './utils';
import { ScaleUpMetrics } from './metrics';

import { Config } from './config';
import nock from 'nock';
import { locallyCached, clearLocalCache, redisLocked } from './cache';
import moment from 'moment';
import { DescribeInstancesCommandOutput } from '@aws-sdk/client-ec2';

const runnerConfigFn = jest.fn().mockImplementation((awsRegion: string) => {
  return `${awsRegion}-BLAH`;
});
const mockEC2 = {
  createTags: jest.fn().mockResolvedValue({}),
  deleteTags: jest.fn().mockResolvedValue({}),
  createReplaceRootVolumeTask: jest.fn().mockResolvedValue({}),
  describeIamInstanceProfileAssociations: jest.fn().mockResolvedValue({}),
  describeInstances: jest.fn().mockResolvedValue({}),
  describeInstanceAttribute: jest.fn().mockResolvedValue({ BlockDeviceMappings: [] }),
  modifyInstanceAttribute: jest.fn().mockResolvedValue({}),
  runInstances: jest.fn().mockResolvedValue({}),
  terminateInstances: jest.fn().mockResolvedValue({}),
  describeImages: jest.fn().mockImplementation(() =>
    Promise.resolve({
      Images: [
        { CreationDate: '2024-07-09T12:32:23+0000', ImageId: 'ami-234' },
        { CreationDate: '2024-07-09T13:55:23+0000', ImageId: 'ami-AGDGADU113' },
        { CreationDate: '2024-07-09T13:32:23+0000', ImageId: 'ami-113' },
        { CreationDate: '2024-07-09T13:32:23+0000', ImageId: 'ami-1113' },
      ],
    }),
  ),
};

const mockSSMdescribeParametersRet = jest.fn().mockResolvedValue({});
const mockSSM = {
  deleteParameter: jest.fn().mockResolvedValue({}),
  describeParameters: mockSSMdescribeParametersRet,
  putParameter: jest.fn().mockResolvedValue({}),
};
jest.mock('@aws-sdk/client-ec2', () => ({
  EC2: jest.fn().mockImplementation(() => mockEC2),
}));
jest.mock('@aws-sdk/client-ssm', () => ({
  SSM: jest.fn().mockImplementation(() => mockSSM),
}));
const mockSQS = {
  sendMessageBatch: jest.fn().mockResolvedValue({}),
};
jest.mock('@aws-sdk/client-sqs', () => ({
  SQS: jest.fn().mockImplementation(() => mockSQS),
}));
jest.mock('@aws-sdk/client-cloudwatch', () => ({
  CloudWatch: jest.requireActual('@aws-sdk/client-cloudwatch').CloudWatch,
}));
jest.mock('./utils', () => ({
  /* eslint-disable-next-line @typescript-eslint/no-explicit-any */
  ...(jest.requireActual('./utils') as any),
  shuffleArrayInPlace: <T>(a: Array<T>) => a.sort(),
}));
jest.mock('./cache', () => ({
  /* eslint-disable-next-line @typescript-eslint/no-explicit-any */
  ...(jest.requireActual('./cache') as any),
  redisClearCacheKeyPattern: jest.fn(),
  redisLocked: jest.fn().mockImplementation(async <T>(ns: string, k: string, cb: () => Promise<T>): Promise<T> => {
    return await cb();
  }),
  redisCached: jest
    .fn()
    .mockImplementation(async <T>(ns: string, k: string, t: number, j: number, fn: () => Promise<T>): Promise<T> => {
      return await locallyCached(ns, k, t, fn);
    }),
  /* eslint-disable-next-line @typescript-eslint/no-unused-vars */
  getJoinedStressTestExperiment: jest.fn().mockImplementation(async (experimentKey: string, defaultValue: string) => {
    return false;
  }),
}));
jest.mock('./gh-auth');

function createExpectedRunInstancesLinux(
  runnerParameters: RunnerInputParameters,
  subnetId: number,
  enableOrg = false,
  vpcIdx: string | undefined = undefined,
  ami: string | undefined = undefined,
) {
  const vpcId = vpcIdx ?? Config.Instance.shuffledVPCsForAwsRegion(Config.Instance.awsRegion)[0];
  const tags = [
    { Key: 'Application', Value: 'github-action-runner' },
    { Key: 'RunnerType', Value: runnerParameters.runnerType.runnerTypeName },
  ];
  if (enableOrg) {
    tags.push({
      Key: 'Org',
      Value: runnerParameters.orgName as string,
    });
  } else {
    tags.push({
      Key: 'Repo',
      Value: runnerParameters.repoName as string,
    });
  }
  const secGroup = Config.Instance.vpcIdToSecurityGroupIds.get(vpcId) || [];
  const snetId = ['sub-0113', 'sub-7777', 'sub-1234', 'sub-4321', 'sub-1235', 'sub-4322'][subnetId];
  return {
    MaxCount: 1,
    MinCount: 1,
    LaunchTemplate: {
      LaunchTemplateName: runnerParameters.runnerType.runnerTypeName.includes('.nvidia.gpu')
        ? Config.Instance.launchTemplateNameLinuxNvidia
        : Config.Instance.launchTemplateNameLinux,
      Version: runnerParameters.runnerType.runnerTypeName.includes('.nvidia.gpu')
        ? Config.Instance.launchTemplateVersionLinuxNvidia
        : Config.Instance.launchTemplateVersionLinux,
    },
    InstanceType: runnerParameters.runnerType.instance_type,
    BlockDeviceMappings: [
      {
        DeviceName: '/dev/xvda',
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
        SubnetId: snetId,
        Groups: secGroup,
        DeviceIndex: 0,
      },
    ],
    TagSpecifications: [
      {
        ResourceType: 'instance',
        Tags: tags,
      },
    ],
    ImageId: ami,
  };
}

const metrics = new ScaleUpMetrics();

function expectReuseFinalizeStarted(runnerParameters: RunnerInputParameters) {
  expect(mockEC2.describeIamInstanceProfileAssociations).toBeCalledWith({
    Filters: [
      { Name: 'instance-id', Values: ['i-0113'] },
      { Name: 'state', Values: ['associated'] },
    ],
  });
  expect(mockSSM.deleteParameter).toBeCalledWith({ Name: 'wg113-i-0113' });
  expect(mockEC2.createTags).toBeCalledWith({
    Resources: ['i-0113'],
    Tags: [{ Key: 'ReuseTaskId', Value: 'replacevol-0113' }],
  });
  expect(mockSSM.putParameter).not.toBeCalled();
  expect(mockSQS.sendMessageBatch).toBeCalledTimes(1);
  const sqsCall = mockSQS.sendMessageBatch.mock.calls[0][0];
  expect(sqsCall.QueueUrl).toEqual('https://sqs.us-east-1.amazonaws.com/123/gi-ci-reuse-finalize');
  expect(sqsCall.Entries).toHaveLength(1);
  expect(sqsCall.Entries[0].DelaySeconds).toEqual(30);
  expect(JSON.parse(sqsCall.Entries[0].MessageBody)).toEqual({
    instanceId: 'i-0113',
    awsRegion: 'us-east-1',
    replaceRootVolumeTaskId: 'replacevol-0113',
    jobAssociationId: 'iip-assoc-job',
    runnerType: runnerParameters.runnerType,
    actionRequest: {
      id: 1,
      eventType: 'workflow_job',
      repositoryOwner: 'jeanschmidt',
      repositoryName: 'regularizationTheory',
      installationId: 113,
    },
    startedAt: 1653609600,
  });
}

beforeEach(async () => {
  jest.resetModules();
  jest.clearAllMocks();
  jest.restoreAllMocks();
  nock.disableNetConnect();

  jest.spyOn(metrics, 'sendMetrics').mockImplementation(async () => {
    return;
  });

  Date.now = jest.fn(() => new Date(Date.UTC(2022, 4, 27)).valueOf());
});

describe('list instances', () => {
  const mockDescribeInstances = mockEC2.describeInstances;
  const config = {
    awsRegion: 'us-east-1',
    environment: 'gi-ci',
    minimumRunningTimeInMinutes: 45,
    shuffledAwsRegionInstances: ['us-east-1'],
  };

  beforeEach(() => {
    resetRunnersCaches();
    clearLocalCache();
    mockDescribeInstances.mockClear();
    const mockRunningInstances: DescribeInstancesCommandOutput = {
      Reservations: [
        {
          Instances: [
            {
              LaunchTime: new Date('2020-10-10T14:48:00.000+09:00'),
              InstanceId: 'i-1234',
              Tags: [
                { Key: 'Repo', Value: 'CoderToCat/hello-world' },
                { Key: 'Org', Value: 'CoderToCat' },
                { Key: 'Application', Value: 'github-action-runner' },
              ],
            },
            {
              LaunchTime: new Date('2020-10-11T14:48:00.000+09:00'),
              InstanceId: 'i-5678',
              Tags: [
                { Key: 'Repo', Value: 'SomeAwesomeCoder/some-amazing-library' },
                { Key: 'Org', Value: 'SomeAwesomeCoder' },
                { Key: 'Application', Value: 'github-action-runner' },
              ],
            },
          ],
        },
      ],
      $metadata: {},
    };
    mockDescribeInstances.mockResolvedValue(mockRunningInstances);
    jest.spyOn(Config, 'Instance', 'get').mockImplementation(() => config as unknown as Config);
  });

  it('ec2 fails', async () => {
    const errMsg = 'Error message';
    mockDescribeInstances.mockClear().mockRejectedValue(Error(errMsg));
    expect(listRunners(metrics)).rejects.toThrowError(errMsg);
  });

  it('returns a list of instances', async () => {
    const resp = await listRunners(metrics);
    expect(resp.length).toBe(2);
    expect(resp).toContainEqual({
      awsRegion: Config.Instance.awsRegion,
      instanceId: 'i-1234',
      launchTime: new Date('2020-10-10T14:48:00.000+09:00'),
      repo: 'CoderToCat/hello-world',
      org: 'CoderToCat',
    });
    expect(resp).toContainEqual({
      awsRegion: Config.Instance.awsRegion,
      instanceId: 'i-5678',
      launchTime: new Date('2020-10-11T14:48:00.000+09:00'),
      repo: 'SomeAwesomeCoder/some-amazing-library',
      org: 'SomeAwesomeCoder',
    });
  });

  it('keeps only past or clock-skew EphemeralRunnerFinished tag values', async () => {
    const nowSeconds = Math.floor(new Date().getTime() / 1000);
    const tagValues: Record<string, string> = {
      'i-past': `${nowSeconds - 600}`,
      'i-skew': `${nowSeconds + 120}`,
      'i-future': `${nowSeconds + 3600}`,
      'i-garbage': 'not-a-number',
      'i-partial': `${nowSeconds - 600}abc`,
    };
    mockDescribeInstances.mockResolvedValue({
      Reservations: [
        {
          Instances: Object.entries(tagValues).map(([instanceId, value]) => ({
            InstanceId: instanceId,
            Tags: [
              { Key: 'Application', Value: 'github-action-runner' },
              { Key: 'EphemeralRunnerFinished', Value: value },
            ],
          })),
        },
      ],
      $metadata: {},
    });

    const resp = await listRunners(metrics);
    const finished = Object.fromEntries(resp.map((r) => [r.instanceId, r.ephemeralRunnerFinished]));

    expect(finished).toEqual({
      'i-past': nowSeconds - 600,
      'i-skew': nowSeconds + 120,
      'i-future': undefined,
      'i-garbage': undefined,
      'i-partial': undefined,
    });
  });

  it('calls EC2 describe instances', async () => {
    await listRunners(metrics);
    expect(mockEC2.describeInstances).toBeCalled();
  });

  it('filters instances on repo name', async () => {
    await listRunners(metrics, { repoName: 'SomeAwesomeCoder/some-amazing-library' });
    expect(mockEC2.describeInstances).toBeCalledWith({
      Filters: [
        { Name: 'tag:Application', Values: ['github-action-runner'] },
        { Name: 'instance-state-name', Values: ['running', 'pending'] },
        { Name: 'tag:Repo', Values: ['SomeAwesomeCoder/some-amazing-library'] },
      ],
    });
  });

  it('filters instances on org name', async () => {
    await listRunners(metrics, { orgName: 'SomeAwesomeCoder' });
    expect(mockEC2.describeInstances).toBeCalledWith({
      Filters: [
        { Name: 'tag:Application', Values: ['github-action-runner'] },
        { Name: 'instance-state-name', Values: ['running', 'pending'] },
        { Name: 'tag:Org', Values: ['SomeAwesomeCoder'] },
      ],
    });
  });

  it('filters instances on org name', async () => {
    await listRunners(metrics, { environment: 'unit-test-environment' });
    expect(mockEC2.describeInstances).toBeCalledWith({
      Filters: [
        { Name: 'tag:Application', Values: ['github-action-runner'] },
        { Name: 'instance-state-name', Values: ['running', 'pending'] },
        { Name: 'tag:Environment', Values: ['unit-test-environment'] },
      ],
    });
  });

  it('filters instances on both org name and repo name', async () => {
    await listRunners(metrics, { orgName: 'SomeAwesomeCoder', repoName: 'SomeAwesomeCoder/some-amazing-library' });
    expect(mockEC2.describeInstances).toBeCalledWith({
      Filters: [
        { Name: 'tag:Application', Values: ['github-action-runner'] },
        { Name: 'instance-state-name', Values: ['running', 'pending'] },
        { Name: 'tag:Org', Values: ['SomeAwesomeCoder'] },
        { Name: 'tag:Repo', Values: ['SomeAwesomeCoder/some-amazing-library'] },
      ],
    });
  });
});

describe('listSSMParameters', () => {
  beforeEach(() => {
    mockSSMdescribeParametersRet.mockClear();
    resetRunnersCaches();
    const config = {
      environment: 'gi-ci',
      minimumRunningTimeInMinutes: 45,
    };
    jest.spyOn(Config, 'Instance', 'get').mockImplementation(() => config as unknown as Config);
  });

  it('calls twice, check if cached, resets cache, calls again', async () => {
    const api1 = ['gi-ci-ilalala', 'gi-ci-ihelloWorld'];
    const api2 = ['gi-ci-iasdf', 'gi-ci-ifdsa'];
    const api3 = ['gi-ci-iAGDGADUWG113', 'gi-ci-i33'];
    const ret1 = new Map(api1.concat(api2).map((s) => [s, { Name: s }]));
    const ret2 = new Map(api3.map((s) => [s, { Name: s }]));

    mockSSMdescribeParametersRet.mockResolvedValueOnce({
      NextToken: 'token',
      Parameters: api1.map((s) => {
        return { Name: s };
      }),
    });
    mockSSMdescribeParametersRet.mockResolvedValueOnce({
      Parameters: api2.map((s) => {
        return { Name: s };
      }),
    });
    mockSSMdescribeParametersRet.mockResolvedValueOnce({
      Parameters: api3.map((s) => {
        return { Name: s };
      }),
    });

    await expect(listSSMParameters(metrics, Config.Instance.awsRegion)).resolves.toEqual(ret1);
    await expect(listSSMParameters(metrics, Config.Instance.awsRegion)).resolves.toEqual(ret1);
    resetRunnersCaches();
    await expect(listSSMParameters(metrics, Config.Instance.awsRegion)).resolves.toEqual(ret2);

    expect(mockSSMdescribeParametersRet).toBeCalledTimes(3);
    expect(mockSSM.describeParameters).toBeCalledWith();
    expect(mockSSM.describeParameters).toBeCalledWith({ NextToken: 'token' });
    expect(mockSSM.describeParameters).toBeCalledWith();
  });
});

describe('ensureDeleteOnTermination', () => {
  beforeEach(() => {
    mockEC2.describeInstanceAttribute.mockClear();
    mockEC2.modifyInstanceAttribute.mockClear();
  });

  it('does nothing when all volumes have DeleteOnTermination=true', async () => {
    mockEC2.describeInstanceAttribute.mockResolvedValueOnce({
      BlockDeviceMappings: [{ DeviceName: '/dev/xvda', Ebs: { DeleteOnTermination: true, VolumeId: 'vol-111' } }],
    });

    await ensureDeleteOnTermination(mockEC2 as any, 'i-1234', 'us-east-1', metrics);

    expect(mockEC2.describeInstanceAttribute).toBeCalledWith({
      InstanceId: 'i-1234',
      Attribute: 'blockDeviceMapping',
    });
    expect(mockEC2.modifyInstanceAttribute).not.toBeCalled();
  });

  it('fixes volumes with DeleteOnTermination=false', async () => {
    mockEC2.describeInstanceAttribute.mockResolvedValueOnce({
      BlockDeviceMappings: [{ DeviceName: '/dev/xvda', Ebs: { DeleteOnTermination: false, VolumeId: 'vol-111' } }],
    });

    await ensureDeleteOnTermination(mockEC2 as any, 'i-5678', 'us-east-1', metrics);

    expect(mockEC2.modifyInstanceAttribute).toBeCalledWith({
      InstanceId: 'i-5678',
      BlockDeviceMappings: [{ DeviceName: '/dev/xvda', Ebs: { DeleteOnTermination: true } }],
    });
  });

  it('only fixes volumes that need fixing', async () => {
    mockEC2.describeInstanceAttribute.mockResolvedValueOnce({
      BlockDeviceMappings: [
        { DeviceName: '/dev/xvda', Ebs: { DeleteOnTermination: true, VolumeId: 'vol-111' } },
        { DeviceName: '/dev/sdb', Ebs: { DeleteOnTermination: false, VolumeId: 'vol-222' } },
      ],
    });

    await ensureDeleteOnTermination(mockEC2 as any, 'i-9999', 'us-east-1', metrics);

    expect(mockEC2.modifyInstanceAttribute).toBeCalledWith({
      InstanceId: 'i-9999',
      BlockDeviceMappings: [{ DeviceName: '/dev/sdb', Ebs: { DeleteOnTermination: true } }],
    });
  });

  it('does nothing when no block devices returned', async () => {
    mockEC2.describeInstanceAttribute.mockResolvedValueOnce({ BlockDeviceMappings: [] });

    await ensureDeleteOnTermination(mockEC2 as any, 'i-1234', 'us-east-1', metrics);

    expect(mockEC2.modifyInstanceAttribute).not.toBeCalled();
  });

  it('does not throw on failure — logs warning instead', async () => {
    mockEC2.describeInstanceAttribute.mockRejectedValueOnce(new Error('API error'));
    const warnSpy = jest.spyOn(console, 'warn').mockImplementation();

    await ensureDeleteOnTermination(mockEC2 as any, 'i-1234', 'us-east-1', metrics);

    expect(warnSpy).toBeCalledWith(expect.stringContaining('Failed to fix DeleteOnTermination'));
    expect(mockEC2.modifyInstanceAttribute).not.toBeCalled();
    warnSpy.mockRestore();
  });
});

describe('terminateRunner', () => {
  beforeEach(() => {
    mockSSMdescribeParametersRet.mockClear();
    mockEC2.terminateInstances.mockClear();
    mockEC2.describeInstanceAttribute.mockClear().mockResolvedValue({ BlockDeviceMappings: [] });
    mockEC2.modifyInstanceAttribute.mockClear();
    const config = {
      environment: 'gi-ci',
      minimumRunningTimeInMinutes: 45,
    };
    jest.spyOn(Config, 'Instance', 'get').mockImplementation(() => config as unknown as Config);

    resetRunnersCaches();
  });

  it('calls ensureDeleteOnTermination before terminateInstances', async () => {
    const runner: RunnerInfo = {
      awsRegion: Config.Instance.awsRegion,
      instanceId: 'i-1234',
      environment: 'gi-ci',
    };
    await terminateRunner(runner, metrics);

    expect(mockEC2.describeInstanceAttribute).toBeCalledWith({
      InstanceId: 'i-1234',
      Attribute: 'blockDeviceMapping',
    });
    expect(mockEC2.terminateInstances).toBeCalledWith({
      InstanceIds: [runner.instanceId],
    });
  });

  it('still terminates even if ensureDeleteOnTermination fails', async () => {
    mockEC2.describeInstanceAttribute.mockRejectedValueOnce(new Error('API error'));
    const runner: RunnerInfo = {
      awsRegion: Config.Instance.awsRegion,
      instanceId: 'i-1234',
      environment: 'gi-ci',
    };
    jest.spyOn(console, 'warn').mockImplementation();

    await terminateRunner(runner, metrics);

    expect(mockEC2.terminateInstances).toBeCalledWith({
      InstanceIds: [runner.instanceId],
    });
  });

  it('fails to terminate', async () => {
    const errMsg = 'Error message';
    const runner: RunnerInfo = {
      awsRegion: Config.Instance.awsRegion,
      instanceId: '1234',
    };
    mockEC2.terminateInstances.mockClear().mockRejectedValueOnce(Error(errMsg));
    expect(terminateRunner(runner, metrics)).rejects.toThrowError(errMsg);
  });

  it('terminates multiple runners', async () => {
    const runner1: RunnerInfo = {
      awsRegion: Config.Instance.awsRegion,
      instanceId: '1234',
      environment: 'environ',
    };
    const runner2: RunnerInfo = {
      awsRegion: Config.Instance.awsRegion,
      instanceId: '1235',
      environment: 'environ',
    };
    await terminateRunner(runner1, metrics);
    await terminateRunner(runner2, metrics);

    expect(mockEC2.terminateInstances).toBeCalledTimes(2);
  });
});

describe('findAmiID', () => {
  beforeEach(() => {
    clearLocalCache();
    mockEC2.terminateInstances.mockClear();

    resetRunnersCaches();
  });

  it('lists twice, make sure is cached and sorted', async () => {
    const result1 = await findAmiID(metrics, 'REGION', 'FILTER');
    expect(mockEC2.describeImages).toBeCalledTimes(1);
    expect(mockEC2.describeImages).toBeCalledWith({
      Owners: ['amazon'],
      Filters: [
        {
          Name: 'name',
          Values: ['FILTER'],
        },
        {
          Name: 'state',
          Values: ['available'],
        },
      ],
    });
    expect(result1).toBe('ami-AGDGADU113');

    const result2 = await findAmiID(metrics, 'REGION', 'FILTER');
    expect(mockEC2.describeImages).toBeCalledTimes(1);
    expect(result2).toBe('ami-AGDGADU113');

    await findAmiID(metrics, 'REGION2', 'FILTER');
    expect(mockEC2.describeImages).toBeCalledTimes(2);

    await findAmiID(metrics, 'REGION', 'FILTER2');
    expect(mockEC2.describeImages).toBeCalledTimes(3);
  });

  it('handles filter with separator and custom account ID', async () => {
    const result = await findAmiID(metrics, 'REGION', 'my-image|123456789012');
    expect(mockEC2.describeImages).toBeCalledTimes(1);
    expect(mockEC2.describeImages).toBeCalledWith({
      Owners: ['123456789012'],
      Filters: [
        {
          Name: 'name',
          Values: ['my-image'],
        },
        {
          Name: 'state',
          Values: ['available'],
        },
      ],
    });
    expect(result).toBe('ami-AGDGADU113');
  });
});

describe('tryReuseRunner', () => {
  const regionToVpc = new Map([['us-east-1', ['vpc-agdgaduwg113']]]);
  const config = {
    datetimeDeploy: '20201010T144800',
    launchTemplateNameLinux: 'launch-template-name-linux',
    launchTemplateVersionLinux: '1-linux',
    launchTemplateNameWindows: 'launch-template-name-windows',
    launchTemplateVersionWindows: '1-windows',
    awsRegion: 'us-east-1',
    shuffledAwsRegionInstances: ['us-east-1'],
    awsRegionsToVpcIds: regionToVpc,
    subnetIdToAZ: new Map([
      ['sub-1234', 'us-east-1a'],
      ['sub-4321', 'us-east-1b'],
      ['sub-0113', 'us-east-1c'],
      ['sub-7777', 'us-east-1c'],
    ]),
    azToSubnetIds: new Map([
      ['us-east-1a', ['sub-1234']],
      ['us-east-1b', ['sub-4321']],
      ['us-east-1c', ['sub-0113', 'sub-7777']],
    ]),
    vpcIdToSubnetIds: new Map([['vpc-agdgaduwg113', ['sub-1234', 'sub-4321', 'sub-0113', 'sub-7777']]]),
    subnetIdToVpcId: new Map([
      ['sub-1234', 'vpc-agdgaduwg113'],
      ['sub-4321', 'vpc-agdgaduwg113'],
      ['sub-0113', 'vpc-agdgaduwg113'],
      ['sub-7777', 'vpc-agdgaduwg113'],
    ]),
    vpcIdToSecurityGroupIds: new Map([['vpc-agdgaduwg113', ['sg1', 'sg2']]]),
    shuffledVPCsForAwsRegion: jest.fn().mockImplementation(() => {
      return ['vpc-agdgaduwg113'];
    }),
    environment: 'gi-ci',
    minimumRunningTimeInMinutes: 45,
    reuseFinalizeQueueUrl: 'https://sqs.us-east-1.amazonaws.com/123/gi-ci-reuse-finalize',
    runnerJobProfileArn: 'arn:aws:iam::123:instance-profile/job-profile',
  };
  const actionRequest = {
    id: 1,
    eventType: 'workflow_job',
    repositoryOwner: 'jeanschmidt',
    repositoryName: 'regularizationTheory',
    installationId: 113,
  };

  beforeEach(() => {
    resetRunnersCaches();
    clearLocalCache();

    jest.spyOn(Config, 'Instance', 'get').mockImplementation(() => config as unknown as Config);

    mockEC2.describeInstances.mockClear();
    mockEC2.describeIamInstanceProfileAssociations.mockClear().mockResolvedValue({
      IamInstanceProfileAssociations: [
        { AssociationId: 'iip-assoc-job', IamInstanceProfile: { Arn: config.runnerJobProfileArn } },
      ],
    });
    mockEC2.createReplaceRootVolumeTask
      .mockClear()
      .mockResolvedValue({ ReplaceRootVolumeTask: { ReplaceRootVolumeTaskId: 'replacevol-0113' } });
    mockSSM.deleteParameter.mockClear().mockResolvedValue({});
    mockSQS.sendMessageBatch.mockClear().mockResolvedValue({});
  });

  describe('repo', () => {
    const mockDescribeInstances = jest.fn().mockResolvedValue({});
    const runnerParameters: RunnerInputParameters = {
      runnerConfig: runnerConfigFn,
      environment: 'wg113',
      repoName: 'jeanschmidt/regularizationTheory',
      runnerType: {
        instance_type: 'c5.2xlarge',
        os: 'linux',
        disk_size: 100,
        runnerTypeName: 'linuxCpu',
        is_ephemeral: true,
      },
    };

    it('does not have any runner', async () => {
      // SSM putParameter
      mockSSM.putParameter.mockClear().mockResolvedValue({});

      //createTags
      mockEC2.createTags.mockClear().mockResolvedValue({});

      //deleteTags
      mockEC2.deleteTags.mockClear().mockResolvedValue({});

      //createReplaceRootVolumeTask

      // describeInstances
      const mockDescribeInstances = mockEC2.describeInstances;
      const mockRunningInstances: DescribeInstancesCommandOutput = {
        Reservations: [],
        $metadata: {},
      };
      mockDescribeInstances.mockClear().mockResolvedValue(mockRunningInstances);

      await expect(tryReuseRunner(runnerParameters, metrics, actionRequest)).rejects.toThrow(NoRunnersAvailable);

      expect(mockEC2.describeInstances).toBeCalledWith({
        Filters: [
          { Name: 'tag:Application', Values: ['github-action-runner'] },
          { Name: 'instance-state-name', Values: ['running', 'pending'] },
          { Name: 'instance-type', Values: ['c5.2xlarge'] },
          { Name: 'tag:ApplicationDeployDatetime', Values: ['20201010T144800'] },
          { Name: 'tag:Environment', Values: ['wg113'] },
          { Name: 'tag:Repo', Values: ['jeanschmidt/regularizationTheory'] },
          { Name: 'tag:RunnerType', Values: ['linuxCpu'] },
          { Name: 'tag:GithubRunnerID', Values: ['*'] },
          { Name: 'tag:EphemeralRunnerFinished', Values: ['*'] },
        ],
      });
      expect(mockSSM.putParameter).not.toBeCalled();
      expect(mockEC2.createTags).not.toBeCalled();
      expect(mockEC2.deleteTags).not.toBeCalled();
      expect(mockEC2.createReplaceRootVolumeTask).not.toBeCalled();
    });

    it('has a runner, but free less than a minute ago', async () => {
      // SSM putParameter
      mockSSM.putParameter.mockClear().mockResolvedValue({});

      //createTags
      mockEC2.createTags.mockClear().mockResolvedValue({});

      //deleteTags
      mockEC2.deleteTags.mockClear().mockResolvedValue({});

      //createReplaceRootVolumeTask

      // describeInstances
      mockEC2.describeInstances.mockClear().mockImplementation(mockDescribeInstances);
      const ephemeralRunnerFinished = Math.floor(
        moment(new Date()).subtract(30, 'seconds').utc().toDate().getTime() / 1000,
      );
      const launchTime = moment(new Date()).subtract(5, 'minutes').utc().toDate();
      const mockRunningInstances: DescribeInstancesCommandOutput = {
        Reservations: [
          {
            Instances: [
              {
                LaunchTime: launchTime,
                InstanceId: 'i-0113',
                Placement: {
                  AvailabilityZone: 'us-east-1a',
                },
                Tags: [
                  { Key: 'Repo', Value: 'jeanschmidt/regularizationTheory' },
                  { Key: 'Application', Value: 'github-action-runner' },
                  { Key: 'GithubRunnerID', Value: '1234' },
                  { Key: 'EphemeralRunnerFinished', Value: ephemeralRunnerFinished.toString() },
                ],
              },
            ],
          },
        ],
        $metadata: {},
      };
      mockDescribeInstances.mockClear().mockResolvedValue(mockRunningInstances);

      await expect(tryReuseRunner(runnerParameters, metrics, actionRequest)).rejects.toThrow(NoRunnersAvailable);

      expect(mockEC2.describeInstances).toBeCalledWith({
        Filters: [
          { Name: 'tag:Application', Values: ['github-action-runner'] },
          { Name: 'instance-state-name', Values: ['running', 'pending'] },
          { Name: 'instance-type', Values: ['c5.2xlarge'] },
          { Name: 'tag:ApplicationDeployDatetime', Values: ['20201010T144800'] },
          { Name: 'tag:Environment', Values: ['wg113'] },
          { Name: 'tag:Repo', Values: ['jeanschmidt/regularizationTheory'] },
          { Name: 'tag:RunnerType', Values: ['linuxCpu'] },
          { Name: 'tag:GithubRunnerID', Values: ['*'] },
          { Name: 'tag:EphemeralRunnerFinished', Values: ['*'] },
        ],
      });
      expect(mockSSM.putParameter).not.toBeCalled();
      expect(mockEC2.createTags).not.toBeCalled();
      expect(mockEC2.deleteTags).not.toBeCalled();
      expect(mockEC2.createReplaceRootVolumeTask).not.toBeCalled();
    });

    it('has a runner, but free more than minimumRunningTimeInMinutes ago', async () => {
      // SSM putParameter
      mockSSM.putParameter.mockClear().mockResolvedValue({});

      //createTags
      mockEC2.createTags.mockClear().mockResolvedValue({});

      //deleteTags
      mockEC2.deleteTags.mockClear().mockResolvedValue({});

      //createReplaceRootVolumeTask

      // describeInstances
      mockEC2.describeInstances.mockClear().mockImplementation(mockDescribeInstances);
      const ephemeralRunnerFinished = Math.floor(
        moment(new Date())
          .subtract(Config.Instance.minimumRunningTimeInMinutes + 10, 'minutes')
          .utc()
          .toDate()
          .getTime() / 1000,
      );
      const launchTime = moment(new Date()).subtract(5, 'minutes').utc().toDate();
      const mockRunningInstances: DescribeInstancesCommandOutput = {
        Reservations: [
          {
            Instances: [
              {
                LaunchTime: launchTime,
                InstanceId: 'i-0113',
                Placement: {
                  AvailabilityZone: 'us-east-1a',
                },
                Tags: [
                  { Key: 'Repo', Value: 'jeanschmidt/regularizationTheory' },
                  { Key: 'Application', Value: 'github-action-runner' },
                  { Key: 'GithubRunnerID', Value: '1234' },
                  { Key: 'EphemeralRunnerFinished', Value: ephemeralRunnerFinished.toString() },
                ],
              },
            ],
          },
        ],
        $metadata: {},
      };
      mockDescribeInstances.mockClear().mockResolvedValue(mockRunningInstances);

      await expect(tryReuseRunner(runnerParameters, metrics, actionRequest)).rejects.toThrow(NoRunnersAvailable);

      expect(mockEC2.describeInstances).toBeCalledWith({
        Filters: [
          { Name: 'tag:Application', Values: ['github-action-runner'] },
          { Name: 'instance-state-name', Values: ['running', 'pending'] },
          { Name: 'instance-type', Values: ['c5.2xlarge'] },
          { Name: 'tag:ApplicationDeployDatetime', Values: ['20201010T144800'] },
          { Name: 'tag:Environment', Values: ['wg113'] },
          { Name: 'tag:Repo', Values: ['jeanschmidt/regularizationTheory'] },
          { Name: 'tag:RunnerType', Values: ['linuxCpu'] },
          { Name: 'tag:GithubRunnerID', Values: ['*'] },
          { Name: 'tag:EphemeralRunnerFinished', Values: ['*'] },
        ],
      });
      expect(mockSSM.putParameter).not.toBeCalled();
      expect(mockEC2.createTags).not.toBeCalled();
      expect(mockEC2.deleteTags).not.toBeCalled();
      expect(mockEC2.createReplaceRootVolumeTask).not.toBeCalled();
    });

    it('has a runner, and succeeds', async () => {
      // SSM putParameter
      mockSSM.putParameter.mockClear().mockResolvedValue({});

      //createTags
      mockEC2.createTags.mockClear().mockResolvedValue({});

      //deleteTags
      mockEC2.deleteTags.mockClear().mockResolvedValue({});

      //createReplaceRootVolumeTask
      const mockDescribeInstances = mockEC2.describeInstances;

      // describeInstances
      mockEC2.describeInstances.mockClear().mockImplementation(mockDescribeInstances);
      const ephemeralRunnerFinished = Math.floor(
        moment(new Date()).subtract(10, 'minutes').utc().toDate().getTime() / 1000,
      );
      const launchTime = moment(new Date()).subtract(5, 'minutes').utc().toDate();
      const mockRunningInstances: DescribeInstancesCommandOutput = {
        Reservations: [
          {
            Instances: [
              {
                LaunchTime: launchTime,
                InstanceId: 'i-0113',
                Placement: {
                  AvailabilityZone: 'us-east-1a',
                },
                Tags: [
                  { Key: 'Repo', Value: 'jeanschmidt/regularizationTheory' },
                  { Key: 'Application', Value: 'github-action-runner' },
                  { Key: 'GithubRunnerID', Value: '1234' },
                  { Key: 'EphemeralRunnerFinished', Value: ephemeralRunnerFinished.toString() },
                ],
              },
            ],
          },
        ],
        $metadata: {},
      };
      mockDescribeInstances.mockClear().mockResolvedValue(mockRunningInstances);

      expect(await tryReuseRunner(runnerParameters, metrics, actionRequest)).toEqual({
        awsRegion: 'us-east-1',
        az: 'us-east-1a',
        ephemeralRunnerFinished: ephemeralRunnerFinished,
        launchTime: launchTime,
        ghRunnerId: '1234',
        instanceId: 'i-0113',
        repo: 'jeanschmidt/regularizationTheory',
      });

      expect(mockEC2.describeInstances).toBeCalledWith({
        Filters: [
          { Name: 'tag:Application', Values: ['github-action-runner'] },
          { Name: 'instance-state-name', Values: ['running', 'pending'] },
          { Name: 'instance-type', Values: ['c5.2xlarge'] },
          { Name: 'tag:ApplicationDeployDatetime', Values: ['20201010T144800'] },
          { Name: 'tag:Environment', Values: ['wg113'] },
          { Name: 'tag:Repo', Values: ['jeanschmidt/regularizationTheory'] },
          { Name: 'tag:RunnerType', Values: ['linuxCpu'] },
          { Name: 'tag:GithubRunnerID', Values: ['*'] },
          { Name: 'tag:EphemeralRunnerFinished', Values: ['*'] },
        ],
      });
      expect(mockEC2.createTags).toBeCalledWith({
        Resources: ['i-0113'],
        Tags: [{ Key: 'EBSVolumeReplacementRequestTm', Value: '1653609600' }],
      });
      expect(mockEC2.deleteTags).toBeCalledWith({
        Resources: ['i-0113'],
        Tags: [{ Key: 'GithubRunnerID' }, { Key: 'EphemeralRunnerFinished' }],
      });
      expect(mockEC2.createReplaceRootVolumeTask).toBeCalledWith({
        DeleteReplacedRootVolume: true,
        InstanceId: 'i-0113',
      });
      expectReuseFinalizeStarted(runnerParameters);
    });

    it('has a runner, and fail', async () => {
      // SSM putParameter
      mockSSM.putParameter.mockClear().mockResolvedValue({});

      //createTags
      mockEC2.createTags.mockClear().mockRejectedValue('Error');

      //deleteTags
      mockEC2.deleteTags.mockClear().mockResolvedValue({});

      //createReplaceRootVolumeTask

      // describeInstances
      const ephemeralRunnerFinished = Math.floor(
        moment(new Date()).subtract(10, 'minutes').utc().toDate().getTime() / 1000,
      );
      const launchTime = moment(new Date()).subtract(5, 'minutes').utc().toDate();
      const mockRunningInstances: DescribeInstancesCommandOutput = {
        Reservations: [
          {
            Instances: [
              {
                LaunchTime: launchTime,
                InstanceId: 'i-0113',
                Placement: {
                  AvailabilityZone: 'us-east-1a',
                },
                Tags: [
                  { Key: 'Repo', Value: 'jeanschmidt/regularizationTheory' },
                  { Key: 'Application', Value: 'github-action-runner' },
                  { Key: 'GithubRunnerID', Value: '1234' },
                  { Key: 'EphemeralRunnerFinished', Value: ephemeralRunnerFinished.toString() },
                ],
              },
            ],
          },
        ],
        $metadata: {},
      };
      mockDescribeInstances.mockClear().mockResolvedValue(mockRunningInstances);

      await expect(tryReuseRunner(runnerParameters, metrics, actionRequest)).rejects.toThrow(NoRunnersAvailable);

      expect(mockEC2.describeInstances).toBeCalledWith({
        Filters: [
          { Name: 'tag:Application', Values: ['github-action-runner'] },
          { Name: 'instance-state-name', Values: ['running', 'pending'] },
          { Name: 'instance-type', Values: ['c5.2xlarge'] },
          { Name: 'tag:ApplicationDeployDatetime', Values: ['20201010T144800'] },
          { Name: 'tag:Environment', Values: ['wg113'] },
          { Name: 'tag:Repo', Values: ['jeanschmidt/regularizationTheory'] },
          { Name: 'tag:RunnerType', Values: ['linuxCpu'] },
          { Name: 'tag:GithubRunnerID', Values: ['*'] },
          { Name: 'tag:EphemeralRunnerFinished', Values: ['*'] },
        ],
      });
      expect(mockEC2.createTags).toBeCalledWith({
        Resources: ['i-0113'],
        Tags: [{ Key: 'EBSVolumeReplacementRequestTm', Value: '1653609600' }],
      });
      expect(mockEC2.deleteTags).not.toBeCalled();
      expect(mockEC2.createReplaceRootVolumeTask).not.toBeCalled();
    });
  });

  describe('root volume replacement start', () => {
    const runnerParameters: RunnerInputParameters = {
      runnerConfig: runnerConfigFn,
      environment: 'wg113',
      repoName: 'jeanschmidt/regularizationTheory',
      runnerType: {
        instance_type: 'c5.2xlarge',
        os: 'linux',
        disk_size: 100,
        runnerTypeName: 'linuxCpu',
        is_ephemeral: true,
      },
    };

    const ephemeralRunnerFinished = () =>
      Math.floor(moment(new Date()).subtract(10, 'minutes').utc().toDate().getTime() / 1000).toString();

    function instanceWithTags(tags: Array<{ Key: string; Value: string }>) {
      return {
        Reservations: [
          {
            Instances: [
              {
                LaunchTime: moment(new Date()).subtract(5, 'minutes').utc().toDate(),
                InstanceId: 'i-0113',
                Placement: { AvailabilityZone: 'us-east-1a' },
                Tags: tags,
              },
            ],
          },
        ],
        $metadata: {},
      };
    }

    function candidateTags() {
      return [
        { Key: 'Repo', Value: 'jeanschmidt/regularizationTheory' },
        { Key: 'Application', Value: 'github-action-runner' },
        { Key: 'GithubRunnerID', Value: '1234' },
        { Key: 'EphemeralRunnerFinished', Value: ephemeralRunnerFinished() },
      ];
    }

    beforeEach(() => {
      mockSSM.putParameter.mockClear().mockResolvedValue({});
      mockEC2.createTags.mockClear().mockResolvedValue({});
      mockEC2.deleteTags.mockClear().mockResolvedValue({});
      mockEC2.describeInstances.mockClear().mockResolvedValue(instanceWithTags(candidateTags()));
    });

    function expectInstanceUntouched() {
      expect(mockEC2.createTags).not.toBeCalled();
      expect(mockEC2.deleteTags).not.toBeCalled();
      expect(mockSSM.deleteParameter).not.toBeCalled();
      expect(mockEC2.createReplaceRootVolumeTask).not.toBeCalled();
      expect(mockSQS.sendMessageBatch).not.toBeCalled();
    }

    it.each([
      ['REUSE_FINALIZE_QUEUE_URL', { reuseFinalizeQueueUrl: undefined }],
      ['RUNNER_JOB_PROFILE_ARN', { runnerJobProfileArn: undefined }],
    ])('does not reuse when %s is not set', async (_name, override) => {
      jest.spyOn(Config, 'Instance', 'get').mockImplementation(() => ({ ...config, ...override } as unknown as Config));

      await expect(tryReuseRunner(runnerParameters, metrics, actionRequest)).rejects.toThrow(NoRunnersAvailable);

      expect(mockEC2.describeInstances).not.toBeCalled();
      expect(mockEC2.describeIamInstanceProfileAssociations).not.toBeCalled();
      expectInstanceUntouched();
    });

    it.each([
      ['another profile', [{ AssociationId: 'iip-assoc-x', IamInstanceProfile: { Arn: 'arn:other' } }]],
      ['no association', []],
      [
        'more than one association',
        [
          { AssociationId: 'iip-assoc-job', IamInstanceProfile: { Arn: config.runnerJobProfileArn } },
          { AssociationId: 'iip-assoc-job2', IamInstanceProfile: { Arn: config.runnerJobProfileArn } },
        ],
      ],
      ['an association without id', [{ IamInstanceProfile: { Arn: config.runnerJobProfileArn } }]],
    ])('skips a candidate with %s', async (_name, associations) => {
      mockEC2.describeIamInstanceProfileAssociations.mockResolvedValue({
        IamInstanceProfileAssociations: associations,
      });

      await expect(tryReuseRunner(runnerParameters, metrics, actionRequest)).rejects.toThrow(NoRunnersAvailable);

      expect(mockEC2.describeIamInstanceProfileAssociations).toBeCalledTimes(1);
      expectInstanceUntouched();
    });

    it('re-reads the candidate inside the lock before changing it', async () => {
      expect((await tryReuseRunner(runnerParameters, metrics, actionRequest)).instanceId).toEqual('i-0113');

      expect(mockEC2.describeInstances).toBeCalledWith({ InstanceIds: ['i-0113'] });
      const reReadOrder = mockEC2.describeInstances.mock.invocationCallOrder[1];
      expect(reReadOrder).toBeLessThan(mockEC2.describeIamInstanceProfileAssociations.mock.invocationCallOrder[0]);
      expect(reReadOrder).toBeLessThan(mockEC2.createTags.mock.invocationCallOrder[0]);
      expectReuseFinalizeStarted(runnerParameters);
    });

    it.each([
      [
        'already carries a ReuseTaskId tag',
        instanceWithTags([...candidateTags(), { Key: 'ReuseTaskId', Value: 'replacevol-other' }]),
      ],
      [
        'no longer carries the EphemeralRunnerFinished tag',
        instanceWithTags([
          { Key: 'Repo', Value: 'jeanschmidt/regularizationTheory' },
          { Key: 'Application', Value: 'github-action-runner' },
        ]),
      ],
      ['is no longer returned by EC2', { Reservations: [], $metadata: {} }],
      [
        'finished another job since it was listed',
        instanceWithTags([
          { Key: 'Repo', Value: 'jeanschmidt/regularizationTheory' },
          { Key: 'Application', Value: 'github-action-runner' },
          { Key: 'GithubRunnerID', Value: '5678' },
          { Key: 'EphemeralRunnerFinished', Value: `${Math.floor(Date.now() / 1000)}` },
        ]),
      ],
    ])('skips a candidate that %s when re-read', async (_name, reRead) => {
      const listing = instanceWithTags(candidateTags());
      mockEC2.describeInstances.mockImplementation(async (params: { InstanceIds?: string[] }) => {
        return params.InstanceIds === undefined ? listing : reRead;
      });

      await expect(tryReuseRunner(runnerParameters, metrics, actionRequest)).rejects.toThrow(NoRunnersAvailable);

      expect(mockEC2.describeInstances).toBeCalledWith({ InstanceIds: ['i-0113'] });
      expect(mockEC2.describeIamInstanceProfileAssociations).not.toBeCalled();
      expectInstanceUntouched();
    });

    it('ignores a missing runner config parameter', async () => {
      mockSSM.deleteParameter.mockRejectedValue(Object.assign(new Error('not found'), { name: 'ParameterNotFound' }));

      expect((await tryReuseRunner(runnerParameters, metrics, actionRequest)).instanceId).toEqual('i-0113');

      expectReuseFinalizeStarted(runnerParameters);
    });

    it('gives up the candidate when deleting the runner config parameter fails', async () => {
      mockSSM.deleteParameter.mockRejectedValue(Object.assign(new Error('denied'), { name: 'AccessDeniedException' }));

      await expect(tryReuseRunner(runnerParameters, metrics, actionRequest)).rejects.toThrow(NoRunnersAvailable);

      expect(mockEC2.createReplaceRootVolumeTask).not.toBeCalled();
      expect(mockSQS.sendMessageBatch).not.toBeCalled();
    });

    it('gives up the candidate when the replace task has no id', async () => {
      mockEC2.createReplaceRootVolumeTask.mockResolvedValue({ ReplaceRootVolumeTask: {} });

      await expect(tryReuseRunner(runnerParameters, metrics, actionRequest)).rejects.toThrow(NoRunnersAvailable);

      expect(mockEC2.createTags).not.toBeCalledWith(
        expect.objectContaining({ Tags: [expect.objectContaining({ Key: 'ReuseTaskId' })] }),
      );
      expect(mockSQS.sendMessageBatch).not.toBeCalled();
      expect(mockSSM.putParameter).not.toBeCalled();
    });

    it('gives up the candidate when the finalize message cannot be sent', async () => {
      mockSQS.sendMessageBatch.mockRejectedValue(new Error('sqs down'));

      await expect(tryReuseRunner(runnerParameters, metrics, actionRequest)).rejects.toThrow(NoRunnersAvailable);

      expect(mockEC2.createReplaceRootVolumeTask).toBeCalledTimes(1);
      expect(mockSSM.putParameter).not.toBeCalled();
    });
  });

  describe('org', () => {
    const mockDescribeInstances = jest.fn().mockResolvedValue({});
    const runnerParameters: RunnerInputParameters = {
      runnerConfig: runnerConfigFn,
      environment: 'wg113',
      orgName: 'jeanschmidt',
      runnerType: {
        instance_type: 'c5.2xlarge',
        os: 'linux',
        disk_size: 100,
        runnerTypeName: 'linuxCpu',
        is_ephemeral: true,
      },
    };

    it('does not have any runner', async () => {
      // SSM putParameter
      mockSSM.putParameter.mockClear().mockResolvedValue({});

      //createTags
      mockEC2.createTags.mockClear().mockResolvedValue({});

      //deleteTags
      mockEC2.deleteTags.mockClear().mockResolvedValue({});

      //createReplaceRootVolumeTask

      // describeInstances
      mockEC2.describeInstances.mockClear().mockImplementation(mockDescribeInstances);
      const mockRunningInstances: DescribeInstancesCommandOutput = {
        Reservations: [],
        $metadata: {},
      };
      mockDescribeInstances.mockClear().mockResolvedValue(mockRunningInstances);

      await expect(tryReuseRunner(runnerParameters, metrics, actionRequest)).rejects.toThrow(NoRunnersAvailable);

      expect(mockEC2.describeInstances).toBeCalledWith({
        Filters: [
          { Name: 'tag:Application', Values: ['github-action-runner'] },
          { Name: 'instance-state-name', Values: ['running', 'pending'] },
          { Name: 'instance-type', Values: ['c5.2xlarge'] },
          { Name: 'tag:ApplicationDeployDatetime', Values: ['20201010T144800'] },
          { Name: 'tag:Environment', Values: ['wg113'] },
          { Name: 'tag:Org', Values: ['jeanschmidt'] },
          { Name: 'tag:RunnerType', Values: ['linuxCpu'] },
          { Name: 'tag:GithubRunnerID', Values: ['*'] },
          { Name: 'tag:EphemeralRunnerFinished', Values: ['*'] },
        ],
      });
      expect(redisLocked).not.toBeCalled();
      expect(mockSSM.putParameter).not.toBeCalled();
      expect(mockEC2.createTags).not.toBeCalled();
      expect(mockEC2.deleteTags).not.toBeCalled();
      expect(mockEC2.createReplaceRootVolumeTask).not.toBeCalled();
    });

    it('has a runner, and succeeds', async () => {
      // SSM putParameter
      mockSSM.putParameter.mockClear().mockResolvedValue({});

      //createTags
      mockEC2.createTags.mockClear().mockResolvedValue({});

      //deleteTags
      mockEC2.deleteTags.mockClear().mockResolvedValue({});

      //createReplaceRootVolumeTask

      // describeInstances
      const mockDescribeInstances = mockEC2.describeInstances;

      const ephemeralRunnerFinished = Math.floor(
        moment(new Date()).subtract(10, 'minutes').utc().toDate().getTime() / 1000,
      );
      const launchTime = moment(new Date()).subtract(5, 'minutes').utc().toDate();
      const mockRunningInstances: DescribeInstancesCommandOutput = {
        Reservations: [
          {
            Instances: [
              {
                LaunchTime: launchTime,
                InstanceId: 'i-0113',
                Placement: {
                  AvailabilityZone: 'us-east-1a',
                },
                Tags: [
                  { Key: 'Repo', Value: 'jeanschmidt/regularizationTheory' },
                  { Key: 'Application', Value: 'github-action-runner' },
                  { Key: 'GithubRunnerID', Value: '1234' },
                  { Key: 'EphemeralRunnerFinished', Value: ephemeralRunnerFinished.toString() },
                ],
              },
            ],
          },
        ],
        $metadata: {},
      };
      mockDescribeInstances.mockClear().mockResolvedValue(mockRunningInstances);

      expect(await tryReuseRunner(runnerParameters, metrics, actionRequest)).toEqual({
        awsRegion: 'us-east-1',
        az: 'us-east-1a',
        ephemeralRunnerFinished: ephemeralRunnerFinished,
        ghRunnerId: '1234',
        instanceId: 'i-0113',
        launchTime: launchTime,
        repo: 'jeanschmidt/regularizationTheory',
      });

      expect(mockEC2.describeInstances).toBeCalledWith({
        Filters: [
          { Name: 'tag:Application', Values: ['github-action-runner'] },
          { Name: 'instance-state-name', Values: ['running', 'pending'] },
          { Name: 'instance-type', Values: ['c5.2xlarge'] },
          { Name: 'tag:ApplicationDeployDatetime', Values: ['20201010T144800'] },
          { Name: 'tag:Environment', Values: ['wg113'] },
          { Name: 'tag:Org', Values: ['jeanschmidt'] },
          { Name: 'tag:RunnerType', Values: ['linuxCpu'] },
          { Name: 'tag:GithubRunnerID', Values: ['*'] },
          { Name: 'tag:EphemeralRunnerFinished', Values: ['*'] },
        ],
      });
      expect(mockEC2.createTags).toBeCalledWith({
        Resources: ['i-0113'],
        Tags: [{ Key: 'EBSVolumeReplacementRequestTm', Value: '1653609600' }],
      });
      expect(mockEC2.deleteTags).toBeCalledWith({
        Resources: ['i-0113'],
        Tags: [{ Key: 'GithubRunnerID' }, { Key: 'EphemeralRunnerFinished' }],
      });
      expect(mockEC2.createReplaceRootVolumeTask).toBeCalledWith({
        DeleteReplacedRootVolume: true,
        InstanceId: 'i-0113',
      });
      expectReuseFinalizeStarted(runnerParameters);
    });

    it('has a runner, and fail', async () => {
      // SSM putParameter
      mockSSM.putParameter.mockClear().mockResolvedValue({});

      //createTags
      mockEC2.createTags.mockClear().mockRejectedValue('Error');

      //deleteTags
      mockEC2.deleteTags.mockClear().mockResolvedValue({});

      //createReplaceRootVolumeTask

      // describeInstances
      const mockDescribeInstances = mockEC2.describeInstances;
      const ephemeralRunnerFinished = Math.floor(
        moment(new Date()).subtract(10, 'minutes').utc().toDate().getTime() / 1000,
      );
      const launchTime = moment(new Date()).subtract(5, 'minutes').utc().toDate();
      const mockRunningInstances: DescribeInstancesCommandOutput = {
        Reservations: [
          {
            Instances: [
              {
                LaunchTime: launchTime,
                InstanceId: 'i-0113',
                Placement: {
                  AvailabilityZone: 'us-east-1a',
                },
                Tags: [
                  { Key: 'Repo', Value: 'jeanschmidt/regularizationTheory' },
                  { Key: 'Application', Value: 'github-action-runner' },
                  { Key: 'GithubRunnerID', Value: '1234' },
                  { Key: 'EphemeralRunnerFinished', Value: ephemeralRunnerFinished.toString() },
                ],
              },
            ],
          },
        ],
        $metadata: {},
      };
      mockDescribeInstances.mockClear().mockResolvedValue(mockRunningInstances);

      await expect(tryReuseRunner(runnerParameters, metrics, actionRequest)).rejects.toThrow(NoRunnersAvailable);

      expect(mockEC2.describeInstances).toBeCalledWith({
        Filters: [
          { Name: 'tag:Application', Values: ['github-action-runner'] },
          { Name: 'instance-state-name', Values: ['running', 'pending'] },
          { Name: 'instance-type', Values: ['c5.2xlarge'] },
          { Name: 'tag:ApplicationDeployDatetime', Values: ['20201010T144800'] },
          { Name: 'tag:Environment', Values: ['wg113'] },
          { Name: 'tag:Org', Values: ['jeanschmidt'] },
          { Name: 'tag:RunnerType', Values: ['linuxCpu'] },
          { Name: 'tag:GithubRunnerID', Values: ['*'] },
          { Name: 'tag:EphemeralRunnerFinished', Values: ['*'] },
        ],
      });
      expect(mockEC2.createTags).toBeCalledWith({
        Resources: ['i-0113'],
        Tags: [{ Key: 'EBSVolumeReplacementRequestTm', Value: '1653609600' }],
      });
      expect(mockEC2.deleteTags).not.toBeCalled();
      expect(mockEC2.createReplaceRootVolumeTask).not.toBeCalled();
    });
  });
});

describe('createRunner', () => {
  describe('single region', () => {
    const mockRunInstances = jest.fn().mockResolvedValue({});
    const mockPutParameter = jest.fn().mockResolvedValue({});
    const regionToVpc = new Map([['us-east-1', ['vpc-agdgaduwg113']]]);
    const config = {
      launchTemplateNameLinux: 'launch-template-name-linux',
      launchTemplateVersionLinux: '1-linux',
      launchTemplateNameWindows: 'launch-template-name-windows',
      launchTemplateVersionWindows: '1-windows',
      awsRegion: 'us-east-1',
      shuffledAwsRegionInstances: ['us-east-1'],
      awsRegionsToVpcIds: regionToVpc,
      subnetIdToAZ: new Map([
        ['sub-1234', 'us-east-1a'],
        ['sub-4321', 'us-east-1b'],
        ['sub-0113', 'us-east-1c'],
        ['sub-7777', 'us-east-1c'],
      ]),
      azToSubnetIds: new Map([
        ['us-east-1a', ['sub-1234']],
        ['us-east-1b', ['sub-4321']],
        ['us-east-1c', ['sub-0113', 'sub-7777']],
      ]),
      vpcIdToSubnetIds: new Map([['vpc-agdgaduwg113', ['sub-1234', 'sub-4321', 'sub-0113', 'sub-7777']]]),
      subnetIdToVpcId: new Map([
        ['sub-1234', 'vpc-agdgaduwg113'],
        ['sub-4321', 'vpc-agdgaduwg113'],
        ['sub-0113', 'vpc-agdgaduwg113'],
        ['sub-7777', 'vpc-agdgaduwg113'],
      ]),
      vpcIdToSecurityGroupIds: new Map([['vpc-agdgaduwg113', ['sg1', 'sg2']]]),
      shuffledVPCsForAwsRegion: jest.fn().mockImplementation(() => {
        return ['vpc-agdgaduwg113'];
      }),
      environment: 'gi-ci',
      minimumRunningTimeInMinutes: 45,
    };
    const mockDescribeInstances = jest.fn().mockResolvedValue({});

    beforeEach(() => {
      mockEC2.describeInstances = mockDescribeInstances;
      const mockRunningInstances: DescribeInstancesCommandOutput = {
        Reservations: [
          {
            Instances: [
              {
                LaunchTime: new Date('2020-10-10T14:48:00.000+09:00'),
                InstanceId: 'i-0113',
                Placement: {
                  AvailabilityZone: 'us-east-1a',
                },
                Tags: [
                  { Key: 'Repo', Value: 'CoderToCat/hello-world' },
                  { Key: 'Org', Value: 'CoderToCat' },
                  { Key: 'Application', Value: 'github-action-runner' },
                ],
              },
              {
                LaunchTime: new Date('2020-10-10T14:48:00.000+09:00'),
                InstanceId: 'i-1234',
                Placement: {
                  AvailabilityZone: 'us-east-1b',
                },
                Tags: [
                  { Key: 'Repo', Value: 'CoderToCat/hello-world' },
                  { Key: 'Org', Value: 'CoderToCat' },
                  { Key: 'Application', Value: 'github-action-runner' },
                ],
              },
              {
                LaunchTime: new Date('2020-10-11T14:48:00.000+09:00'),
                InstanceId: 'i-5678',
                Placement: {
                  AvailabilityZone: 'us-east-1b',
                },
                Tags: [
                  { Key: 'Repo', Value: 'SomeAwesomeCoder/some-amazing-library' },
                  { Key: 'Org', Value: 'SomeAwesomeCoder' },
                  { Key: 'Application', Value: 'github-action-runner' },
                ],
              },
            ],
          },
        ],
        $metadata: {},
      };
      mockDescribeInstances.mockResolvedValue(mockRunningInstances);
      mockEC2.runInstances = mockRunInstances;
      mockRunInstances.mockReturnValue({
        Instances: [
          {
            InstanceId: 'i-1234',
          },
        ],
      });
      mockSSM.putParameter.mockImplementation(() => mockPutParameter);

      resetRunnersCaches();
      clearLocalCache();

      jest.spyOn(Config, 'Instance', 'get').mockImplementation(() => config as unknown as Config);
    });

    it('calls run instances with the correct config for repo && linux', async () => {
      const runnerParameters = {
        runnerConfig: runnerConfigFn,
        environment: 'wg113',
        repoName: 'SomeAwesomeCoder/some-amazing-library',
        orgName: undefined,
        runnerType: {
          instance_type: 'c5.2xlarge',
          os: 'linux',
          max_available: 200,
          disk_size: 100,
          runnerTypeName: 'linuxCpu',
          is_ephemeral: true,
        },
      };

      await createRunner(runnerParameters, metrics);

      expect(mockEC2.runInstances).toHaveBeenCalledTimes(1);
      expect(mockEC2.runInstances).toBeCalledWith(createExpectedRunInstancesLinux(runnerParameters, 0));
      expect(runnerConfigFn).toBeCalledTimes(1);
      expect(runnerConfigFn).toBeCalledWith(config.awsRegion, false);
    });

    it('calls run instances with the correct config for repo && linux && organization', async () => {
      const runnerParameters = {
        runnerConfig: runnerConfigFn,
        environment: 'wg113',
        repoName: undefined,
        orgName: 'SomeAwesomeCoder',
        runnerType: {
          instance_type: 'c5.2xlarge',
          os: 'linux',
          max_available: 200,
          disk_size: 100,
          runnerTypeName: 'linuxCpu.nvidia.gpu',
          is_ephemeral: true,
        },
      };

      await createRunner(runnerParameters, metrics);

      expect(mockEC2.runInstances).toHaveBeenCalledTimes(1);
      expect(mockEC2.runInstances).toBeCalledWith(createExpectedRunInstancesLinux(runnerParameters, 0, true));
      expect(runnerConfigFn).toBeCalledTimes(1);
      expect(runnerConfigFn).toBeCalledWith(config.awsRegion, false);
    });

    it('calls run instances with the correct config for repo && windows', async () => {
      const runnerParameters = {
        runnerConfig: runnerConfigFn,
        environment: 'wg113',
        repoName: 'SomeAwesomeCoder/some-amazing-library',
        orgName: undefined,
        runnerType: {
          instance_type: 'c5.2xlarge',
          os: 'windows',
          max_available: 200,
          disk_size: 100,
          runnerTypeName: 'linuxCpu',
          is_ephemeral: true,
        },
      };

      await createRunner(runnerParameters, metrics);

      expect(runnerConfigFn).toBeCalledTimes(1);
      expect(runnerConfigFn).toBeCalledWith(config.awsRegion, false);
      expect(mockEC2.runInstances).toHaveBeenCalledTimes(1);
      const secGroup = Config.Instance.vpcIdToSecurityGroupIds.get('vpc-agdgaduwg113') || [];
      expect(mockEC2.runInstances).toBeCalledWith({
        MaxCount: 1,
        MinCount: 1,
        LaunchTemplate: {
          LaunchTemplateName: Config.Instance.launchTemplateNameWindows,
          Version: Config.Instance.launchTemplateVersionWindows,
        },
        InstanceType: runnerParameters.runnerType.instance_type,
        BlockDeviceMappings: [
          {
            DeviceName: '/dev/sda1',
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
            SubnetId: 'sub-0113',
            Groups: secGroup,
            DeviceIndex: 0,
          },
        ],
        TagSpecifications: [
          {
            ResourceType: 'instance',
            Tags: [
              { Key: 'Application', Value: 'github-action-runner' },
              { Key: 'RunnerType', Value: runnerParameters.runnerType.runnerTypeName },
              {
                Key: 'Repo',
                Value: runnerParameters.repoName,
              },
            ],
          },
        ],
      });
    });

    it('creates ssm parameters for each created instance', async () => {
      await createRunner(
        {
          runnerConfig: runnerConfigFn,
          environment: 'wg113',
          repoName: 'SomeAwesomeCoder/some-amazing-library',
          orgName: undefined,
          runnerType: {
            instance_type: 'c5.2xlarge',
            os: 'linux',
            max_available: 200,
            disk_size: 100,
            runnerTypeName: 'linuxCpu',
            is_ephemeral: true,
          },
        },
        metrics,
      );
      expect(runnerConfigFn).toBeCalledTimes(1);
      expect(runnerConfigFn).toBeCalledWith(config.awsRegion, false);
      expect(mockSSM.putParameter).toBeCalledTimes(1);
      expect(mockSSM.putParameter).toBeCalledWith({
        Name: 'wg113-i-1234',
        Value: 'us-east-1-BLAH',
        Type: 'SecureString',
        Policies: expect.any(String),
        Tags: [{ Key: 'RunnerInstanceId', Value: 'i-1234' }],
      });
      // Verify the Policies parameter contains the correct expiration policy structure
      const putParameterCall = mockSSM.putParameter.mock.calls[0][0];
      const policies = JSON.parse(putParameterCall.Policies);
      expect(policies).toEqual([
        {
          Type: 'Expiration',
          Version: '1.0',
          Attributes: {
            Timestamp: expect.any(String),
          },
        },
      ]);

      // Verify the timestamp is approximately 30 minutes in the future
      const expirationTime = new Date(policies[0].Attributes.Timestamp);
      const now = Date.now();
      const timeDiff = expirationTime.getTime() - now;
      expect(timeDiff).toBeGreaterThan(25 * 60 * 1000); // at least 25 minutes (allowing for test execution time)
      expect(timeDiff).toBeLessThan(35 * 60 * 1000); // at most 35 minutes (allowing for clock differences)
    });

    it('creates ssm experiment parameters when joining experiment', async () => {
      const runnerParameters = {
        runnerConfig: runnerConfigFn,
        environment: 'wg113',
        repoName: 'SomeAwesomeCoder/some-amazing-library',
        orgName: undefined,
        runnerType: {
          instance_type: 'c5.2xlarge',
          os: 'linux',
          max_available: 200,
          disk_size: 100,
          runnerTypeName: 'linuxCpu',
          is_ephemeral: true,
          ami_experiment: {
            ami: 'a random ami filter',
            percentage: 0.1,
          },
        },
      };
      jest.spyOn(global.Math, 'random').mockReturnValueOnce(0.0999);

      await createRunner(runnerParameters, metrics);
      expect(mockEC2.describeImages).toBeCalledTimes(1);
      expect(mockEC2.describeImages).toBeCalledWith({
        Owners: ['amazon'],
        Filters: [
          {
            Name: 'name',
            Values: ['a random ami filter'],
          },
          {
            Name: 'state',
            Values: ['available'],
          },
        ],
      });
      expect(mockSSM.putParameter).toBeCalledTimes(1);
      expect(mockSSM.putParameter).toBeCalledWith({
        Name: 'wg113-i-1234',
        Value: 'us-east-1-BLAH #ON_AMI_EXPERIMENT',
        Type: 'SecureString',
        Policies: expect.any(String),
        Tags: [{ Key: 'RunnerInstanceId', Value: 'i-1234' }],
      });
      expect(mockEC2.runInstances).toBeCalledTimes(1);
      expect(mockEC2.runInstances).toBeCalledWith(
        createExpectedRunInstancesLinux(runnerParameters, 0, false, undefined, 'ami-AGDGADU113'),
      );
    });

    it('does not create ssm parameters when no instance is created', async () => {
      mockRunInstances.mockReturnValue({
        Instances: [],
      });
      await expect(
        createRunner(
          {
            runnerConfig: runnerConfigFn,
            environment: 'wg113',
            repoName: 'SomeAwesomeCoder/some-amazing-library',
            orgName: undefined,
            runnerType: {
              instance_type: 'c5.2xlarge',
              os: 'linux',
              max_available: 200,
              disk_size: 100,
              runnerTypeName: 'linuxCpu',
              is_ephemeral: true,
            },
          },
          metrics,
        ),
      ).rejects.toThrow();
      expect(runnerConfigFn).toBeCalledTimes(0);
      expect(mockSSM.putParameter).not.toBeCalled();
    });

    it('fails to attach to any network and raises exception', async () => {
      const errorMsg = 'test error msg ASDF';
      mockRunInstances.mockClear().mockRejectedValue(new Error(errorMsg));
      const runnerParameters = {
        runnerConfig: runnerConfigFn,
        environment: 'wg113',
        repoName: 'SomeAwesomeCoder/some-amazing-library',
        orgName: undefined,
        runnerType: {
          instance_type: 'c5.2xlarge',
          os: 'linux',
          max_available: 200,
          disk_size: 100,
          runnerTypeName: 'linuxCpu',
          is_ephemeral: true,
        },
      };

      await expect(createRunner(runnerParameters, metrics)).rejects.toThrow();

      expect(runnerConfigFn).toBeCalledTimes(0);
      expect(mockEC2.runInstances).toHaveBeenCalledTimes(4);
      expect(mockEC2.runInstances).toBeCalledWith(createExpectedRunInstancesLinux(runnerParameters, 0));
      expect(mockEC2.runInstances).toBeCalledWith(createExpectedRunInstancesLinux(runnerParameters, 1));
      expect(mockEC2.runInstances).toBeCalledWith(createExpectedRunInstancesLinux(runnerParameters, 2));
      expect(mockEC2.runInstances).toBeCalledWith(createExpectedRunInstancesLinux(runnerParameters, 3));

      expect(mockSSM.putParameter).not.toBeCalled();
    });
  });

  describe('multiregion', () => {
    const mockRunInstances = jest.fn().mockResolvedValue({});
    const mockPutParameter = jest.fn().mockResolvedValue({});
    const regionToVpc = new Map([
      ['us-east-1', ['vpc-agdgaduwg113-11', 'vpc-agdgaduwg113-12']],
      ['us-west-1', ['vpc-agdgaduwg113-21', 'vpc-agdgaduwg113-22']],
    ]);
    const vpcToSg = new Map([
      ['vpc-agdgaduwg113-11', ['sg1', 'sg2']],
      ['vpc-agdgaduwg113-12', ['sg3', 'sg4']],
      ['vpc-agdgaduwg113-21', ['sg5', 'sg6']],
      ['vpc-agdgaduwg113-22', ['sg7', 'sg8']],
    ]);
    const config = {
      launchTemplateNameLinux: 'launch-template-name-linux',
      launchTemplateVersionLinux: '1-linux',
      launchTemplateNameWindows: 'launch-template-name-windows',
      launchTemplateVersionWindows: '1-windows',
      awsRegion: 'us-east-1',
      awsRegionsToVpcIds: regionToVpc,
      subnetIdToAZ: new Map([
        ['sub-1234', 'us-east-1a'],
        ['sub-1235', 'us-east-1a'],
        ['sub-4321', 'us-east-1b'],
        ['sub-4322', 'us-east-1b'],
        ['sub-1130', 'us-west-1a'],
        ['sub-1131', 'us-west-1a'],
        ['sub-0113', 'us-west-1b'],
        ['sub-1113', 'us-west-1b'],
      ]),
      azToSubnetIds: new Map([
        ['us-east-1a', ['sub-1234', 'sub-1235']],
        ['us-east-1b', ['sub-4321', 'sub-4322']],
        ['us-west-1a', ['sub-1130', 'sub-1131']],
        ['us-west-1b', ['sub-0113', 'sub-1113']],
      ]),
      vpcIdToSubnetIds: new Map([
        ['vpc-agdgaduwg113-11', ['sub-1234', 'sub-4321']],
        ['vpc-agdgaduwg113-12', ['sub-1235', 'sub-4322']],
        ['vpc-agdgaduwg113-21', ['sub-1130', 'sub-0113']],
        ['vpc-agdgaduwg113-22', ['sub-1131', 'sub-1113']],
      ]),
      subnetIdToVpcId: new Map([
        ['sub-1234', 'vpc-agdgaduwg113-11'],
        ['sub-1235', 'vpc-agdgaduwg113-12'],
        ['sub-4321', 'vpc-agdgaduwg113-11'],
        ['sub-4322', 'vpc-agdgaduwg113-12'],
        ['sub-1130', 'vpc-agdgaduwg113-21'],
        ['sub-1131', 'vpc-agdgaduwg113-22'],
        ['sub-0113', 'vpc-agdgaduwg113-21'],
        ['sub-1113', 'vpc-agdgaduwg113-22'],
      ]),
      shuffledAwsRegionInstances: ['us-east-1', 'us-west-1'],
      vpcIdToSecurityGroupIds: vpcToSg,
      shuffledVPCsForAwsRegion: jest.fn().mockImplementation((awsRegion: string) => {
        return Array.from(regionToVpc.get(awsRegion) ?? []);
      }),
      environment: 'gi-ci',
      minimumRunningTimeInMinutes: 45,
    };
    const runInstanceSuccess = {
      Instances: [
        {
          InstanceId: 'i-1234',
        },
      ],
    };
    const mockDescribeInstances = jest.fn().mockResolvedValue({});

    beforeEach(() => {
      mockEC2.runInstances = mockRunInstances;
      mockRunInstances.mockReturnValue(runInstanceSuccess);
      mockSSM.putParameter = mockPutParameter;
      mockEC2.describeInstances = mockDescribeInstances;
      const mockRunningInstances: DescribeInstancesCommandOutput = {
        Reservations: [
          {
            Instances: [
              {
                LaunchTime: new Date('2020-10-10T14:48:00.000+09:00'),
                InstanceId: 'i-0113',
                Placement: {
                  AvailabilityZone: 'us-east-1a',
                },
                Tags: [
                  { Key: 'Repo', Value: 'CoderToCat/hello-world' },
                  { Key: 'Org', Value: 'CoderToCat' },
                  { Key: 'Application', Value: 'github-action-runner' },
                ],
              },
              {
                LaunchTime: new Date('2020-10-10T14:48:00.000+09:00'),
                InstanceId: 'i-1234',
                Placement: {
                  AvailabilityZone: 'us-east-1b',
                },
                Tags: [
                  { Key: 'Repo', Value: 'CoderToCat/hello-world' },
                  { Key: 'Org', Value: 'CoderToCat' },
                  { Key: 'Application', Value: 'github-action-runner' },
                ],
              },
              {
                LaunchTime: new Date('2020-10-11T14:48:00.000+09:00'),
                InstanceId: 'i-5678',
                Placement: {
                  AvailabilityZone: 'us-east-1b',
                },
                Tags: [
                  { Key: 'Repo', Value: 'SomeAwesomeCoder/some-amazing-library' },
                  { Key: 'Org', Value: 'SomeAwesomeCoder' },
                  { Key: 'Application', Value: 'github-action-runner' },
                ],
              },
            ],
          },
        ],
        $metadata: {},
      };
      mockDescribeInstances.mockResolvedValue(mockRunningInstances);
      jest.spyOn(Config, 'Instance', 'get').mockImplementation(() => config as unknown as Config);
    });

    it('succeed in the first try, first subnet and region', async () => {
      const runnerParameters = {
        runnerConfig: runnerConfigFn,
        environment: 'wg113',
        repoName: 'SomeAwesomeCoder/some-amazing-library',
        orgName: undefined,
        runnerType: {
          instance_type: 'c5.2xlarge',
          os: 'linux',
          max_available: 200,
          disk_size: 100,
          runnerTypeName: 'linuxCpu',
          is_ephemeral: true,
        },
      };

      expect(await createRunner(runnerParameters, metrics)).toEqual(config.shuffledAwsRegionInstances[0]);

      expect(mockEC2.runInstances).toHaveBeenCalledTimes(1);
      expect(mockEC2.runInstances).toBeCalledWith(createExpectedRunInstancesLinux(runnerParameters, 2));
      expect(runnerConfigFn).toBeCalledTimes(1);
      expect(runnerConfigFn).toBeCalledWith(config.shuffledAwsRegionInstances[0], false);
    });

    it('succeed, 2nd subnet and 1st region', async () => {
      mockRunInstances.mockClear().mockRejectedValueOnce(new Error('test error msg'));
      mockRunInstances.mockClear().mockResolvedValueOnce(runInstanceSuccess);

      const runnerParameters = {
        runnerConfig: runnerConfigFn,
        environment: 'wg113',
        repoName: 'SomeAwesomeCoder/some-amazing-library',
        orgName: undefined,
        runnerType: {
          instance_type: 'c5.2xlarge',
          os: 'linux',
          max_available: 200,
          disk_size: 100,
          runnerTypeName: 'linuxCpu',
          is_ephemeral: true,
        },
      };

      expect(await createRunner(runnerParameters, metrics)).toEqual(config.shuffledAwsRegionInstances[0]);

      expect(mockEC2.runInstances).toHaveBeenCalledTimes(2);
      expect(mockEC2.runInstances).toBeCalledWith(
        createExpectedRunInstancesLinux(runnerParameters, 2, false, 'vpc-agdgaduwg113-11'),
      );
      expect(mockEC2.runInstances).toBeCalledWith(
        createExpectedRunInstancesLinux(runnerParameters, 4, false, 'vpc-agdgaduwg113-12'),
      );
      expect(runnerConfigFn).toBeCalledTimes(1);
      expect(runnerConfigFn).toBeCalledWith(config.shuffledAwsRegionInstances[0], false);
    });

    it('succeed, 1nd subnet and 2nd region', async () => {
      for (let i = 0; i < 4; i++) {
        mockRunInstances.mockRejectedValueOnce(new Error('test error msg'));
      }
      mockRunInstances.mockResolvedValueOnce(runInstanceSuccess);

      const runnerParameters = {
        runnerConfig: runnerConfigFn,
        environment: 'wg113',
        repoName: 'SomeAwesomeCoder/some-amazing-library',
        orgName: undefined,
        runnerType: {
          instance_type: 'c5.2xlarge',
          os: 'linux',
          max_available: 200,
          disk_size: 100,
          runnerTypeName: 'linuxCpu',
          is_ephemeral: true,
        },
      };

      expect(await createRunner(runnerParameters, metrics)).toEqual(config.shuffledAwsRegionInstances[1]);

      expect(mockEC2.runInstances).toHaveBeenCalledTimes(5);
      expect(mockEC2.runInstances).toBeCalledWith(
        createExpectedRunInstancesLinux(runnerParameters, 2, false, 'vpc-agdgaduwg113-11'),
      );
      expect(mockEC2.runInstances).toBeCalledWith(
        createExpectedRunInstancesLinux(runnerParameters, 4, false, 'vpc-agdgaduwg113-12'),
      );
      expect(mockEC2.runInstances).toBeCalledWith(
        createExpectedRunInstancesLinux(runnerParameters, 3, false, 'vpc-agdgaduwg113-11'),
      );
      expect(mockEC2.runInstances).toBeCalledWith(
        createExpectedRunInstancesLinux(runnerParameters, 5, false, 'vpc-agdgaduwg113-12'),
      );
      expect(mockEC2.runInstances).toBeCalledWith(
        createExpectedRunInstancesLinux(
          runnerParameters,
          0,
          false,
          Config.Instance.shuffledVPCsForAwsRegion('us-west-1')[0],
        ),
      );
      expect(runnerConfigFn).toBeCalledTimes(1);
      expect(runnerConfigFn).toBeCalledWith(config.shuffledAwsRegionInstances[1], false);
    });

    it('fails, everywere', async () => {
      for (let i = 0; i < 8; i++) {
        mockRunInstances.mockClear().mockRejectedValueOnce(new Error('test error msg'));
      }

      const runnerParameters = {
        runnerConfig: runnerConfigFn,
        environment: 'wg113',
        repoName: 'SomeAwesomeCoder/some-amazing-library',
        orgName: undefined,
        runnerType: {
          instance_type: 'c5.2xlarge',
          os: 'linux',
          max_available: 200,
          disk_size: 100,
          runnerTypeName: 'linuxCpu',
          is_ephemeral: true,
        },
      };

      await expect(createRunner(runnerParameters, metrics)).rejects.toThrow();

      expect(mockEC2.runInstances).toHaveBeenCalledTimes(8);
      expect(runnerConfigFn).toBeCalledTimes(0);
    });
  });
});
