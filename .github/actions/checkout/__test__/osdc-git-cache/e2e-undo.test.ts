import * as fs from 'fs'
import * as path from 'path'
import {checkoutState, fsck} from './checkout-state'
import {IProject} from './fixture-repositories'
import {World} from './test-harness'
import {
  afterCheckout,
  askedReplicas,
  comparable,
  describeOnLinux,
  directState,
  expectClean,
  expectIsolated,
  filesUnder,
  publishSmall,
  pytorch,
  replicasFor,
  telemetry,
  withoutCache
} from './e2e-tools'

jest.setTimeout(60000)

let world: World
let project: IProject
/** A commit with third_party/lib as its only submodule. */
let commit: string

const directory = (name: string): string => path.join(world.workspace, name)

async function newWorld(): Promise<void> {
  world = await World.create()
  project = await world.project()
  commit = await publishSmall(world, project)
}

describeOnLinux('recovery', () => {
  beforeEach(newWorld)
  afterEach(async () => world.close())

  it.each([true, false])(
    'a replica that ends between fetch and lazy read, with a peer: %s',
    async hasPeer => {
      const [first, second] = await replicasFor(world, {
        repository: pytorch,
        oid: commit
      })
      if (!hasPeer) {
        await second.stop()
      }
      first.fail({
        ...{operation: 'fetch', repository: pytorch, after: 1},
        run: () => void first.stop(),
        stallAt: 0
      })
      if (hasPeer) {
        world.github.goOffline()
      }
      await world.checkout({commit, repositoryPath: directory('cached')})
      const state = await expectClean(world, directory('cached'))
      expect(first.seen('fetch', pytorch)).toHaveLength(2)
      expect(telemetry(world).path.root).toBe(hasPeer ? 'cache' : 'mixed')
      expect(state).toEqual(comparable(await directState(world, {commit})))
    }
  )

  it('undoes the refs of a fetch that failed late', async () => {
    const root = await world.repository(pytorch)
    const pins = [{repository: pytorch, oid: commit}]
    const [first, second] = await replicasFor(world, pins[0])
    const overrides = {commit, fetchTags: true, submodules: false}
    await root.setRef('refs/tags/x/1', project.commit)
    await world.publish(pins, [first, second])
    await world.checkout({...overrides, commit: project.commit})

    // The tag x cannot be where x/1 is: git writes the other refs, and fails.
    await root.deleteRef('refs/tags/x/1')
    await root.setRef('refs/tags/x', project.commit)
    await root.setRef('refs/tags/ghost', project.commit)
    await world.publish(pins, [first])
    await root.deleteRef('refs/tags/x')
    await root.deleteRef('refs/tags/ghost')
    await root.setRef('refs/tags/x/1', project.commit)
    await world.publish(pins, [second])

    world.github.goOffline()
    await world.checkout(overrides)
    expect(world.log).toMatch(/\[new tag\] +ghost/)
    expect(world.log).toContain(`${first.origin} did not serve`)
    const {repositories} = await expectClean(world, world.workspace)
    const tags = repositories['.'].refs.filter(ref => ref.includes('/tags/'))
    expect(tags.map(tag => tag.split(' ')[0])).toEqual([
      'refs/tags/v1.0',
      'refs/tags/x/1'
    ])
  })

  it('keeps to the tags of its view when they change upstream', async () => {
    const root = await world.repository(pytorch)
    const pins = [{repository: pytorch, oid: commit}]
    await root.setRef('refs/tags/x/goes', project.commit)
    await root.setRef('refs/tags/x/moves', project.commit)
    await world.publish(pins)
    const run = async (): Promise<void> => {
      await root.deleteRef('refs/tags/x/goes')
      await root.setRef('refs/tags/x/moves', commit)
      await world.publish(pins)
    }
    for (const replica of world.replicas) {
      replica.fail({operation: 'discovery', times: 1, run})
    }
    await world.checkout({commit, fetchTags: true, submodules: false})
    expect(telemetry(world).path.root).toBe('cache')
    expect((await root.refs()).get('refs/tags/x/moves')).toBe(commit)
    const {repositories} = await expectClean(world, world.workspace)
    const refs = repositories['.'].refs.filter(ref => ref.includes('/tags/x/'))
    expect(refs).toEqual([
      `refs/tags/x/goes ${project.commit}`,
      `refs/tags/x/moves ${project.commit}`
    ])
  })

  it('goes on at a peer when a view ends at the read of .gitmodules', async () => {
    const overrides = {
      ...{commit, filter: undefined, sparseCheckoutConeMode: false},
      sparseCheckout: ['/torch/deep/']
    }
    const [first, second] = await replicasFor(world, {
      repository: pytorch,
      oid: commit
    })
    first.fail({
      ...{operation: 'fetch', repository: pytorch, after: 2},
      status: 410
    })
    world.github.goOffline()
    await world.checkout({...overrides, repositoryPath: directory('cached')})
    const state = await expectClean(world, directory('cached'))
    expect(state.files).not.toHaveProperty(['.gitmodules'])
    expect(second.seen('fetch', pytorch)).toHaveLength(1)
    expect(telemetry(world)).toMatchObject({
      path: {root: 'cache', dependency: 'cache'},
      fallbacks: {root: {}, dependency: {}}
    })
    expect(state).toEqual(comparable(await directState(world, overrides)))
  })

  it('fails when the checkout ends at another commit', async () => {
    const {commit: other} = project
    await world.checkout({commit: other, submodules: false})
    afterCheckout(
      path.join(world.workspace, '.git'),
      `git update-ref --no-deref HEAD ${other}`
    )
    await expect(world.checkout({commit, submodules: false})).rejects.toThrow(
      `HEAD is not ${commit}`
    )
    expect(telemetry(world)).toMatchObject({
      outcome: 'failure',
      fallbacks: {root: {wrong_output: 1}}
    })
  })

  it('leaves nothing of failed attempts, and what is not its own', async () => {
    const shallow = {commit: project.commit, fetchDepth: 1, filter: undefined}
    // Not tree:0: git 2.56.1 aborts when that follows an unfiltered shallow fetch.
    const full = {commit, clean: false, submodules: false, filter: 'blob:none'}
    const work = async (name: string): Promise<void> => {
      const repositoryPath = directory(name)
      await world.checkout({...shallow, repositoryPath, submodules: false})
      fs.writeFileSync(path.join(repositoryPath, 'mine.txt'), 'mine\n')
      fs.appendFileSync(path.join(repositoryPath, 'README.md'), 'mine\n')
      for (const replica of world.replicas) {
        replica.fail({operation: 'fetch', after: 1, corruptPack: true})
      }
      await world.checkout({...full, repositoryPath})
    }
    const packs = (name: string): number =>
      filesUnder(directory(`${name}/.git/objects/pack`)).filter(file =>
        file.endsWith('.pack')
      ).length
    for (const replica of world.replicas) {
      replica.fail({operation: 'fetch', times: 1, cutAt: 60})
    }
    await work('cached')
    expect(world.log).toContain('did not serve')
    const state = await expectClean(world, directory('cached'))
    expect(state.files).toHaveProperty(['mine.txt'])
    await withoutCache(world, async () => work('direct'))
    expect(state).toEqual(comparable(await checkoutState(directory('direct'))))
    expect(packs('cached')).toBe(packs('direct'))
  })

  it('fails as GitHub fails when nothing works', async () => {
    for (const replica of world.replicas) {
      replica.fail({operation: 'fetch', cutAt: 60})
    }
    world.github.fail({status: 500})
    await expect(world.checkout({commit})).rejects.toThrow('exit code 128')
    const [, afterCache] = world.log.split('GitHub serves pytorch/pytorch')
    expect(afterCache.match(/returned error: 500/g)).toHaveLength(3)
    expect(afterCache).not.toContain('did not serve')
    expect(telemetry(world).outcome).toBe('failure')
    await fsck(world.workspace)
    expectIsolated(world)
    expect(await world.git(['for-each-ref'])).toBe('')

    await world.cleanup()
    expect(
      fs
        .readdirSync(path.join(world.root, 'temp'))
        .filter(name => name.startsWith('git-credentials-'))
    ).toEqual([])
    expect(askedReplicas(world)).not.toEqual([])
  })
})
