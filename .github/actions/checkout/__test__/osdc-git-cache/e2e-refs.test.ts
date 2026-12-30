import * as fs from 'fs'
import * as path from 'path'
import {checkoutState} from './checkout-state'
import {IProject} from './fixture-repositories'
import {lines} from './fixture-tools'
import {World} from './test-harness'
import {
  describeOnLinux,
  directState,
  executorch,
  expectIsolated,
  expectSameAsDirect,
  lib,
  Overrides,
  pytorch,
  reset,
  telemetry,
  askedReplicas
} from './e2e-tools'
import type {ILookupReply} from '../../lib/osdc-git-cache/types'

jest.setTimeout(60000)

let world: World
let project: IProject
let merge: string

function lookedUpProfiles(repository: string): string[] {
  return world.replicas
    .flatMap(replica => replica.seen('lookup', repository))
    .map(({url}) => url.replace(/.*=/, ''))
}

/** What git prints in the cached and in the direct checkout. */
async function printed(...args: string[]): Promise<string[]> {
  const directories = ['cached', 'direct'].map(name =>
    path.join(world.workspace, name)
  )
  return [
    await world.git(args, directories[0]),
    await world.git(args, directories[1])
  ]
}

async function expectSame(...args: string[]): Promise<void> {
  const [cached, direct] = await printed(...args)
  expect(cached).toBe(direct)
  expect(cached).not.toBe('')
}

async function newWorld(): Promise<void> {
  world = await World.create()
  project = await world.project()
  const {oid = ''} =
    project.pins.find(({repository}) => repository === lib) ?? {}
  const root = await world.repository(pytorch)
  await root.setRef('refs/tags/ciflow/trunk/1', project.commit)
  const other = await world.repository(executorch)
  const base = await other.commit(
    {'README.md': 'et\n'},
    {submodules: {lib: {url: `https://github.com/${lib}`, oid}}}
  )
  merge = await other.commit(
    {'a.py': '1\n'},
    {ref: 'refs/pull/7/merge', parent: base}
  )
  await other.commit({'b.py': '1\n'})
  await world.publish([...project.pins, {repository: executorch, oid: merge}])
}

