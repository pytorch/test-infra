/* eslint-disable i18n-text/no-en */
import * as core from '@actions/core'
import {createHash} from 'crypto'
import * as fs from 'fs'
import * as https from 'https'
import * as os from 'os'
import * as path from 'path'
import {performance} from 'perf_hooks'
import {
  contractVersion,
  FallbackReason,
  handlePattern,
  hasExactKeys,
  hasUniqueNames,
  ICacheConfig,
  IDependencyEntry,
  IHit,
  ILookupReply,
  IMainObservation,
  isInteger,
  isRepoEntry,
  LookupStatus,
  matches,
  oidPattern,
  Profile
} from './types'

const lookupTimeoutMs = 2500
const maxReplyBytes = 4 * 1024 * 1024
const pendingBudgetMs = 15000
const failedBudgetMs = 5000
const replyKeys = [
  ...['version', 'repoId', 'oid', 'profile', 'status', 'generation', 'main'],
  ...['tagsComplete', 'dependencies', 'retryAfterMs']
]
/** What stood in the way of a hit, the most telling first. */
const reasons = ['pending_budget', 'stale_main', 'busy', 'miss'] as const

export interface ILookupRequest {
  repoId: string
  oid: string
  profile: Profile
  /** false: ask once, never wait for a pending fill. */
  wait: boolean
  /** Whether a hit can be used, such as whether its main is fresh enough. */
  accept?: (hit: IHit) => boolean
  /** Replicas that failed this work already. */
  avoid?: ReadonlySet<string>
}

export type LookupResult =
  | {hit: IHit}
  | {hit?: undefined; reason: FallbackReason}

export interface ILookupTotals extends Record<LookupStatus, number> {
  failed: number
  responseBytes: number
  askingMs: number
  waitingMs: number
}

export interface IClock {
  /** Milliseconds that never go back. */
  now(): number
  sleep(ms: number): Promise<void>
  random(): number
}

const realClock: IClock = {
  now: () => performance.now(),
  sleep: async ms => new Promise(resolve => setTimeout(resolve, ms)),
  random: () => Math.random()
}

/** What the calls of the action for one checkout have spent together. */
interface ILedger {
  pendingMs: number
  failedMs: number
  /** Replicas by how their last lookup ended. */
  failed: string[]
  answered: string[]
}

export function ledgerPath(
  env: typeof process.env,
  repositoryPath: string,
  commit: string
): string {
  const {GITHUB_RUN_ID, GITHUB_RUN_ATTEMPT, GITHUB_JOB, RUNNER_TEMP} = env
  const job = [GITHUB_RUN_ID, GITHUB_RUN_ATTEMPT, GITHUB_JOB]
  const digest = createHash('sha256')
    .update([...job, repositoryPath, commit].join('\0'))
    .digest('hex')
  return path.join(RUNNER_TEMP || os.tmpdir(), `osdc-git-cache-${digest}.json`)
}

export class LookupClient {
  readonly dependencies = new Map<string, IDependencyEntry>()
  readonly totals: ILookupTotals = {
    hit: 0,
    pending: 0,
    busy: 0,
    miss: 0,
    failed: 0,
    responseBytes: 0,
    askingMs: 0,
    waitingMs: 0
  }
  private readonly agent = new https.Agent({
    keepAlive: true,
    ca: this.config.ca,
    rejectUnauthorized: true
  })
  private readonly ledger = readLedger(this.ledgerFile)

  constructor(
    private readonly config: ICacheConfig,
    private readonly ledgerFile: string,
    private readonly clock: IClock = realClock
  ) {}

