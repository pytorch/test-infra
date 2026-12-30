/* eslint-disable i18n-text/no-en */
import * as core from '@actions/core'
import * as fs from 'fs'
import * as io from '@actions/io'
import * as path from 'path'
import {findConflictingConfig, parseRepositoryUrl} from './config'
import {
  RepositorySnapshot,
  gitDirectoryOf,
  headOf,
  hideMirror,
  local
} from './snapshot'
import {IOrigin, Sources, WrongOutputError} from './sources'
import {IHit, findRepository} from './types'

const maxModulesBytes = 1024 * 1024

interface ISubmodule {
  parent: string
  /** Relative to the parent, as git knows it. */
  path: string
  directory: string
  /** Where git puts the git directory of a new clone. */
  gitDirectory: string
  pin: string
  url: string
}

interface IWalkOptions {
  clean: boolean
  depth: number
  recursive: boolean
  filter?: string
}

/**
 * Updates submodules one by one, each by a `git submodule update` of its own,
 * from the cache or from GitHub. What is more than the checkout of a recorded
 * commit is left: the caller then runs that command for all of them, which
 * finds the finished ones in place.
 */
export class SubmoduleWalk {
  private readonly git = this.sources.git

  constructor(
    private readonly sources: Sources,
    private readonly options: IWalkOptions
  ) {}

  /** Whether nothing below this repository is left. Never fails. */
  async run(directory: string): Promise<boolean> {
    try {
      return await this.walk(directory)
    } catch (error) {
      return left(error)
    }
  }

  private async walk(directory: string): Promise<boolean> {
    let submodules: (ISubmodule | undefined)[]
    try {
      submodules = await this.list(directory)
    } catch (error) {
      return left(error)
    }
    let isComplete = submodules.every(submodule => submodule)
    for (const submodule of submodules) {
      if (submodule && !(await this.update(submodule))) {
        isComplete = false
      }
    }
    return isComplete
  }

  /** The submodules of a repository; undefined for one that is left. */
  private async list(parent: string): Promise<(ISubmodule | undefined)[]> {
    const read = async (args: string[], optional = false): Promise<string> =>
      local(this.git, ['-C', parent, ...args], {optional})

    const listed = await read(['ls-files', '-s', '-z', '--', '.gitmodules'])
    if (!listed) {
      const hasLinks = /^160000 /m.test(await read(['ls-files', '-s']))
      return hasLinks ? [undefined] : []
    }
    const [, blob] = /^100\d+ ([0-9a-f]{40}) 0\t/.exec(listed) ?? []
    if (Number(await read(['cat-file', '-s', blob])) > maxModulesBytes) {
      throw new Error('.gitmodules is too large')
    }
    // Fails for a submodule that .gitmodules does not list.
    await read(['submodule', 'init'])
    const text = await read([
      ...['config', '--no-includes', '-z', '--list', '--blob', blob]
    ])
    if (text.includes('\ufffd')) {
      throw new Error('.gitmodules is not UTF-8')
    }
    const names = parseModules(text)
    const pattern = String.raw`^submodule\..*\.(url|update)$`
    const settings = new Map(
      readEntries(await read(['config', '-z', '--get-regexp', pattern], true))
    )
    const modules = path.join(await gitDirectoryOf(this.git, parent), 'modules')
    const links = await read([
      ...['--literal-pathspecs', 'ls-files', '-s', '-z', '--'],
      ...names.keys()
    ])
    return [
      ...links.matchAll(/(?<=^|\0)160000 ([0-9a-f]{40}) 0\t([^\0]*)\0/g)
    ].map(([, pin, name]) => {
      const section = names.get(name)
      const url = settings.get(`submodule.${section}.url`)
      const strategy = settings.get(`submodule.${section}.update`)
      return section && url && (strategy ?? 'checkout') === 'checkout'
        ? {
            ...{parent, path: name, pin, url},
            directory: path.join(parent, name),
            gitDirectory: path.join(modules, section)
          }
        : undefined
    })
  }

  private async update(submodule: ISubmodule): Promise<boolean> {
    const {parent, path: relative, directory, pin} = submodule
    await fs.promises.mkdir(directory, {recursive: true})
    const real = await fs.promises.realpath(directory)
    if (real !== path.join(await fs.promises.realpath(parent), relative)) {
      return false
    }
    // One at its commit is left too: its files can have changed.
    const isCurrent = (await headOf(this.git, directory)) === pin
    if (!isCurrent && !(await this.checkOut(submodule))) {
      return false
    }
    const isComplete = !this.options.recursive || (await this.walk(directory))
    return isComplete && !isCurrent
  }

