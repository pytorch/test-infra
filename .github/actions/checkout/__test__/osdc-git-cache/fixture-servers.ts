/* eslint-disable i18n-text/no-en */
import * as crypto from 'crypto'
import * as fs from 'fs'
import * as http from 'http'
import * as net from 'net'
import * as path from 'path'
import {once} from 'events'
import {
  contractVersion,
  generationHeader,
  handlePattern,
  ILookupReply,
  IRepoEntry,
  normalizeName,
  Profile
} from '../../lib/osdc-git-cache/types'
import {repositoryPath} from './fixture-repositories'
import {ITls, linkTree} from './fixture-tools'
import {
  FixtureServer,
  headerBytes,
  IAnswer,
  IFault,
  IRequest,
  Operation,
  text
} from './git-http-server'

/** github.com, and the proxy through which the job reaches it and nothing else. */
export class GitHub extends FixtureServer {
  /** Every `host:port` the proxy was asked for, and the URLs of plain HTTP. */
  readonly connections: string[] = []
  /** Headers between git and the proxy, both ways, of opened tunnels. */
  tunnelBytes = 0
  readonly directory: string
  private online = true
  private readonly proxy = http.createServer()
  private readonly sockets = new Set<net.Socket>()

  constructor(tls: ITls, directory: string) {
    super(tls)
    this.directory = directory
    this.proxy.on('request', (request, response) => {
      this.connections.push(request.url ?? '')
      response.writeHead(403).end()
    })
    this.proxy.on('connect', (request, client: net.Socket) => {
      this.connections.push(request.url ?? '')
      if (request.url !== 'github.com:443' || !this.online) {
        client.end('HTTP/1.1 403 Forbidden\r\n\r\n')
        return
      }
      const {port} = this.server.address() as net.AddressInfo
      const upstream = net.connect(port, '127.0.0.1', () => {
        const answer = 'HTTP/1.1 200 Connection established\r\n\r\n'
        this.tunnelBytes += headerBytes(request) + answer.length
        client.write(answer)
        client.pipe(upstream).pipe(client)
      })
      this.join(client, upstream)
      this.join(upstream, client)
    })
  }

  /** The URL of the proxy. */
  async start(): Promise<string> {
    await this.listen('127.0.0.1')
    this.proxy.listen(0, '127.0.0.1')
    await once(this.proxy, 'listening')
    const {port} = this.proxy.address() as net.AddressInfo
    return `http://127.0.0.1:${port}`
  }

  /** Hosts other than github.com that somebody tried to reach through the proxy. */
  strangers(): string[] {
    return this.connections.filter(host => host !== 'github.com:443')
  }

  goOffline(): void {
    this.online = false
    for (const socket of this.sockets) {
      socket.destroy()
    }
  }

  goOnline(): void {
    this.online = true
  }

  async close(): Promise<void> {
    this.goOffline()
    const closed = once(this.proxy, 'close')
    this.proxy.close()
    this.proxy.closeAllConnections()
    await closed
    await super.close()
  }

  protected describe(
    url: string
  ): Pick<IRequest, 'operation' | 'repository' | 'oid'> {
    const [, name = '', operation = ''] =
      /^\/([^/]+\/[^/]+)\/(info\/refs\?service=git-upload-pack|git-upload-pack)$/.exec(
        url
      ) ?? []
    return {
      operation: gitOperation(operation),
      repository: normalizeName(name),
      oid: ''
    }
  }

  protected serve(request: IRequest): IAnswer | string {
    if (request.operation === 'other') {
      return text(404, 'Not Found')
    }
    const directory = repositoryPath(this.directory, request.repository)
    return fs.existsSync(directory)
      ? directory
      : {
          ...text(401, 'Repository not found.'),
          headers: {'WWW-Authenticate': 'Basic realm="GitHub"'}
        }
  }

