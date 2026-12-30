import * as core from '@actions/core'
import * as fs from 'fs'
import * as os from 'os'
import * as path from 'path'
import * as cache from '../../lib/osdc-git-cache/config'
import * as classifier from '../../lib/osdc-git-cache/job-classifier'
import {
  hasUniqueNames,
  IMainObservation,
  IRepoEntry,
  isRepoEntry,
  Profile,
  Refresh
} from '../../lib/osdc-git-cache/types'
import {ITls, makeTls} from './fixture-tools'

const fixtures = path.join(__dirname, 'fixtures', 'v1')
const sha = '676ce37b43b870616f429fa51961dc1957d452b0'
const mainSha = '6a177fbd8995f9fe88ed2eafefd56fd8e444e8ea'
const mainSpec = '+refs/heads/main:refs/remotes/origin/main'
const now = 1798575700
// Valid on 2020-01-01 only.
const expired = `-----BEGIN CERTIFICATE-----
MIIBMjCB2qADAgECAgEBMAoGCCqGSM49BAMCMBIxEDAOBgNVBAMMB2V4cGlyZWQw
HhcNMjAwMTAxMDAwMDAwWhcNMjAwMTAyMDAwMDAwWjASMRAwDgYDVQQDDAdleHBp
cmVkMFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEIAuDOJb4Ommv+UMCMQPEcc/2
fYajeRVrHY+7zoC+2J8T9BgYWGpPgWxZu4um3lz9DJ9DjyjNTQfxgTkx6glLPqMh
MB8wHQYDVR0OBBYEFKoTQtOAOpY9m+7Ku/4PjUjuQds3MAoGCCqGSM49BAMCA0cA
MEQCHwChW7RWsfGpBuKX2zh99yLpxb2cyZHnGWT7f56eJusCIQCdIc0mnib66A7Z
AXXWZjPIZVLfM1t6F2zeNjpD7BdwUA==
-----END CERTIFICATE-----
`

type Json = Record<string, unknown>
const readFixture = (name: string): Json =>
  JSON.parse(fs.readFileSync(path.join(fixtures, name), 'utf8'))

let root: string
let tls: ITls
let info: jest.SpyInstance
let count = 0

const newDirectory = (): string => {
  const directory = path.join(root, `${count++}`)
  fs.mkdirSync(directory)
  return directory
}

beforeAll(async () => {
  root = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'config-'))
  tls = await makeTls('IP:127.0.0.1')
})

beforeEach(() => {
  info = jest.spyOn(core, 'info').mockImplementation(() => undefined)
  jest.spyOn(core, 'debug').mockImplementation(() => undefined)
})

afterEach(() => jest.restoreAllMocks())

afterAll(async () => fs.promises.rm(root, {recursive: true}))

