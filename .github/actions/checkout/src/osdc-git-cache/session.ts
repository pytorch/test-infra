/* eslint-disable i18n-text/no-en */
import * as core from '@actions/core'
import * as fs from 'fs'
import * as io from '@actions/io'
import * as os from 'os'
import * as path from 'path'
import {performance} from 'perf_hooks'
import * as urlHelper from '../url-helper'
import {IGitCommandManager} from '../git-command-manager'
import {IGitSourceSettings} from '../git-source-settings'
import {
  createMirrorHome,
  findConflictingConfig,
  loadConfig,
  mountDirectory,
  parseControl,
  parseRepositoryUrl
} from './config'
import {allowsStaleMain, checkMain, planRootFetch} from './job-classifier'
import {LookupClient, ledgerPath} from './lookup-client'
import {
  RepositorySnapshot,
  headOf,
  hideMirror,
  local,
  removeLeftovers,
  resolve
} from './snapshot'
import {IOrigin, Sources, UndoError, WrongOutputError} from './sources'
import {SubmoduleWalk} from './submodules'
import {Telemetry} from './telemetry'
import {Control, IHit, IMainObservation, findRepository} from './types'

type FetchOptions = Parameters<IGitCommandManager['fetch']>[1]

/**
 * The steps of a checkout that can reach the network. Each does what the
 * command manager's method of the same name does, from the cache or directly.
 */
