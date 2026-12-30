import * as fs from 'fs'
import * as path from 'path'
import {checkoutState, fsck, ICheckoutState} from './checkout-state'
import {IPin, IProject} from './fixture-repositories'
import {Replica} from './fixture-servers'
import {IRequest} from './git-http-server'
import {fakeToken, World} from './test-harness'

export const describeOnLinux =
  process.platform === 'linux' ? describe : describe.skip
export const pytorch = 'pytorch/pytorch'
export const executorch = 'pytorch/executorch'
export const lib = 'fixtures/lib'

export type Overrides = NonNullable<Parameters<World['checkout']>[0]>

interface ITotals {
  commands: number
  requests: number
  headerBytes: number
  bodyBytes: number
}

export interface ITelemetry {
  control: string
  outcome: string
  path: {root: string; dependency: string}
  git: Record<'root' | 'dependency', Record<'cache' | 'direct', ITotals>>
  fallbacks: Record<'root' | 'dependency', Record<string, number>>
  lookups: Record<string, number>
  staleMainAgeSeconds: number | null
}

/** All that a replica may learn of a job, by header. */
const allowedHeaders = [
  ...['accept', 'accept-encoding', 'accept-language', 'connection'],
  ...['content-encoding', 'content-length', 'content-type', 'git-protocol'],
  ...['host', 'pragma', 'user-agent', 'x-osdc-git-generation']
]

export function telemetryLine(world: World): string {
  const lines: string[] =
    world.log.match(/^OSDC_GIT_CACHE_TELEMETRY_V1 .*$/gm) ?? []
  expect(lines).toHaveLength(1)
  return lines[0]
}

export function telemetry(world: World): ITelemetry {
  return JSON.parse(telemetryLine(world).replace(/^\S+ /, ''))
}

export function askedReplicas({replicas}: World): IRequest[] {
  return replicas.flatMap(({requests}) => requests)
}

/** Forgets what servers were asked, faults, and what earlier jobs left. */
export function reset({github, replicas, root}: World): void {
  const temporary = path.join(root, 'temp')
  for (const name of fs.readdirSync(temporary)) {
    fs.rmSync(path.join(temporary, name), {recursive: true, force: true})
  }
  github.goOnline()
  github.connections.length = 0
  for (const server of [github, ...replicas]) {
    server.requests.length = 0
    server.recover()
  }
}

/** Replicas in the order in which they are asked for a commit. */
export async function replicasFor(
  world: World,
  {repository, oid}: IPin
): Promise<[Replica, Replica]> {
  const repositoryPath = path.join(world.workspace, 'probe')
  const [owner, name] = repository.split('/')
  await world.checkout({
    ...{repositoryPath, commit: oid, submodules: false},
    ...{repositoryOwner: owner, repositoryName: name}
  })
  fs.rmSync(repositoryPath, {recursive: true})
  const [a, b] = world.replicas
  const isFirst = a.seen('lookup').length > 0
  reset(world)
  return isFirst ? [a, b] : [b, a]
}

/**
 * What must be equal wherever submodules came from. One from the cache lacks
 * the branches and tags of its upstream, and so the boundary of a shallow
 * clone of its default branch. A shallow one also fetches all branches later,
 * for the cache does not name the default one.
 */
export function comparable(
  state: ICheckoutState,
  {fetchDepth = 0}: Overrides = {}
): ICheckoutState {
  const repositories = {...state.repositories}
  for (const [name, repository] of Object.entries(repositories)) {
    if (name !== '.') {
      repositories[name] = {
        ...repository,
        refs: repository.refs.filter(
          ref => !/^refs\/(heads\/main|remotes\/origin\/.*|tags\/.*) /.test(ref)
        ),
        shallow: repository.shallow.length ? ['(some)'] : [],
        config: repository.config.filter(
          line =>
            !line.startsWith('remote.origin.fetch=') ||
            (fetchDepth === 0 && !repository.shallow.length)
        )
      }
    }
  }
  return {...state, repositories}
}

/** Runs something as on a runner without the mount, with GitHub online. */
export async function withoutCache(
  world: World,
  action: () => Promise<void>
): Promise<void> {
  const away = `${world.mount}-away`
  world.github.goOnline()
  fs.renameSync(world.mount, away)
  try {
    await action()
  } finally {
    fs.renameSync(away, world.mount)
  }
}