describe('loadConfig', () => {
  const load = async (
    config: string | undefined,
    ca: string | undefined
  ): ReturnType<typeof cache.loadConfig> => {
    const directory = newDirectory()
    for (const [name, text] of [
      ['config.json', config],
      ['ca.pem', ca]
    ]) {
      if (text !== undefined) {
        fs.writeFileSync(path.join(directory, name as string), text)
      }
    }
    return cache.loadConfig(directory)
  }
  const valid = readFixture('config.json')
  const [pt, et] = valid['roots'] as Json[]

  it('reads the example of the contract', async () => {
    const result = await load(JSON.stringify(valid), tls.ca)
    const {version, ...rest} = valid
    expect(version).toBe(1)
    expect(result).toEqual({
      ...rest,
      ca: tls.ca,
      caPath: expect.stringMatching(/\/ca\.pem$/)
    })
    expect(info).not.toHaveBeenCalled()
  })

  it('is silent without a mount and off Linux', async () => {
    expect(await load(undefined, undefined)).toBeUndefined()
    expect(await cache.loadConfig(path.join(root, 'none'))).toBeUndefined()
    const platform = process.platform
    Object.defineProperty(process, 'platform', {value: 'darwin'})
    try {
      expect(await load(JSON.stringify(valid), tls.ca)).toBeUndefined()
    } finally {
      Object.defineProperty(process, 'platform', {value: platform})
    }
    expect(info).not.toHaveBeenCalled()
  })

  const origin = (value: unknown): Json => ({replicas: [value]})
  it.each<[string, Json]>([
    ['another version', {version: 2}],
    ['an extra key', {extra: 1}],
    ['no replicas', {replicas: []}],
    ['replicas twice', {replicas: ['https://a', 'https://a']}],
    ['an http origin', origin('http://git-a')],
    ['an origin with a path', origin('https://git-a/')],
    ['an origin with credentials', origin('https://u@git-a')],
    ['an origin that is no string', origin(1)],
    ['port 99999', origin('https://git-a:99999')],
    ['port 0', origin('https://git-a:0')],
    ['no roots', {roots: []}],
    ['roots that are no list', {roots: {}}],
    ['a root with an extra key', {roots: [{...pt, pins: []}]}],
    ['a bad repository id', {roots: [{...pt, repoId: '../x'}]}],
    ['a bad name', {roots: [{...pt, name: 'pytorch'}]}],
    ['an id twice', {roots: [pt, {...et, repoId: 'pt'}]}],
    ['a name twice', {roots: [pt, {...et, name: 'PyTorch/PyTorch.git'}]}],
    ['an alias taken', {roots: [pt, {...et, aliases: ['pytorch/PYTORCH']}]}],
    ['an age over 12 h', {maxStaleMainSeconds: 43201}],
    ['a fractional age', {maxStaleMainSeconds: 1.5}],
    ['an age that is a string', {maxStaleMainSeconds: '1'}]
  ])('refuses %s, with one line', async (_, change) => {
    const config = JSON.stringify({...valid, ...change})
    expect(await load(config, tls.ca)).toBeUndefined()
    expect(info).toHaveBeenCalledTimes(1)
  })

  it('refuses a missing key, bad JSON, half a mount and a big file', async () => {
    const text = JSON.stringify(valid)
    const {roots, ...missing} = valid
    expect(roots).toBeDefined()
    expect(await load(JSON.stringify(missing), tls.ca)).toBeUndefined()
    expect(await load(text.slice(1), tls.ca)).toBeUndefined()
    expect(await load(text, undefined)).toBeUndefined()
    expect(await load(undefined, tls.ca)).toBeUndefined()
    expect(await load(text.padEnd(1024 * 1024 + 1), tls.ca)).toBeUndefined()
    expect(info).toHaveBeenCalledTimes(5)
    expect(await load(text.padEnd(1024 * 1024), tls.ca)).toBeDefined()
  })

  it.each<[string, boolean, (ca: string) => string]>([
    ['two certificates', true, ca => ca + tls.cert],
    ['an expired one and a valid one', true, ca => expired + ca],
    ['comments', true, ca => `# old\n\n${expired}# new\r\n${ca}`],
    ['an empty file', false, () => ''],
    ['only comments', false, () => '# none\n'],
    ['garbage', false, () => 'garbage'],
    ['a truncated block', false, ca => ca.slice(0, ca.length / 2)],
    ['a valid and a truncated block', false, ca => ca + ca.slice(0, 200)],
    ['a valid and a cut block', false, ca => ca + ca.replace(/\n.{20}/, '\n')],
    ['text between blocks', false, ca => `${ca}text\n${ca}`],
    ['a private key', false, ca => ca + tls.key]
  ])('handles a CA bundle with %s', async (_, accepted, bundle) => {
    const ca = bundle(tls.ca)
    const result = await load(JSON.stringify(valid), ca)
    expect(result?.ca).toBe(accepted ? ca : undefined)
    expect(info).toHaveBeenCalledTimes(accepted ? 0 : 1)
  })
})

it.each(fs.readdirSync(fixtures).filter(name => name.startsWith('lookup_')))(
  'the shared validators accept the repositories of %s',
  name => {
    const dependencies = readFixture(name)['dependencies'] as unknown[]
    expect(dependencies.every(entry => isRepoEntry(entry, ['pins']))).toBe(true)
    expect(dependencies.some(entry => isRepoEntry(entry))).toBe(false)
    expect(hasUniqueNames(dependencies as IRepoEntry[])).toBe(true)
  }
)

it.each([
  ['https://github.com/pytorch/pytorch', 'pytorch/pytorch'],
  ['https://github.com/pytorch/pytorch.git', 'pytorch/pytorch'],
  ['https://github.com/pytorch/pytorch/', 'pytorch/pytorch'],
  ['HTTPS://GitHub.com/Google/XNNPACK.git/', 'google/xnnpack'],
  ['https://github.com/a/b.c_d-e', 'a/b.c_d-e'],
  ...[
    '',
    'http://github.com/a/b',
    'https://github.com/a',
    'https://github.com/a/b/c',
    'https://github.com/a/..',
    'https://github.com/a/.git',
    'https://github.com/a/b.git.git',
    'https://github.com/../a/b',
    'https://github.com/a/b%2e',
    'https://github.com/a/b?c',
    'https://github.com/a/b#c',
    'https://github.com/a/b\n',
    ' https://github.com/a/b',
    'https://github.com/a/b c',
    'https://github.com:443/a/b',
    'https://user@github.com/a/b',
    'https://github.com.evil/a/b',
    'https://gitlab.com/a/b',
    'https://github.com\\a/b',
    'git@github.com:a/b.git',
    'ssh://git@github.com/a/b',
    '../b.git'
  ].map(bad => [bad, undefined])
])('parseRepositoryUrl(%j) is %s', (value, expected) => {
  expect(cache.parseRepositoryUrl(value as string)).toBe(expected)
})