  async find(request: ILookupRequest): Promise<LookupResult> {
    const {clock, ledger} = this
    const savedLedger = JSON.stringify(ledger)
    const budgetMs = pendingBudgetMs - ledger.pendingMs
    let pendingSince = Infinity
    // Without a budget to begin with, there is one round and it is not cut.
    const leftMs = (): number =>
      budgetMs ? pendingSince + budgetMs - clock.now() : Infinity
    try {
      let replicas = this.inOrder(request)
      for (;;) {
        const seen = new Set<FallbackReason>()
        const pending: string[] = []
        let retryAfterMs = Infinity
        for (const replica of this.failedLast(replicas)) {
          const reply = await this.ask(replica, request, leftMs())
          if (reply?.status === 'hit') {
            const hit = toHit(replica, reply)
            if (!request.accept || request.accept(hit)) {
              return {hit}
            }
            seen.add('stale_main')
          } else if (reply?.status === 'pending') {
            seen.add('pending_budget')
            pendingSince = Math.min(pendingSince, clock.now())
            pending.push(replica)
            retryAfterMs = Math.min(retryAfterMs, Number(reply.retryAfterMs))
          } else if (reply) {
            seen.add(reply.status)
          }
        }
        const jitteredMs = retryAfterMs * (0.85 + 0.3 * clock.random())
        const waitMs = Math.min(Math.max(jitteredMs, 100), 3000)
        const mayWait = request.wait && budgetMs && pending.length
        if (!mayWait || waitMs >= leftMs()) {
          if (leftMs() < 1) {
            seen.add('pending_budget')
          }
          return {reason: reasons.find(name => seen.has(name)) ?? 'unreachable'}
        }
        this.totals.waitingMs += waitMs
        await clock.sleep(waitMs)
        replicas = pending
      }
    } finally {
      const spentMs = Math.max(0, clock.now() - pendingSince)
      ledger.pendingMs += Math.min(Math.ceil(spentMs), budgetMs)
      if (JSON.stringify(ledger) !== savedLedger) {
        this.saveLedger()
      }
    }
  }

  close(): void {
    this.agent.destroy()
  }

  /** The jobs of one commit begin at the same replica, those of others elsewhere. */
  private inOrder({repoId, oid, avoid}: ILookupRequest): string[] {
    const {replicas} = this.config
    const first =
      createHash('sha256').update(`${repoId}\0${oid}`).digest().readUInt32BE() %
      replicas.length
    return [...replicas.slice(first), ...replicas.slice(0, first)].filter(
      replica => !avoid?.has(replica)
    )
  }

  private failedLast(replicas: string[]): string[] {
    const {failed} = this.ledger
    const rank = (replica: string): number => failed.indexOf(replica)
    return [...replicas].sort((a, b) => rank(a) - rank(b))
  }

  /** The replica's reply, or undefined when it gave no valid one or was not asked. */
  private async ask(
    replica: string,
    request: ILookupRequest,
    leftMs: number
  ): Promise<ILookupReply | undefined> {
    const {ledger, totals} = this
    const answered = ledger.answered.includes(replica)
    const failedLeftMs = answered ? Infinity : failedBudgetMs - ledger.failedMs
    const timeoutMs = Math.ceil(Math.min(lookupTimeoutMs, leftMs, failedLeftMs))
    if (timeoutMs <= 0) {
      return undefined
    }
    const others = ledger.failed.filter(name => name !== replica)
    const started = this.clock.now()
    try {
      const body = await this.get(replica, request, timeoutMs)
      const reply = parseReply(body, request)
      ledger.failed = others
      ledger.answered = [...new Set([...ledger.answered, replica])]
      totals[reply.status]++
      for (const dependency of reply.dependencies) {
        this.dependencies.set(dependency.repoId, dependency)
      }
      core.debug(`Git cache ${replica} answered a lookup: ${reply.status}`)
      return reply
    } catch (error) {
      const failedMs = ledger.failedMs + this.clock.now() - started
      ledger.failed = [...others, replica]
      ledger.answered = ledger.answered.filter(name => name !== replica)
      ledger.failedMs = Math.min(Math.ceil(failedMs), failedBudgetMs)
      totals.failed++
      core.debug(`Git cache ${replica} failed a lookup: ${messageOf(error)}`)
      return undefined
    } finally {
      totals.askingMs += this.clock.now() - started
    }
  }

  private async get(
    replica: string,
    {repoId, oid, profile}: ILookupRequest,
    timeoutMs: number
  ): Promise<string> {
    const url = `${replica}/v1/lookup/${repoId}/${oid}?profile=${profile}`
    return new Promise<string>((resolve, reject) => {
      const request = https.get(url, {
        agent: this.agent,
        headers: {Accept: 'application/json'}
      })
      const fail = (message: string): void => {
        reject(new Error(message))
        request.destroy()
      }
      const timer = setTimeout(
        () => fail(`no complete answer in ${timeoutMs} ms`),
        timeoutMs
      )
      request.on('error', reject)
      request.on('close', () => {
        clearTimeout(timer)
        reject(new Error('the connection ended early'))
      })
      request.on('response', response => {
        const chunks: Buffer[] = []
        let size = 0
        response.on('error', reject)
        response.on('data', (chunk: Buffer) => {
          size += chunk.length
          this.totals.responseBytes += chunk.length
          chunks.push(chunk)
          if (size > maxReplyBytes) {
            fail('the reply is too large')
          }
        })
        response.on('end', () => {
          clearTimeout(timer)
          resolve(Buffer.concat(chunks).toString())
        })
        if (response.statusCode !== 200) {
          fail(`HTTP status ${response.statusCode}`)
        }
      })
    })
  }