describeOnLinux('refs and modes', () => {
  beforeAll(newWorld)
  beforeEach(() => reset(world))
  afterAll(async () => world.close())

  it('merge commit of an ExecuTorch pull request, depth 1', async () => {
    world.github.goOffline()
    const {repositories} = await expectSameAsDirect(world, {
      ...{repositoryName: 'executorch', commit: merge, fetchDepth: 1},
      ...{ref: 'refs/pull/7/merge', filter: undefined},
      submodulesFilter: undefined
    })
    expect(repositories['.'].refs).toContain(
      `refs/remotes/pull/7/merge ${merge}`
    )
    expect(repositories['lib'].config).toContain(
      'remote.origin.fetch=+refs/heads/*:refs/remotes/origin/*'
    )
    expect(telemetry(world).path).toEqual({root: 'cache', dependency: 'cache'})
    expect(lookedUpProfiles(executorch)).toEqual(['pin-main'])
  })

  it('ciflow tag with every tag', async () => {
    world.github.goOffline()
    await expectSameAsDirect(world, {
      ...{commit: project.commit, fetchTags: true, submodules: false}
    })
    expect(telemetry(world).path.root).toBe('cache')
    expect(lookedUpProfiles(pytorch)).toEqual(['pin-main-tags'])
    await expectSame('describe')
    await expectSame('describe', '--tags', '--exact-match')
    await expectSame('merge-base', 'HEAD', 'origin/main')
  })

  it.each<[string, Overrides]>([
    ['cone', {sparseCheckout: ['torch/deep']}],
    [
      'without .gitmodules',
      {sparseCheckout: ['/torch/deep/'], sparseCheckoutConeMode: false}
    ]
  ])('sparse checkout with nested submodules: %s', async (_, overrides) => {
    world.github.goOffline()
    const {files} = await expectSameAsDirect(world, {
      ...{commit: project.commit, filter: undefined},
      ...overrides
    })
    expect(files).toHaveProperty(['torch/deep/b.py'])
    expect(telemetry(world).path.root).toBe('cache')
  })

  it('sparse checkout from GitHub, submodules from the cache', async () => {
    await expectSameAsDirect(world, {
      ...{commit: project.commit, filter: undefined},
      ...{sparseCheckout: ['/torch/deep/'], sparseCheckoutConeMode: false},
      env: {OSDC_GIT_CACHE_CONTROL: 'mixed'}
    })
    const {path: found, git} = telemetry(world)
    expect(found).toEqual({root: 'direct', dependency: 'cache'})
    const seen = world.github.seen(undefined, pytorch)
    expect(git).toMatchObject({root: {direct: {requests: seen.length / 2}}})
  })

  it('all branches from GitHub, submodules from the cache', async () => {
    await expectSameAsDirect(world, {
      ...{commit: project.commit, singleBranch: false}
    })
    expect(telemetry(world)).toMatchObject({
      path: {root: 'direct', dependency: 'cache'},
      fallbacks: {root: {unsupported: 1}, dependency: {}}
    })
  })

  it('a repository that the configuration does not name', async () => {
    const other = await world.repository('pytorch/other')
    const commit = await other.commit({a: '1'})
    await expectSameAsDirect(world, {
      ...{commit, repositoryName: 'other', submodules: false}
    })
    expect(askedReplicas(world)).toEqual([])
    expect(world.log).not.toMatch(/OSDC|Git object cache/)
  })

  it('a main that moves', async () => {
    const {commit, main} = project
    const root = await world.repository(pytorch)
    const push = {commit: main, ref: 'refs/heads/main', submodules: false}
    const newer = await root.commit({'README.md': 'third\n'})

    const {repositories} = await expectSameAsDirect(world, push)
    expect(repositories['.'].head).toBe('ref: refs/heads/main')
    expect(repositories['.'].refs).toEqual([
      `refs/heads/main ${main}`,
      `refs/remotes/origin/main ${main}`
    ])
    expect(telemetry(world).path.root).toBe('cache')
    expect(lookedUpProfiles(pytorch)).toEqual(['pin'])

    await world.publish([{repository: pytorch, oid: commit}])
    reset(world)
    world.github.goOffline()
    const pull = {commit, submodules: false}
    await world.checkout({
      ...{...pull, repositoryPath: path.join(world.workspace, 'cached')}
    })
    expect(world.github.connections).toEqual([])
    await directState(world, pull)
    await expectSame('rev-parse', 'HEAD', 'origin/main')
    await expectSame('merge-base', 'HEAD', 'origin/main')
    expect((await printed('rev-parse', 'origin/main'))[0].trim()).toBe(newer)
  })
})

const hour = 3600
const now = (): number => Math.floor(Date.now() / 1000)

const pull = 'refs/pull/1/merge'

/** Makes replicas answer with a `main` seen `age` seconds ago. */
function observe(age: number, refresh = 'transient'): void {
  for (const replica of world.replicas) {
    replica.fail({
      operation: 'lookup',
      reply: usual => ({
        ...usual,
        main: usual.main && {...usual.main, observedAt: now() - age, refresh}
      })
    })
  }
}

function job(id: string, workflow: string, ref: string): Overrides['env'] {
  const repository = id === 'job' ? executorch : pytorch
  const isPull = ref.startsWith('refs/pull/')
  return {
    GITHUB_BASE_REF: isPull ? 'main' : '',
    GITHUB_JOB: id,
    GITHUB_REF: ref,
    GITHUB_REPOSITORY: repository,
    GITHUB_EVENT_NAME: isPull ? 'pull_request' : 'push',
    GITHUB_WORKFLOW_REF: `${repository}/.github/workflows/${workflow}@${ref}`
  }
}