describe('planRootFetch', () => {
  const pull = `+${sha}:refs/remotes/pull/1/merge`
  const branch = `+${sha}:refs/remotes/origin/main`
  const freshMain = `+${mainSha}:refs/remotes/origin/main`
  const observed: IMainObservation = {
    oid: mainSha,
    observedAt: now,
    refresh: 'fresh'
  }

  it.each<[string[], boolean, string, string[]]>([
    [[sha], false, 'pin', [sha]],
    [[pull], false, 'pin', [pull]],
    [[branch], false, 'pin', [branch]],
    [[sha, mainSpec], false, 'pin-main', [sha, freshMain]],
    [[pull, mainSpec], false, 'pin-main', [pull, freshMain]],
    [[pull, mainSpec], true, 'pin-main-tags', [pull, freshMain]],
    [[branch], true, 'pin-main-tags', [branch]]
  ])('serves %j, tags %s, as %s', (refSpecs, tags, profile, expected) => {
    const plan = classifier.planRootFetch(refSpecs, tags, sha)
    expect(plan?.profile).toBe(profile)
    expect(plan?.refSpecs(observed)).toEqual(expected)
  })

  it('does not fetch without the main it was asked for', () => {
    const plan = classifier.planRootFetch([sha, mainSpec], false, sha)
    expect(() => plan?.refSpecs(null)).toThrow('no main')
  })

  it.each<[string[], string]>([
    [[], sha],
    [[sha], sha.toUpperCase()],
    [[sha], sha.slice(1)],
    [[sha], mainSha],
    [[`+${sha}:`], sha],
    [[`${sha}:refs/heads/x`], sha],
    [['+refs/heads/x:refs/remotes/origin/x'], sha],
    [['+refs/heads/*:refs/remotes/origin/*', '+refs/tags/*:refs/tags/*'], sha],
    [[sha, sha], sha],
    [[mainSpec, sha], sha],
    [[sha, mainSpec, mainSpec], sha],
    [[sha, mainSpec, '+refs/heads/x:refs/remotes/origin/x'], sha],
    [[sha, '+refs/heads/main*:refs/remotes/origin/main*'], sha],
    [[branch, mainSpec], sha]
  ])('sends %j at %j direct', (refSpecs, commit) => {
    expect(classifier.planRootFetch(refSpecs, false, commit)).toBeUndefined()
  })
})

it.each<
  [Refresh | null, Profile, number, boolean, number, 'fresh' | 'stale' | null]
>([
  [null, 'pin', 0, false, 0, 'fresh'],
  [null, 'pin-main', 0, true, 43200, null],
  [null, 'pin-main-tags', 0, true, 43200, null],
  ['fresh', 'pin-main', 99999, false, 0, 'fresh'],
  ['fresh', 'pin-main-tags', 0, false, 0, 'fresh'],
  ['fresh', 'pin-main', -30, false, 0, 'fresh'],
  ['fresh', 'pin-main', -31, true, 43200, null],
  ['transient', 'pin-main', -31, true, 43200, null],
  ['transient', 'pin-main', 600, true, 600, 'stale'],
  ['transient', 'pin-main', 601, true, 600, null],
  ['backoff', 'pin-main', 43200, true, 43200, 'stale'],
  ['backoff', 'pin-main', 43201, true, 99999, null],
  ['backoff', 'pin-main', 0, true, 0, null],
  ['backoff', 'pin-main', 0, false, 43200, null],
  ['transient', 'pin-main-tags', 0, true, 43200, null]
])(
  'checkMain: %s main for %s, aged %d, allowed %s up to %d, is %s',
  (refresh, profile, age, allowed, limit, expected) => {
    const main = refresh && {oid: mainSha, observedAt: now - age, refresh}
    expect(
      classifier.checkMain(main, profile, allowed, limit, now) ?? null
    ).toBe(expected)
  }
)

