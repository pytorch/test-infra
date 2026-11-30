import { mocked } from 'jest-mock';

const mockSMgetSecretValue = jest.fn();

jest.mock('@aws-sdk/client-secrets-manager', () => ({
  SecretsManager: jest.fn().mockImplementation(() => ({
    getSecretValue: mockSMgetSecretValue,
  })),
}));

jest.mock('redis');

const secretId = 'arn:aws:secretsmanager:us-east-1:123456789012:secret:redis-auth';
const password = 'p4ss-W0rd-value';
const mockedClient = { connect: jest.fn() };
const credentialsTtlMs = 5 * 60 * 1000;
const failedCredentialsTtlMs = 10 * 1000;
const failedCreateDelayMs = 1000;

let createClient: typeof import('redis').createClient;
let Config: typeof import('./config').Config;
let createRedisClient: typeof import('./redis-client').createRedisClient;

function mockConfig(redisSecretId: string) {
  jest
    .spyOn(Config, 'Instance', 'get')
    .mockImplementation(
      () => ({ redisEndpoint: 'redis.example.internal', redisSecretId } as unknown as typeof Config.Instance),
    );
}

function secretValue(secret: unknown) {
  return { SecretString: JSON.stringify(secret) };
}

function loggedText(): string {
  return (console.error as jest.Mock).mock.calls.flat().join('\n');
}

async function expectCreateRejects(message: string) {
  const assertion = expect(createRedisClient()).rejects.toThrow(message);
  await jest.advanceTimersByTimeAsync(failedCreateDelayMs);
  await assertion;
}

const invalidSecretMessage = `Redis secret ${secretId} must hold non-empty string "username" and "password"`;

beforeEach(async () => {
  jest.resetModules();
  jest.useFakeTimers();
  ({ createClient } = await import('redis'));
  ({ Config } = await import('./config'));
  ({ createRedisClient } = await import('./redis-client'));

  mockSMgetSecretValue.mockReset();
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  (mocked(createClient) as any).mockReset().mockReturnValue(mockedClient);
  jest.spyOn(console, 'error').mockImplementation(() => undefined);
  mockConfig(secretId);
});

afterEach(() => {
  jest.useRealTimers();
  jest.restoreAllMocks();
});

describe('createRedisClient', () => {
  it('creates an unconnected TLS client with the credentials from the secret', async () => {
    mockSMgetSecretValue.mockResolvedValueOnce(secretValue({ username: 'scaler', password }));

    expect(await createRedisClient()).toBe(mockedClient);
    expect(mockSMgetSecretValue).toBeCalledWith({ SecretId: secretId });
    expect(createClient).toBeCalledTimes(1);
    expect(createClient).toBeCalledWith({
      url: 'rediss://redis.example.internal:6379',
      username: 'scaler',
      password,
    });
    expect(mockedClient.connect).not.toBeCalled();
  });

  it('reuses the credentials for 5 minutes, then reads the rotated password', async () => {
    mockSMgetSecretValue
      .mockResolvedValueOnce(secretValue({ username: 'scaler', password }))
      .mockResolvedValueOnce(secretValue({ username: 'scaler', password: 'rotated' }));

    await createRedisClient();
    jest.advanceTimersByTime(credentialsTtlMs - 1);
    await createRedisClient();

    expect(mockSMgetSecretValue).toBeCalledTimes(1);
    expect(createClient).toHaveBeenLastCalledWith(expect.objectContaining({ password }));

    jest.advanceTimersByTime(1);
    await createRedisClient();

    expect(mockSMgetSecretValue).toBeCalledTimes(2);
    expect(createClient).toHaveBeenLastCalledWith(expect.objectContaining({ password: 'rotated' }));
    expect(createClient).toBeCalledTimes(3);
  });

  it('shares one in-flight fetch between concurrent calls', async () => {
    mockSMgetSecretValue.mockResolvedValueOnce(secretValue({ username: 'scaler', password }));

    await Promise.all([createRedisClient(), createRedisClient(), createRedisClient()]);

    expect(mockSMgetSecretValue).toBeCalledTimes(1);
    expect(createClient).toBeCalledTimes(3);
  });

  it('rejects an empty secret id without calling Secrets Manager', async () => {
    mockConfig('');

    await expectCreateRejects('Redis secret id is not set (REDIS_SECRET_ID)');
    expect(mockSMgetSecretValue).not.toBeCalled();
    expect(createClient).not.toBeCalled();
  });

  it('rejects a secret without SecretString', async () => {
    mockSMgetSecretValue.mockResolvedValueOnce({ SecretString: undefined });

    await expectCreateRejects(`Redis secret ${secretId} has no SecretString`);
    expect(createClient).not.toBeCalled();
  });

  it('rejects a secret that is not JSON without logging its content', async () => {
    mockSMgetSecretValue.mockResolvedValueOnce({ SecretString: password });

    await expectCreateRejects(`Redis secret ${secretId} is not valid JSON`);
    expect(loggedText()).toContain(secretId);
    expect(loggedText()).not.toContain(password);
    expect(createClient).not.toBeCalled();
  });

  it.each([
    ['missing username', { password }],
    ['missing password', { username: 'scaler' }],
    ['empty username', { username: '', password }],
    ['empty password', { username: 'scaler', password: '' }],
    ['non-string password', { username: 'scaler', password: 1234 }],
    ['JSON null', null],
  ])('rejects a secret with %s without logging the password', async (_, secret) => {
    mockSMgetSecretValue.mockResolvedValueOnce(secretValue(secret));

    await expectCreateRejects(invalidSecretMessage);
    expect(loggedText()).not.toContain(password);
    expect(createClient).not.toBeCalled();
  });

  it('reuses a Secrets Manager failure for 10 seconds, then reads the secret again', async () => {
    mockSMgetSecretValue
      .mockRejectedValueOnce(Error('AccessDeniedException'))
      .mockResolvedValueOnce(secretValue({ username: 'scaler', password }));

    await expectCreateRejects('AccessDeniedException');
    jest.advanceTimersByTime(failedCredentialsTtlMs - failedCreateDelayMs - 1);
    await expectCreateRejects('AccessDeniedException');
    expect(mockSMgetSecretValue).toBeCalledTimes(1);

    expect(await createRedisClient()).toBe(mockedClient);
    expect(mockSMgetSecretValue).toBeCalledTimes(2);
    expect(createClient).toBeCalledTimes(1);
  });

  it('waits before rethrowing a failure, so a tight retry loop yields to pending timers', async () => {
    mockSMgetSecretValue.mockRejectedValue(Error('AccessDeniedException'));
    const maxAttempts = 5;
    let attempts = 0;
    const retryLoop = (async () => {
      while (attempts < maxAttempts) {
        await createRedisClient().catch(() => undefined);
        attempts++;
      }
    })();
    const pendingTimer = jest.fn();
    setTimeout(pendingTimer, 0);

    for (let i = 0; i < 100; i++) {
      await Promise.resolve();
    }
    expect(attempts).toBe(0);

    await jest.advanceTimersByTimeAsync(0);
    expect(pendingTimer).toBeCalledTimes(1);
    expect(attempts).toBe(0);

    await jest.advanceTimersByTimeAsync(failedCreateDelayMs - 1);
    expect(attempts).toBe(0);
    await jest.advanceTimersByTimeAsync(1);
    expect(attempts).toBe(1);

    await jest.advanceTimersByTimeAsync(failedCreateDelayMs * (maxAttempts - 1));
    await retryLoop;
    expect(attempts).toBe(maxAttempts);
    expect(mockSMgetSecretValue).toBeCalledTimes(1);
  });
});
