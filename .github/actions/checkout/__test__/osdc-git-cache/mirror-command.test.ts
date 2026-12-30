import * as core from '@actions/core'
import * as fs from 'fs'
import * as https from 'https'
import * as os from 'os'
import * as path from 'path'
import {AddressInfo} from 'net'
import {IncomingHttpHeaders} from 'http'
import * as cache from '../../lib/osdc-git-cache/config'
import {
  createCommandManager,
  IGitCommandManager
} from '../../lib/git-command-manager'
import {IHit} from '../../lib/osdc-git-cache/types'
import {ITls, makeTls, run} from './fixture-tools'

const url = 'https://github.com/pytorch/pytorch'
const packetLine = (text: string): string =>
  `${(text.length + 4).toString(16).padStart(4, '0')}${text}`
const advertisement = [
  packetLine('# service=git-upload-pack\n'),
  '0000',
  packetLine('version 2\n'),
  packetLine('ls-refs\n'),
  '0000'
].join('')

let root: string
let tls: ITls
let count = 0

const newDirectory = (): string => {
  const directory = path.join(root, `${count++}`)
  fs.mkdirSync(directory)
  return directory
}

beforeAll(async () => {
  root = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'mirror-'))
  tls = await makeTls('IP:127.0.0.1')
})

beforeEach(() => {
  jest.spyOn(core, 'debug').mockImplementation(() => undefined)
})

afterEach(() => jest.restoreAllMocks())

afterAll(async () => fs.promises.rm(root, {recursive: true}))

it.each([
  [undefined, 'normal', 0],
  ['', 'normal', 0],
  ['direct', 'direct', 0],
  ['mixed', 'mixed', 0],
  ['Mixed', 'direct', 1],
  ['off', 'direct', 1]
])('parseControl(%j) is %s', (value, expected, warnings) => {
  const warning = jest.spyOn(core, 'warning').mockImplementation()
  expect(cache.parseControl(value)).toBe(expected)
  expect(warning).toHaveBeenCalledTimes(warnings)
})

it('mirrorEnvironment keeps what is not about transport', () => {
  const kept = {
    PATH: '/bin',
    GIT_TERMINAL_PROMPT: '0',
    GCM_INTERACTIVE: 'Never',
    GIT_LFS_SKIP_SMUDGE: '1',
    GIT_HTTP_USER_AGENT: 'agent',
    GIT_INDEX_FILE: '/index'
  }
  const dropped =
    'https_proxy HTTPS_PROXY all_proxy no_proxy SSL_CERT_FILE SSL_CERT_DIR ' +
    'CURL_CA_BUNDLE CURL_HOME SSH_ASKPASS SSH_ASKPASS_REQUIRE GIT_ASKPASS ' +
    'GIT_SSL_NO_VERIFY GIT_CONFIG_COUNT GIT_CONFIG_PARAMETERS GIT_DIR ' +
    'GIT_CONFIG_GLOBAL GIT_TRACE_CURL XDG_CONFIG_HOME NETRC HOME'
  const env = Object.fromEntries(dropped.split(' ').map(name => [name, 'x']))
  expect(
    cache.mirrorEnvironment({...env, ...kept, UNSET: undefined}, '/home')
  ).toEqual({...kept, HOME: '/home', GIT_CONFIG_NOSYSTEM: '1'})
})