  private join(socket: net.Socket, other: net.Socket): void {
    this.sockets.add(socket)
    socket.on('error', () => other.destroy())
    socket.on('close', () => {
      this.sockets.delete(socket)
      other.destroy()
    })
  }
}

function gitOperation(suffix: string): Operation {
  if (suffix === 'git-upload-pack') {
    return 'fetch'
  }
  return suffix.startsWith('info/refs') ? 'discovery' : 'other'
}

interface ICachedRepository {
  entry: IRepoEntry
  isRoot: boolean
  pins: Set<string>
  main: string
  observedAt: number
  /** The view that lookups hand out. */
  generation: string
  withdrawn: boolean
}

interface IView {
  repository: string
  directory: string
}

/** One replica of the cache. It knows what publish() told it, and nothing else. */
export class Replica extends FixtureServer {
  origin = ''
  private readonly directory: string
  private readonly host: string
  private readonly roots: IRepoEntry[]
  private readonly repositories = new Map<string, ICachedRepository>()
  private readonly views = new Map<string, IView>()

  constructor(
    tls: ITls,
    options: {directory: string; host: string; roots: IRepoEntry[]}
  ) {
    super(tls)
    this.directory = options.directory
    this.host = options.host
    this.roots = options.roots
  }

  async start(): Promise<void> {
    this.origin = `https://${this.host}:${await this.listen(this.host)}`
  }

  /** The URL of a repository's git remote. */
  remote(name: string): string {
    return `${this.origin}/v1/git/${this.find(name).entry.repoId}.git`
  }

  /** The generation that lookups hand out now. */
  generation(name: string): string {
    return this.find(name).generation
  }

  /**
   * Makes a new generation out of what the bare repository at `source` holds
   * now. Of a root, the tips of the branches it serves can be looked up too.
   */
  publish(
    name: string,
    oid: string,
    source: string,
    refs: Map<string, string>
  ): void {
    const wanted = normalizeName(name)
    const root = this.roots.find(entry => normalizeName(entry.name) === wanted)
    const known = this.repositories.get(wanted)
    const pins = new Set([...(known?.pins ?? []), oid])
    const entry = root ?? {
      repoId: `dep-${wanted.replace(/[^a-z0-9]/g, '-')}`,
      name,
      aliases: []
    }
    const generation = newGeneration()
    const directory = path.join(
      this.directory,
      generation,
      `${entry.repoId}.git`
    )
    linkTree(path.join(source, 'objects'), path.join(directory, 'objects'))
    fs.mkdirSync(path.join(directory, 'refs'))
    fs.writeFileSync(path.join(directory, 'HEAD'), 'ref: refs/heads/main\n')
    const served = new Map(
      [...pins].map((pin): [string, string] => [`refs/osdc/pins/${pin}`, pin])
    )
    for (const [ref, tip] of root ? refs : []) {
      if (/^refs\/(heads\/(main$|release\/)|tags\/)/.test(ref)) {
        served.set(ref, tip)
        if (ref.startsWith('refs/heads/')) {
          pins.add(tip)
        }
      }
    }
    fs.writeFileSync(
      path.join(directory, 'packed-refs'),
      [...served]
        .sort(([a], [b]) => (a < b ? -1 : 1))
        .map(([ref, tip]) => `${tip} ${ref}\n`)
        .join('')
    )
    this.views.set(generation, {repository: wanted, directory})
    this.repositories.set(wanted, {
      ...{entry, pins, generation, isRoot: !!root, withdrawn: false},
      main: refs.get('refs/heads/main') ?? '',
      observedAt: Math.floor(Date.now() / 1000)
    })
  }

  /** Ends every generation handed out so far. The next lookup gets a new one. */
  expire(name: string): void {
    const repository = this.find(name)
    const {directory} = this.views.get(repository.generation) as IView
    for (const [generation, view] of this.views) {
      if (view.repository === normalizeName(name)) {
        this.views.delete(generation)
      }
    }
    repository.generation = newGeneration()
    this.views.set(repository.generation, {
      repository: normalizeName(name),
      directory
    })
  }

