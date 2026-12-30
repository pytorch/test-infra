import * as fs from 'fs'
import * as path from 'path'
import {normalizeName} from '../../lib/osdc-git-cache/types'
import {lines, run} from './fixture-tools'

const firstCommitTime = 1700000000

export interface IPin {
  repository: string
  oid: string
}

interface ICommitOptions {
  /** The ref that moves to the commit; `refs/heads/main` when absent. */
  ref?: string
  /** The tip of the ref when absent. */
  parent?: string
  /**
   * Path to gitlink. Unless `files` has a `.gitmodules`, one that lists
   * exactly these is written; the name of a submodule is its path.
   */
  submodules?: Record<string, {url: string; oid: string}>
}

/** A repository on GitHub. The same calls give the same object ids. */
export class Repository {
  readonly name: string
  readonly directory: string
  private commits = 0

  constructor(name: string, directory: string) {
    this.name = name
    this.directory = directory
  }

  /** Commits changes: a file's content, [mode, content], or null to delete it. */
  async commit(
    files: Record<string, string | [string, string] | null>,
    {ref = 'refs/heads/main', parent, submodules = {}}: ICommitOptions = {}
  ): Promise<string> {
    const links = Object.entries(submodules)
    const changes = {...files}
    if (links.length && !('.gitmodules' in changes)) {
      changes['.gitmodules'] = links
        .map(
          ([name, {url}]) =>
            `[submodule "${name}"]\n\tpath = ${name}\n\turl = ${url}\n`
        )
        .join('')
    }
    const from = parent ?? (await this.refs()).get(ref)
    const time = firstCommitTime + this.commits++
    const data = (content: string): string =>
      `data ${Buffer.byteLength(content)}\n${content}\n`
    return await this.import(
      `commit ${ref}\nmark :1\ncommitter Fixture <fixture@example.com> ${time} +0000\n`,
      data(`commit ${this.commits}`),
      from ? `from ${from}\n` : '',
      ...Object.entries(changes).map(([name, change]) => {
        if (change === null) {
          return `D ${JSON.stringify(name)}\n`
        }
        const [mode, content] =
          typeof change === 'string' ? ['100644', change] : change
        return `M ${mode} inline ${JSON.stringify(name)}\n${data(content)}`
      }),
      ...links.map(
        ([name, {oid}]) => `M 160000 ${oid} ${JSON.stringify(name)}\n`
      )
    )
  }

  /** An annotated tag. Returns the id of the tag object. */
  async tag(name: string, oid: string): Promise<string> {
    return await this.import(
      `tag ${name}\nmark :1\nfrom ${oid}\n`,
      `tagger Fixture <fixture@example.com> ${firstCommitTime} +0000\n`,
      `data ${name.length}\n${name}\n`
    )
  }

  async setRef(ref: string, oid: string): Promise<void> {
    await run('git', ['update-ref', ref, oid], {cwd: this.directory})
  }

  async deleteRef(ref: string): Promise<void> {
    await run('git', ['update-ref', '-d', ref], {cwd: this.directory})
  }

  async refs(): Promise<Map<string, string>> {
    const output = await run('git', ['for-each-ref'], {cwd: this.directory})
    return new Map(
      lines(output).map((line): [string, string] => {
        const [oid, , ref] = line.split(/\s/)
        return [ref, oid]
      })
    )
  }

  private async import(...commands: string[]): Promise<string> {
    const output = await run('git', ['fast-import', '--quiet', '--force'], {
      cwd: this.directory,
      input: `${commands.join('')}get-mark :1\n`
    })
    return output.trim()
  }
}

/** Where a repository lies in the directory of a server. */
export function repositoryPath(directory: string, name: string): string {
  return path.join(directory, `${normalizeName(name)}.git`)
}

export async function openRepository(
  name: string,
  directory: string
): Promise<Repository> {
  if (!fs.existsSync(directory)) {
    await run('git', [
      ...['init', '--quiet', '--bare', '--template='],
      ...['--initial-branch=main', directory]
    ])
  }
  return new Repository(name, directory)
}

export interface IProject {
  /** The commit of a pull request, one commit after an old `main`. */
  commit: string
  /** `main` now. It is not an ancestor of `commit`. */
  main: string
  /** `commit`, and all submodule commits it reaches. */
  pins: IPin[]
}

/**
 * pytorch/pytorch with submodules three levels deep: third_party/lib and
 * third_party/outer, then middle and inner within the latter.
 */
export async function makeProject(directory: string): Promise<IProject> {
  const open = async (name: string): Promise<Repository> =>
    openRepository(name, repositoryPath(directory, name))
  const pins: IPin[] = []
  const dependency = async (
    repository: string,
    submodules: ICommitOptions['submodules'] = {}
  ): Promise<{url: string; oid: string}> => {
    const upstream = await open(repository)
    await upstream.commit({'old.txt': `${repository}\n`})
    const oid = await upstream.commit(
      {'source.c': `int ${path.basename(repository)};\n`},
      {submodules}
    )
    await upstream.tag('v1', oid)
    await upstream.commit({'later.txt': 'not pinned\n'})
    pins.push({repository, oid})
    return {url: `https://github.com/${repository}`, oid}
  }
  const inner = await dependency('fixtures/inner')
  const middle = await dependency('fixtures/middle', {inner})
  const outer = await dependency('fixtures/outer', {middle})
  const lib = await dependency('fixtures/lib')
  lib.url += '.git'

  const root = await open('pytorch/pytorch')
  await root.commit({'README.md': 'first\n', 'torch/a.py': 'a = 1\n'})
  const base = await root.commit(
    {'run.sh': ['100755', '#!/bin/sh\n'], link: ['120000', 'README.md']},
    {submodules: {'third_party/lib': lib, 'third_party/outer': outer}}
  )
  await root.tag('v1.0', base)
  const commit = await root.commit(
    {'torch/a.py': 'a = 2\n', 'torch/deep/b.py': 'b = 1\n'},
    {ref: 'refs/pull/1/head', parent: base}
  )
  const main = await root.commit({'README.md': 'second\n'})
  pins.push({repository: root.name, oid: commit})
  return {commit, main, pins}
}
