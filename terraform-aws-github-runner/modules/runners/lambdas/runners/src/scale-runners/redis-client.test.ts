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
const mockedClient = { connect: jest.fn(), on: jest.fn() };
const credentialsTtlMs = 5 * 60 * 1000;
const failedCredentialsTtlMs = 10 * 1000;
const failedCreateDelayMs = 1000;

let createClient: typeof import('redis').createClient;
let Config: typeof import('./config').Config;
let connectRedisClient: typeof import('./redis-client').connectRedisClient;

function mockConfig(redisSecretId: string, redisEndpoint = 'redis.example.internal') {
  jest
    .spyOn(Config, 'Instance', 'get')
    .mockImplementation(() => ({ redisEndpoint, redisSecretId } as unknown as typeof Config.Instance));
}

function secretValue(secret: unknown) {
  return { SecretString: JSON.stringify(secret) };
}

function loggedText(): string {
  return (console.error as jest.Mock).mock.calls.flat().join('\n');
}

async function expectCreateRejects(message: string) {
  const assertion = expect(connectRedisClient()).rejects.toThrow(message);
  await jest.advanceTimersByTimeAsync(failedCreateDelayMs);
  await assertion;
}

const invalidSecretMessage = `Redis secret ${secretId} must hold non-empty string "username" and "password"`;

beforeEach(async () => {
  jest.resetModules();
  jest.useFakeTimers();
  ({ createClient } = await import('redis'));
  ({ Config } = await import('./config'));
  ({ connectRedisClient } = await import('./redis-client'));

  mockSMgetSecretValue.mockReset();
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  (mocked(createClient) as any).mockReset().mockReturnValue(mockedClient);
  mockedClient.connect.mockReset().mockResolvedValue(undefined);
  mockedClient.on.mockReset();
  jest.spyOn(console, 'error').mockImplementation(() => undefined);
  mockConfig(secretId);
});

afterEach(() => {
  jest.useRealTimers();
  jest.restoreAllMocks();
});

describe('connectRedisClient', () => {
  it('connects a TLS client with the credentials from the secret', async () => {
    mockSMgetSecretValue.mockResolvedValueOnce(secretValue({ username: 'scaler', password }));

    expect(await connectRedisClient()).toBe(mockedClient);
    expect(mockSMgetSecretValue).toBeCalledWith({ SecretId: secretId });
    expect(createClient).toBeCalledTimes(1);
    expect(createClient).toBeCalledWith({
      url: 'rediss://redis.example.internal:6379',
      username: 'scaler',
      password,
    });
    expect(mockedClient.connect).toBeCalledTimes(1);

    const handlers = Object.fromEntries(mockedClient.on.mock.calls);
    expect(() => handlers.error(Error('socket closed'))).toThrow('socket closed');
    expect(() => handlers.ready()).not.toThrow();
  });

  it('reuses the credentials for 5 minutes, then reads the rotated password', async () => {
    mockSMgetSecretValue
      .mockResolvedValueOnce(secretValue({ username: 'scaler', password }))
      .mockResolvedValueOnce(secretValue({ username: 'scaler', password: 'rotated' }));

    await connectRedisClient();
    jest.advanceTimersByTime(credentialsTtlMs - 1);
    await connectRedisClient();

    expect(mockSMgetSecretValue).toBeCalledTimes(1);
    expect(createClient).toHaveBeenLastCalledWith(expect.objectContaining({ password }));

    jest.advanceTimersByTime(1);
    await connectRedisClient();

    expect(mockSMgetSecretValue).toBeCalledTimes(2);
    expect(createClient).toHaveBeenLastCalledWith(expect.objectContaining({ password: 'rotated' }));
    expect(createClient).toBeCalledTimes(3);
  });

  it('shares one in-flight fetch between concurrent calls', async () => {
    mockSMgetSecretValue.mockResolvedValueOnce(secretValue({ username: 'scaler', password }));

    await Promise.all([connectRedisClient(), connectRedisClient(), connectRedisClient()]);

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

    expect(await connectRedisClient()).toBe(mockedClient);
    expect(mockSMgetSecretValue).toBeCalledTimes(2);
    expect(createClient).toBeCalledTimes(1);
  });

  it('waits before rethrowing a failure, so a tight retry loop yields to pending timers', async () => {
    mockSMgetSecretValue.mockRejectedValue(Error('AccessDeniedException'));
    const maxAttempts = 5;
    let attempts = 0;
    const retryLoop = (async () => {
      while (attempts < maxAttempts) {
        await connectRedisClient().catch(() => undefined);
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
  it('rejects an empty endpoint without creating a client', async () => {
    mockConfig(secretId, '');
    mockSMgetSecretValue.mockResolvedValueOnce(secretValue({ username: 'scaler', password }));

    await expectCreateRejects('Redis endpoint is not set (REDIS_ENDPOINT)');
    expect(createClient).not.toBeCalled();
  });

  it('waits before rethrowing a synchronous client construction error', async () => {
    mockSMgetSecretValue.mockResolvedValueOnce(secretValue({ username: 'scaler', password }));
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    (mocked(createClient) as any).mockImplementation(() => {
      throw TypeError('Invalid URL');
    });
    let settled = false;
    const attempt = connectRedisClient().catch((e) => {
      settled = true;
      return e;
    });

    await jest.advanceTimersByTimeAsync(failedCreateDelayMs - 1);
    expect(settled).toBe(false);
    await jest.advanceTimersByTimeAsync(1);
    expect(String(await attempt)).toContain('Invalid URL');
  });

  it('reads the secret again 10 seconds after Redis rejects the credentials', async () => {
    mockSMgetSecretValue
      .mockResolvedValueOnce(secretValue({ username: 'scaler', password: 'stale' }))
      .mockResolvedValueOnce(secretValue({ username: 'scaler', password }));
    mockedClient.connect.mockRejectedValueOnce(Error('WRONGPASS invalid username-password pair'));

    await expectCreateRejects('WRONGPASS');
    expect(loggedText()).toContain('WRONGPASS');
    expect(loggedText()).not.toContain('stale');
    jest.advanceTimersByTime(failedCredentialsTtlMs - failedCreateDelayMs - 1);
    await connectRedisClient();
    expect(mockSMgetSecretValue).toBeCalledTimes(1);

    jest.advanceTimersByTime(1);
    await connectRedisClient();
    expect(mockSMgetSecretValue).toBeCalledTimes(2);
    expect(createClient).toHaveBeenLastCalledWith(expect.objectContaining({ password }));
  });

  it('keeps the credentials and waits after a connection failure that is not an auth error', async () => {
    mockSMgetSecretValue.mockResolvedValueOnce(secretValue({ username: 'scaler', password }));
    mockedClient.connect.mockRejectedValueOnce(Error('connect ECONNREFUSED 10.0.0.1:6379'));

    await expectCreateRejects('ECONNREFUSED');
    jest.advanceTimersByTime(credentialsTtlMs - failedCreateDelayMs - 1);
    await connectRedisClient();

    expect(mockSMgetSecretValue).toBeCalledTimes(1);
    expect(mockedClient.connect).toBeCalledTimes(2);
  });
});
