import * as fs from 'fs'
import * as path from 'path'
import {checkoutState, fsck} from './checkout-state'
import {
  askedReplicas,
  comparable,
  describeOnLinux,
  directState,
  expectIsolated,
  expectSameAsDirect,
  filesUnder,
  lib,
  pytorch,
  telemetry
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
      shallow: {url: `${libUrl}\n\tshallow = true`, oid},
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
        dependency: 'mixed'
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
