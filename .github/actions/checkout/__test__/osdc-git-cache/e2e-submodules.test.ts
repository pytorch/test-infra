import * as fs from 'fs'
import * as path from 'path'
import * as gitExecHelper from '../../lib/git-exec-helper'
import {checkoutState, fsck, hashFiles} from './checkout-state'
import {IProject, Repository} from './fixture-repositories'
import {run} from './fixture-tools'
import {World} from './test-harness'
import {
  comparable,
  describeOnLinux,
  expectIsolated,
  expectSameAsDirect,
  lib,
  Overrides,
  pytorch,
  reset,
  telemetry,
  withoutCache
} from './e2e-tools'

jest.setTimeout(60000)

type Links = Record<string, {url: string; oid: string}>

let world: World
let project: IProject
let root: Repository
let libPin: string
/** A commit without submodules. */
let base: string
let pulls = 1

const url = (name: string): string => `https://github.com/${name}`

function gitmodules(
  paths: string[],
  {name = lib, more = ''}: {name?: string; more?: string} = {}
): string {
  return paths
    .map(
      item =>
        `[submodule "${item}"]\n\tpath = ${item}\n\turl = ${url(name)}\n${more}`
    )
    .join('')
}

/** A published commit on `base`, with these submodules alone. */
async function pull(
  files: Parameters<Repository['commit']>[0],
  submodules: Links = {}
): Promise<string> {
  const oid = await root.commit(files, {
    ...{parent: base, ref: `refs/pull/${++pulls}/head`, submodules}
  })
  await world.publish([{repository: pytorch, oid}])
  return oid
}

/** Two commits of a new repository on GitHub. */
async function twoCommits(
  name: string,
  children: [Links, Links] = [{}, {}]
): Promise<[string, string]> {
  const repository = await world.repository(name)
  const first = await repository.commit(
    {'a.txt': `${name} 1\n`},
    {submodules: children[0]}
  )
  const second = await repository.commit(
    {'a.txt': `${name} 2\n`, 'b.txt': 'new\n'},
    {submodules: children[1]}
  )
  return [first, second]
}

const directory = (name: string): string => path.join(world.workspace, name)

/** The same failure and the same files, with and without the cache. */
async function expectSameFailure(
  overrides: Overrides,
  message: RegExp
): Promise<void> {
  const [cached, direct] = ['cached', 'direct'].map(directory)
  await expect(
    world.checkout({...overrides, repositoryPath: cached})
  ).rejects.toThrow(message)
  expectIsolated(world)
  await withoutCache(world, async () =>
    expect(
      world.checkout({...overrides, repositoryPath: direct})
    ).rejects.toThrow(message)
  )
  expect(hashFiles(cached)).toEqual(hashFiles(direct))
}

