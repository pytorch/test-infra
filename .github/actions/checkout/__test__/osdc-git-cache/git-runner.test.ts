import * as core from '@actions/core'
import * as exec from '@actions/exec'
import * as fs from 'fs'
import * as http from 'http'
import * as io from '@actions/io'
import * as net from 'net'
import * as os from 'os'
import * as path from 'path'
import {once} from 'events'
import {spawn} from 'child_process'
import {
  GitTimeoutError,
  IRunOptions,
  runGit
} from '../../lib/osdc-git-cache/git-runner'
import {Telemetry, TrafficCounter} from '../../lib/osdc-git-cache/telemetry'
import {bareEnvironment, ITls, lines, makeTls, run} from './fixture-tools'
import {openRepository} from './fixture-repositories'
import {FixtureServer, IRequest} from './git-http-server'

const noTraffic = {requests: 0, headerBytes: 0, bodyBytes: 0}
const notMeasured = {requests: null, headerBytes: null, bodyBytes: null}

let directory: string
let output: jest.SpyInstance
let debug: jest.SpyInstance

function printed(): string {
  return Buffer.concat(
    output.mock.calls.map(([data]) => Buffer.from(data))
  ).toString()
}

async function script(text: string): Promise<string> {
  const file = path.join(
    directory,
    `script-${fs.readdirSync(directory).length}`
  )
  await fs.promises.writeFile(file, `#!/bin/bash\n${text}\n`, {mode: 0o700})
  return file
}

async function runScript(
  text: string,
  options: Partial<IRunOptions> = {}
): Promise<number> {
  const counter = new TrafficCounter()
  return runGit(await script(text), [], {counter, silent: true, ...options})
}

function isAlive(pid: number): boolean {
  try {
    // A process that nobody has waited for yet still has an entry.
    return !/^State:\s+Z/m.test(fs.readFileSync(`/proc/${pid}/status`, 'utf8'))
  } catch {
    return false
  }
}

beforeEach(async () => {
  directory = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'runner-'))
  output = jest.spyOn(process.stdout, 'write').mockReturnValue(true)
  debug = jest.spyOn(core, 'debug').mockImplementation()
})

afterEach(async () => {
  jest.restoreAllMocks()
  await fs.promises.rm(directory, {recursive: true})
})

