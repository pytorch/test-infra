/**
 * The v1 contract of the OSDC Git object cache, and the types its client modules share.
 * The service defines the contract: osdc/modules/git-object-cache/fixtures/v1 in pytorch/ci-infra.
 */

export const contractVersion = 1
export const generationHeader = 'X-OSDC-Git-Generation'
export const oidPattern = /^[0-9a-f]{40}$/
export const handlePattern = /^[A-Za-z0-9_-]+$/

/** Oldest auxiliary main the contract ever allows, whatever the configuration says. */
export const maxStaleMainSeconds = 43200
/** How far in the client's future an observation may lie. */
export const maxClockSkewSeconds = 30

export type Profile = 'pin' | 'pin-main' | 'pin-main-tags'
export type LookupStatus = 'hit' | 'pending' | 'busy' | 'miss'
export type Refresh = 'fresh' | 'transient' | 'backoff'

/** A repository the cache serves. Names are `owner/repo`; compare them with normalizeName(). */
export interface IRepoEntry {
  repoId: string
  name: string
  aliases: string[]
}

export interface IDependencyEntry extends IRepoEntry {
  pins: string[]
}

export interface ICacheConfig {
  /** Service origins, in order, such as `https://git-a.git-object-cache.svc`. */
  replicas: string[]
  roots: IRepoEntry[]
  maxStaleMainSeconds: number
  /** The mounted CA bundle, for git. */
  caPath: string
  /** Its validated content, for lookups. */
  ca: string
}

export interface IMainObservation {
  oid: string
  /** Unix seconds. */
  observedAt: number
  refresh: Refresh
}

export interface ILookupReply {
  version: typeof contractVersion
  repoId: string
  oid: string
  profile: Profile
  status: LookupStatus
  generation: string | null
  main: IMainObservation | null
  tagsComplete: boolean
  dependencies: IDependencyEntry[]
  retryAfterMs: number | null
}

/** One immutable view of one repository at one replica. */
export interface IHit {
  replica: string
  repoId: string
  oid: string
  generation: string
  main: IMainObservation | null
}

/** `direct`: no cache at all. `mixed`: direct root, cached dependencies. */
export type Control = 'normal' | 'direct' | 'mixed'

/** Whose traffic a git command causes. */
export type Scope = 'root' | 'dependency'
export type Source = 'cache' | 'direct'

/** Why something was fetched from GitHub although the cache could have been used. */
export type FallbackReason =
  | 'control'
  | 'unsupported'
  | 'conflicting_config'
  | 'miss'
  | 'busy'
  | 'pending_budget'
  | 'stale_main'
  | 'unreachable'
  | 'gone'
  | 'withdrawn'
  | 'timeout'
  | 'git_error'
  | 'wrong_output'

/** HTTP traffic of git commands. null: not measured. */
export interface ITraffic {
  requests: number | null
  /** Request and response headers, as libcurl reports them. */
  headerBytes: number | null
  /** Request and response bodies, as libcurl reports them. */
  bodyBytes: number | null
}

const repoNamePattern =
  /^[A-Za-z0-9][A-Za-z0-9-]{0,38}\/(?!\.{0,2}(?:\.git)?$)[A-Za-z0-9._-]{1,100}(?:\.git)?$/i

/** `owner/repo` as names are compared: without case and an optional final `.git`. */
export function normalizeName(name: string): string {
  return name.toLowerCase().replace(/\.git$/, '')
}

/** Whether a value is an object with exactly these keys: the contract is closed. */
export function hasExactKeys(
  value: unknown,
  keys: string[]
): value is Record<string, unknown> {
  return (
    typeof value === 'object' &&
    value !== null &&
    !Array.isArray(value) &&
    Object.keys(value).length === keys.length &&
    keys.every(key => Object.prototype.hasOwnProperty.call(value, key))
  )
}

export function matches(value: unknown, pattern: RegExp): value is string {
  return typeof value === 'string' && pattern.test(value)
}

export function isRepoName(value: unknown): value is string {
  return matches(value, repoNamePattern)
}

export function isInteger(
  value: unknown,
  minimum: number,
  maximum = Number.MAX_SAFE_INTEGER
): value is number {
  return (
    typeof value === 'number' &&
    Number.isSafeInteger(value) &&
    value >= minimum &&
    value <= maximum
  )
}

export function isRepoEntry(
  value: unknown,
  otherKeys: string[] = []
): value is IRepoEntry {
  return (
    hasExactKeys(value, ['repoId', 'name', 'aliases', ...otherKeys]) &&
    matches(value.repoId, handlePattern) &&
    isRepoName(value.name) &&
    Array.isArray(value.aliases) &&
    value.aliases.every(isRepoName)
  )
}

/** Whether no name or alias of the entries is taken twice. */
export function hasUniqueNames(entries: IRepoEntry[]): boolean {
  const names = entries
    .flatMap(entry => [entry.name, ...entry.aliases])
    .map(normalizeName)
  return new Set(names).size === names.length
}

export function findRepository<T extends IRepoEntry>(
  entries: Iterable<T>,
  name: string
): T | undefined {
  const wanted = normalizeName(name)
  return Array.from(entries).find(entry =>
    [entry.name, ...entry.aliases].some(
      known => normalizeName(known) === wanted
    )
  )
}

export function isMain(value: unknown): value is IMainObservation {
  return (
    hasExactKeys(value, ['oid', 'observedAt', 'refresh']) &&
    matches(value.oid, oidPattern) &&
    isInteger(value.observedAt, 1) &&
    matches(value.refresh, /^(?:fresh|transient|backoff)$/)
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

export function areDependencies(value: unknown): value is IDependencyEntry[] {
  return (
    Array.isArray(value) && value.every(isDependency) && hasUniqueNames(value)
  )
}
