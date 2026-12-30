/* eslint-disable i18n-text/no-en */
import * as fs from 'fs'
import * as https from 'https'
import * as path from 'path'
import {checkoutState, fsck} from './checkout-state'
import {IPin, IProject} from './fixture-repositories'
import {Replica} from './fixture-servers'
import {fakeToken, World} from './test-harness'

const describeOnLinux = process.platform === 'linux' ? describe : describe.skip
const pytorch = 'pytorch/pytorch'
const basic = Buffer.from(`x-access-token:${fakeToken}`).toString('base64')

jest.setTimeout(30000)

let world: World
let project: IProject

async function newWorld(): Promise<void> {
  world = await World.create()
  project = await world.project()
}

describeOnLinux('direct checkouts in the fixture world', () => {
  beforeEach(async () => {
    await newWorld()
    world.unmount()
  })
  afterEach(async () => world.close())

  it('checks out three levels of submodules from the fixture GitHub', async () => {
    const before = {...process.env}
    await world.checkout({commit: project.commit})
    expect(process.env).toEqual(before)

    expect(world.outputs).toEqual({commit: project.commit})
    expect(world.log).toContain('Fetching the repository')
    expect(world.log).not.toContain(fakeToken)
    expect(world.log).not.toContain(basic)

    const state = await checkoutState(world.workspace)
    const inner = 'third_party/outer/middle/inner/source.c'
    expect(Object.keys(state.files)).toHaveLength(16)
    expect(state.files['run.sh']).toMatch(/^1007/)
    expect(state.files['link']).toMatch(/^120/)
    expect(fs.readFileSync(path.join(world.workspace, inner), 'utf8')).toBe(
      'int inner;\n'
    )
    const heads = Object.values(state.repositories).map(({head}) => head)
    expect(heads.sort()).toEqual(project.pins.map(({oid}) => oid).sort())
    expect(state.repositories['.']).toMatchObject({
      head: project.commit,
      refs: [`refs/remotes/origin/main ${project.main}`],
      shallow: [],
      status: []
    })
    await fsck(world.workspace)

    const fetches = world.github.seen('fetch', pytorch)
    expect(fetches.length).toBeGreaterThan(1)
    for (const request of world.github.requests) {
      expect(request.headers).toContainEqual([
        'authorization',
        `basic ${basic}`
      ])
      expect(request.status).toBe(200)
      expect(request.bodyBytesOut).toBeGreaterThan(0)
      expect(request.headerBytesOut).toBeGreaterThan(50)
    }
    expect(world.github.strangers()).toEqual([])
    expect(world.replicas.flatMap(({requests}) => requests)).toEqual([])
  })

  it('compares checkouts in different directories, and sees differences', async () => {
    const [first, second] = ['first', 'second'].map(name =>
      path.join(world.workspace, name)
    )
    await world.checkout({commit: project.commit, repositoryPath: first})
    await world.checkout({commit: project.commit, repositoryPath: second})
    const state = await checkoutState(first)
    expect(await checkoutState(second)).toEqual(state)

    fs.appendFileSync(path.join(second, 'third_party/lib/source.c'), '//')
    const changed = await checkoutState(second)
    expect(changed.files).not.toEqual(state.files)
    expect(changed.repositories['third_party/lib'].status).toEqual([
      ' M source.c'
    ])
  })

  it('removes the credentials in the post step', async () => {
    await world.checkout({commit: project.commit})
    const credentials = (): string[] =>
      fs
        .readdirSync(path.join(world.root, 'temp'))
        .filter(name => name.startsWith('git-credentials-'))
    expect(credentials()).toHaveLength(1)
    await world.cleanup()
    expect(credentials()).toEqual([])
    expect(world.log).toContain('Removing credentials config')
  })

  it('fails without GitHub, after the retries of today', async () => {
    world.github.goOffline()
    await expect(world.checkout({commit: project.commit})).rejects.toThrow(
      /exit code 128[^]*--- log ---/
    )
    expect(world.log.match(/before trying again/g)).toHaveLength(2)
    expect(world.github.connections).toEqual(Array(3).fill('github.com:443'))
  })

  it('recovers from single failures of GitHub', async () => {
    world.github.fail({operation: 'discovery', times: 1, status: 429})
    world.github.fail({operation: 'fetch', times: 1, cutAt: 40})
    await world.checkout({commit: project.commit})
    expect(world.log.match(/before trying again/g)).toHaveLength(2)
    expect(world.log).toContain('429')
  })

  it('reports and refuses other hosts', async () => {
    const root = await world.repository('pytorch/other')
    const url = 'https://example.com/a/b'
    const commit = await root.commit(
      {},
      {submodules: {x: {url, oid: project.commit}}}
    )
    await expect(
      world.checkout({commit, repositoryName: 'other'})
    ).rejects.toThrow("unable to access 'https://example.com/a/b/'")
    expect(world.github.strangers()).toContain('example.com:443')
  })
})