describe('runGit', () => {
  it.each([
    ['success', 'echo out; printf tail', {}],
    ['a warning', 'echo err >&2; printf tail >&2', {}],
    ['a failure', 'echo out; exit 3', {}],
    ['an ignored failure', 'exit 3', {ignoreReturnCode: true}],
    ['silence', 'echo out; echo err >&2', {silent: true}],
    ['a missing directory', 'exit 0', {cwd: '/nonexistent'}]
  ])('looks like exec.exec() in case of %s', async (_, text, options) => {
    const file = await script(text)
    const args = ['fetch', 'a b']
    const observe = async (
      start: (all: exec.ExecOptions) => Promise<number>
    ): Promise<unknown> => {
      output.mockClear()
      const seen: Record<string, string[]> = {}
      const listeners = Object.fromEntries(
        ['stdout', 'stderr', 'stdline', 'errline'].map(name => [
          name,
          (data: Buffer | string) =>
            void (seen[name] = [...(seen[name] ?? []), String(data)])
        ])
      )
      const result = await start({...options, listeners}).catch(
        error => error.message
      )
      // The pipes decide how output is split into pieces.
      for (const name of ['stdout', 'stderr']) {
        seen[name] = [(seen[name] ?? []).join('')]
      }
      return {result, seen, printed: printed()}
    }
    const expected = await observe(async all => exec.exec(file, args, all))
    const actual = await observe(async all =>
      runGit(file, args, {...all, counter: new TrafficCounter()})
    )
    expect(actual).toEqual(expected)
  })

  it('shows other arguments than it runs, and a note', async () => {
    const file = await script('echo "$@"')
    await runGit(
      file,
      ['secret'],
      {counter: new TrafficCounter(), note: 'from the cache'},
      ['shown']
    )
    expect(printed()).toBe(`[command]${file} shown (from the cache)\nsecret\n`)
  })

  it('says why git did not start', async () => {
    const counter = new TrafficCounter()
    await expect(runGit('/nonexistent', [], {counter})).rejects.toThrow(
      /error when attempting to execute the process '\/nonexistent'.*ENOENT/
    )
  })

  it('reports a git that was killed as a shell does', async () => {
    const options = {ignoreReturnCode: true}
    expect(await runScript('kill -KILL $$', options)).toBe(137)
    await expect(runScript('kill -KILL $$')).rejects.toThrow('exit code 137')
  })

  it('passes much output and split characters on whole', async () => {
    let size = 0
    let count = 0
    const stdout = (data: Buffer): void => void (size += data.length)
    const stdline = (line: string): void =>
      void (count += line === 'äöü€' ? 1 : 0)
    await runScript('yes äöü€ | head -n 2000000', {
      listeners: {stdout, stdline}
    })
    expect(size).toBe(2000000 * 10)
    expect(count).toBe(2000000)
  })

  it('goes on after a listener of lines failed', async () => {
    const stdline = jest.fn(() => {
      throw new Error('synthetic')
    })
    await runScript('echo a; echo b', {listeners: {stdline}})
    expect(stdline).toHaveBeenCalledTimes(2)
    expect(debug).toHaveBeenCalledWith(expect.stringContaining('synthetic'))
  })

  it('gives git no input', async () => {
    expect(await runScript('! read')).toBe(0)
  })

  it('sets the trace and drops what would change it', async () => {
    const file = path.join(directory, 'environment')
    await runScript(`export -p | grep -o "GIT_.*" > ${file}`, {
      env: {
        PATH: process.env['PATH'] ?? '',
        GIT_CURL_VERBOSE: '1',
        GIT_TRACE_BARE: '1',
        GIT_TRACE_CURL: '/dev/stderr',
        GIT_TRACE_CURL_COMPONENTS: 'data',
        GIT_TRACE_CURL_NO_DATA: '1',
        GIT_TRACE_REDACT: '0',
        GIT_TERMINAL_PROMPT: '0'
      }
    })
    expect(lines(fs.readFileSync(file, 'utf8')).sort()).toEqual([
      'GIT_TERMINAL_PROMPT="0"',
      'GIT_TRACE_CURL="3"',
      'GIT_TRACE_REDACT="1"'
    ])
  })

  it('does not wait for a process that git left behind', async () => {
    const stdline = jest.fn()
    const started = Date.now()
    await runScript('sleep 60 & echo $!', {listeners: {stdline}})
    expect(Date.now() - started).toBeLessThan(5000)
    const [[pid]] = stdline.mock.calls
    expect(isAlive(Number(pid))).toBe(true)
    process.kill(Number(pid))
  })

  it.each<[string, string, unknown]>([
    ['nothing', 'exit 0', noTraffic],
    ['garbage', 'head -c 3000000 /dev/urandom >&3', notMeasured],
    ['other text', 'echo "fatal: Send header: GET " >&3', notMeasured],
    ['a closed trace', 'exec 3>&-', noTraffic]
  ])('counts %s', async (_, text, traffic) => {
    const counter = new TrafficCounter()
    expect(await runScript(text, {counter})).toBe(0)
    expect(counter.traffic).toEqual(traffic)
  })

  it('succeeds although the counter fails', async () => {
    const counter = new TrafficCounter()
    jest.spyOn(counter, 'push').mockImplementation(() => {
      throw new Error('synthetic')
    })
    expect(await runScript('seq 100000 >&3', {counter})).toBe(0)
    expect(counter.traffic).toEqual(notMeasured)
  })

  it('ends the whole group at the limit', async () => {
    const file = path.join(directory, 'pid')
    const started = Date.now()
    const running = runScript(
      `(trap '' TERM; echo $BASHPID > ${file}; while :; do sleep 0.1; done) &
       wait`,
      {limits: {connectMs: 100, totalMs: 500}}
    )
    await expect(running).rejects.toThrow(GitTimeoutError)
    await expect(running).rejects.toThrow('did not finish within 500 ms')
    expect(Date.now() - started).toBeGreaterThanOrEqual(2400)
    expect(Date.now() - started).toBeLessThan(4500)
    // Once killed, it exists until its new parent has collected it.
    const pid = Number(fs.readFileSync(file, 'utf8'))
    while (isAlive(pid)) {
      await new Promise(resolve => setTimeout(resolve, 20))
    }
  })

  it('reports the limit when git ends well on SIGTERM', async () => {
    const running = runScript(
      `trap 'exit 0' TERM; while :; do sleep 0.05; done`,
      {limits: {connectMs: 100, totalMs: 300}, ignoreReturnCode: true}
    )
    await expect(running).rejects.toThrow(GitTimeoutError)
  })

  it('limits each attempt to connect', async () => {
    const row = '22:20:57.646114 http.c:849              '
    const trying = `echo '${row}== Info:   Trying 127.0.0.1:1...' >&3`
    const sending = `echo '${row}=> Send header, 0000000018 bytes (0x00000012)
${row}=> Send header: GET / HTTP/1.1' >&3`
    const attempt = `${trying}; sleep 0.3; ${sending}`
    const limits = {connectMs: 500, totalMs: 10000}
    expect(await runScript(`${attempt}; sleep 0.6`, {limits})).toBe(0)
    expect(
      await runScript(`${attempt}; ${attempt}; ${attempt}`, {limits})
    ).toBe(0)
    await expect(
      runScript(`${attempt}; ${trying}; sleep 5`, {limits})
    ).rejects.toThrow('did not connect within 500 ms')
  })

  it.each(['SIGINT', 'SIGTERM'] as const)(
    'ends git, then itself, on %s',
    async signal => {
      const pids = path.join(directory, 'pids')
      const git = await script(
        `(trap '' TERM INT; echo $BASHPID; while :; do sleep 0.1; done) > ${pids} &
         echo ready; wait`
      )
      const library = path.join(__dirname, '../../lib/osdc-git-cache')
      const child = spawn(
        process.execPath,
        [
          '-e',
          `const {runGit} = require('${library}/git-runner')
           const {TrafficCounter} = require('${library}/telemetry')
           runGit('${git}', [], {counter: new TrafficCounter()})
             .finally(() => console.log('went on'))`
        ],
        {env: bareEnvironment, stdio: ['ignore', 'pipe', 'inherit']}
      )
      let text = ''
      child.stdout.on('data', data => {
        if (!text.includes('ready') && String(data).includes('ready')) {
          setTimeout(() => child.kill(signal), 200)
        }
        text += data
      })
      const [, endedBy] = await once(child, 'close')
      expect(endedBy).toBe(signal)
      expect(text).not.toContain('went on')
      const pid = Number(fs.readFileSync(pids, 'utf8'))
      expect(pid).toBeGreaterThan(0)
      expect(isAlive(pid)).toBe(false)
    }
  )

  it('leaves no signal handler behind', async () => {
    const count = (): number[] =>
      ['SIGINT', 'SIGTERM'].map(name => process.listenerCount(name))
    const before = count()
    await runScript('exit 0')
    await runScript('exit 1').catch(() => undefined)
    expect(count()).toEqual(before)
  })
})