  private saveLedger(): void {
    try {
      fs.writeFileSync(this.ledgerFile, JSON.stringify(this.ledger))
    } catch (error) {
      core.debug(`What lookups spent was not saved: ${messageOf(error)}`)
    }
  }
}

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}

function readLedger(file: string): ILedger {
  try {
    const value: unknown = JSON.parse(fs.readFileSync(file, 'utf8'))
    if (isLedger(value)) {
      return value
    }
    core.debug('What lookups spent was not read: the file is malformed')
  } catch (error) {
    if ((error as {code?: string}).code !== 'ENOENT') {
      core.debug(`What lookups spent was not read: ${messageOf(error)}`)
    }
  }
  return {pendingMs: 0, failedMs: 0, failed: [], answered: []}
}

function isLedger(value: unknown): value is ILedger {
  return (
    hasExactKeys(value, ['pendingMs', 'failedMs', 'failed', 'answered']) &&
    isInteger(value.pendingMs, 0, pendingBudgetMs) &&
    isInteger(value.failedMs, 0, failedBudgetMs) &&
    areNames(value.failed) &&
    areNames(value.answered)
  )
}

function areNames(value: unknown): value is string[] {
  return Array.isArray(value) && value.every(name => typeof name === 'string')
}

function toHit(replica: string, reply: ILookupReply): IHit {
  const {repoId, oid, main} = reply
  return {replica, repoId, oid, generation: String(reply.generation), main}
}

function parseReply(body: string, request: ILookupRequest): ILookupReply {
  let value: unknown
  try {
    value = JSON.parse(body)
  } catch {
    // The parser's message quotes the body.
    throw new Error('the reply is not JSON')
  }
  if (!isReply(value, request)) {
    throw new Error('the reply is malformed or answers another question')
  }
  return value
}

function isReply(
  value: unknown,
  {repoId, oid, profile}: ILookupRequest
): value is ILookupReply {
  if (!hasExactKeys(value, replyKeys)) {
    return false
  }
  const {status, generation, main, tagsComplete, retryAfterMs} = value
  const isHit = status === 'hit'
  const hasTags = profile === 'pin-main-tags'
  return (
    value.version === contractVersion &&
    value.repoId === repoId &&
    value.oid === oid &&
    value.profile === profile &&
    includes(['hit', 'pending', 'busy', 'miss'], status) &&
    (isHit ? matches(generation, handlePattern) : generation === null) &&
    (isHit && profile !== 'pin'
      ? isMain(main) && (!hasTags || main.refresh === 'fresh')
      : main === null) &&
    (isHit && !hasTags
      ? typeof tagsComplete === 'boolean'
      : tagsComplete === isHit) &&
    (status === 'pending'
      ? isInteger(retryAfterMs, 1)
      : retryAfterMs === null) &&
    areDependencies(value.dependencies)
  )
}

function includes(allowed: unknown[], value: unknown): boolean {
  return allowed.includes(value)
}

function isMain(value: unknown): value is IMainObservation {
  return (
    hasExactKeys(value, ['oid', 'observedAt', 'refresh']) &&
    matches(value.oid, oidPattern) &&
    isInteger(value.observedAt, 1) &&
    includes(['fresh', 'transient', 'backoff'], value.refresh)
  )
}

function isDependency(value: unknown): value is IDependencyEntry {
  const pins = (value as IDependencyEntry | null)?.pins
  return (
    isRepoEntry(value, ['pins']) &&
    Array.isArray(pins) &&
    pins.every(pin => matches(pin, oidPattern)) &&
    new Set(pins).size === pins.length
  )
}

function areDependencies(value: unknown): value is IDependencyEntry[] {
  return (
    Array.isArray(value) && value.every(isDependency) && hasUniqueNames(value)
  )
}
