import * as fs from 'fs'
import * as path from 'path'
import {defaultExecutor} from '../git-exec-helper'
import {IGitCommandManager} from '../git-command-manager'
import {mirrorUrl} from './config'
import {IHit} from './types'

const linkPrefix = 'ref: '
/** What git changes besides refs, logs and objects. */
const changedFiles = [
  'HEAD',
  'FETCH_HEAD',
  'index',
  'shallow',
  'config',
  'config.worktree',
  'info/sparse-checkout'
]

/**
 * Runs a git command of the client's own: not logged, not measured, and
 * without a way to a server. Resolves with its output, or with '' when it is
 * optional and fails.
 */
export async function local(
  git: IGitCommandManager,
  args: string[],
  {input, optional}: {input?: string; optional?: boolean} = {}
): Promise<string> {
  const output: Buffer[] = []
  const {exitCode} = await git.withExecutor(
    async (gitPath, allArgs, options) =>
      defaultExecutor(gitPath, allArgs, {
        ...options,
        // Also stops the reads of missing objects, in every version of git.
        env: {...options.env, GIT_ALLOW_PROTOCOL: 'none'},
        input: input === undefined ? undefined : Buffer.from(input)
      }),
    async () =>
      git.execGit(args, optional, true, {
        stdout: (data: Buffer) => output.push(data)
      })
  )
  return exitCode === 0 ? Buffer.concat(output).toString() : ''
}

/**
 * The object id of a revision in the repository at `directory`, or ''. Never
 * one of a repository around it.
 */
export async function resolve(
  git: IGitCommandManager,
  directory: string,
  revision: string
): Promise<string> {
  const args = ['rev-parse', '--verify', '--quiet', revision]
  return await ownOutput(git, directory, args)
}

export async function headOf(
  git: IGitCommandManager,
  directory: string
): Promise<string> {
  return await resolve(git, directory, 'HEAD')
}

export async function gitDirectoryOf(
  git: IGitCommandManager,
  directory: string
): Promise<string> {
  return await ownOutput(git, directory, ['rev-parse', '--absolute-git-dir'])
}

async function ownOutput(
  git: IGitCommandManager,
  directory: string,
  args: string[]
): Promise<string> {
  const own = ['-C', directory, '--git-dir=.git', ...args]
  return (await local(git, own, {optional: true})).replace(/\n$/, '')
}

/** The files in a directory; none when there is no such directory. */
async function filesIn(
  directory: string,
  recursive = false
): Promise<string[]> {
  try {
    const options = {recursive, withFileTypes: true} as const
    const entries = await fs.promises.readdir(directory, options)
    return entries
      .filter(entry => !entry.isDirectory())
      .map(entry => path.join(entry.parentPath, entry.name))
  } catch (error) {
    if ((error as {code?: string}).code === 'ENOENT') {
      return []
    }
    throw error
  }
}

/** Removes the locks and the unfinished packs that a failed git left. */
export async function removeLeftovers(gitDirectory: string): Promise<void> {
  const files = [
    ...(await filesIn(gitDirectory)),
    ...(await filesIn(path.join(gitDirectory, 'info'))),
    ...(await filesIn(path.join(gitDirectory, 'objects', 'pack'))),
    ...(await filesIn(path.join(gitDirectory, 'refs'), true))
  ]
  for (const file of files) {
    if (/\.lock$|\/pack\/tmp_[^/]*$/.test(file)) {
      await fs.promises.unlink(file)
    }
  }
}

