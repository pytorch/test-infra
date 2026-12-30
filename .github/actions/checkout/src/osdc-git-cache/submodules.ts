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
import {IOrigin, Sources, UndoError, WrongOutputError} from './sources'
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
 * Updates submodules one by one: locally when all of it is there, else each by
 * a `git submodule update` of its own, from the cache or from GitHub. What is
 * more than the checkout of a recorded commit is left: the caller then runs
 * that command for all of them, which finds the finished ones in place.
 */
export class SubmoduleWalk {
  private readonly git = this.sources.git
  private readonly depth =
    this.options.depth > 0 ? [`--depth=${this.options.depth}`] : []

  constructor(
    private readonly sources: Sources,
    private readonly options: IWalkOptions
  ) {}

  /**
   * Whether nothing below this repository is left. Fails only with an
   * UndoError.
   */
  async run(directory: string): Promise<boolean> {
    try {
      return await this.walk(directory)
    } catch (error) {
      if (error instanceof UndoError) {
        throw error
      }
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
    if (!names.size) {
      return []
    }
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
    if (!(await makeDirectories(submodule.parent, submodule.path))) {
      return false
    }
    if (!(await this.reset(submodule)) && !(await this.checkOut(submodule))) {
      return false
    }
    if ((await headOf(this.git, submodule.directory)) !== submodule.pin) {
      return false
    }
    return !this.options.recursive || (await this.walk(submodule.directory))
  }

  /**
   * Whether the submodule was at its pin, and has its index and files as there
   * now, with nothing but what is here.
   */
  private async reset(submodule: ISubmodule): Promise<boolean> {
    if ((await headOf(this.git, submodule.directory)) !== submodule.pin) {
      return false
    }
    try {
      await local(this.git, this.updateArgs(submodule, ['--no-fetch']))
      return true
    } catch (error) {
      const {message} = error as Error
      core.info(`${submodule.path} is not all here: ${message}`)
      return false
    }
  }

  /** Whether the submodule was checked out. Fails when GitHub does. */
  private async checkOut(submodule: ISubmodule): Promise<boolean> {
    const {directory, gitDirectory} = submodule
    const content = await fs.promises.readdir(directory)
    const isNew = !content.length && !fs.existsSync(gitDirectory)
    if (!isNew && !content.includes('.git')) {
      return false
    }
    if (!(await this.fetchCached(submodule, isNew))) {
      const args = this.updateArgs(submodule, this.depth)
      await this.sources.direct('dependency', async () => {
        await this.git.execGit(args)
      })
    }
    return true
  }

  private updateArgs(
    {parent, path: relative}: ISubmodule,
    options: string[]
  ): string[] {
    const {filter} = this.options
    return [
      ...['-C', parent, '--literal-pathspecs', '-c', 'protocol.version=2'],
      ...['-c', 'fetch.recurseSubmodules=no', '-c', 'submodule.recurse=false'],
      ...['submodule', 'update', '--init', '--force'],
      ...options,
      ...(filter ? [`--filter=${filter}`] : []),
      ...['--', relative]
    ]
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
    if (!isNew && (await findConflictingConfig(git, directory, url))) {
      sources.fallBack(origin, 'conflicting_config')
      return false
    }

    // A depth, asked for or recommended by .gitmodules, implies a single
    // branch, but views of submodules have none.
    const branches = ['--no-recommend-shallow', '--no-single-branch']
    const update = this.updateArgs(submodule, [...this.depth, ...branches])
    let before: RepositorySnapshot | undefined
    const work = async (hit: IHit): Promise<void> => {
      if (!isNew) {
        const itsGitDirectory = await gitDirectoryOf(git, directory)
        before = before ?? (await RepositorySnapshot.take(git, itsGitDirectory))
        if (!options.clean) {
          await git.execGit([
            ...['-C', directory, 'fetch', '--no-tags'],
            ...['--no-recurse-submodules', ...this.depth, 'origin', pin]
          ])
          await sources.completeCommit(directory, pin)
        }
      }
      await git.execGit(update)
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
}

function left(error: unknown): false {
  core.info(`Left to git submodule update: ${(error as Error).message}`)
  core.debug(`${(error as Error).stack}`)
  return false
}

/**
 * Whether the path below the parent is a directory now. One behind a symbolic
 * link is not, and nothing is made there.
 */
async function makeDirectories(
  parent: string,
  relative: string
): Promise<boolean> {
  let directory = parent
  for (const segment of relative.split('/')) {
    directory = path.join(directory, segment)
    try {
      await fs.promises.mkdir(directory)
    } catch (error) {
      if ((error as {code?: string}).code !== 'EEXIST') {
        throw error
      }
      if (!(await fs.promises.lstat(directory)).isDirectory()) {
        return false
      }
    }
  }
  return true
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
 * when the name is not safe to use as a path, or when a path or a URL is given
 * twice: git has to deal with those.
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
