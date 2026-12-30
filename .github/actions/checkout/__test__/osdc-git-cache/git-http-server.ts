import * as http from 'http'
import * as https from 'https'
import * as net from 'net'
import * as path from 'path'
import * as zlib from 'zlib'
import {spawn} from 'child_process'
import {once} from 'events'
import {Readable} from 'stream'
import {ILookupReply, normalizeName} from '../../lib/osdc-git-cache/types'
import {bareEnvironment, Environment, gitDirectory, ITls} from './fixture-tools'

export type Operation = 'lookup' | 'discovery' | 'ls-refs' | 'fetch' | 'other'

/** One request that reached a server. Bytes are without TLS and chunk framing. */
export interface IRequest {
  operation: Operation
  /** Normalized `owner/repo`; the repository id when a replica does not know it. */
  repository: string
  oid: string
  method: string
  url: string
  /** Names in lower case, in the order and as often as they were sent. */
  headers: [string, string][]
  status: number
  headerBytesIn: number
  headerBytesOut: number
  bodyBytesIn: number
  bodyBytesOut: number
  /** Sizes and line ends of the chunks of the answer. */
  framingBytesOut: number
}

/** What goes wrong, for the requests that have all the given properties. */
export interface IFault {
  operation?: Operation
  repository?: string
  oid?: string
  /** Matching requests served as usual first. */
  after?: number
  /** Matching requests that then get the fault; all when absent. */
  times?: number
  /** Called when the fault takes effect: at the cut or stall, else before the answer. */
  run?: () => unknown
  status?: number
  headers?: http.OutgoingHttpHeaders
  body?: string
  /** Makes another lookup reply out of the usual one. */
  reply?: (usual: ILookupReply) => unknown
  /** Ends the connection after so many body bytes. A shorter answer is an error. */
  cutAt?: number
  /** Sends nothing more after so many body bytes; 0: not even a status. */
  stallAt?: number
  corruptPack?: boolean
}

export interface IAnswer {
  status: number
  headers?: http.OutgoingHttpHeaders
  body: Buffer[] | Readable
}

export const text = (status: number, body: string): IAnswer => ({
  status,
  body: [Buffer.from(body)]
})

export abstract class FixtureServer {
  readonly requests: IRequest[] = []
  protected readonly server: https.Server
  private readonly faults: {fault: IFault; matched: number}[] = []
  private readonly transfers = new Set<{
    repository: string
    response: http.ServerResponse
  }>()
  private readonly errors: unknown[] = []

  constructor(tls: ITls) {
    this.server = https.createServer(tls, async (request, response) => {
      try {
        await this.exchange(request, response)
      } catch (error) {
        this.errors.push(error)
        response.destroy()
      }
    })
  }

  protected abstract describe(
    url: string
  ): Pick<IRequest, 'operation' | 'repository' | 'oid'>

  /** An answer, or the bare repository that git is to serve. */
  protected abstract serve(request: IRequest, fault?: IFault): IAnswer | string

  async listen(host: string): Promise<number> {
    this.server.listen(0, host)
    await once(this.server, 'listening')
    return (this.server.address() as net.AddressInfo).port
  }

  /** From now on nobody can connect, and who was connected no longer is. */
  async stop(): Promise<void> {
    if (this.server.listening) {
      const closed = once(this.server, 'close')
      this.server.close()
      this.server.closeAllConnections()
      await closed
    }
  }

  async close(): Promise<void> {
    await this.stop()
    if (this.errors.length) {
      throw this.errors[0]
    }
  }

  fail(fault: IFault): void {
    this.faults.push({fault, matched: 0})
  }

  recover(): void {
    this.faults.length = 0
  }

  seen(operation?: Operation, repository?: string): IRequest[] {
    return this.requests.filter(request =>
      matchesRequest({operation, repository}, request)
    )
  }

