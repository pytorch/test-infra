import * as core from '@actions/core'
import * as fs from 'fs'
import * as io from '@actions/io'
import * as path from 'path'
import {performance} from 'perf_hooks'
import {GitExecutor} from '../git-exec-helper'
import {IGitCommandManager} from '../git-command-manager'
import {mirrorEnvironment, mirrorOptions} from './config'
import {GitTimeoutError, IRunOptions, runGit} from './git-runner'
import {ILookupRequest, LookupClient} from './lookup-client'
import {Telemetry, TrafficCounter} from './telemetry'
import {FallbackReason, ICacheConfig, IHit, Scope, Source} from './types'

const limits = {connectMs: 10000, totalMs: 600000}
/** A replica that takes this long to fail is not used again. */
const slowFailureMs = 10000

/** git did as told, but the result is not what the cache promised. */
export class WrongOutputError extends Error {}

/**
 * A repository is neither as it was nor as it should be. Nothing may go on
 * with it, not even from GitHub.
 */
export class UndoError extends Error {}

/** A repository at one commit, and where its objects come from. */
export interface IOrigin {
  scope: Scope
  /** Only for the log. */
  name: string
  repoId: string
  oid: string
  /** The URL of its remote, exactly as git has it. */
  url: string
  /** The view that served it last. undefined: GitHub, or nothing yet. */
  hit?: IHit
  /** Why GitHub had to serve it. */
  reason?: FallbackReason
}

/** Runs git commands directly, or with a view of the cache in GitHub's place. */
export class Sources {
  private hasWaited = false
  private readonly slow = new Set<string>()
  private statuses: ReadonlyMap<number, number> = new Map()

  constructor(
    readonly git: IGitCommandManager,
    readonly config: ICacheConfig,
    readonly lookups: LookupClient,
    readonly telemetry: Telemetry,
    /** Holds `home` and `empty`. */
    private readonly directory: string
  ) {}

  async direct(scope: Scope, action: () => Promise<void>): Promise<void> {
    const executor: GitExecutor = async (gitPath, args, options) =>
      this.measure(scope, 'direct', options, async measured =>
        runGit(gitPath, args, measured)
      )
    await this.git.withExecutor(executor, action)
  }

  /**
   * Does work with one view of the cache: the one that served the origin
   * before, else what lookups find. undo() must leave nothing of a failed try.
   * Resolves with whether a view could do it.
   */
  async throughCache(
    origin: IOrigin,
    work: (hit: IHit) => Promise<void>,
    undo: () => Promise<void>,
    request: Pick<ILookupRequest, 'profile' | 'accept'> = {profile: 'pin'}
  ): Promise<boolean> {
    const {name, oid, repoId} = origin
    const avoid = new Set(this.slow)
    const expired = new Set<string>()
    let hit = origin.hit
    let reason: FallbackReason | undefined
    origin.hit = undefined
    for (let tries = 0; tries <= this.config.replicas.length; tries++) {
      if (!hit) {
        const wanted = {...request, repoId, oid, avoid, wait: true}
        const found = await this.lookups.find(wanted)
        if (!found.hit) {
          reason = reason ?? found.reason
          break
        }
        hit = found.hit
      }
      const {replica} = hit
      const started = performance.now()
      try {
        await this.withHit(origin, hit, work)
        origin.hit = hit
        return true
      } catch (error) {
        reason = this.reasonOf(error)
        const {message} = error as Error
        core.info(`${replica} did not serve ${name}: ${reason}, ${message}`)
        // An expired view is no fault of the replica: it can hand out another.
        if (reason !== 'gone' || expired.has(replica)) {
          avoid.add(replica)
        }
        expired.add(replica)
        if (performance.now() - started >= slowFailureMs) {
          this.slow.add(replica)
        }
        hit = undefined
      }
      try {
        await undo()
      } catch (error) {
        core.debug(`${(error as Error).stack}`)
        throw new UndoError(
          `Undoing a failed attempt to get ${name} from the Git object cache failed, so its repository cannot be used: ${(error as Error).message}`
        )
      }
    }
    this.fallBack(origin, reason ?? 'git_error')
    if (reason !== 'unreachable' && !this.hasWaited) {
      // Jobs that lose the cache together must not reach GitHub together.
      this.hasWaited = true
      const ms = 200 + 1000 * Math.random()
      await new Promise(resolve => setTimeout(resolve, ms))
    }
    return false
  }

  fallBack(origin: IOrigin, reason: FallbackReason): void {
    const {scope, name} = origin
    origin.reason = reason
    this.telemetry.fallback(scope, reason)
    core.info(`GitHub serves ${name}, not the Git object cache: ${reason}`)
  }

  /**
   * Writes the files of a commit elsewhere for a moment: when that works, all
   * its objects are here, and a checkout cannot fail for want of one.
   */
  async completeCommit(directory: string, oid: string): Promise<void> {
    const temporary = await fs.promises.mkdtemp(
      path.join(this.directory, 'tree-')
    )
    const index = path.join(temporary, 'index')
    const tree = path.join(temporary, 'tree')
    await fs.promises.mkdir(tree)
    this.git.setEnvironmentVariable('GIT_INDEX_FILE', index)
    try {
      await this.git.execGit([
        ...['-C', directory, `--work-tree=${tree}`, 'read-tree'],
        ...['--reset', '-u', '--no-sparse-checkout', oid]
      ])
    } finally {
      this.git.removeEnvironmentVariable('GIT_INDEX_FILE')
      await io.rmRF(temporary)
    }
  }

  async close(): Promise<void> {
    this.lookups.close()
    await io.rmRF(this.directory)
  }

  private async withHit(
    {scope, url}: IOrigin,
    hit: IHit,
    work: (view: IHit) => Promise<void>
  ): Promise<void> {
    const {config, directory} = this
    const home = path.join(directory, 'home')
    const empty = path.join(directory, 'empty')
    const routing = mirrorOptions(hit, url, config.caPath, empty)
    const note = 'through the Git object cache'
    this.statuses = new Map()
    const executor: GitExecutor = async (gitPath, args, options) =>
      this.measure(scope, 'cache', options, async measured => {
        this.statuses = measured.counter.statuses
        const env = mirrorEnvironment(options.env ?? {}, home)
        const routed = {...measured, env, note, limits}
        return await runGit(gitPath, [...routing, ...args], routed, args)
      })
    await this.git.withExecutor(executor, async () => work(hit))
  }

  private async measure(
    scope: Scope,
    source: Source,
    options: Parameters<GitExecutor>[2],
    command: (measured: IRunOptions) => Promise<number>
  ): Promise<number> {
    const counter = new TrafficCounter()
    let isOk = false
    try {
      const exitCode = await command({...options, counter})
      isOk = exitCode === 0 || !!options.ignoreReturnCode
      return exitCode
    } finally {
      this.telemetry.command(scope, source, counter, isOk)
    }
  }

  private reasonOf(error: unknown): FallbackReason {
    if (this.statuses.has(410)) {
      return 'gone'
    }
    if (this.statuses.has(403)) {
      return 'withdrawn'
    }
    if (error instanceof GitTimeoutError) {
      return 'timeout'
    }
    return error instanceof WrongOutputError ? 'wrong_output' : 'git_error'
  }
}