/** Puts a repository's own URL in FETCH_HEAD, where git writes the one it used. */
export async function hideMirror(
  gitDirectory: string,
  hit: IHit,
  url: string
): Promise<void> {
  const shown = (name: string): string => name.replace(/(?:\.git)?\/*$/, '')
  const file = path.join(gitDirectory, 'FETCH_HEAD')
  const content = await readOptional(file)
  if (content) {
    const text = content.toString().split(shown(mirrorUrl(hit)))
    await fs.promises.writeFile(file, text.join(shown(url)))
  }
}

async function readOptional(file: string): Promise<Buffer | undefined> {
  try {
    return await fs.promises.readFile(file)
  } catch (error) {
    if ((error as {code?: string}).code === 'ENOENT') {
      return undefined
    }
    throw error
  }
}

/** How a repository was, to put it back after a failed fetch or checkout. */
export class RepositorySnapshot {
  private constructor(
    private readonly git: IGitCommandManager,
    private readonly gitDirectory: string,
    /** By name: an object id, or `ref: ` and the target of a symbolic ref. */
    private readonly refs: Map<string, string>,
    private readonly files: Map<string, Buffer | undefined>,
    /** Sizes, for git only ever appends to a log. */
    private readonly logs: Map<string, number>,
    private readonly packs: Set<string>
  ) {}

  static async take(
    git: IGitCommandManager,
    gitDirectory: string
  ): Promise<RepositorySnapshot> {
    const files = new Map<string, Buffer | undefined>()
    for (const name of changedFiles) {
      const file = path.join(gitDirectory, name)
      files.set(file, await readOptional(file))
    }
    const logs = new Map<string, number>()
    for (const log of await filesIn(path.join(gitDirectory, 'logs'), true)) {
      logs.set(log, (await fs.promises.stat(log)).size)
    }
    return new RepositorySnapshot(
      git,
      gitDirectory,
      await listRefs(git, gitDirectory),
      files,
      logs,
      new Set(await filesIn(path.join(gitDirectory, 'objects', 'pack')))
    )
  }

  async restore(): Promise<void> {
    const {gitDirectory} = this
    await removeLeftovers(gitDirectory)
    await this.restoreRefs()
    for (const [file, content] of this.files) {
      if (!content) {
        await fs.promises.rm(file, {force: true})
      } else if (!(await readOptional(file))?.equals(content)) {
        // git trusts an index by its date, so one that is right keeps it.
        await fs.promises.writeFile(file, content)
      }
    }
    for (const log of await filesIn(path.join(gitDirectory, 'logs'), true)) {
      const size = this.logs.get(log)
      if (size === undefined) {
        await fs.promises.unlink(log)
      } else if ((await fs.promises.stat(log)).size > size) {
        await fs.promises.truncate(log, size)
      }
    }
    for (const file of await filesIn(
      path.join(gitDirectory, 'objects', 'pack')
    )) {
      if (!this.packs.has(file)) {
        await fs.promises.unlink(file)
      }
    }
  }

  private async restoreRefs(): Promise<void> {
    const {git, gitDirectory, refs} = this
    const now = await listRefs(git, gitDirectory)
    const added = [...now.keys()].filter(name => !refs.has(name))
    const lost = [...refs].filter(([name, target]) => now.get(name) !== target)
    const isLink = ([, target]: [string, string]): boolean =>
      target.startsWith(linkPrefix)
    // A ref can only come back once none is left whose name contains its own.
    for (const commands of [
      added.map(name => `delete ${name}\n`),
      lost
        .filter(ref => !isLink(ref))
        .map(([name, oid]) => `update ${name} ${oid}\n`)
    ]) {
      const args = ['--git-dir', gitDirectory, 'update-ref', '--no-deref']
      await local(git, [...args, '--stdin'], {input: commands.join('')})
    }
    for (const [name, target] of lost.filter(isLink)) {
      const args = ['symbolic-ref', name, target.slice(linkPrefix.length)]
      await local(git, ['--git-dir', gitDirectory, ...args])
    }
  }
}

async function listRefs(
  git: IGitCommandManager,
  gitDirectory: string
): Promise<Map<string, string>> {
  const format = '--format=%(refname) %(objectname) %(symref)'
  const args = ['--git-dir', gitDirectory, 'for-each-ref', format]
  const lines = (await local(git, args)).split('\n').slice(0, -1)
  return new Map(
    lines.map((line): [string, string] => {
      const [name, oid, target] = line.split(' ')
      return [name, target ? `${linkPrefix}${target}` : oid]
    })
  )
}