describeOnLinux('freshness of main', () => {
  let live: string

  beforeAll(async () => {
    await newWorld()
    live = await (await world.repository(pytorch)).commit({'live.txt': ''})
  })
  beforeEach(() => {
    reset(world)
    fs.rmSync(world.workspace, {recursive: true})
    fs.mkdirSync(world.workspace)
  })
  afterAll(async () => world.close())

  it.each([
    ['build', 'pull.yml', pull],
    ['test', 'trunk.yml', 'refs/heads/main'],
    ['lint', 'lint.yml', pull],
    ['test', 'inductor-unittest.yml', pull],
    ['job', 'pull.yml', pull]
  ])('an old one is good enough for %s of %s', async (id, workflow, ref) => {
    observe(12 * hour - 60)
    world.github.goOffline()
    const isExecutorch = id === 'job'
    await world.checkout({
      ...{commit: isExecutorch ? merge : project.commit, submodules: false},
      repositoryName: isExecutorch ? 'executorch' : 'pytorch',
      env: job(id, workflow, ref)
    })
    const [first] = world.replicas.flatMap(replica => replica.seen('lookup'))
    expect(first).toBeDefined()
    const {repositories} = await checkoutState(world.workspace)
    const [used] = repositories['.'].refs
    const oid = used.replace('refs/remotes/origin/main ', '')
    if (!isExecutorch) {
      expect(oid).toBe(project.main)
    }
    expect(world.log).toMatch(
      new RegExp(`^::warning::.*${oid}.*(719 minutes|12 hours|11\\.9)`, 'm')
    )
    expect(telemetry(world).staleMainAgeSeconds).toBeGreaterThan(11 * hour)
    expectIsolated(world)
  })

  it.each<[string, number, Overrides['env']]>([
    [
      'target determination',
      hour,
      job('target-determination', 'pull.yml', pull)
    ],
    [
      'the build of the indexer',
      hour,
      job('build', 'target-determination-indexer.yml', 'refs/heads/main')
    ],
    ['a tag', hour, job('build', 'trunk.yml', 'refs/tags/ciflow/trunk/1')],
    [
      'a release branch',
      hour,
      job('build', 'pull.yml', 'refs/heads/release/2.12')
    ],
    ['an unknown workflow', hour, job('build', 'new.yml', pull)],
    ['a main of over 12 hours', 12 * hour + 60, job('build', 'pull.yml', pull)],
    ['a main of the future', -32, job('build', 'pull.yml', pull)]
  ])('an old one is refused for %s', async (_, age, env) => {
    observe(age)
    await expectLiveMain({env})
  })

  it('an old one is refused when the configuration forbids it', async () => {
    observe(60)
    world.configure({maxStaleMainSeconds: 0})
    await expectLiveMain({env: job('build', 'pull.yml', pull)})
    world.configure({maxStaleMainSeconds: 12 * hour})
  })

  it('a fresh one of the future is refused too', async () => {
    observe(-32, 'fresh')
    await expectLiveMain({})
  })

  it('tags that are not all there are refused', async () => {
    const reply = (usual: ILookupReply): ILookupReply => ({
      ...usual,
      tagsComplete: false
    })
    for (const replica of world.replicas) {
      replica.fail({operation: 'lookup', reply})
    }
    await expectLiveMain({fetchTags: true})
  })

  async function expectLiveMain(overrides: Overrides): Promise<void> {
    await world.checkout({
      ...{commit: project.commit, submodules: false},
      ...overrides
    })
    const {repositories} = await checkoutState(world.workspace)
    expect(repositories['.'].refs).toContain(`refs/remotes/origin/main ${live}`)
    expect(world.log).not.toContain('::warning::')
    expect(telemetry(world)).toMatchObject({
      path: {root: 'direct'},
      staleMainAgeSeconds: null
    })
    expect(askedReplicas(world).map(({operation}) => operation)).toEqual(
      askedReplicas(world).map(() => 'lookup')
    )
  }
})

describeOnLinux('comparisons with main', () => {
  beforeEach(newWorld)
  afterEach(async () => world.close())

  it('have another merge base when main is older', async () => {
    const root = await world.repository(pytorch)
    const older = project.main
    const live = await root.commit(
      {'torch/merged.py': ''},
      {parent: older, ref: 'refs/heads/next'}
    )
    const commit = await root.commit(
      {'docs/a.md': ''},
      {parent: live, ref: 'refs/pull/9/merge'}
    )
    /** What reuse-old-whl looks at. */
    const compare = async (): Promise<string[]> => {
      fs.rmSync(world.workspace, {recursive: true})
      fs.mkdirSync(world.workspace)
      await world.publish([{repository: pytorch, oid: commit}])
      await world.checkout({
        ...{commit, filter: undefined, submodules: false},
        env: job('build', 'pull.yml', pull)
      })
      expect(telemetry(world).path.root).toBe('cache')
      const base = await world.git(['merge-base', 'HEAD', 'origin/main'])
      const range = [base.trim(), 'HEAD']
      const files = await world.git(['diff', '--name-only', ...range])
      return [base.trim(), ...lines(files)]
    }
    observe(hour)
    expect(await compare()).toEqual([older, 'docs/a.md', 'torch/merged.py'])
    expect(world.log).toContain('::warning::')

    reset(world)
    await root.setRef('refs/heads/main', live)
    expect(await compare()).toEqual([live, 'docs/a.md'])
    expect(world.log).not.toContain('::warning::')
  })
})