/** Serves one repository, and knows what its answers take beyond the bodies themselves. */
class GitServer extends FixtureServer {
  framingBytes = 0
  isChunked = true

  constructor(
    tls: ITls,
    private readonly repository: string
  ) {
    super(tls)
    this.server.prependListener(
      'request',
      (_: http.IncomingMessage, response: http.ServerResponse) => {
        response.useChunkedEncodingByDefault = this.isChunked
        const write = response.write.bind(response)
        const countingWrite = (chunk: Buffer, sent: () => void): boolean => {
          if (this.isChunked && chunk.length) {
            this.framingBytes += chunk.length.toString(16).length + 4
          }
          return write(chunk, sent)
        }
        Reflect.set(response, 'write', countingWrite)
        response.on('finish', () => {
          this.framingBytes += this.isChunked ? '0\r\n\r\n'.length : 0
        })
      }
    )
  }

  protected describe(): Pick<IRequest, 'operation' | 'repository' | 'oid'> {
    return {operation: 'fetch', repository: 'root', oid: ''}
  }

  protected serve(): string {
    return this.repository
  }

  sum(
    key: 'headerBytesIn' | 'headerBytesOut' | 'bodyBytesIn' | 'bodyBytesOut'
  ) {
    return this.requests.reduce((total, request) => total + request[key], 0)
  }
}

