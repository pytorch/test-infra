import * as core from '@actions/core'
import * as fs from 'fs'
import * as http from 'http'
import * as https from 'https'
import * as net from 'net'
import * as os from 'os'
import * as path from 'path'
import {once} from 'events'
import {
  ILookupRequest,
  LookupClient
} from '../../lib/osdc-git-cache/lookup-client'
import {ILookupReply} from '../../lib/osdc-git-cache/types'
import {ITls} from './fixture-tools'

export type Handler = (
  request: http.IncomingMessage,
  response: http.ServerResponse
) => void
export type Json = Record<string, unknown>

const fixtures = path.join(__dirname, 'fixtures', 'v1')
export const lookupFixtures = fs
  .readdirSync(fixtures)
  .filter(name => name.startsWith('lookup_'))

export function fixture(name: string): ILookupReply & Json {
  return JSON.parse(fs.readFileSync(path.join(fixtures, name), 'utf8'))
}

export function questionOf(reply: ILookupReply): ILookupRequest {
  const {repoId, oid, profile} = reply
  return {repoId, oid, profile, wait: false}
}

export const hit = fixture('lookup_hit_pin_main_fresh.json')
export const stale = fixture('lookup_hit_pin_main_transient.json')
export const pending = fixture('lookup_pending.json')
export const busy = fixture('lookup_busy.json')
export const miss = fixture('lookup_miss_root_with_deps.json')
export const question = {...questionOf(hit), wait: true}

/** Time passes only in sleep() and where a test says so. */
export class FakeClock {
  time = 1000
  jitter = 0.5
  readonly sleeps: number[] = []

  now(): number {
    return this.time
  }

  async sleep(ms: number): Promise<void> {
    this.sleeps.push(ms)
    this.time += ms
  }

  random(): number {
    return this.jitter
  }
}

export const answer =
  (reply: unknown): Handler =>
  (_, response) =>
    response.end(JSON.stringify(reply))
export const reset: Handler = request => request.socket.destroy()

export class Replica {
  readonly requests: http.IncomingMessage[] = []
  /** The answers to the first requests; the last one is repeated. */
  answers: Handler[] = [answer(miss)]
  url = ''
  private readonly server: https.Server

  constructor(tls: ITls, onRequest: (url: string) => void = () => undefined) {
    this.server = https.createServer(tls, (request, response) => {
      const turn = Math.min(this.requests.length, this.answers.length - 1)
      this.requests.push(request)
      onRequest(this.url)
      this.answers[turn](request, response)
    })
  }

  async listen(): Promise<void> {
    this.server.listen(0, '127.0.0.1')
    await once(this.server, 'listening')
    const {port} = this.server.address() as net.AddressInfo
    this.url = `https://127.0.0.1:${port}`
  }

  async close(): Promise<void> {
    this.server.close()
    this.server.closeAllConnections()
    await once(this.server, 'close')
  }
}

/** Replicas, and clients of them that share a clock and a ledger. */
export class LookupFixture {
  readonly clock = new FakeClock()
  readonly directory = fs.mkdtempSync(path.join(os.tmpdir(), 'lookup-'))
  readonly debug = jest.spyOn(core, 'debug').mockImplementation()
  ledger = path.join(this.directory, 'ledger.json')
  /** The replicas of new clients, as configured. */
  configured: Replica[] = []
  /** Whom the clients asked, in order. */
  asked: string[] = []
  private readonly replicas: Replica[] = []
  private readonly clients: LookupClient[] = []

  constructor(private readonly tls: ITls) {}

  async startReplica(tls = this.tls): Promise<Replica> {
    const replica = new Replica(tls, url => this.asked.push(url))
    await replica.listen()
    this.replicas.push(replica)
    return replica
  }

  /** Replicas in the order in which the question goes to them. */
  async start(...answers: Handler[][]): Promise<Replica[]> {
    this.configured = await Promise.all(
      answers.map(async () => this.startReplica())
    )
    this.asked = []
    await this.newClient().find({...question, wait: false})
    const byTurn = [...this.configured].sort(
      (a, b) => this.asked.indexOf(a.url) - this.asked.indexOf(b.url)
    )
    for (const [i, replica] of byTurn.entries()) {
      replica.answers = answers[i]
      replica.requests.length = 0
    }
    this.asked = []
    fs.rmSync(this.ledger, {force: true})
    return byTurn
  }

  /**
   * Puts the client's timeouts on the fake clock. What it returns makes a
   * handler answer after so many milliseconds, unless the client gave up.
   */
  slowReplies(): (ms: number, handler: Handler) => Handler {
    let due = Infinity
    let giveUp = (): void => undefined
    const setTimer = (callback: () => void, ms = 0): NodeJS.Timeout => {
      due = this.clock.time + ms
      giveUp = callback
      return undefined as unknown as NodeJS.Timeout
    }
    jest
      .spyOn(global, 'setTimeout')
      .mockImplementation(setTimer as typeof setTimeout)
    return (ms, handler) =>
      (...exchange) => {
        const answered = this.clock.time + ms < due
        this.clock.time = answered ? this.clock.time + ms : due
        answered ? handler(...exchange) : giveUp()
      }
  }

  newClient(of = this.configured, ca = this.tls.ca): LookupClient {
    const client = new LookupClient(
      {
        replicas: of.map(({url}) => url),
        roots: [],
        maxStaleMainSeconds: 43200,
        caPath: '',
        ca
      },
      this.ledger,
      this.clock
    )
    this.clients.push(client)
    return client
  }

  async close(): Promise<void> {
    for (const client of this.clients) {
      client.close()
    }
    await Promise.all(this.replicas.map(async replica => replica.close()))
    await fs.promises.rm(this.directory, {recursive: true})
    jest.restoreAllMocks()
  }
}
