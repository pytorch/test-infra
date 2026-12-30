import * as crypto from 'crypto'
import * as fs from 'fs'
import * as path from 'path'
import {lines, run} from './fixture-tools'

/** What a checkout left on disk. Equal for equal checkouts, in any directory. */
export interface IRepositoryState {
  head: string
  refs: string[]
  shallow: string[]
  sparse: string
  config: string[]
  status: string[]
}

export interface ICheckoutState {
  /** By path; `.` is the root repository. */
  repositories: Record<string, IRepositoryState>
  /** Mode and hash of every file and link, those of submodules included. */
  files: Record<string, string>
}

/** Fails unless every repository of the checkout is sound. */
export async function fsck(directory: string): Promise<void> {
  for (const name of await submodulePaths(directory)) {
    await inspect(path.join(directory, name), [
      ...['fsck', '--full', '--no-dangling']
    ])
  }
}

export async function checkoutState(
  directory: string
): Promise<ICheckoutState> {
  const repositories: Record<string, IRepositoryState> = {}
  for (const name of await submodulePaths(directory)) {
    repositories[name] = await repositoryState(directory, name)
  }
  return {repositories, files: hashFiles(directory)}
}

/** Reads a repository without any chance of a lazy fetch from the servers. */
async function inspect(cwd: string, args: string[]): Promise<string> {
  const offline = ['-c', 'http.proxy=http://127.0.0.1:1']
  return await run('git', [...offline, ...args], {cwd})
}

/** `.`, then every checked out submodule, parents first. */
async function submodulePaths(directory: string): Promise<string[]> {
  const output = await inspect(directory, [
    ...['submodule', '--quiet', 'foreach', '--recursive'],
    'echo "$displaypath"'
  ])
  return ['.', ...lines(output)]
}

async function repositoryState(
  directory: string,
  name: string
): Promise<IRepositoryState> {
  const cwd = path.join(directory, name)
  const read = async (...args: string[]): Promise<string[]> =>
    lines(await inspect(cwd, args))
  const [gitDirectory] = await read('rev-parse', '--absolute-git-dir')
  const readOptional = (file: string): string => {
    const full = path.join(gitDirectory, file)
    return fs.existsSync(full) ? fs.readFileSync(full, 'utf8') : ''
  }
  return {
    head: readOptional('HEAD').trim(),
    refs: await read('for-each-ref', '--format=%(refname) %(objectname)'),
    shallow: lines(readOptional('shallow')).sort(),
    sparse: readOptional('info/sparse-checkout'),
    config: (await read('config', '--local', '--no-includes', '--list'))
      .map(line =>
        line
          .split(directory)
          .join('<directory>')
          .replace(/\/github\/workspace(\/[^/]+)?(?=\/\.git)/, '<container>')
          .replace(/\/[^=]*(git-credentials-)[0-9a-f-]+/, '<temp>/$1')
      )
      .sort(),
    status: await read('status', '--porcelain', '--ignored')
  }
}

export function hashFiles(
  directory: string,
  prefix = ''
): Record<string, string> {
  const result: Record<string, string> = {}
  for (const name of fs.readdirSync(path.join(directory, prefix)).sort()) {
    const file = path.join(prefix, name)
    const full = path.join(directory, file)
    const stat = fs.lstatSync(full)
    if (name === '.git') {
      continue
    }
    if (stat.isDirectory()) {
      Object.assign(result, hashFiles(directory, file))
      continue
    }
    const content = stat.isSymbolicLink()
      ? fs.readlinkSync(full)
      : fs.readFileSync(full)
    const hash = crypto.createHash('sha256').update(content).digest('hex')
    result[file] = `${stat.mode.toString(8)} ${hash}`
  }
  return result
}