export class GitCacheSession
  implements
    Pick<
      IGitCommandManager,
      | 'checkout'
      | 'disableSparseCheckout'
      | 'fetch'
      | 'sparseCheckout'
      | 'submoduleUpdate'
    >
{
  private readonly git = this.sources.git
  private readonly directory = this.settings.repositoryPath
  private readonly gitDirectory = path.join(this.directory, '.git')
  private hasSucceeded = false
  private isRootDirect = false
  private isRootLookedUp = false
  /**
   * With `clean: false`, how a populated repository was before the cache was
   * used. Set until files are written: a failure puts it back.
   */
  private before?: RepositorySnapshot

  constructor(
    private readonly sources: Sources,
    private readonly settings: IGitSourceSettings,
    private readonly control: Control,
    private readonly root: IOrigin
  ) {}

  async fetch(refSpecs: string[], options: FetchOptions): Promise<void> {
    await this.timed('fetch', async () => {
      if (this.isRootDirect || !(await this.fetchCached(refSpecs, options))) {
        this.isRootDirect = true
        await this.orUnchanged(async () =>
          this.sources.direct('root', async () =>
            this.git.fetch(refSpecs, options)
          )
        )
      }
    })
  }

  async disableSparseCheckout(): Promise<void> {
    await this.writeFiles(async () => this.git.disableSparseCheckout())
  }

  async sparseCheckout(sparseCheckout: string[]): Promise<void> {
    await this.writeFiles(async () => this.git.sparseCheckout(sparseCheckout))
  }

  async checkout(ref: string, startPoint: string): Promise<void> {
    await this.writeFiles(async hit => {
      await this.git.checkout(ref, startPoint)
      if (!this.isRootDirect) {
        await this.expect('HEAD', this.root.oid)
      }
      if (this.settings.submodules) {
        await this.readModules(!!hit)
      }
    })
  }

  async submoduleUpdate(
    depth: number,
    recursive: boolean,
    filter?: string
  ): Promise<void> {
    await this.timed('submodules', async () => {
      const {clean} = this.settings
      const options = {clean, depth, recursive, filter}
      const walk = new SubmoduleWalk(this.sources, options)
      if (!(await this.canWalk()) || !(await walk.run(this.directory))) {
        await this.sources.direct('dependency', async () =>
          this.git.submoduleUpdate(depth, recursive, filter)
        )
      }
    })
  }

  succeed(): void {
    this.hasSucceeded = true
  }

  /** Never fails. */
  async close(): Promise<void> {
    const {lookups, telemetry} = this.sources
    telemetry.emit(this.hasSucceeded ? 'success' : 'failure', lookups.totals)
    try {
      await this.sources.close()
    } catch (error) {
      core.info(`Closing the Git object cache: ${(error as Error).stack}`)
    }
  }

  /** Whether the cache served the fetch. Fails only with an UndoError. */
  private async fetchCached(
    refSpecs: string[],
    options: FetchOptions
  ): Promise<boolean> {
    const {git, gitDirectory, root, settings, sources} = this
    try {
      const plan = planRootFetch(refSpecs, !!options.fetchTags, settings.commit)
      if (this.control !== 'normal') {
        sources.fallBack(root, 'control')
        return false
      }
      if (!plan) {
        sources.fallBack(root, 'unsupported')
        return false
      }
      const key = await findConflictingConfig(git, this.directory, root.url)
      if (key) {
        core.info(`The repository has a setting of its own for ${key}`)
        sources.fallBack(root, 'conflicting_config')
        return false
      }

      const {profile} = plan
      const staleAllowed = allowsStaleMain(process.env, root.name)
      const {maxStaleMainSeconds: maxAge} = sources.config
      const judge = ({main}: IHit): ReturnType<typeof checkMain> =>
        checkMain(main, profile, staleAllowed, maxAge, Date.now() / 1000)
      let before: RepositorySnapshot | undefined
      const work = async (hit: IHit): Promise<void> => {
        before = before ?? (await RepositorySnapshot.take(git, gitDirectory))
        if (!settings.clean && (await headOf(git, this.directory))) {
          this.before = this.before ?? before
        }
        const wanted = plan.refSpecs(hit.main)
        await git.fetch(wanted, {...options, singleAttempt: true})
        for (const refSpec of wanted) {
          const [oid, ref] = refSpec.replace(/^\+/, '').split(':')
          await this.expect(`${ref || oid}^{commit}`, oid)
        }
        await hideMirror(gitDirectory, hit, root.url)
      }
      this.isRootLookedUp = true
      const isDone = await sources.throughCache(
        root,
        work,
        async () => before?.restore(),
        {profile, accept: hit => judge(hit) !== undefined}
      )
      if (root.hit?.main && judge(root.hit) !== 'fresh') {
        this.warnOfStaleMain(root.hit.main)
      }
      return isDone
    } catch (error) {
      if (error instanceof UndoError) {
        throw error
      }
      core.info(`The Git object cache failed: ${(error as Error).stack}`)
      return false
    }
  }

  /** Runs a step that writes files, with the objects of the root's origin. */
  private async writeFiles(
    action: (hit?: IHit) => Promise<void>
  ): Promise<void> {
    await this.timed('checkout', async () => {
      // A sparse checkout must not read the files that it leaves out.
      if (this.before && !this.settings.sparseCheckout) {
        await this.orUnchanged(async () =>
          this.read(async () =>
            this.sources.completeCommit(this.directory, this.root.oid)
          )
        )
      }
      this.before = undefined
      await this.read(action)
    })
  }

  /** git submodule reads .gitmodules even when a sparse checkout leaves it out. */
  private async readModules(isRequired: boolean): Promise<void> {
    const list = ['ls-tree', 'HEAD', '--', '.gitmodules']
    const entry = await local(this.git, list, {optional: !isRequired})
    const [, oid] = / blob ([0-9a-f]{40})\t/.exec(entry) ?? []
    if (oid) {
      await this.git.execGit(['cat-file', '-s', oid], !isRequired, true)
    }
  }

  /** Runs commands that can read missing objects from the root's origin. */
  private async read(action: (hit?: IHit) => Promise<void>): Promise<void> {
    const {gitDirectory, root, sources} = this
    const undo = async (): Promise<void> => removeLeftovers(gitDirectory)
    if (!root.hit || !(await sources.throughCache(root, action, undo))) {
      await sources.direct('root', async () => action())
    }
  }

  private async orUnchanged(action: () => Promise<void>): Promise<void> {
    try {
      await action()
    } catch (error) {
      try {
        await this.before?.restore()
      } catch (another) {
        core.info(`Undoing the fetch failed: ${(another as Error).stack}`)
      }
      throw error
    }
  }

  /** Whether submodules can come from the cache one by one. Never fails. */
  private async canWalk(): Promise<boolean> {
    const {control, directory, git, root, sources} = this
    const {lookups} = sources
    const isActive = ['config', '--get-all', 'submodule.active']
    let reason = root.reason ?? 'miss'
    try {
      if (control === 'direct') {
        reason = 'control'
      } else if (await local(git, isActive, {optional: true})) {
        reason = 'unsupported'
      } else {
        if (!this.isRootLookedUp) {
          const oid = await headOf(git, directory)
          const {repoId} = root
          const request = {repoId, oid, profile: 'pin', wait: false} as const
          const found = oid ? await lookups.find(request) : undefined
          reason = found && !found.hit ? found.reason : 'miss'
        }
        if (lookups.dependencies.size > 0) {
          return true
        }
      }
    } catch (error) {
      core.info(`The Git object cache failed: ${(error as Error).stack}`)
    }
    const name = 'the submodules'
    sources.fallBack({...root, scope: 'dependency', name}, reason)
    return false
  }

  private async expect(revision: string, oid: string): Promise<void> {
    if ((await resolve(this.git, this.directory, revision)) !== oid) {
      throw new WrongOutputError(`${revision} is not ${oid}`)
    }
  }

  private async timed(
    phase: Parameters<Telemetry['time']>[0],
    action: () => Promise<void>
  ): Promise<void> {
    const started = performance.now()
    try {
      await action()
    } finally {
      this.sources.telemetry.time(phase, performance.now() - started)
    }
  }

  private warnOfStaleMain({oid, observedAt}: IMainObservation): void {
    const seconds = Math.max(0, Math.round(Date.now() / 1000 - observedAt))
    const minutes = Math.round(seconds / 60)
    core.warning(
      `GitHub does not answer: origin/main is ${oid}, as last seen ${minutes} minutes ago. Comparing with it can give another result than with the live main.`
    )
    this.sources.telemetry.staleMain(seconds)
  }
}

