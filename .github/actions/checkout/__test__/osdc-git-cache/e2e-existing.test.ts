import * as fs from 'fs'
import * as path from 'path'
import {RepositorySnapshot} from '../../lib/osdc-git-cache/snapshot'
import {checkoutState, fsck, ICheckoutState} from './checkout-state'
import {
  afterCheckout,
  askedReplicas,
  comparable,
  describeOnLinux,
  directState,
  expectIsolated,
  expectSameAsDirect,
  filesUnder,
  lib,
  pytorch,
  telemetry,
  withoutCache
} from './e2e-tools'
import {IProject} from './fixture-repositories'
import {World} from './test-harness'

jest.setTimeout(60000)

const libUrl = `https://github.com/${lib}`

let world: World
let project: IProject

function pinOf(repository: string): string {
  const pin = project.pins.find(known => known.repository === repository)
  return pin?.oid ?? ''
}

/** Removes the packs that hold an object, as if git had never read it. */
async function forget(directory: string, revision: string): Promise<void> {
  const oid = (await world.git(['rev-parse', revision], directory)).trim()
  const own = await world.git(['rev-parse', '--absolute-git-dir'], directory)
  const files = filesUnder(path.join(own.trim(), 'objects/pack'))
  for (const index of files.filter(file => file.endsWith('.idx'))) {
    const held = await world.git(['verify-pack', '-v', index], directory)
    if (held.includes(oid)) {
      const pack = index.replace(/idx$/, '')
      for (const file of files.filter(name => name.startsWith(pack))) {
        fs.rmSync(file)
      }
    }
  }
}

async function newWorld(): Promise<void> {
  world = await World.create()
  project = await world.project()
}

describeOnLinux('a checkout that the cache can serve in part', () => {
  beforeEach(newWorld)
  afterEach(async () => world.close())

  it('takes submodules from the cache after a miss of the root', async () => {
    await world.publish(project.pins.slice(0, -1))
    await expectSameAsDirect(world, {commit: project.commit})
    expect(telemetry(world)).toMatchObject({
      path: {root: 'direct', dependency: 'cache'},
      fallbacks: {root: {miss: 1}, dependency: {}}
    })
  })

  it('looks each pin of one repository up by itself', async () => {
    const upstream = await world.repository(lib)
    const known = {url: libUrl, oid: await upstream.commit({a: '1'})}
    await world.publish([{repository: lib, oid: known.oid}])
    const unknown = {url: libUrl, oid: await upstream.commit({a: '2'})}
    const root = await world.repository(pytorch)
    const commit = await root.commit(
      {},
      {ref: 'refs/pull/3/head', submodules: {x: unknown, y: known}}
    )
    await world.publish([{repository: pytorch, oid: commit}])
    await expectSameAsDirect(world, {commit})
    expect(telemetry(world)).toMatchObject({
      path: {root: 'cache', dependency: 'mixed'},
      fallbacks: {root: {}, dependency: {miss: 1}}
    })
  })

  it('leaves to git what is more than the checkout of a pin', async () => {
    const root = await world.repository(pytorch)
    const stranger = await world.repository('fixtures/stranger')
    const oid = pinOf(lib)
    const submodules = {
      lib: {url: libUrl, oid},
      none: {url: `${libUrl}\n\tupdate = none`, oid},
      relative: {url: '../../fixtures/lib.git', oid},
      stranger: {
        url: 'https://github.com/fixtures/stranger',
        oid: await stranger.commit({a: '1'})
      }
    }
    const commit = await root.commit({}, {ref: 'refs/pull/3/head', submodules})
    await world.publish([...project.pins, {repository: pytorch, oid: commit}])
    await expectSameAsDirect(world, {commit, submodulesFilter: undefined})
    expect(telemetry(world)).toMatchObject({
      path: {root: 'cache', dependency: 'mixed'},
      fallbacks: {root: {}, dependency: {unsupported: 1}},
      lookups: {hit: 3}
    })
  })
})

