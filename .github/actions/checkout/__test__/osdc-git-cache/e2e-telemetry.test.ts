import * as lookupClient from '../../lib/osdc-git-cache/lookup-client'
import * as snapshot from '../../lib/osdc-git-cache/snapshot'
import {checkoutState} from './checkout-state'
import {IProject} from './fixture-repositories'
import {IRequest} from './git-http-server'
import {fakeToken, World} from './test-harness'
import {
  askedReplicas,
  comparable,
  describeOnLinux,
  directState,
  expectIsolated,
  Overrides,
  pytorch,
  replicasFor,
  telemetry,
  telemetryLine
} from './e2e-tools'
import type {ILookupReply} from '../../lib/osdc-git-cache/types'

jest.setTimeout(60000)

let world: World
let project: IProject

beforeEach(async () => {
  if (process.platform === 'linux') {
    world = await World.create()
    project = await world.project()
    await world.publish(project.pins)
  }
})
afterEach(async () => world?.close())

describeOnLinux('telemetry', () => {
  interface ISeen {
    requests: number
    headerBytes: number
    /** Without and with the framing of chunks, which some libcurls count. */
    bodyBytes: [number, number]
  }

  /** What servers saw of git, for a root or for all submodules. */
  function seen(scope: string, requests: IRequest[]): ISeen {
    const git = requests.filter(
      ({operation, repository}) =>
        operation !== 'lookup' &&
        (repository === pytorch) === (scope === 'root')
    )
    const sum = (value: (request: IRequest) => number): number =>
      git.reduce((total, request) => total + value(request), 0)
    return {
      requests: git.length,
      headerBytes: sum(r => r.headerBytesIn + r.headerBytesOut),
      bodyBytes: [
        sum(r => r.bodyBytesIn + r.bodyBytesOut),
        sum(r => r.bodyBytesIn + r.bodyBytesOut + r.framingBytesOut)
      ]
    }
  }

  it.each<[string, Overrides, {root: string; dependency: string}]>([
    ['cached', {}, {root: 'cache', dependency: 'cache'}],
    [
      'mixed',
      {env: {OSDC_GIT_CACHE_CONTROL: 'mixed'}},
      {root: 'direct', dependency: 'cache'}
    ],
    [
      'direct',
      {env: {OSDC_GIT_CACHE_CONTROL: 'direct'}},
      {root: 'direct', dependency: 'direct'}
    ],
    ['recovered', {}, {root: 'mixed', dependency: 'cache'}]
  ])('counts what the servers saw: %s', async (name, overrides, used) => {
    const {commit} = project
    if (name === 'recovered') {
      for (const replica of world.replicas) {
        replica.fail({
          ...{operation: 'fetch', repository: pytorch, after: 1},
          status: 503
        })
      }
    }
    await world.checkout({commit, ...overrides})
    const {git, path: paths, lookups} = telemetry(world)
    expect(paths).toEqual(used)

    const cached = askedReplicas(world)
    const direct = world.github.requests
    for (const scope of ['root', 'dependency'] as const) {
      const ofCache = seen(scope, cached)
      const ofGithub = seen(scope, direct)
      const {cache, direct: github} = git[scope]
      expect(cache.requests).toBe(ofCache.requests)
      expect(cache.headerBytes).toBe(ofCache.headerBytes)
      expect(ofCache.bodyBytes).toContain(cache.bodyBytes)
      expect(github.requests).toBe(ofGithub.requests)
      expect(ofGithub.bodyBytes).toContain(github.bodyBytes)
    }
    // The headers for the proxy belong to no repository.
    expect(
      git.root.direct.headerBytes + git.dependency.direct.headerBytes
    ).toBe(
      seen('root', direct).headerBytes +
        seen('dependency', direct).headerBytes +
        world.github.tunnelBytes
    )
    const asked = cached.filter(({operation}) => operation === 'lookup')
    expect(lookups.hit).toBe(asked.length)
    expect(lookups.responseBytes).toBe(
      asked.reduce((sum, {bodyBytesOut}) => sum + bodyBytesOut, 0)
    )

    const line = telemetryLine(world)
    expect(line).not.toMatch(/https?:|\/\/|basic|x-osdc|127\.0\.0/i)
    expect(line).not.toContain(fakeToken)
    const generations = cached.flatMap(({headers}) =>
      headers.filter(([header]) => header.startsWith('x-osdc'))
    )
    for (const [, generation] of generations) {
      expect(line).not.toContain(generation)
    }
  })
})