describe('traffic of git', () => {
  let tls: ITls
  let fixture: string
  let git: string
  let server: GitServer
  let url: string

  beforeAll(async () => {
    tls = await makeTls('IP:127.0.0.1')
    git = await io.which('git', true)
    fixture = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'traffic-'))
    const repository = await openRepository(
      'root',
      path.join(fixture, 'root.git')
    )
    const text = Array.from({length: 60000}, (_, i) => `${i * 7919}\n`).join('')
    await repository.commit({text})
    await fs.promises.writeFile(path.join(fixture, 'ca.pem'), tls.ca)
  })

  afterAll(async () => {
    await fs.promises.rm(fixture, {recursive: true})
  })

  beforeEach(async () => {
    server = new GitServer(tls, path.join(fixture, 'root.git'))
    url = `https://127.0.0.1:${await server.listen('127.0.0.1')}/root.git`
  })

  afterEach(async () => {
    await server.close()
  })

  async function clone(
    options: Partial<IRunOptions> = {},
    settings: string[] = []
  ): Promise<TrafficCounter> {
    const counter = new TrafficCounter()
    const ca = `http.sslCAInfo=${path.join(fixture, 'ca.pem')}`
    const target = path.join(directory, 'clone')
    const args = ['clone', '--bare', url, target]
    await runGit(
      git,
      ['-c', ca, ...settings, ...args],
      {counter, env: bareEnvironment, ...options},
      args
    )
    return counter
  }

  it.each([
    ['chunked', true],
    ['plain', false]
  ])('is what the server saw, with %s bodies', async (_, isChunked) => {
    server.isChunked = isChunked
    const counter = await clone()
    expect(server.requests).toHaveLength(3)
    expect(server.sum('bodyBytesOut')).toBeGreaterThan(100000)
    expect(counter.traffic).toEqual({
      requests: 3,
      headerBytes: server.sum('headerBytesIn') + server.sum('headerBytesOut'),
      bodyBytes:
        server.sum('bodyBytesIn') +
        server.sum('bodyBytesOut') +
        server.framingBytes
    })
    expect(server.framingBytes > 0).toBe(isChunked)
    expect([...counter.statuses]).toEqual([[200, 3]])
  })

  it('is counted up to an interruption', async () => {
    server.fail({after: 2, cutAt: 50000})
    const counter = new TrafficCounter()
    await expect(clone({counter})).rejects.toThrow('exit code 128')
    const sent = server.sum('bodyBytesIn') + server.sum('bodyBytesOut')
    const {requests, bodyBytes} = counter.traffic
    expect(requests).toBe(3)
    expect(bodyBytes).toBeGreaterThan(sent - 50000)
    expect(bodyBytes).toBeLessThanOrEqual(sent + server.framingBytes)
  })

  it('has the statuses of failures', async () => {
    server.fail({status: 503, body: 'busy'})
    const counter = new TrafficCounter()
    await expect(clone({counter})).rejects.toThrow('exit code 128')
    expect([...counter.statuses]).toEqual([[503, 1]])
  })

  it('is zero for a local command', async () => {
    const counter = new TrafficCounter()
    await runGit(git, ['version'], {counter, env: bareEnvironment})
    expect(counter.traffic).toEqual(noTraffic)
  })

  it('never shows a credential, whatever the job traces', async () => {
    const env = {
      ...bareEnvironment,
      GIT_CURL_VERBOSE: '1',
      GIT_TRACE_CURL: '1',
      GIT_TRACE_REDACT: '0'
    }
    const counter = await clone({env}, [
      ...['-c', 'http.extraHeader=Authorization: Basic c3ludGhldGlj']
    ])
    const seen = server.requests.map(({headers}) =>
      new Map(headers).get('authorization')
    )
    expect(new Set(seen)).toEqual(new Set(['Basic c3ludGhldGlj']))
    const telemetry = new Telemetry({
      ...{repository: 'o/r', commit: 'c', control: 'normal' as const}
    })
    telemetry.command('root', 'direct', counter, true)
    telemetry.emit('success', undefined)
    expect(printed()).toContain('Cloning into bare repository')
    expect(printed()).toContain('OSDC_GIT_CACHE_TELEMETRY_V1')
    expect(printed()).not.toMatch(/c3ludGhldGlj|authorization/i)
  })

  it('has a limit to connect that TLS counts for', async () => {
    const silent = net.createServer(() => undefined)
    silent.listen(0, '127.0.0.1')
    await once(silent, 'listening')
    url = `https://127.0.0.1:${(silent.address() as net.AddressInfo).port}/`
    const limits = {connectMs: 500, totalMs: 20000}
    await expect(clone({limits})).rejects.toThrow('did not connect')
    silent.close()
  })

  it('has no limit to connect once a request was sent', async () => {
    server.fail({stallAt: 0})
    const limits = {connectMs: 300, totalMs: 1500}
    await expect(clone({limits})).rejects.toThrow('did not finish')
  })

  it('is the same however the trace is cut into pieces', async () => {
    const file = path.join(directory, 'trace')
    const ca = `http.sslCAInfo=${path.join(fixture, 'ca.pem')}`
    await run('git', ['-c', ca, 'ls-remote', url], {
      env: {...bareEnvironment, GIT_TRACE_CURL: file}
    })
    const trace = await fs.promises.readFile(file)
    const count = (size: number): unknown => {
      const counter = new TrafficCounter()
      for (let i = 0; i < trace.length; i += size) {
        counter.push(trace.subarray(i, i + size))
      }
      return counter.traffic
    }
    expect(count(trace.length)).toMatchObject({requests: 2})
    expect(count(1)).toEqual(count(trace.length))
    expect(count(7)).toEqual(count(trace.length))
  })
})