/** A lookup as a client makes it: the status, headers and body. */
async function lookUp(
  replica: Replica,
  oid: string,
  {id = 'pt', profile = 'pin-main'} = {}
): Promise<{status?: number; location?: string; body: string}> {
  return new Promise((resolve, reject) => {
    const ca = fs.readFileSync(path.join(world.mount, 'ca.pem'))
    const url = `${replica.origin}/v1/lookup/${id}/${oid}?profile=${profile}`
    const request = https.get(url, {ca, agent: false}, response => {
      let body = ''
      response.setEncoding('utf8')
      response.on('data', chunk => (body += chunk))
      response.on('error', reject)
      response.on('end', () =>
        resolve({
          status: response.statusCode,
          location: response.headers.location,
          body
        })
      )
    })
    request.on('error', reject)
  })
}

const reply = async (
  ...args: Parameters<typeof lookUp>
): Promise<Record<string, unknown>> => JSON.parse((await lookUp(...args)).body)

/** The options that send git's requests for these repositories to a replica. */
function route(replica: Replica, names: string[]): string[] {
  return names
    .flatMap(name => {
      const remote = replica.remote(name)
      const generation = replica.generation(name)
      return [
        `url.${remote}.insteadOf=https://github.com/${name}`,
        `url.${remote}.insteadOf=https://github.com/${name}.git`,
        `http.${remote}.extraHeader=X-OSDC-Git-Generation: ${generation}`,
        `http.${remote}.sslCAInfo=${world.mount}/ca.pem`,
        `http.${remote}.proxy=`
      ]
    })
    .flatMap(setting => ['-c', setting])
}