  protected cutTransfers(repository: string): void {
    for (const transfer of this.transfers) {
      if (transfer.repository === repository) {
        transfer.response.destroy()
      }
    }
  }

  private takeFault(request: IRequest): IFault | undefined {
    const matching = this.faults.filter(({fault}) =>
      matchesRequest(fault, request)
    )
    for (const entry of matching) {
      entry.matched++
    }
    return matching.find(
      ({fault: {after = 0, times = Infinity}, matched}) =>
        matched > after && matched <= after + times
    )?.fault
  }

  private async exchange(
    incoming: http.IncomingMessage,
    response: http.ServerResponse
  ): Promise<void> {
    const gone = new Promise<void>(resolve => response.once('close', resolve))
    const chunks: Buffer[] = []
    try {
      for await (const chunk of incoming) {
        chunks.push(chunk)
      }
    } catch {
      return // The client left before it had sent its whole request.
    }
    const sent = Buffer.concat(chunks)
    const body =
      incoming.headers['content-encoding'] === 'gzip'
        ? zlib.gunzipSync(sent)
        : sent
    const {method = '', url = ''} = incoming
    const headers = headersOf(incoming)
    const request: IRequest = {
      ...this.describe(url),
      ...{method, url, headers, status: 0},
      headerBytesIn: headerBytes(incoming),
      headerBytesOut: 0,
      bodyBytesIn: sent.length,
      bodyBytesOut: 0,
      framingBytesOut: 0
    }
    if (
      request.operation === 'fetch' &&
      body.subarray(0, 64).includes('command=ls-refs')
    ) {
      request.operation = 'ls-refs'
    }
    this.requests.push(request)

    const fault = this.takeFault(request)
    const breaksOff =
      fault && (fault.cutAt !== undefined || fault.stallAt !== undefined)
    if (fault && !breaksOff) {
      await fault.run?.()
    }
    const served =
      fault?.status || fault?.body !== undefined
        ? {
            ...text(fault.status ?? 200, fault.body ?? ''),
            headers: fault.headers
          }
        : this.serve(request, fault)
    const answer =
      typeof served === 'string'
        ? await runBackend(served, request, body, response)
        : served
    const transfer = {repository: request.repository, response}
    this.transfers.add(transfer)
    try {
      await send(response, request, answer, fault, gone)
    } finally {
      this.transfers.delete(transfer)
    }
  }
}

function headersOf({rawHeaders}: http.IncomingMessage): [string, string][] {
  return rawHeaders.flatMap((name, i): [string, string][] =>
    i % 2 ? [] : [[name.toLowerCase(), rawHeaders[i + 1]]]
  )
}

/** The size of a request without its body. */
export function headerBytes(request: http.IncomingMessage): number {
  return headersOf(request).reduce(
    (sum, [name, value]) => sum + name.length + value.length + 4,
    `${request.method} ${request.url} HTTP/1.1\r\n\r\n`.length
  )
}

function matchesRequest(
  wanted: Pick<IFault, 'operation' | 'repository' | 'oid'>,
  request: IRequest
): boolean {
  return (
    (!wanted.operation || wanted.operation === request.operation) &&
    (!wanted.repository ||
      normalizeName(wanted.repository) === request.repository) &&
    (!wanted.oid || wanted.oid === request.oid)
  )
}