/** A session, or undefined when the checkout has nothing to do with the cache. */
export async function openGitCache(
  git: IGitCommandManager,
  settings: IGitSourceSettings
): Promise<GitCacheSession | undefined> {
  if (settings.sshKey || settings.lfs) {
    return undefined
  }
  let directory: string | undefined
  try {
    const config = await loadConfig(mountDirectory())
    const url = urlHelper.getFetchUrl(settings)
    const name = parseRepositoryUrl(url)
    const entry = config && name && findRepository(config.roots, name)
    if (!config || !name || !entry) {
      return undefined
    }
    const {commit, repositoryPath} = settings
    const control = parseControl(process.env['OSDC_GIT_CACHE_CONTROL'])
    directory = await fs.promises.mkdtemp(
      path.join(process.env['RUNNER_TEMP'] || os.tmpdir(), 'osdc-git-cache-')
    )
    await fs.promises.mkdir(path.join(directory, 'empty'))
    await fs.promises.mkdir(path.join(directory, 'home'))
    await createMirrorHome(git, path.join(directory, 'home'))
    const ledger = ledgerPath(process.env, repositoryPath, commit)
    const sources = new Sources(
      git,
      config,
      new LookupClient(config, ledger),
      new Telemetry({repository: name, commit, control}),
      directory
    )
    const {repoId} = entry
    const root: IOrigin = {scope: 'root', name, repoId, oid: commit, url}
    return new GitCacheSession(sources, settings, control, root)
  } catch (error) {
    core.info(`The Git object cache is not used: ${(error as Error).stack}`)
    if (directory) {
      await io.rmRF(directory)
    }
    return undefined
  }
}