describe('with real git', () => {
  let git: IGitCommandManager
  let repository: string
  let global: string
  let home: string

  const config = async (...args: string[]): Promise<string> =>
    run('git', ['config', ...args])
  const mirrorGit = async (args: string[], env = {}): Promise<string> =>
    run('git', args, {
      cwd: repository,
      env: cache.mirrorEnvironment({...process.env, ...env}, home)
    })

  beforeEach(async () => {
    repository = newDirectory()
    home = newDirectory()
    const jobHome = newDirectory()
    global = path.join(jobHome, '.gitconfig')
    fs.writeFileSync(global, '')
    await run('git', ['init', '--quiet', repository])
    await run('git', ['remote', 'add', 'origin', url], {cwd: repository})
    git = await createCommandManager(repository, false, false)
    git.setEnvironmentVariable('HOME', jobHome)
    git.setEnvironmentVariable('GIT_CONFIG_SYSTEM', `${jobHome}/system`)
  })

  it('createMirrorHome copies checkout settings unchanged', async () => {
    const values = [
      '',
      'plain',
      '  spaces  ',
      '"quoted" \\n \\',
      'two\nlines\n',
      '# ; no comment',
      'tab\tcr\rend',
      'ünï'
    ]
    for (const value of values) {
      await config('--file', global, '--add', 'safe.directory', value)
      await config('--file', global, '--add', 'filter.a."\\ B.clean', value)
    }
    fs.appendFileSync(global, '[core]\n\tautocrlf\n')
    const expected = await config('--file', global, '--null', '--list')

    const included = path.join(root, 'included')
    await config('--file', included, 'core.eol', 'lf')
    await config('--file', global, 'include.path', included)
    for (const key of [
      'http.proxy',
      'core.askPass',
      'core.sshCommand',
      'core.gitProxy',
      'credential.helper',
      'url.https://evil/.insteadOf'
    ]) {
      await config('--file', global, key, 'x')
    }
    const system = path.join(path.dirname(global), 'system')
    await config('--file', system, 'core.autocrlf', 'input')

    await cache.createMirrorHome(git, home)
    const copy = path.join(home, '.gitconfig')
    expect(await config('--file', copy, '--null', '--list')).toBe(
      `core.autocrlf\ninput\0${expected}core.eol\nlf\0`
    )
  })

  it('createMirrorHome writes an empty file without settings', async () => {
    fs.unlinkSync(global)
    await cache.createMirrorHome(git, home)
    expect(fs.readFileSync(path.join(home, '.gitconfig'), 'utf8')).toBe('')
  })

  it('findConflictingConfig leaves out the global configuration', async () => {
    await config('--file', global, 'http.proxy', 'x')
    expect(
      await cache.findConflictingConfig(git, repository, url)
    ).toBeUndefined()
  })

  it('findConflictingConfig refuses what git cannot read', async () => {
    fs.appendFileSync(path.join(repository, '.git', 'config'), '[broken')
    expect(await cache.findConflictingConfig(git, repository, url)).toBe(
      '(unreadable)'
    )
  })

  const github = 'https://github.com/'
  it.each<[string, string, boolean]>([
    ['http.https://github.com/.extraheader', 'AUTHORIZATION: basic x', false],
    ['http.extraHeader', 'x', true],
    ['http.https://github.com/.proxy', 'x', true],
    ['http.https://GitHub.com/.extraheader', 'x', true],
    ['http.proxy', 'x', true],
    ['http.sslVerify', 'false', true],
    [`url.${github}.insteadOf`, 'git@github.com:', false],
    [`url.${github}.insteadOf`, 'org-1@github.com:', false],
    [`url.${github}.insteadOf`, '', true],
    [`url.${github}.insteadOf`, 'https:', true],
    [`url.${github}.insteadOf`, 'https://github.com/pytorch/', true],
    [`url.${github}.pushInsteadOf`, 'HTTPS://GITHUB.COM/a', true],
    ['url.https://proxy/.insteadOf', 'git@github.com:', true],
    ['url.https://user:token@a.b/.insteadOf', 'git@github.com:', true],
    ['http.https://user:token@a.b/.proxy', 'x', true],
    ['url.git@github.com:.pushInsteadOf', github, true],
    ['remote.origin.promisor', 'true', false],
    ['remote.origin.partialCloneFilter', 'blob:none', false],
    ['remote.fork.promisor', 'true', true],
    ['remote.fork.partialCloneFilter', 'blob:none', true],
    ['remote.origin.proxy', '', true],
    ['remote.origin.proxyAuthMethod', 'basic', true],
    ['remote.origin.vcs', 'hg', true],
    ['remote.origin.uploadpack', 'x', true],
    ['extensions.partialClone', 'origin', false],
    ['extensions.partialClone', 'fork', true],
    ['core.gitProxy', 'x', true],
    ['core.autocrlf', 'true', false],
    ['fetch.bundleURI', 'https://x/bundle', true],
    ['protocol.version', '2', false],
    ['protocol.allow', 'never', true],
    ['protocol.https.allow', 'never', true]
  ])('findConflictingConfig: %s=%s is a conflict: %s', async (...row) => {
    const [key, value, conflict] = row
    const included = path.join(newDirectory(), 'included')
    await config('--file', included, key, value)
    await config(
      '--file',
      path.join(repository, '.git', 'config'),
      `includeIf.gitdir:${repository}/.git.path`,
      included
    )
    const name = key.replace(/\..*\./, '.').toLowerCase()
    expect(await cache.findConflictingConfig(git, repository, url)).toBe(
      conflict ? name : undefined
    )
  })

  const other = 'https://user:token@github.com/pytorch/pytorch'
  it.each<[string, string[], string | undefined]>([
    ['no URL', [], 'remote.url'],
    ['the URL', [url], undefined],
    ['another URL', [other], 'remote.url'],
    ['another URL first', [other, url], 'remote.url'],
    ['another URL last', [url, other], 'remote.url'],
    ['the URL twice', [url, url], 'remote.url']
  ])('findConflictingConfig with %s in origin', async (_, urls, expected) => {
    const file = path.join(repository, '.git', 'config')
    await config('--file', file, '--unset', 'remote.origin.url')
    for (const value of urls) {
      await config('--file', file, '--add', 'remote.origin.url', value)
    }
    const key = await cache.findConflictingConfig(git, repository, url)
    expect(key).toBe(expected)
  })

  it('findConflictingConfig reads the worktree configuration', async () => {
    const inRepository = async (...args: string[]): Promise<string> =>
      config('--file', path.join(repository, '.git', args[0]), ...args.slice(1))
    await inRepository('config.worktree', 'http.proxy', 'x')
    expect(
      await cache.findConflictingConfig(git, repository, url)
    ).toBeUndefined()
    await inRepository('config', 'extensions.worktreeConfig', 'true')
    expect(await cache.findConflictingConfig(git, repository, url)).toBe(
      'http.proxy'
    )
    fs.unlinkSync(path.join(repository, '.git', 'config.worktree'))
    expect(
      await cache.findConflictingConfig(git, repository, url)
    ).toBeUndefined()
  })

  describe('a mirror command', () => {
    let server: https.Server
    let hit: IHit
    let caPath: string
    let options: string[]
    let requests: {path: string; headers: IncomingHttpHeaders}[]

    beforeEach(async () => {
      requests = []
      server = https.createServer(tls, (request, response) => {
        requests.push({path: request.url ?? '', headers: request.headers})
        response.setHeader('Set-Cookie', 'cookie=1; Path=/')
        if (request.url?.startsWith('/v1/git/moved.git/')) {
          response.writeHead(302, {Location: '/elsewhere'}).end()
        } else if (request.url?.startsWith('/v1/git/private.git/')) {
          response.writeHead(401, {'WWW-Authenticate': 'Basic realm="x"'}).end()
        } else if (request.method === 'GET') {
          response.setHeader(
            'Content-Type',
            'application/x-git-upload-pack-advertisement'
          )
          response.end(advertisement)
        } else {
          response.setHeader(
            'Content-Type',
            'application/x-git-upload-pack-result'
          )
          response.end('0000')
        }
      })
      await new Promise<void>(resolve =>
        server.listen(0, '127.0.0.1', () => resolve())
      )
      const {port} = server.address() as AddressInfo
      hit = {
        replica: `https://127.0.0.1:${port}`,
        repoId: 'pt',
        oid: '676ce37b43b870616f429fa51961dc1957d452b0',
        generation: 'g1',
        main: null
      }
      caPath = path.join(newDirectory(), 'ca.pem')
      fs.writeFileSync(caPath, tls.ca)
      options = cache.mirrorOptions(hit, url, caPath, newDirectory())
    })

    afterEach(async () => new Promise(resolve => server.close(resolve)))

    it('carries nothing of the job but the checkout settings', async () => {
      const leaks = {
        'http.extraHeader': 'X-Job: secret',
        'http.proxy': 'http://127.0.0.1:1',
        'http.sslVerify': 'false',
        'url.https://127.0.0.1:1/.insteadOf': url,
        'credential.helper': '!echo password=secret',
        'core.autocrlf': 'true',
        'safe.directory': '*'
      }
      for (const [key, value] of Object.entries(leaks)) {
        await config('--file', global, key, value)
      }
      await cache.createMirrorHome(git, home)
      const environment = {
        https_proxy: 'http://127.0.0.1:1',
        ALL_PROXY: 'http://127.0.0.1:1',
        GIT_CONFIG_COUNT: '1',
        GIT_CONFIG_KEY_0: 'http.extraHeader',
        GIT_CONFIG_VALUE_0: 'X-Job: secret'
      }
      await mirrorGit([...options, 'ls-remote', url], environment)

      expect(requests.map(request => request.path)).toEqual([
        '/v1/git/pt.git/info/refs?service=git-upload-pack',
        '/v1/git/pt.git/git-upload-pack'
      ])
      for (const {headers} of requests) {
        expect(headers['x-osdc-git-generation']).toBe('g1')
        expect(headers['git-protocol']).toBe('version=2')
        for (const name of ['x-job', 'authorization', 'cookie']) {
          expect(headers[name]).toBeUndefined()
        }
      }
      expect(await mirrorGit(['config', 'core.autocrlf'])).toBe('true\n')
    })

    it('asks no other remote of the repository', async () => {
      const git = async (...args: string[]): Promise<string> =>
        run('git', args, {cwd: repository})
      await git('remote', 'add', 'other', `${hit.replica}/other.git`)
      await git('config', 'fetch.all', 'true')
      await mirrorGit([...options, 'fetch'])
      expect(requests.length).toBeGreaterThan(0)
      for (const request of requests) {
        expect(request.path).toMatch(/^\/v1\/git\/pt\.git\//)
      }
    })

    it('honours safe.directory of the job', async () => {
      const status = async (): Promise<string> =>
        run('git', [...options, 'status', '--short'], {
          cwd: repository,
          env: {
            ...cache.mirrorEnvironment(process.env, home),
            GIT_TEST_ASSUME_DIFFERENT_OWNER: '1'
          }
        })
      await cache.createMirrorHome(git, home)
      await expect(status()).rejects.toThrow('dubious ownership')
      await config('--file', global, 'safe.directory', repository)
      await cache.createMirrorHome(git, home)
      expect(await status()).toBe('')
    })

    it('trusts only the mounted bundle', async () => {
      fs.writeFileSync(caPath, (await makeTls('IP:127.0.0.1')).ca)
      await expect(
        mirrorGit([...options, 'ls-remote', url], {GIT_SSL_NO_VERIFY: '1'})
      ).rejects.toThrow(/certificate/i)
      expect(requests).toEqual([])
    })

    it.each([
      ['follows no redirect', 'moved'],
      ['offers no credentials', 'private']
    ])('%s', async (_, repoId) => {
      const refused = {...hit, repoId}
      const local = path.join(repository, '.git', 'config')
      const answer = '!echo username=a; echo password=secret #'
      await config('--file', local, 'credential.helper', answer)
      await config('--file', local, 'core.askPass', 'echo')
      await expect(
        mirrorGit([
          ...cache.mirrorOptions(refused, url, caPath, newDirectory()),
          'ls-remote',
          url
        ])
      ).rejects.toThrow()
      expect(requests.map(request => request.path)).toEqual([
        `/v1/git/${repoId}.git/info/refs?service=git-upload-pack`
      ])
    })
  })
})