/** The state of the direct checkout, in `direct` within the workspace. */
export async function directState(
  world: World,
  overrides: Overrides
): Promise<ICheckoutState> {
  const repositoryPath = path.join(world.workspace, 'direct')
  fs.rmSync(repositoryPath, {recursive: true, force: true})
  const {log} = world
  await withoutCache(world, async () =>
    world.checkout({...overrides, repositoryPath})
  )
  world.log = log
  return await checkoutState(repositoryPath)
}

/**
 * Checks out into `cached` within the workspace, and expects a sound
 * repository that is as the direct checkout leaves it.
 */
export async function expectSameAsDirect(
  world: World,
  overrides: Overrides
): Promise<ICheckoutState> {
  const repositoryPath = path.join(world.workspace, 'cached')
  fs.rmSync(repositoryPath, {recursive: true, force: true})
  await world.checkout({...overrides, repositoryPath})
  await fsck(repositoryPath)
  expectIsolated(world)
  const state = await checkoutState(repositoryPath)
  const direct = await directState(world, overrides)
  expect(comparable(state, overrides)).toEqual(comparable(direct, overrides))
  return state
}

/** Lets git run a script at the end of every checkout in a repository. */
export function afterCheckout(gitDirectory: string, script: string): void {
  const hooks = path.join(gitDirectory, 'hooks')
  fs.mkdirSync(hooks, {recursive: true})
  const file = path.join(hooks, 'post-checkout')
  fs.writeFileSync(file, `#!/bin/sh\n${script}\n`, {mode: 0o755})
}

export function filesUnder(directory: string): string[] {
  return fs
    .readdirSync(directory, {recursive: true, withFileTypes: true})
    .filter(entry => entry.isFile())
    .map(entry => path.join(entry.parentPath, entry.name))
}

/** The job stays out of the replicas, and the replicas out of the job. */
export function expectIsolated(world: World, secrets: string[] = []): void {
  const basic = Buffer.from(`x-access-token:${fakeToken}`).toString('base64')
  for (const {headers, operation} of askedReplicas(world)) {
    const names = headers.map(([name]) => name)
    expect(allowedHeaders).toEqual(expect.arrayContaining(names))
    expect(names.filter(name => name === 'x-osdc-git-generation')).toHaveLength(
      operation === 'lookup' ? 0 : 1
    )
    const values = headers.map(([, value]) => value).join('\n')
    for (const secret of [fakeToken, basic, ...secrets]) {
      expect(values).not.toContain(secret)
    }
  }
  const {log, replicas, root, workspace} = world
  for (const secret of [fakeToken, basic, ...secrets]) {
    expect(log).not.toContain(secret)
  }
  expect(log).not.toMatch(/^.*x-osdc-git-generation/im)

  const marks = ['X-OSDC-Git', world.mount, ...replicas.map(r => r.origin)]
  for (const file of filesUnder(workspace)) {
    const content = fs.readFileSync(file, 'latin1')
    const found = marks.filter(mark => content.includes(mark))
    expect({file, found}).toEqual({file, found: []})
  }
  const temporary = fs.readdirSync(path.join(root, 'temp'))
  expect(
    temporary.filter(name => /^osdc-git-cache-(?!\w{64}\.json$)/.test(name))
  ).toEqual([])
}

/** A published commit whose only submodule is third_party/lib. */
export async function publishSmall(
  world: World,
  project: IProject
): Promise<string> {
  const root = await world.repository(pytorch)
  const commit = await root.commit(
    {
      '.gitmodules': `[submodule "lib"]\n\tpath = third_party/lib\n\turl = https://github.com/${lib}\n`,
      'third_party/outer': null
    },
    {parent: project.commit, ref: 'refs/pull/2/head'}
  )
  await world.publish([...project.pins, {repository: pytorch, oid: commit}])
  return commit
}

/** No attempt left anything behind, and nothing waited 10 to 20 s. */
export async function expectClean(
  world: World,
  directory: string
): Promise<ICheckoutState> {
  await fsck(directory)
  expectIsolated(world)
  expect(world.log).not.toContain('before trying again')
  expect(
    filesUnder(path.join(directory, '.git')).filter(file =>
      /\.lock$|\/tmp_[^/]*$/.test(file)
    )
  ).toEqual([])
  return comparable(await checkoutState(directory))
}
