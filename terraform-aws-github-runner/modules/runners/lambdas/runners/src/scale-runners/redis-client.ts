import { RedisClientType, createClient } from 'redis';
import { SecretsManager } from '@aws-sdk/client-secrets-manager';
import { Config } from './config';
import { expBackOff, sleep } from './utils';

interface RedisCredentials {
  username: string;
  password: string;
}

function nonEmptyString(value: unknown): value is string {
  return typeof value === 'string' && value.length > 0;
}

async function getRedisCredentials(secretId: string): Promise<RedisCredentials> {
  try {
    if (!secretId) {
      throw Error('Redis secret id is not set (REDIS_SECRET_ID)');
    }

    const secretsManager = new SecretsManager();
    const data = await expBackOff(() => secretsManager.getSecretValue({ SecretId: secretId }));
    if (data.SecretString === undefined) {
      throw Error(`Redis secret ${secretId} has no SecretString`);
    }

    let parsed: unknown;
    try {
      parsed = JSON.parse(data.SecretString);
    } catch {
      // JSON.parse error messages quote the input, which here is the secret.
      throw Error(`Redis secret ${secretId} is not valid JSON`);
    }

    const { username, password } = (parsed ?? {}) as Record<string, unknown>;
    if (!nonEmptyString(username) || !nonEmptyString(password)) {
      throw Error(`Redis secret ${secretId} must hold non-empty string "username" and "password"`);
    }
    return { username, password };
  } catch (e) {
    console.error(`[getRedisCredentials]: ${e}`);
    throw e;
  }
}

const CREDENTIALS_TTL_MS = 5 * 60 * 1000;
const FAILED_CREDENTIALS_TTL_MS = 10 * 1000;
const FAILED_CREATE_DELAY_MS = 1000;

interface CredentialsMemo {
  secretId: string;
  promise: Promise<RedisCredentials>;
  expiresAt: number;
}

let credentialsMemo: CredentialsMemo | undefined;

// The redis pool retries a failed client creation immediately and without limit, so both outcomes of a
// fetch are reused for a while instead of reading the secret again on every retry.
function memoizedRedisCredentials(secretId: string): Promise<RedisCredentials> {
  if (credentialsMemo?.secretId === secretId && Date.now() < credentialsMemo.expiresAt) {
    return credentialsMemo.promise;
  }
  const memo: CredentialsMemo = { secretId, promise: getRedisCredentials(secretId), expiresAt: Infinity };
  credentialsMemo = memo;
  memo.promise.then(
    () => {
      memo.expiresAt = Date.now() + CREDENTIALS_TTL_MS;
    },
    () => {
      memo.expiresAt = Date.now() + FAILED_CREDENTIALS_TTL_MS;
    },
  );
  return memo.promise;
}

function isAuthError(e: unknown): boolean {
  return /\b(WRONGPASS|NOAUTH)\b/.test(String(e));
}

export async function connectRedisClient(): Promise<RedisClientType> {
  try {
    const { username, password } = await memoizedRedisCredentials(Config.Instance.redisSecretId);
    if (!Config.Instance.redisEndpoint) {
      throw Error('Redis endpoint is not set (REDIS_ENDPOINT)');
    }
    const client = createClient({
      url: `rediss://${Config.Instance.redisEndpoint}:6379`,
      username,
      password,
    }) as RedisClientType;
    client.on('error', (err) => {
      /* istanbul ignore next */
      throw new Error(err);
    });
    client.on('ready', () => {
      /* istanbul ignore next */
      console.debug('Redis client ready');
    });
    console.debug('Redis client connecting');
    await client.connect();
    console.debug('Redis client connected');
    return client;
  } catch (e) {
    console.error(`[connectRedisClient]: ${e}`);
    if (isAuthError(e) && credentialsMemo) {
      credentialsMemo.expiresAt = Math.min(credentialsMemo.expiresAt, Date.now() + FAILED_CREDENTIALS_TTL_MS);
    }
    // The pool retries a failed create immediately, and a memoized rejection or a bad endpoint fails
    // without waiting on any timer, so without this the retry loop never yields to the event loop.
    await sleep(FAILED_CREATE_DELAY_MS);
    throw e;
  }
}