describeOnLinux('a second call of the action', () => {
  beforeEach(async () => {
    await newWorld()
    await world.publish(project.pins)
    world.github.goOffline()
  })
  afterEach(async () => world.close())

  /** The arguments of the `git submodule update` commands of the last call. */
  const updates = (): string[] =>
    world.log.match(/(?<=^\[command\].* submodule update ).*$/gm) ?? []

  it('puts a submodule at its pin back before it reads what is in it', async () => {
    const {commit} = project
    const work = async (name: string): Promise<ICheckoutState> => {
      const repositoryPath = path.join(world.workspace, name)
      await world.checkout({commit, repositoryPath})
      const outer = path.join(repositoryPath, 'third_party/outer')
      await world.git(['checkout', '--quiet', '-b', 'mine'], outer)
      fs.appendFileSync(
        path.join(outer, '.gitmodules'),
        `[submodule "foreign"]\n\tpath = foreign\n\turl = ${libUrl}\n`
      )
      const link = ['--cacheinfo', `160000,${pinOf(lib)},foreign`]
      await world.git(['update-index', '--add', ...link], outer)
      await world.git(['add', '.gitmodules'], outer)
      await world.checkout({commit, repositoryPath})
      return comparable(await checkoutState(repositoryPath))
    }
    const state = await work('cached')
    expect(updates()).toEqual([])
    expect(world.github.connections).toEqual([])
    expect(telemetry(world)).toMatchObject({
      path: {root: 'none', dependency: 'none'},
      lookups: {hit: 1}
    })
    expect(state.repositories).not.toHaveProperty(['third_party/outer/foreign'])
    await withoutCache(world, async () =>
      expect(state).toEqual(await work('direct'))
    )
  })

  it.each([true, false])(
    'takes what a submodule at its pin lacks from the cache, clean: %s',
    async clean => {
      const {commit} = project
      await world.checkout({commit, clean})
      const state = await checkoutState(world.workspace)
      const directory = path.join(world.workspace, 'third_party/lib')
      await forget(directory, 'HEAD:source.c')
      fs.rmSync(path.join(directory, 'source.c'))
      await world.checkout({commit, clean})
      expect(updates()).toEqual([
        expect.stringMatching(/-- third_party\/lib \(through the .* cache\)$/)
      ])
      expect(world.github.connections).toEqual([])
      expect(telemetry(world).path.dependency).toBe('cache')
      expect(await checkoutState(world.workspace)).toEqual(state)
      await fsck(world.workspace)
    }
  )

  it('writes only into the workspace, wherever a submodule says it is', async () => {
    const {commit} = project
    await world.checkout({commit})
    const state = await checkoutState(world.workspace)
    const outside = path.join(world.root, 'outside')
    fs.mkdirSync(outside)
    fs.writeFileSync(path.join(outside, 'source.c'), 'not ours\n')
    const directory = path.join(world.workspace, 'third_party/lib')
    fs.writeFileSync(path.join(directory, 'source.c'), 'changed\n')
    await world.git(['config', 'core.worktree', outside], directory)
    await world.checkout({commit})
    expect(fs.readdirSync(outside)).toEqual(['source.c'])
    const file = path.join(outside, 'source.c')
    expect(fs.readFileSync(file, 'utf8')).toBe('not ours\n')
    expect(await checkoutState(world.workspace)).toEqual(state)
  })

  it('leaves to git a submodule that does not stay at its pin', async () => {
    const {commit} = project
    world.github.goOnline()
    await world.checkout({commit})
    const modules = path.join(world.workspace, '.git/modules/third_party')
    const once = path.join(world.root, 'moved')
    afterCheckout(
      path.join(modules, 'lib'),
      `[ -e '${once}' ] || { touch '${once}'; git update-ref --no-deref HEAD HEAD~1; }`
    )
    await world.checkout({commit})
    expect(fs.existsSync(once)).toBe(true)
    expect(updates()).toEqual([expect.stringContaining('--recursive')])
    const directory = path.join(world.workspace, 'third_party/lib')
    const head = await world.git(['rev-parse', 'HEAD'], directory)
    expect(head.trim()).toBe(pinOf(lib))
  })

  it('reads no file that a sparse checkout leaves out', async () => {
    const root = await world.repository(pytorch)
    const ref = 'refs/pull/3/head'
    const [first, second] = [
      await root.commit({'torch/deep/b.py': 'b1', 'other/a': 'a1'}, {ref}),
      await root.commit({'torch/deep/b.py': 'b2', 'other/a': 'a2'}, {ref})
    ]
    await world.publish([
      {repository: pytorch, oid: first},
      {repository: pytorch, oid: second}
    ])
    const settings = {
      ...{clean: false, filter: undefined, submodules: false},
      sparseCheckout: ['torch/deep']
    }
    await world.checkout({...settings, commit: first})
    await world.checkout({...settings, commit: second})
    const file = path.join(world.workspace, 'torch/deep/b.py')
    expect(fs.readFileSync(file, 'utf8')).toBe('b2')
    const list = ['rev-list', '--no-walk', '--objects', '--missing=print']
    const objects = await world.git([...list, second])
    const left = await world.git(['rev-parse', `${second}:other/a`])
    expect(objects).toContain(`?${left}`)
  })

  it('makes nothing behind a symbolic link that git would not', async () => {
    const {commit} = project
    world.github.goOnline()
    const work = async (name: string): Promise<string[]> => {
      const outside = path.join(world.root, `outside-${name}`)
      fs.mkdirSync(outside)
      const repositoryPath = path.join(world.workspace, name)
      await world.checkout({commit, repositoryPath, submodules: false})
      afterCheckout(
        path.join(repositoryPath, '.git'),
        `rm -r third_party && ln -s '${outside}' third_party`
      )
      try {
        await world.checkout({commit, repositoryPath})
      } catch (error) {
        // Newer git refuses to go on; older git follows the link.
        expect(String(error)).toContain('symbolic link')
      }
      return fs.readdirSync(outside)
    }
    const made = await work('cached')
    await withoutCache(world, async () =>
      expect(made).toEqual(await work('direct'))
    )
  })
})

