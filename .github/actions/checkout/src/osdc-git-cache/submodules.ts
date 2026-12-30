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
/** What git reads as a boolean, but for its rarer spellings. */
const truePattern = /^(?:true|yes|on|-?[1-9]\d{0,8})$/i
const falsePattern = /^(?:false|no|off|0)$/i

interface ISubmodule {
  parent: string
  /** Relative to the parent, as git knows it. */
  path: string
  directory: string
  /** Where git puts the git directory of a new clone. */
  gitDirectory: string
  pin: string
  url: string
  /** Whether .gitmodules wants a new clone to have no history. */
  isShallow: boolean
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
    const modules = parseModules(text)
    if (!modules.size) {
      return []
    }
    const pattern = String.raw`^submodule\..*\.(url|update)$`
    const settings = new Map(
      readEntries(await read(['config', '-z', '--get-regexp', pattern], true))
    )
    const clones = path.join(await gitDirectoryOf(this.git, parent), 'modules')
    const links = await read([
      ...['--literal-pathspecs', 'ls-files', '-s', '-z', '--'],
      ...modules.keys()
    ])
    return [
      ...links.matchAll(/(?<=^|\0)160000 ([0-9a-f]{40}) 0\t([^\0]*)\0/g)
    ].map(([, pin, name]) => {
      const {section, isShallow = false} = modules.get(name) ?? {}
      const url = settings.get(`submodule.${section}.url`)
      const strategy = settings.get(`submodule.${section}.update`)
      return section && url && (strategy ?? 'checkout') === 'checkout'
        ? {
            ...{parent, path: name, pin, url, isShallow},
            directory: path.join(parent, name),
            gitDirectory: path.join(clones, section)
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
    return !this.options.recursive || (await this.walk(submodule.directory))
  }

  /**
   * Whether the submodule was at its pin, and has its index and files as there
   * now, with nothing but what is here.
   */
  private async reset({
    directory,
    path: name,
    pin
  }: ISubmodule): Promise<boolean> {
    if ((await headOf(this.git, directory)) !== pin) {
      return false
    }
    try {
      const checkout = ['checkout', '--quiet', '--force', pin]
      await local(this.git, ['-C', directory, ...checkout])
      return true
    } catch (error) {
      core.info(`${name} is not all here: ${(error as Error).message}`)
      return false
    }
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
        this.updateOne(submodule, depthOptions(this.options.depth))
      )
    }
    return true
  }

  private async updateOne(
    {parent, path: relative}: ISubmodule,
    options: string[]
  ): Promise<void> {
    const {filter} = this.options
    await this.git.execGit([
      ...['-C', parent, '--literal-pathspecs', '-c', 'protocol.version=2'],
      ...['-c', 'fetch.recurseSubmodules=no', '-c', 'submodule.recurse=false'],
      ...['submodule', 'update', '--init', '--force'],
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
    if (!isNew && (await findConflictingConfig(git, directory, url))) {
      sources.fallBack(origin, 'conflicting_config')
      return false
    }

    const isShallow = isNew && submodule.isShallow
    const depth = depthOptions(options.depth || (isShallow ? 1 : 0))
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
      await this.updateOne(submodule, [...depth, ...branches])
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

function depthOptions(depth: number): string[] {
  return depth > 0 ? [`--depth=${depth}`] : []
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

/** The keys and values that `git config -z` prints. A key alone is true. */
function readEntries(output: string): [string, string][] {
  return output
    .split('\0')
    .slice(0, -1)
    .map(entry => {
      const [key, ...value] = entry.split('\n')
      return [key, value.length ? value.join('\n') : 'true']
    })
}

interface IModule {
  /** The submodule's name, or '' when git has to deal with it. */
  section: string
  isShallow: boolean
}

/**
 * The submodules by their paths, from the text of `.gitmodules`. git has to
 * deal with one whose name is not safe to use as a path, that has two paths or
 * URLs, or that is shallow in a way not understood here.
 */
function parseModules(output: string): Map<string, IModule> {
  const names = new Map<string, string>()
  const seen = new Set<string>()
  const odd = new Set<string>()
  const shallow = new Set<string>()
  for (const [key, value] of readEntries(output)) {
    const [, name, variable] = /^submodule\.([^]+)\.(\w+)$/.exec(key) ?? []
    if (!name) {
      continue
    }
    if (
      (seen.has(key) && ['path', 'url', 'shallow'].includes(variable)) ||
      name.split('/').includes('..') ||
      path.isAbsolute(name)
    ) {
      odd.add(name)
    }
    seen.add(key)
    if (variable === 'path') {
      names.set(value, names.has(value) ? '' : name)
    } else if (variable === 'shallow' && truePattern.test(value)) {
      shallow.add(name)
    } else if (variable === 'shallow' && !falsePattern.test(value)) {
      odd.add(name)
    }
  }
  return new Map(
    [...names].map(([key, name]): [string, IModule] => [
      key,
      {section: odd.has(name) ? '' : name, isShallow: shallow.has(name)}
    ])
  )
}