  /** As when GitHub no longer serves the repository: running transfers end too. */
  withdraw(name: string): void {
    this.find(name).withdrawn = true
    this.cutTransfers(normalizeName(name))
  }

  protected describe(
    url: string
  ): Pick<IRequest, 'operation' | 'repository' | 'oid'> {
    const [, lookedUp, oid = ''] =
      /^\/v1\/lookup\/([^/?]*)\/([^/?]*)/.exec(url) ?? []
    const [, fetched, suffix = ''] =
      /^\/v1\/git\/([\w-]+)\.git\/(info\/refs\?service=git-upload-pack|git-upload-pack)$/.exec(
        url
      ) ?? []
    const repoId = lookedUp ?? fetched ?? ''
    return {
      operation: lookedUp === undefined ? gitOperation(suffix) : 'lookup',
      repository: normalizeName(this.byId(repoId)?.entry.name ?? repoId),
      oid
    }
  }

  protected serve(request: IRequest, fault?: IFault): IAnswer | string {
    if (request.operation === 'other') {
      return text(404, 'not found')
    }
    if (request.operation === 'lookup') {
      return this.lookup(request, fault)
    }
    const handles = request.headers.filter(
      ([name]) => name === generationHeader.toLowerCase()
    )
    if (handles.length !== 1 || !handlePattern.test(handles[0][1])) {
      return text(400, `want one ${generationHeader} header`)
    }
    const view = this.views.get(handles[0][1])
    if (view?.repository !== request.repository) {
      return text(410, 'unknown or expired generation')
    }
    return this.find(view.repository).withdrawn
      ? text(403, 'the repository was withdrawn')
      : view.directory
  }

  private lookup(request: IRequest, fault?: IFault): IAnswer {
    const [, repoId, oid, profile] =
      /^\/v1\/lookup\/([\w-]+)\/([0-9a-f]{40})\?profile=(pin|pin-main|pin-main-tags)$/.exec(
        request.url
      ) ?? []
    if (!profile) {
      return text(400, 'malformed lookup')
    }
    const usual = this.reply(repoId, oid, profile as Profile)
    return {
      ...text(200, JSON.stringify(fault?.reply ? fault.reply(usual) : usual)),
      headers: {'Content-Type': 'application/json', 'Cache-Control': 'no-store'}
    }
  }

  private reply(repoId: string, oid: string, profile: Profile): ILookupReply {
    const repository = this.byId(repoId)
    const isRoot = this.roots.some(root => root.repoId === repoId)
    const dependencies = [...this.repositories.values()]
      .filter(other => isRoot && !other.isRoot && !other.withdrawn)
      .map(({entry, pins}) => ({...entry, pins: [...pins]}))
    const usual: ILookupReply = {
      ...{version: contractVersion, repoId, oid, profile, dependencies},
      ...{status: 'miss', generation: null, main: null},
      ...{tagsComplete: false, retryAfterMs: null}
    }
    const wantsMain = profile !== 'pin'
    if (
      !repository?.pins.has(oid) ||
      repository.withdrawn ||
      (wantsMain && !(repository.isRoot && repository.main))
    ) {
      return usual
    }
    return {
      ...usual,
      status: 'hit',
      generation: repository.generation,
      main: wantsMain
        ? {
            oid: repository.main,
            observedAt: repository.observedAt,
            refresh: 'fresh'
          }
        : null,
      tagsComplete: profile === 'pin-main-tags'
    }
  }

  private byId(repoId: string): ICachedRepository | undefined {
    return [...this.repositories.values()].find(
      ({entry}) => entry.repoId === repoId
    )
  }

  private find(name: string): ICachedRepository {
    const repository = this.repositories.get(normalizeName(name))
    if (!repository) {
      throw new Error(`${name} was never published to ${this.origin}`)
    }
    return repository
  }
}

function newGeneration(): string {
  return `g${crypto.randomBytes(16).toString('hex')}`
}