async function send(
  response: http.ServerResponse,
  request: IRequest,
  answer: IAnswer,
  fault: IFault | undefined,
  gone: Promise<void>
): Promise<void> {
  const limit = fault?.cutAt ?? fault?.stallAt ?? Infinity
  const breakOff = async (): Promise<void> => {
    await fault?.run?.()
    if (fault?.cutAt === undefined) {
      await gone
    }
    response.destroy()
  }
  if (limit === 0) {
    return breakOff()
  }
  request.status = answer.status
  response.writeHead(answer.status, answer.headers)
  request.headerBytesOut = String(Reflect.get(response, '_header')).length
  const body = fault?.corruptPack ? await corruptPack(answer.body) : answer.body
  for await (const chunk of body) {
    const part = chunk.subarray(0, limit - request.bodyBytesOut)
    request.bodyBytesOut += part.length
    if (part.length) {
      request.framingBytesOut += part.length.toString(16).length + 4
    }
    // Its callback runs once the bytes are on their way, or the client is gone.
    await new Promise(resolve => response.write(part, resolve))
    if (response.destroyed || request.bodyBytesOut >= limit) {
      break
    }
  }
  if (response.destroyed) {
    return
  }
  if (request.bodyBytesOut >= limit) {
    return breakOff()
  }
  if (limit !== Infinity) {
    throw new Error(
      `An answer of ${request.bodyBytesOut} bytes was to break off after ${limit}`
    )
  }
  request.framingBytesOut += 5
  response.end()
  await gone
}

async function corruptPack(body: IAnswer['body']): Promise<Buffer[]> {
  const chunks: Buffer[] = []
  for await (const chunk of body) {
    chunks.push(chunk)
  }
  const whole = Buffer.concat(chunks)
  const pack = whole.indexOf('PACK')
  if (pack >= 0) {
    whole[pack + 20] ^= 0xff
  }
  return [whole]
}

/** Runs git http-backend, with the settings of the service, until it ends or the client is gone. */
async function runBackend(
  directory: string,
  request: IRequest,
  body: Buffer,
  response: http.ServerResponse
): Promise<IAnswer> {
  const settings = [
    ['uploadpack.allowFilter', 'true'],
    ['uploadpack.allowAnySHA1InWant', 'true'],
    ['transfer.hideRefs', 'refs/osdc/'],
    ['http.receivepack', 'false']
  ]
  const [, operation, query] =
    /\/(info\/refs|git-upload-pack)(?:\?(.*))?$/.exec(request.url) ?? []
  const env: Environment = {
    ...bareEnvironment,
    GIT_HTTP_EXPORT_ALL: '1',
    GIT_PROJECT_ROOT: path.dirname(directory),
    PATH_INFO: `/${path.basename(directory)}/${operation}`,
    QUERY_STRING: query ?? '',
    REQUEST_METHOD: request.method,
    REMOTE_ADDR: '127.0.0.1',
    CONTENT_LENGTH: String(body.length),
    CONTENT_TYPE: new Map(request.headers).get('content-type'),
    GIT_PROTOCOL: new Map(request.headers).get('git-protocol'),
    GIT_CONFIG_COUNT: String(settings.length)
  }
  for (const [i, [key, value]] of settings.entries()) {
    env[`GIT_CONFIG_KEY_${i}`] = key
    env[`GIT_CONFIG_VALUE_${i}`] = value
  }
  const child = spawn(path.join(gitDirectory, 'git-http-backend'), [], {
    env,
    stdio: ['pipe', 'pipe', 'ignore']
  })
  response.once('close', () => child.kill())
  // git need not read all of a request it refuses.
  child.stdin.on('error', () => undefined)
  child.stdin.end(body)

  const output = child.stdout[Symbol.asyncIterator]()
  let head = Buffer.alloc(0)
  while (!head.includes('\r\n\r\n')) {
    const {value, done} = await output.next()
    if (done) {
      return text(500, 'git did not answer')
    }
    head = Buffer.concat([head, value])
  }
  const end = head.indexOf('\r\n\r\n')
  const headers = Object.fromEntries(
    head
      .toString('latin1', 0, end)
      .split('\r\n')
      .map(line => line.split(/: (.*)/, 2))
  )
  const {Status: status = '200', ...others} = headers
  return {
    status: parseInt(status),
    headers: others,
    body: Readable.from(
      (async function* () {
        yield head.subarray(end + 4)
        yield* {[Symbol.asyncIterator]: () => output}
      })()
    )
  }
}