  /** Whether the submodule is at its pin now. Fails when GitHub does. */
  private async checkOut(submodule: ISubmodule): Promise<boolean> {
    const {directory, gitDirectory} = submodule
    const content = await fs.promises.readdir(directory)
    const isNew = !content.length && !fs.existsSync(gitDirectory)
    if (!isNew && !content.includes('.git')) {
      return false
    }
    if (!(await this.fetchCached(submodule, isNew))) {
      await this.sources.direct('dependency', async () =>
        this.updateOne(submodule)
      )
    }
    return true
  }

  private async updateOne(
    {parent, path: relative}: ISubmodule,
    options: string[] = []
  ): Promise<void> {
    const {depth, filter} = this.options
    await this.git.execGit([
      ...['-C', parent, '--literal-pathspecs', '-c', 'protocol.version=2'],
      ...['-c', 'fetch.recurseSubmodules=no', '-c', 'submodule.recurse=false'],
      ...['submodule', 'update', '--init', '--force'],
      ...(depth > 0 ? [`--depth=${depth}`] : []),
      ...options,
      ...(filter ? [`--filter=${filter}`] : []),
      ...['--', relative]
    ])
  }

  private async fetchCached(
    submodule: ISubmodule,
    isNew: boolean
  ): Promise<boolean> {
    const {git, options, sources} = this
    const {directory, gitDirectory, pin, url} = submodule
    const known = [
      ...sources.lookups.dependencies.values(),
      ...sources.config.roots
    ]
    const entry = findRepository(known, parseRepositoryUrl(url) ?? '')
    const repoId = entry?.repoId ?? ''
    const origin: IOrigin = {
      scope: 'dependency',
      ...{name: submodule.path, repoId, oid: pin, url}
    }
    if (!entry) {
      sources.fallBack(origin, 'unsupported')
      return false
    }
    if (!isNew && (await this.hasConflict(directory, url))) {
      sources.fallBack(origin, 'conflicting_config')
      return false
    }

    const depth = options.depth > 0 ? [`--depth=${options.depth}`] : []
    // A depth implies a single branch, but views of submodules have none.
    const branches = depth.length ? ['--no-single-branch'] : []
    let before: RepositorySnapshot | undefined
    const work = async (hit: IHit): Promise<void> => {
      if (!isNew) {
        const itsGitDirectory = await gitDirectoryOf(git, directory)
        before = before ?? (await RepositorySnapshot.take(git, itsGitDirectory))
        if (!options.clean) {
          await git.execGit([
            ...['-C', directory, 'fetch', '--no-tags'],
            ...['--no-recurse-submodules', ...depth, 'origin', pin]
          ])
          await sources.completeCommit(directory, pin)
        }
      }
      await this.updateOne(submodule, branches)
      if ((await headOf(git, directory)) !== pin) {
        throw new WrongOutputError(`${directory} is not at ${pin}`)
      }
      await hideMirror(await gitDirectoryOf(git, directory), hit, url)
    }
    const undo = async (): Promise<void> => {
      await before?.restore()
      if (isNew) {
        for (const name of await fs.promises.readdir(directory)) {
          await io.rmRF(path.join(directory, name))
        }
        await io.rmRF(gitDirectory)
      }
    }
    return await sources.throughCache(origin, work, undo)
  }

  private async hasConflict(directory: string, url: string): Promise<boolean> {
    const remote = await local(
      this.git,
      ['-C', directory, 'config', '--get', 'remote.origin.url'],
      {optional: true}
    )
    return (
      remote.trim() !== url ||
      (await findConflictingConfig(this.git, directory)) !== undefined
    )
  }
}

function left(error: unknown): false {
  core.info(`Left to git submodule update: ${(error as Error).message}`)
  core.debug(`${(error as Error).stack}`)
  return false
}

/** The keys and values that `git config -z` prints. */
function readEntries(output: string): [string, string][] {
  return output
    .split('\0')
    .slice(0, -1)
    .map(entry => {
      const [key, ...value] = entry.split('\n')
      return [key, value.join('\n')]
    })
}

/**
 * The names of submodules by their paths, from the text of `.gitmodules`. ''
 * when the name is not safe to use as a path, when a path or a URL is given
 * twice, or when the submodule is to be shallow whatever the depth.
 */
function parseModules(output: string): Map<string, string> {
  const names = new Map<string, string>()
  const seen = new Set<string>()
  const odd = new Set<string>()
  for (const [key, value] of readEntries(output)) {
    const [, name, variable] = /^submodule\.([^]+)\.(\w+)$/.exec(key) ?? []
    if (!name) {
      continue
    }
    if (
      (seen.has(key) && ['path', 'url'].includes(variable)) ||
      variable === 'shallow' ||
      name.split('/').includes('..') ||
      path.isAbsolute(name)
    ) {
      odd.add(name)
    }
    seen.add(key)
    if (variable === 'path') {
      names.set(value, names.has(value) ? '' : name)
    }
  }
  return new Map(
    [...names].map(([key, name]) => [key, odd.has(name) ? '' : name])
  )
}