describe('TrafficCounter', () => {
  const prefix = '22:20:57.646111 http.c:837              '

  it('is not misled by content', () => {
    const counter = new TrafficCounter()
    counter.push(
      Buffer.from(
        [
          `${prefix}<= Recv data, 0000000060 bytes (0x0000003c)`,
          `${prefix}<= Recv data: ${prefix}=> Send header, 0000009999 bytes`,
          `${prefix}<= Recv header: X: ${prefix}=> Send header: GET / HTTP/1.1`,
          `${prefix}<= Recv header: X: HTTP/1.1 500`,
          `${prefix}<= Recv SSL data, 0000009999 bytes (0x0000270f)`,
          `${prefix}== Info: ${prefix}== Info:   Trying 127.0.0.1`,
          `=> Send data, 0000009999 bytes (0x0000270f)`,
          ''
        ].join('\n')
      )
    )
    expect(counter.traffic).toEqual({...noTraffic, bodyBytes: 60})
    expect(counter.statuses.size).toBe(0)
    expect(counter.connecting).toBe(false)
  })

  it('keeps nothing of a line without an end', () => {
    const counter = new TrafficCounter()
    counter.push(Buffer.from(`${prefix}<= Recv data, 0000000060 bytes `))
    for (let i = 0; i < 1000; i++) {
      counter.push(
        Buffer.alloc(65536, `${prefix}=> Send data, 0000000001 bytes`)
      )
    }
    expect(Reflect.get(counter, 'rest').length).toBeLessThanOrEqual(4096)
    counter.push(Buffer.from('\n'))
    expect(counter.traffic).toEqual({...noTraffic, bodyBytes: 60})
  })
})

