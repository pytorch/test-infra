import * as fs from 'fs'
import * as path from 'path'
import {performance} from 'perf_hooks'
import {checkoutState, fsck} from './checkout-state'
import {
  askedReplicas,
  comparable,
  describeOnLinux,
  directState,
  expectIsolated,
  expectSameAsDirect,
  Overrides,
  pytorch,
  telemetry
} from './e2e-tools'
import {IProject} from './fixture-repositories'
import {World} from './test-harness'

jest.setTimeout(60000)

const fromCache = {root: 'cache', dependency: 'cache'}

let world: World
let project: IProject

async function newWorld(): Promise<void> {
  world = await World.create()
  project = await world.project()
}
describeOnLinux('a checkout that the cache can serve', () => {
  beforeEach(async () => {
    await newWorld()
    await world.publish(project.pins)
  })
  afterEach(async () => world.close())

  it('needs no GitHub, and leaves what a direct one does', async () => {
    const {commit} = project
    world.github.goOffline()
    await world.checkout({commit})
    expect(world.github.connections).toEqual([])
    expect(world.outputs).toEqual({commit})
    expect(telemetry(world)).toMatchObject({
      outcome: 'success',
      path: fromCache,
      fallbacks: {root: {}, dependency: {}},
      lookups: {hit: 5, failed: 0}
    })
    const fetched = path.join(world.workspace, '.git', 'FETCH_HEAD')
    expect(fs.readFileSync(fetched, 'utf8')).toContain(
      `'${commit}' of https://github.com/pytorch/pytorch\n`
    )
    await fsck(world.workspace)
    expectIsolated(world)
    const state = await checkoutState(world.workspace)
    expect(state.files).toHaveProperty([
      'third_party/outer/middle/inner/source.c'
    ])
    expect(comparable(state)).toEqual(
      comparable(await directState(world, {commit}))
    )
  })

  it.each<[string, Overrides]>([
    ['full', {filter: undefined, submodulesFilter: undefined}],
    ['blobless', {filter: 'blob:none', submodulesFilter: 'blob:none'}],
    ['of a branch', {ref: 'refs/heads/topic', persistCredentials: false}]
  ])('is the same as a direct one: %s', async (_, overrides) => {
    world.github.goOffline()
    await expectSameAsDirect(world, {commit: project.commit, ...overrides})
    expect(telemetry(world).path).toEqual(fromCache)
  })

  it('works on what an earlier call of the action left', async () => {
    const {commit} = project
    world.github.goOffline()
    await world.checkout({commit})
    const state = await checkoutState(world.workspace)
    fs.rmSync(path.join(world.workspace, 'third_party/lib/source.c'))
    await world.checkout({commit})
    expect(await checkoutState(world.workspace)).toEqual(state)
    expect(world.github.connections).toEqual([])
    expect(world.log).not.toContain('submodule update')
    expect(telemetry(world)).toMatchObject({
      path: {root: 'none', dependency: 'none'},
      fallbacks: {root: {}, dependency: {}},
      lookups: {hit: 1}
    })
    expectIsolated(world)
  })

  it.each([0, 1])(
    'moves on to the other replica when number %i breaks off transfers',
    async index => {
      const replica = world.replicas[index]
      replica.fail({operation: 'fetch', cutAt: 200})
      world.github.goOffline()
      await expectSameAsDirect(world, {commit: project.commit})
      expect(world.log).toContain(`${replica.origin} did not serve`)
      expect(telemetry(world).path).toEqual(fromCache)
    }
  )

  it('asks again when a view expires before the checkout', async () => {
    for (const replica of world.replicas) {
      replica.fail({
        operation: 'fetch',
        repository: pytorch,
        after: 1,
        times: 1,
        run: () => replica.expire(pytorch)
      })
    }
    world.github.goOffline()
    await expectSameAsDirect(world, {commit: project.commit})
    expect(world.log).toContain('did not serve pytorch/pytorch: gone')
    expect(telemetry(world)).toMatchObject({path: fromCache, lookups: {hit: 6}})
  })

  it.each([
    ['at once', 0, {git_error: 4}],
    ['after a while, once', 10000, {unreachable: 4}]
  ])(
    'goes to GitHub when both replicas break off transfers %s',
    async (_, ms, dependency) => {
      const {now} = performance
      let passed = 0
      const clock = jest
        .spyOn(performance, 'now')
        .mockImplementation(() => now.call(performance) + passed)
      for (const replica of world.replicas) {
        const run = (): number => (passed += ms)
        replica.fail({operation: 'fetch', cutAt: 200, run})
      }
      const {commit} = project
      await world.checkout({commit})
      clock.mockRestore()
      expect(telemetry(world)).toMatchObject({
        path: {root: 'direct', dependency: 'direct'},
        fallbacks: {root: {git_error: 1}, dependency}
      })
      await fsck(world.workspace)
      expectIsolated(world)
      expect(await checkoutState(world.workspace)).toEqual(
        await directState(world, {commit})
      )
    }
  )

  it('follows OSDC_GIT_CACHE_CONTROL', async () => {
    const {commit} = project
    const env = {OSDC_GIT_CACHE_CONTROL: 'mixed'}
    await expectSameAsDirect(world, {commit, env})
    expect(telemetry(world)).toMatchObject({
      path: {root: 'direct', dependency: 'cache'},
      fallbacks: {root: {control: 1}, dependency: {}},
      lookups: {hit: 5}
    })

    const asked = askedReplicas(world).length
    fs.rmSync(path.join(world.workspace, 'cached'), {recursive: true})
    env.OSDC_GIT_CACHE_CONTROL = 'direct'
    await expectSameAsDirect(world, {commit, env})
    expect(telemetry(world).path).toEqual({
      root: 'direct',
      dependency: 'direct'
    })
    expect(askedReplicas(world)).toHaveLength(asked)
  })
})
