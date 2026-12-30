import * as fs from 'fs'
import * as config from '../../lib/osdc-git-cache/config'
import {ICheckoutState} from './checkout-state'
import {IPin, IProject} from './fixture-repositories'
import {Replica} from './fixture-servers'
import {IFault} from './git-http-server'
import {World} from './test-harness'
import {
  comparable,
  describeOnLinux,
  directState,
  expectClean,
  lib,
  publishSmall,
  pytorch,
  replicasFor,
  reset,
  telemetry
} from './e2e-tools'

jest.setTimeout(60000)

let world: World
let project: IProject
/** A commit with third_party/lib as its only submodule. */
let commit: string

async function newWorld(): Promise<void> {
  world = await World.create()
  project = await world.project()
  commit = await publishSmall(world, project)
}

function emptyWorkspace(): void {
  fs.rmSync(world.workspace, {recursive: true})
  fs.mkdirSync(world.workspace)
}

function pin(repository: string): IPin {
  return repository === pytorch
    ? {repository, oid: commit}
    : (project.pins.find(known => known.repository === repository) as IPin)
}

const gone = {status: 410}
const faults: [string, IFault][] = [
  ['410', gone],
  ['503', {status: 503}],
  ['403', {status: 403}],
  ['a cut', {cutAt: 60}],
  ['a damaged pack', {corruptPack: true}]
]
const stages: [string, string, IFault][] = [
  ['discovery of the root', pytorch, {operation: 'discovery'}],
  ['fetch of the root', pytorch, {operation: 'fetch'}],
  ['lazy read of the root', pytorch, {operation: 'fetch', after: 1}],
  // git itself does without an answer to the first one, a lazy read.
  ['fetch of a submodule', lib, {operation: 'fetch', after: 1}]
]

describeOnLinux('a replica that fails', () => {
  const first = new Map<string, Replica>()
  const expected = new Map<string, ICheckoutState>()

  beforeAll(async () => {
    await newWorld()
    for (const repository of [pytorch, lib]) {
      const submodules = repository === lib
      emptyWorkspace()
      const direct = await directState(world, {commit, submodules})
      expected.set(repository, comparable(direct))
      first.set(
        repository,
        submodules
          ? await firstForSubmodule()
          : (await replicasFor(world, pin(repository)))[0]
      )
    }
  })
  beforeEach(() => {
    reset(world)
    emptyWorkspace()
  })
  afterAll(async () => world.close())

  async function firstForSubmodule(): Promise<Replica> {
    reset(world)
    emptyWorkspace()
    await world.checkout({commit})
    const [asked] = world.replicas.filter(
      replica => replica.seen('lookup', lib).length
    )
    return asked
  }

  const cases = stages.flatMap(([stage, repository, where]) =>
    faults
      .filter(
        ([, {corruptPack}]) => !corruptPack || where.operation === 'fetch'
      )
      .map(([name, fault]): [string, string, string, IFault] => [
        ...([name, stage, repository] as [string, string, string]),
        {...where, repository, ...fault}
      ])
  )

  it.each(cases)(
    '%s in the %s: its peer serves it',
    async (_, __, repository, fault) => {
      const faulty = first.get(repository) as Replica
      const isGone = fault.status === 410
      faulty.fail({...fault, times: isGone ? 1 : undefined})
      world.github.fail({status: 429})
      await world.checkout({commit, submodules: repository === lib})
      expect(world.log).toContain(`${faulty.origin} did not serve`)
      expect(world.github.connections).toEqual([])
      const peers = world.replicas.filter(replica => replica !== faulty)
      const helped = peers.some(peer => peer.seen('fetch', repository).length)
      expect(helped).toBe(!isGone)
      expect(await expectClean(world, world.workspace)).toEqual(
        expected.get(repository)
      )
    }
  )

  it.each(cases)(
    '%s in the %s at both: GitHub serves it',
    async (_, __, repository, fault) => {
      for (const replica of world.replicas) {
        replica.fail(fault)
      }
      await world.checkout({commit, submodules: repository === lib})
      expect(world.log.match(/ did not serve /g)?.length).toBeGreaterThan(1)
      expect(world.github.seen('fetch', repository)).not.toEqual([])
      expect(telemetry(world).outcome).toBe('success')
      expect(await expectClean(world, world.workspace)).toEqual(
        expected.get(repository)
      )
    }
  )

  it('a silent one is given up', async () => {
    const faulty = first.get(pytorch) as Replica
    faulty.fail({operation: 'fetch', stallAt: 60})
    world.github.goOffline()
    const options = config.mirrorOptions
    const spy = jest
      .spyOn(config, 'mirrorOptions')
      .mockImplementation((...args) =>
        options(...args).map(option =>
          option.replace(/(?<=\.lowSpeedTime=)60$/, '1')
        )
      )
    try {
      await world.checkout({commit, submodules: false})
      expect(spy).toHaveBeenCalled()
    } finally {
      spy.mockRestore()
    }
    expect(world.log).toContain(`${faulty.origin} did not serve`)
    expect(await expectClean(world, world.workspace)).toEqual(
      expected.get(pytorch)
    )
  })
})