describeOnLinux('submodules', () => {
  beforeAll(async () => {
    world = await World.create()
    project = await world.project()
    root = await world.repository(pytorch)
    libPin = project.pins.find(({repository}) => repository === lib)?.oid ?? ''
    await world.publish(project.pins)
    base = await root.commit(
      {'.gitmodules': null, 'third_party/lib': null, 'third_party/outer': null},
      {parent: project.commit, ref: 'refs/pull/1/head'}
    )
  })
  beforeEach(() => {
    reset(world)
    fs.rmSync(world.workspace, {recursive: true})
    fs.mkdirSync(world.workspace)
  })
  afterAll(async () => world.close())

  it('other spellings of a URL, and paths that match as patterns', async () => {
    const oid = libPin
    const commit = await pull(
      {},
      {
        mixed: {url: 'https://github.com/Fixtures/LIB.git', oid},
        relative: {url: '../../Fixtures/lib', oid},
        'third_party/a*': {url: url(lib), oid},
        'third_party/ab': {url: `${url(lib)}.git`, oid}
      }
    )
    world.github.goOffline()
    const {files} = await expectSameAsDirect(world, {commit})
    expect(files).toHaveProperty(['third_party/a*/source.c'])
    expect(files).toHaveProperty(['third_party/ab/source.c'])
    expect(telemetry(world)).toMatchObject({
      path: {root: 'cache', dependency: 'cache'},
      fallbacks: {root: {}, dependency: {}}
    })
  })

  it('a repository that only the pull request adds', async () => {
    const [oid] = await twoCommits('fixtures/added')
    const commit = await pull(
      {},
      {
        added: {url: url('fixtures/added'), oid},
        lib: {url: url(lib), oid: libPin}
      }
    )
    await expectSameAsDirect(world, {commit})
    expect(telemetry(world).path).toEqual({root: 'cache', dependency: 'mixed'})
    expect(
      world.replicas.flatMap(replica => replica.seen('lookup', lib))
    ).toHaveLength(1)
  })

  it('what .gitmodules asks for beyond a checkout', async () => {
    const submodules = {
      kept: {url: url(lib), oid: libPin},
      none: {url: url(lib), oid: libPin}
    }
    const commit = await pull(
      {
        '.gitmodules':
          gitmodules(['kept']) +
          gitmodules(['none'], {more: '\tupdate = none\n'})
      },
      submodules
    )
    const {files} = await expectSameAsDirect(world, {commit})
    expect(files).toHaveProperty(['kept/source.c'])
    expect(files).not.toHaveProperty(['none/source.c'])
  })

  it('shallow in .gitmodules, true and false', async () => {
    const counts = {
      'shallow = true': 1,
      'shallow = Yes': 1,
      'shallow = 2': 1,
      shallow: 1,
      'shallow = false': 2,
      'shallow = OFF': 2,
      'shallow = 0': 2
    }
    const settings = Object.keys(counts)
    const modules = settings.map((more, i) =>
      gitmodules([`m${i}`], {more: `\t${more}\n`})
    )
    const commit = await pull(
      {'.gitmodules': modules.join('')},
      Object.fromEntries(
        settings.map((_, i) => [`m${i}`, {url: url(lib), oid: libPin}])
      )
    )
    world.github.goOffline()
    await expectSameAsDirect(world, {commit})
    expect(telemetry(world)).toMatchObject({
      path: {root: 'cache', dependency: 'cache'},
      fallbacks: {dependency: {}}
    })
    const found: Record<string, number> = {}
    for (const [i, setting] of settings.entries()) {
      const count = ['rev-list', '--count', 'HEAD']
      found[setting] = Number(await world.git(count, directory(`cached/m${i}`)))
    }
    expect(found).toEqual(counts)
  })

  it('a .gitmodules without a submodule', async () => {
    const commit = await pull({'.gitmodules': '# None yet.\n'})
    const spy = jest.spyOn(gitExecHelper, 'defaultExecutor')
    await world.checkout({commit})
    const listings = spy.mock.calls
      .map(([, args]) => args)
      .filter(args => args.includes('ls-files'))
    spy.mockRestore()
    expect(listings.map(args => args.slice(-2))).toEqual([
      ['--', '.gitmodules']
    ])
    expect(telemetry(world).path).toEqual({root: 'cache', dependency: 'none'})
  })

  it('a .gitmodules of more than 1 MiB', async () => {
    const padding = `# ${'x'.repeat(98)}\n`.repeat(11000)
    const commit = await pull(
      {'.gitmodules': padding + gitmodules(['a'])},
      {a: {url: url(lib), oid: libPin}}
    )
    const {files} = await expectSameAsDirect(world, {commit})
    expect(files).toHaveProperty(['a/source.c'])
  })

  it('submodule.active in the configuration', async () => {
    const active = ['--global', 'submodule.active', 'third_party/lib']
    await world.git(['config', ...active])
    try {
      const overrides = {commit: project.commit}
      const {files} = await expectSameAsDirect(world, overrides)
      expect(files).toHaveProperty(['third_party/lib/source.c'])
      expect(files).not.toHaveProperty(['third_party/outer/source.c'])
      expect(telemetry(world).path.dependency).toBe('direct')
    } finally {
      await world.git(['config', '--global', '--unset', 'submodule.active'])
    }
  })

  it('a .gitmodules that is a symbolic link', async () => {
    // git itself refuses to add one, so this makes the tree by hand.
    const git = async (args: string[], input: string): Promise<string> =>
      (await run('git', args, {cwd: root.directory, input})).trim()
    const blob = await git(['hash-object', '-w', '--stdin'], 'modules')
    const tree = await git(
      ['mktree'],
      `120000 blob ${blob}\t.gitmodules\n160000 commit ${libPin}\ta\n`
    )
    const identity = ['-c', 'user.name=x', '-c', 'user.email=x@example.com']
    const commit = await git([...identity, 'commit-tree', tree], 'link')
    await world.publish([{repository: pytorch, oid: commit}])
    await expectSameFailure({commit}, /invalid path '\.gitmodules'/)
  })

  it('a gitlink that .gitmodules does not list', async () => {
    const commit = await pull(
      {'.gitmodules': gitmodules(['a'])},
      {
        a: {url: url(lib), oid: libPin},
        b: {url: '', oid: libPin}
      }
    )
    await expectSameFailure(
      {commit},
      /No url found for submodule path '\S+' in \.gitmodules/
    )
  })

  it('files of the job where a submodule is to be', async () => {
    const commit = await pull({}, {mod: {url: url(lib), oid: libPin}})
    const old = await pull({'c.txt': ''})
    for (const name of ['cached', 'direct']) {
      const repositoryPath = directory(name)
      await world.checkout({
        ...{repositoryPath, commit: old, submodules: false}
      })
      fs.mkdirSync(path.join(repositoryPath, 'mod'))
      fs.writeFileSync(path.join(repositoryPath, 'mod/mine.txt'), 'mine\n')
    }
    await expectSameFailure({commit, clean: false}, /already exists/)
    expect(fs.readFileSync(directory('cached/mod/mine.txt'), 'utf8')).toBe(
      'mine\n'
    )
  })

  it('parents and children from different sources', async () => {
    const [inner] = await twoCommits('nest/inner')
    const [middle, otherMiddle] = await twoCommits('nest/middle', [
      {inner: {url: url('nest/inner'), oid: inner}},
      {}
    ])
    const [outer] = await twoCommits('nest/outer', [
      {middle: {url: url('nest/middle'), oid: middle}},
      {}
    ])
    await world.publish([
      {repository: 'nest/inner', oid: inner},
      {repository: 'nest/middle', oid: otherMiddle},
      {repository: 'nest/outer', oid: outer}
    ])
    const commit = await pull({}, {nest: {url: url('nest/outer'), oid: outer}})
    const {files} = await expectSameAsDirect(world, {
      ...{commit, submodulesFilter: undefined}
    })
    expect(files).toHaveProperty(['nest/middle/inner/a.txt'])
    expect(telemetry(world)).toMatchObject({
      path: {root: 'cache', dependency: 'mixed'},
      fallbacks: {root: {}, dependency: {miss: 1}}
    })
    const fromCache = (name: string): boolean =>
      world.replicas.some(replica => replica.seen('fetch', name).length)
    expect(
      ['outer', 'middle', 'inner'].map(n => fromCache(`nest/${n}`))
    ).toEqual([true, false, true])

    reset(world)
    const flat = {commit, nestedSubmodules: false}
    world.github.goOffline()
    const only = await expectSameAsDirect(world, flat)
    expect(only.files).toHaveProperty(['nest/a.txt'])
    expect(only.files).not.toHaveProperty(['nest/middle/a.txt'])
    expect(telemetry(world).lookups).toMatchObject({hit: 2, miss: 0})
  })

  it('one repository at two pins, below two parents', async () => {
    const pins = await twoCommits('two/child')
    const parents = ['left', 'right']
    const submodules: Links = {}
    for (const [i, name] of parents.entries()) {
      const child = {url: url('two/child'), oid: pins[i]}
      const [oid] = await twoCommits(`two/${name}`, [{child}, {}])
      submodules[name] = {url: url(`two/${name}`), oid}
      await world.publish([{repository: `two/${name}`, oid}])
    }
    await world.publish([{repository: 'two/child', oid: pins[0]}])
    const commit = await pull({}, submodules)
    const {repositories} = await expectSameAsDirect(world, {commit})
    expect(parents.map(name => repositories[`${name}/child`].head)).toEqual(
      pins
    )
    expect(telemetry(world)).toMatchObject({
      path: {root: 'cache', dependency: 'mixed'},
      fallbacks: {root: {}, dependency: {miss: 1}},
      lookups: {hit: 4, miss: 2}
    })
  })

  it('a populated workspace whose pins move at every level', async () => {
    const child = await twoCommits('deep/child')
    const parent = await twoCommits('deep/parent', [
      {child: {url: url('deep/child'), oid: child[0]}},
      {child: {url: url('deep/child'), oid: child[1]}}
    ])
    const other = await twoCommits('deep/other')
    await world.publish([
      ...child.map(oid => ({repository: 'deep/child', oid})),
      ...parent.map(oid => ({repository: 'deep/parent', oid})),
      ...other.map(oid => ({repository: 'deep/other', oid}))
    ])
    const commits = [0, 1].map(i => ({
      parent: {url: url('deep/parent'), oid: parent[i]},
      other: {url: url('deep/other'), oid: other[i]}
    }))
    const first = await pull({}, commits[0])
    const second = await pull({}, commits[1])

    /** Both checkouts, and in between what a job could do. */
    const work = async (repositoryPath: string): Promise<void> => {
      await world.checkout({commit: first, repositoryPath})
      const inside = path.join(repositoryPath, 'parent')
      await world.git(['checkout', '--quiet', '-b', 'mine'], inside)
      fs.appendFileSync(path.join(repositoryPath, 'other/a.txt'), 'mine\n')
      await world.checkout({commit: second, repositoryPath})
    }
    world.github.goOffline()
    await work(directory('cached'))
    expect(world.github.connections).toEqual([])
    expect(telemetry(world).path).toEqual({root: 'cache', dependency: 'cache'})
    expectIsolated(world)
    await fsck(directory('cached'))
    const state = await checkoutState(directory('cached'))
    await withoutCache(world, async () => work(directory('direct')))
    expect(comparable(state)).toEqual(
      comparable(await checkoutState(directory('direct')))
    )
    expect(state.repositories['parent']).toMatchObject({
      head: parent[1],
      refs: [`refs/heads/mine ${parent[0]}`]
    })
    expect(state.repositories['parent/child'].head).toBe(child[1])
    expect(state.repositories['other'].status).toEqual([])
  })
})
