import * as fs from 'fs'
import * as path from 'path'
import {IProject} from './fixture-repositories'
import {World} from './test-harness'
import {
  askedReplicas,
  describeOnLinux,
  expectIsolated,
  pytorch,
  reset,
  telemetry
} from './e2e-tools'

jest.setTimeout(60000)

const secrets = ['job-header', 'job-cookie']
const submodules = [
  'third_party/lib',
  'third_party/outer',
  'third_party/outer/middle',
  'third_party/outer/middle/inner'
]

let world: World
let project: IProject

const inWorld = (name: string): string => path.join(world.root, name)

/** Settings of a job that would reach a server if git took them there. */
function jobSettings(): [string, string][] {
  const proxy = fs
    .readFileSync(inWorld('home/.gitconfig'), 'utf8')
    .replace(/[^]*?proxy = (\S+)[^]*/, '$1')
  return [
    ['http.extraheader', 'X-Job: job-header'],
    ['http.cookiefile', inWorld('cookies')],
    ['http.sslverify', 'false'],
    ['http.proxy', proxy],
    ['url.https://stranger.example/.insteadof', 'https://127.0.0.']
  ]
}

describeOnLinux('isolation', () => {
  beforeAll(async () => {
    world = await World.create()
    project = await world.project()
    await world.publish(project.pins)
    fs.writeFileSync(
      inWorld('cookies'),
      ['127.0.0.1', '127.0.0.2']
        .map(host => `${host}\tFALSE\t/\tFALSE\t0\tjob\tjob-cookie\n`)
        .join('')
    )
    fs.cpSync(world.mount, inWorld('mount-copy'), {recursive: true})
    fs.cpSync(inWorld('home/.gitconfig'), inWorld('gitconfig-copy'))
  })
  beforeEach(() => {
    reset(world)
    fs.rmSync(world.workspace, {recursive: true})
    fs.mkdirSync(world.workspace)
  })
  afterEach(() => {
    fs.rmSync(world.mount, {recursive: true, force: true})
    fs.cpSync(inWorld('mount-copy'), world.mount, {recursive: true})
    fs.cpSync(inWorld('gitconfig-copy'), inWorld('home/.gitconfig'))
  })
  afterAll(async () => world.close())

  const credentialHelper = (): string =>
    `!f() { touch ${inWorld('helper-was-asked')}; }; f`

  it('keeps the global configuration and environment from replicas', async () => {
    for (const [key, value] of [
      ...jobSettings(),
      ['credential.helper', credentialHelper()]
    ]) {
      await world.git(['config', '--global', key, value])
    }
    world.github.goOffline()
    await world.checkout({
      commit: project.commit,
      env: {
        GIT_CURL_VERBOSE: '1',
        GIT_SSL_NO_VERIFY: '1',
        GIT_ASKPASS: credentialHelper()
      }
    })
    expect(telemetry(world).path).toEqual({root: 'cache', dependency: 'cache'})
    expectIsolated(world, secrets)
    expect(world.log).not.toMatch(/^(=> Send|<= Recv|> (GET|POST)|< HTTP)/m)
    expect(world.log).not.toMatch(/content-type: /i)
    expect(world.github.connections).toEqual([])
    expect(fs.existsSync(inWorld('helper-was-asked'))).toBe(false)
  })

  it('goes to GitHub when the repository has such settings', async () => {
    const {commit, main} = project
    await world.checkout({commit, submodules: false})
    await world.git(['config', 'credential.helper', credentialHelper()])
    for (const [i, [key, value]] of jobSettings().entries()) {
      reset(world)
      await world.git(['config', key, value])
      await world.checkout({commit: i % 2 ? commit : main, submodules: false})
      const [section] = key.split('.')
      const [variable] = key.split('.').slice(-1)
      expect(world.log).toContain(`of its own for ${section}.${variable}\n`)
      expect(telemetry(world)).toMatchObject({
        path: {root: 'direct'},
        fallbacks: {root: {conflicting_config: 1}}
      })
      expect(
        askedReplicas(world).filter(({operation}) => operation !== 'lookup')
      ).toEqual([])
      await world.git(['config', '--unset', key])
    }
    reset(world)
    await world.checkout({commit, submodules: false})
    expect(telemetry(world)).toMatchObject({
      path: {root: 'none'},
      fallbacks: {root: {}}
    })
    expectIsolated(world, secrets)
    expect(fs.existsSync(inWorld('helper-was-asked'))).toBe(false)
  })

  it('leaves remotes and credentials as a direct checkout does', async () => {
    world.github.goOffline()
    await world.checkout({commit: project.commit})
    world.github.goOnline()
    const names = ['.', ...submodules]
    const authorized = async (): Promise<boolean[]> => {
      const result: boolean[] = []
      for (const name of names) {
        world.github.requests.length = 0
        const directory = path.join(world.workspace, name)
        const remotes = await world.git(['remote', '-v'], directory)
        expect(remotes).toMatch(
          /^origin\thttps:\/\/github\.com\/(\S+) \(fetch\)( \[.*\])?\norigin\thttps:\/\/github\.com\/\1 \(push\)\n$/
        )
        await world.git(['fetch', '--quiet', 'origin'], directory)
        const heads = await world.git(['branch', '--remotes'], directory)
        expect(heads).toContain('origin/main')
        const requests = world.github.requests
        expect(requests).not.toEqual([])
        result.push(
          requests.every(({headers}) =>
            headers.some(([header]) => header === 'authorization')
          )
        )
      }
      return result
    }
    const before = askedReplicas(world).length
    expect(await authorized()).toEqual(names.map(() => true))
    await world.cleanup()
    expect(await authorized()).toEqual(names.map(() => false))
    expect(askedReplicas(world)).toHaveLength(before)
    expectIsolated(world)
  })

  it.each<[string, () => void]>([
    ['is empty', () => emptyMount(['ca.pem', 'config.json'])],
    ['has no ca.pem', () => emptyMount(['ca.pem'])],
    ['has no config.json', () => emptyMount(['config.json'])],
    ['has another version', () => world.configure({version: 2})]
  ])('checks out from GitHub when the mount %s', async (_, change) => {
    change()
    await world.checkout({commit: project.commit, submodules: false})
    expect(askedReplicas(world)).toEqual([])
    expect(world.log).not.toMatch(/OSDC_GIT|serves/)
    expect(world.github.seen('fetch', pytorch)).not.toEqual([])
  })

  function emptyMount(names: string[]): void {
    for (const name of names) {
      fs.rmSync(path.join(world.mount, name))
    }
  }

  it('does not wait for replicas that it cannot trust', async () => {
    fs.copyFileSync(inWorld('github-ca.pem'), path.join(world.mount, 'ca.pem'))
    await world.checkout({commit: project.commit, submodules: false})
    const {fallbacks, lookups, path: used} = telemetry(world)
    expect(used.root).toBe('direct')
    expect(fallbacks.root).toEqual({unreachable: 1})
    expect(lookups).toMatchObject({failed: 2, waitingMs: 0})
    expect(lookups.askingMs).toBeLessThan(2000)
    expect(askedReplicas(world)).toEqual([])
  })

  it.each(['first', 'last'])(
    'trusts replicas while their CA is the %s of two',
    async place => {
      const file = path.join(world.mount, 'ca.pem')
      const both = [
        fs.readFileSync(file, 'utf8'),
        fs.readFileSync(inWorld('github-ca.pem'), 'utf8')
      ]
      const order = place === 'first' ? both : both.reverse()
      fs.writeFileSync(file, order.join('\n'))
      world.github.goOffline()
      await world.checkout({commit: project.commit})
      expect(telemetry(world)).toMatchObject({
        path: {root: 'cache', dependency: 'cache'},
        lookups: {failed: 0}
      })
      expect(world.github.connections).toEqual([])
    }
  )

  it('goes to GitHub with a warning for an unknown control', async () => {
    await world.checkout({
      ...{commit: project.commit, submodules: false},
      env: {OSDC_GIT_CACHE_CONTROL: 'Direct'}
    })
    expect(world.log).toMatch(/^::warning::.*OSDC_GIT_CACHE_CONTROL/m)
    expect(telemetry(world)).toMatchObject({
      control: 'direct',
      path: {root: 'direct'}
    })
    expect(askedReplicas(world)).toEqual([])
  })
})