describeOnLinux('a checkout into a populated repository', () => {
  let next: string

  beforeEach(async () => {
    await newWorld()
    await world.publish(project.pins)
    const upstream = await world.repository(lib)
    const oid = await upstream.commit({'source.c': 'int newer;\n'})
    const root = await world.repository(pytorch)
    await root.commit({'README.md': 'third\n'})
    next = await root.commit(
      {'torch/a.py': 'a = 3\n', 'torch/c.py': 'c = 1\n', 'run.sh': null},
      {
        parent: project.commit,
        ref: 'refs/pull/2/head',
        submodules: {
          'third_party/lib': {url: `${libUrl}.git`, oid},
          'third_party/outer': {
            url: 'https://github.com/fixtures/outer',
            oid: pinOf('fixtures/outer')
          }
        }
      }
    )
    await world.publish([
      {repository: lib, oid},
      {repository: pytorch, oid: next}
    ])
    world.github.goOffline()
    await world.checkout({commit: project.commit, clean: false})
    fs.writeFileSync(path.join(world.workspace, 'mine.txt'), 'untracked\n')
    fs.appendFileSync(path.join(world.workspace, 'torch/a.py'), '# mine\n')
  })
  afterEach(async () => world.close())

  it.each([true, false])(
    'moves it and its submodules, clean: %s',
    async clean => {
      await world.checkout({commit: next, clean})
      expect(world.github.connections).toEqual([])
      expect(telemetry(world).path).toEqual({
        root: 'cache',
        dependency: 'cache'
      })
      await fsck(world.workspace)
      expectIsolated(world)
      const mine = path.join(world.workspace, 'mine.txt')
      expect(fs.existsSync(mine)).toBe(!clean)
      fs.rmSync(mine, {force: true})
      expect(comparable(await checkoutState(world.workspace))).toEqual(
        comparable(await directState(world, {commit: next}))
      )
    }
  )

  it.each([0, 1])(
    'changes nothing with clean: false when both sources fail after %i transfers',
    async after => {
      // Credentials come and go in the configuration, whatever the source.
      const kept = (): string[][] =>
        filesUnder(world.workspace)
          .filter(file => !/\/\.git\/(objects|index$|.*config$)/.test(file))
          .map(file => [file, fs.readFileSync(file, 'latin1')])
      const files = kept()
      const {status} = (await checkoutState(world.workspace)).repositories['.']
      for (const replica of world.replicas) {
        replica.fail({operation: 'fetch', after, cutAt: 200})
      }
      await expect(
        world.checkout({commit: next, clean: false})
      ).rejects.toThrow('exit code 128')
      expect(telemetry(world)).toMatchObject({
        outcome: 'failure',
        fallbacks: {root: {git_error: 1}}
      })
      expect(kept()).toEqual(files)
      const {repositories} = await checkoutState(world.workspace)
      expect(repositories['.'].status).toEqual(status)
      await fsck(world.workspace)
      expectIsolated(world)
    }
  )

  it.each([pytorch, lib])(
    'ends when a failed attempt at %s cannot be undone',
    async repository => {
      for (const replica of world.replicas) {
        replica.fail({operation: 'fetch', repository, cutAt: 60})
      }
      world.github.goOnline()
      const spy = jest
        .spyOn(RepositorySnapshot.prototype, 'restore')
        .mockRejectedValue(new Error('the disk is full'))
      try {
        await expect(world.checkout({commit: next})).rejects.toThrow(
          /^Undoing a failed attempt to get .* failed, .*: the disk is full$/m
        )
      } finally {
        spy.mockRestore()
      }
      expect(world.github.requests).toEqual([])
      expect(telemetry(world).outcome).toBe('failure')
    }
  )

  it('puts the index of a submodule back', async () => {
    const directory = path.join(world.workspace, 'third_party/lib')
    const index = async (): Promise<string> =>
      world.git(['ls-files', '--stage'], directory)
    const before = await index()
    // Only commands that go to the cache have the variable.
    afterCheckout(
      path.join(world.workspace, '.git/modules/third_party/lib'),
      'test -z "$GIT_CONFIG_NOSYSTEM"'
    )
    await expect(world.checkout({commit: next})).rejects.toThrow('exit code')
    expect(telemetry(world).fallbacks.dependency).toEqual({git_error: 1})
    expect(await index()).toBe(before)
    await fsck(directory)
  })
})

describeOnLinux('a checkout without the mount', () => {
  beforeEach(newWorld)
  afterEach(async () => world.close())

  it('runs the git commands of today', async () => {
    const {commit} = project
    world.unmount()
    await world.checkout({commit, persistCredentials: false})
    const commands = [...world.log.matchAll(/^\[command\]\S*\/git (.*)$/gm)]
      .map(([, args]) => args)
      .filter(args => !/^(config|submodule foreach|version)/.test(args))
    expect(commands).toEqual([
      `init ${world.workspace}`,
      'remote add origin https://github.com/pytorch/pytorch',
      `-c protocol.version=2 fetch --no-tags --prune --no-recurse-submodules --filter=tree:0 origin ${commit} +refs/heads/main:refs/remotes/origin/main`,
      `rev-parse --verify --quiet ${commit}^{object}`,
      'sparse-checkout disable',
      `checkout --progress --force ${commit}`,
      'submodule sync --recursive',
      '-c protocol.version=2 submodule update --init --force --recursive --filter=tree:0',
      'log -1 --format=%H'
    ])
    expect(askedReplicas(world)).toEqual([])
  })
})