describe('allowsStaleMain', () => {
  const job = (
    id: string,
    workflow: string,
    repository = 'pytorch/pytorch',
    ref = 'refs/pull/12/merge'
  ): Record<string, string | undefined> => ({
    GITHUB_REPOSITORY: repository,
    GITHUB_EVENT_NAME: 'pull_request',
    GITHUB_REF: ref,
    GITHUB_REF_TYPE: 'branch',
    GITHUB_BASE_REF: 'main',
    GITHUB_SHA: sha,
    GITHUB_JOB: id,
    GITHUB_WORKFLOW_REF: `${repository}/.github/workflows/${workflow}@${ref}`,
    GITHUB_WORKFLOW_SHA: sha
  })
  const allows = (
    env: Record<string, string | undefined>,
    target = env['GITHUB_REPOSITORY'] ?? ''
  ): boolean => classifier.allowsStaleMain(env, target)

  it.each([
    ['test', 'pull.yml', true],
    ['build', 'trunk.yml', true],
    ['test', 'inductor-nightly.yml', true],
    ['lint', 'lint.yml', true],
    ['build', 's390.yml', true],
    ['test', 's390.yml', false],
    ['target-determination', 'pull.yml', false],
    ['pr-sanity-checks', 'lint.yml', false],
    ['lint', 'nightly.yml', false],
    ['build', 'nightly.yml', false],
    ['build', 'docs-build.yml', false],
    ['build', 'target-determination-indexer.yml', false],
    ['build', 'docker-release.yml', false],
    ['test', 'generated-linux-binary-manywheel-nightly.yml', false],
    ['job', 'pull.yml', false],
    ['test', 'Pull.yml', false],
    ['test', 'x/pull.yml', false],
    ['test', '../workflows/pull.yml', false],
    ['constructor', 'pull.yml', false]
  ])('job %s of %s in pytorch: %s', (id, workflow, expected) => {
    expect(allows(job(id, workflow))).toBe(expected)
  })

  it.each([
    ['job', 'pull.yml', true],
    ['job', 'test-backend-arm.yml', true],
    ['job', 'nightly.yml', false],
    ['job', 'build-wheels-linux.yml', false],
    ['job', 'android-release-artifacts.yml', false],
    ['test', 'pull.yml', false]
  ])('job %s of %s in executorch: %s', (id, workflow, expected) => {
    expect(allows(job(id, workflow, 'pytorch/executorch'))).toBe(expected)
  })

  it.each([
    ['refs/heads/main', true],
    ['refs/heads/release/2.12', false],
    ['refs/heads/orig/release/2.12', false],
    ['refs/heads/nightly', false],
    ['refs/heads/viable/strict', false],
    ['refs/heads/landchecks/1', false],
    ['refs/heads/gh-readonly-queue/main/pr-1', false],
    ['refs/tags/ciflow/trunk/1', false],
    ['main', false]
  ])('a push to %s: %s', (ref, expected) => {
    const env = job('test', 'pull.yml', undefined, ref)
    expect(
      allows({...env, GITHUB_EVENT_NAME: 'push', GITHUB_BASE_REF: ''})
    ).toBe(expected)
  })

  it.each([
    ['pull_request', 'refs/pull/12/merge', '', false],
    ['pull_request', 'refs/pull/12/head', 'main', false],
    ['pull_request', 'refs/heads/main', 'main', false],
    ['push', 'refs/pull/12/merge', '', false],
    ['schedule', 'refs/pull/12/merge', '', false],
    ['schedule', 'refs/heads/main', '', true],
    ['workflow_dispatch', 'refs/pull/12/merge', '', false],
    ['workflow_dispatch', 'refs/heads/main', '', true]
  ])('%s of %s with base %j: %s', (event, ref, base, expected) => {
    const identity = {GITHUB_EVENT_NAME: event, GITHUB_BASE_REF: base}
    const env = job('test', 'pull.yml', undefined, ref)
    expect(allows({...env, ...identity})).toBe(expected)
  })

  it.each<[string, string | undefined]>([
    ['GITHUB_REPOSITORY', 'someone/pytorch'],
    ['GITHUB_EVENT_NAME', 'pull_request_target'],
    ['GITHUB_REF', 'refs/pull/13/merge'],
    ['GITHUB_REF_TYPE', 'tag'],
    ['GITHUB_BASE_REF', 'release/2.12'],
    ['GITHUB_WORKFLOW_SHA', mainSha],
    ['GITHUB_SHA', 'main'],
    ...Object.keys(job('', ''))
      .filter(name => name !== 'GITHUB_REF_TYPE')
      .map((name): [string, undefined] => [name, undefined])
  ])('refuses with %s=%s', (name, value) => {
    const env = {...job('test', 'pull.yml'), [name]: value}
    expect(allows(env, 'pytorch/pytorch')).toBe(false)
  })

  it('refuses the checkout of another repository, and forks', () => {
    expect(allows(job('test', 'pull.yml'), 'pytorch/executorch')).toBe(false)
    expect(allows(job('test', 'pull.yml'), 'PyTorch/pytorch.git')).toBe(true)
    expect(allows(job('test', 'pull.yml', 'someone/pytorch'))).toBe(false)
  })
})