describeOnLinux('cache replicas', () => {
  let replica: Replica
  let other: Replica

  beforeEach(async () => {
    await newWorld()
    await world.publish(project.pins)
    ;[replica, other] = world.replicas
  })
  afterEach(async () => world.close())

  const clone = async (name = 'fixtures/inner'): Promise<string> =>
    world.git([
      ...route(replica, [name]),
      ...['clone', '--quiet', '--bare', '--filter=tree:0'],
      ...[`https://github.com/${name}`, path.join(world.root, 'clone')]
    ])
  const fetchPin = async ({repository, oid}: IPin): Promise<string> => {
    const directory = path.join(world.root, 'fetched')
    await world.git(['init', '--quiet', directory])
    return await world.git(
      [
        ...route(replica, [repository]),
        ...['fetch', '--quiet', `https://github.com/${repository}`, oid]
      ],
      directory
    )
  }

  it('answer lookups from what was published', async () => {
    const root = await world.repository(pytorch)
    const later = await root.commit({'README.md': 'third\n'})

    const hit = await reply(replica, project.commit)
    expect(hit).toMatchObject({
      version: 1,
      repoId: 'pt',
      oid: project.commit,
      status: 'hit',
      generation: replica.generation(pytorch),
      main: {oid: project.main, refresh: 'fresh'},
      tagsComplete: false
    })
    expect(hit.dependencies).toHaveLength(4)
    expect(hit.dependencies).toContainEqual({
      repoId: 'dep-fixtures-inner',
      name: 'fixtures/inner',
      aliases: [],
      pins: [project.pins[0].oid]
    })
    expect(replica.generation(pytorch)).not.toBe(other.generation(pytorch))

    const id = 'dep-fixtures-inner'
    const {oid} = project.pins[0]
    const pin = await reply(replica, oid, {id, profile: 'pin'})
    expect(pin).toMatchObject({status: 'hit', main: null, dependencies: []})
    expect(await reply(replica, oid, {id})).toMatchObject({status: 'miss'})
    const missed = await reply(replica, later)
    expect(missed).toMatchObject({status: 'miss', generation: null, main: null})
    expect(missed.dependencies).toEqual(hit.dependencies)
    expect((await lookUp(replica, 'HEAD')).status).toBe(400)
  })

  it('answer lookups as a test wants them', async () => {
    const {commit} = project
    replica.fail({
      ...{operation: 'lookup', oid: commit, times: 2},
      reply: usual => ({...usual, status: 'pending', retryAfterMs: 500})
    })
    replica.fail({operation: 'lookup', after: 2, times: 1, body: '{"version"'})
    replica.fail({operation: 'lookup', after: 3, times: 1, status: 503})
    const location = `${other.origin}/elsewhere`
    replica.fail({
      ...{operation: 'lookup', after: 4, times: 1},
      ...{status: 302, headers: {location}}
    })
    expect(await reply(replica, commit)).toMatchObject({status: 'pending'})
    expect(await reply(replica, commit)).toMatchObject({status: 'pending'})
    expect((await lookUp(replica, commit)).body).toBe('{"version"')
    expect((await lookUp(replica, commit)).status).toBe(503)
    const redirected = await lookUp(replica, commit)
    expect(redirected).toEqual({status: 302, location, body: ''})
    expect(await reply(replica, commit)).toMatchObject({status: 'hit'})
    expect(await reply(other, commit)).toMatchObject({status: 'hit'})
  })

  it('leave a client without an answer, or refuse it', async () => {
    const stalled = new Promise<void>(resolve =>
      replica.fail({operation: 'lookup', stallAt: 0, run: resolve})
    )
    const waiting = lookUp(replica, project.commit)
    const refused = expect(waiting).rejects.toThrow('socket hang up')
    await stalled
    await replica.stop()
    await refused
    await expect(lookUp(replica, project.commit)).rejects.toThrow(
      'ECONNREFUSED'
    )
  })

  it('serve a treeless checkout with submodules to plain git', async () => {
    world.github.goOffline()
    const names = project.pins.map(({repository}) => repository)
    const options = [...route(replica, names), '-c', 'protocol.version=2']
    const git = async (...args: string[]): Promise<string> =>
      world.git([...options, ...args])
    await git('init', '--quiet')
    await git('remote', 'add', 'origin', `https://github.com/${pytorch}`)
    await git(
      ...['fetch', '--quiet', '--no-tags', '--filter=tree:0', 'origin'],
      ...[project.commit, `+${project.main}:refs/remotes/origin/main`]
    )
    await git('checkout', '--quiet', project.commit)
    await git(
      ...['submodule', '--quiet', 'update', '--init', '--recursive'],
      '--filter=tree:0'
    )

    await fsck(world.workspace)
    const {repositories} = await checkoutState(world.workspace)
    expect(Object.keys(repositories)).toHaveLength(5)
    expect(replica.seen('fetch', pytorch).length).toBeGreaterThan(1)
    for (const request of replica.requests) {
      const headers = request.headers.map(([name]) => name)
      expect(headers.join()).toMatch(
        /^(?!.*generation.*generation).*generation/
      )
      expect(headers).not.toContain('authorization')
      expect(request.status).toBe(200)
    }
    expect(other.requests).toEqual([])
    expect(world.github.requests).toEqual([])
  })

  it('show refs of roots only, and never a hidden one', async () => {
    const list = async (name: string): Promise<string[]> => {
      const output = await world.git([
        ...route(replica, [name]),
        ...['ls-remote', '--quiet', `https://github.com/${name}`]
      ])
      return output.match(/refs\/\S+/g) ?? []
    }
    expect(await list(pytorch)).toEqual([
      'refs/heads/main',
      'refs/tags/v1.0',
      'refs/tags/v1.0^{}'
    ])
    expect(await list('fixtures/inner')).toEqual([])
  })

  it('keep a generation as it was', async () => {
    const name = pytorch
    const old = route(replica, [name])
    const root = await world.repository(name)
    const main = await root.commit({'README.md': 'third\n'})
    await world.publish([{repository: name, oid: main}])
    const mainAt = async (options: string[]): Promise<string> =>
      world.git([...options, 'ls-remote', `https://github.com/${name}`, 'main'])
    expect(await mainAt(old)).toContain(project.main)
    expect(await mainAt(route(replica, [name]))).toContain(main)
  })

  it('refuse requests without a live generation', async () => {
    const url = `https://github.com/${pytorch}`
    const old = route(replica, [pytorch])
    const list = async (options: string[]): Promise<string> =>
      world.git([...options, 'ls-remote', url])
    const bare = old.map(option =>
      option.replace(/extraHeader=.*/, 'extraHeader=')
    )
    await expect(list(bare)).rejects.toThrow('400')
    replica.expire(pytorch)
    await expect(list(old)).rejects.toThrow('410')
    await list(route(replica, [pytorch]))
    replica.withdraw(pytorch)
    await expect(list(route(replica, [pytorch]))).rejects.toThrow('403')
    expect(await reply(replica, project.commit)).toMatchObject({
      status: 'miss'
    })
  })

  it.each([
    ['cut', {cutAt: 60}],
    ['with a damaged pack', {corruptPack: true}],
    ['with an error status', {status: 503}]
  ])('serve packs %s', async (_, fault) => {
    replica.fail({operation: 'fetch', times: 1, ...fault})
    const [pin] = project.pins
    await expect(fetchPin(pin)).rejects.toThrow('fatal')
    expect(replica.seen('fetch', pin.repository)).toHaveLength(1)
    await fetchPin(pin)
  })

  it('end the transfers of a withdrawn repository', async () => {
    const [pin] = project.pins
    replica.fail({
      ...{operation: 'fetch', stallAt: 60},
      run: () => replica.withdraw(pin.repository)
    })
    await expect(fetchPin(pin)).rejects.toThrow('fatal')
  })

  it('fail lazy fetches only', async () => {
    const name = pytorch
    replica.fail({
      ...{operation: 'fetch', repository: name, after: 1, times: 1},
      run: () => replica.expire(name)
    })
    await clone(name)
    const old = route(replica, [name])
    const readTree = async (options: string[]): Promise<string> =>
      world.git(
        [...options, 'cat-file', '-p', 'main^{tree}'],
        path.join(world.root, 'clone')
      )
    await expect(readTree(old)).rejects.toThrow('410')
    expect(await readTree(route(replica, [name]))).toContain('README.md')
  })
})