describeOnLinux('submodules without a list of dependencies', () => {
  const mixed = {OSDC_GIT_CACHE_CONTROL: 'mixed'}

  it.each<[string, Overrides['env'], Record<string, number>]>([
    ['unset', {}, {unreachable: 1}],
    ['mixed', mixed, {control: 1}]
  ])('for want of an answer, control %s', async (_, env, root) => {
    for (const replica of world.replicas) {
      replica.fail({operation: 'lookup', status: 503})
    }
    await world.checkout({commit: project.commit, env})
    expect(telemetry(world)).toMatchObject({
      path: {root: 'direct', dependency: 'direct'},
      fallbacks: {root, dependency: {unreachable: 1}},
      lookups: {failed: 2}
    })
  })

  it('for want of a commit', async () => {
    const spy = jest.spyOn(snapshot, 'headOf').mockResolvedValue('')
    await world.checkout({commit: project.commit, env: mixed})
    spy.mockRestore()
    expect(askedReplicas(world)).toEqual([])
    expect(telemetry(world).fallbacks.dependency).toEqual({miss: 1})
  })
})

const pending = (usual: ILookupReply): ILookupReply => ({
  ...usual,
  ...{status: 'pending', generation: null, main: null},
  ...{tagsComplete: false, retryAfterMs: 750}
})

describeOnLinux('waiting for a cold cache', () => {
  let waits: number[]
  let spy: jest.SpyInstance

  beforeEach(() => {
    waits = []
    let skipped = 0
    const clock = {
      now: () => performance.now() + skipped,
      sleep: async (ms: number) => {
        waits.push(ms)
        skipped += ms
      },
      random: () => 0.5
    }
    const {LookupClient} = lookupClient
    spy = jest
      .spyOn(lookupClient, 'LookupClient')
      .mockImplementation(
        (config, ledger) => new LookupClient(config, ledger, clock)
      )
  })
  afterEach(() => spy.mockRestore())

  it('takes what comes within the time', async () => {
    for (const replica of world.replicas) {
      replica.fail({operation: 'lookup', times: 3, reply: pending})
    }
    world.github.goOffline()
    await world.checkout({commit: project.commit})
    expect(waits.length).toBeGreaterThanOrEqual(3)
    expect(world.github.connections).toEqual([])
    expect(telemetry(world).path).toEqual({root: 'cache', dependency: 'cache'})
  })

  it('takes a hit of the other replica at once', async () => {
    const [root] = project.pins.slice(-1)
    const [first] = await replicasFor(world, root)
    first.fail({operation: 'lookup', reply: pending})
    world.github.goOffline()
    await world.checkout({commit: project.commit})
    expect(waits).toEqual([])
  })

  it('waits once for both calls of checkout-pytorch', async () => {
    const {commit} = project
    for (const replica of world.replicas) {
      replica.fail({operation: 'lookup', reply: pending})
    }
    world.github.goOffline()
    await expect(world.checkout({commit})).rejects.toThrow('exit code 128')
    const total = waits.reduce((sum, ms) => sum + ms, 0)
    expect(total).toBeGreaterThan(13000)
    expect(total).toBeLessThanOrEqual(15000)
    expect(telemetry(world).fallbacks.root).toEqual({pending_budget: 1})

    waits.length = 0
    world.github.goOnline()
    await world.checkout({commit})
    expect(waits).toEqual([])
    expect(telemetry(world)).toMatchObject({
      outcome: 'success',
      path: {root: 'direct', dependency: 'direct'}
    })
    expectIsolated(world)
    expect(comparable(await checkoutState(world.workspace))).toEqual(
      comparable(await directState(world, {commit}))
    )
  })
})