describe('Telemetry', () => {
  function counterOf(...rows: string[]): TrafficCounter {
    const counter = new TrafficCounter()
    counter.push(
      Buffer.from(
        rows.map(row => `22:20:57.646111 http.c:837 ${row}\n`).join('')
      )
    )
    return counter
  }

  function emitted(): Record<string, unknown> {
    const [, json] =
      /^OSDC_GIT_CACHE_TELEMETRY_V1 (.*)\n$/.exec(printed()) ?? []
    return JSON.parse(json)
  }

  const checkout = {
    ...{repository: 'pytorch/pytorch', commit: 'abc'},
    control: 'normal' as const
  }
  const request = [
    '=> Send header, 0000000100 bytes (0x00000064)',
    '=> Send header: GET / HTTP/1.1',
    '<= Recv header, 0000000017 bytes (0x00000011)'
  ]

  it('writes one line of counts', () => {
    const telemetry = new Telemetry(checkout)
    const good = counterOf(
      ...request,
      '<= Recv header: HTTP/1.1 200 OK',
      '<= Recv data, 0000000060 bytes (0x0000003c)'
    )
    const gone = counterOf(...request, '<= Recv header: HTTP/1.1 410 Gone')
    telemetry.command('root', 'cache', gone, false)
    telemetry.command('root', 'cache', good, true)
    telemetry.command('dependency', 'cache', good, true)
    telemetry.command('dependency', 'direct', good, true)
    telemetry.command('dependency', 'direct', counterOf('garbage'), true)
    telemetry.command('dependency', 'direct', good, true)
    telemetry.fallback('dependency', 'miss')
    telemetry.fallback('dependency', 'miss')
    telemetry.staleMain(120)
    telemetry.time('fetch', 1000.4)
    telemetry.time('fetch', 500)
    const lookups = {
      ...{hit: 1, pending: 2, busy: 0, miss: 3, failed: 0},
      ...{responseBytes: 10, askingMs: 5, waitingMs: 700}
    }
    telemetry.emit('success', lookups)
    const none = {
      ...{commands: 0, failed: 0, requests: 0, headerBytes: 0, bodyBytes: 0},
      statuses: {}
    }
    const one = {...none, commands: 1, requests: 1, headerBytes: 117}
    expect(emitted()).toEqual({
      ...checkout,
      version: 1,
      outcome: 'success',
      path: {root: 'cache', dependency: 'mixed'},
      git: {
        root: {
          cache: {
            ...{commands: 2, failed: 1, requests: 2, headerBytes: 234},
            ...{bodyBytes: 60, statuses: {'410': 1}}
          },
          direct: none
        },
        dependency: {
          cache: {...one, bodyBytes: 60},
          direct: {...one, ...notMeasured, commands: 3}
        }
      },
      lookups,
      fallbacks: {root: {}, dependency: {miss: 2}},
      staleMainAgeSeconds: 120,
      durationsMs: {fetch: 1500},
      totalMs: expect.any(Number)
    })
  })

  it('says none when no command succeeded', () => {
    const telemetry = new Telemetry(checkout)
    telemetry.command('root', 'direct', new TrafficCounter(), false)
    telemetry.emit('failure', undefined)
    expect(emitted()).toMatchObject({
      outcome: 'failure',
      path: {root: 'none', dependency: 'none'},
      lookups: null,
      staleMainAgeSeconds: null
    })
  })

  it('never throws', () => {
    jest.spyOn(core, 'info').mockImplementation(() => {
      throw new Error('synthetic')
    })
    new Telemetry(checkout).emit('success', undefined)
    expect(debug).toHaveBeenCalledWith(expect.stringContaining('synthetic'))
  })
})
