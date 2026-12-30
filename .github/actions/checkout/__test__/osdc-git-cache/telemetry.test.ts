import * as core from '@actions/core'
import {Telemetry, TrafficCounter} from '../../lib/osdc-git-cache/telemetry'
import {Source} from '../../lib/osdc-git-cache/types'

const noTraffic = {requests: 0, headerBytes: 0, bodyBytes: 0}
const notMeasured = {requests: null, headerBytes: null, bodyBytes: null}

let output: jest.SpyInstance
let debug: jest.SpyInstance

function printed(): string {
  return Buffer.concat(
    output.mock.calls.map(([data]) => Buffer.from(data))
  ).toString()
}

beforeEach(() => {
  output = jest.spyOn(process.stdout, 'write').mockReturnValue(true)
  debug = jest.spyOn(core, 'debug').mockImplementation()
})

afterEach(() => jest.restoreAllMocks())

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

  it.each<[string, [Source, TrafficCounter, boolean][], string | null]>([
    ['nothing', [], 'none'],
    ['local commands', [['direct', counterOf(), true]], 'none'],
    ['one source', [['direct', counterOf(...request), true]], 'direct'],
    ['an unknown', [['direct', counterOf('garbage'), true]], null],
    [
      'one source, partly unknown',
      [
        ['direct', counterOf(...request), true],
        ['direct', counterOf('garbage'), true]
      ],
      'direct'
    ],
    [
      'the cache and local commands',
      [
        ['cache', counterOf(...request), true],
        ['direct', counterOf(), true]
      ],
      'cache'
    ],
    [
      'the cache and a direct failure',
      [
        ['cache', counterOf(...request), true],
        ['direct', counterOf(...request), false],
        ['direct', counterOf(), true]
      ],
      'cache'
    ],
    [
      'the cache and an unknown',
      [
        ['cache', counterOf(...request), true],
        ['direct', counterOf('garbage'), true]
      ],
      null
    ]
  ])('names the path of %s', (_, commands, expected) => {
    const telemetry = new Telemetry(checkout)
    for (const command of commands) {
      telemetry.command('root', ...command)
    }
    telemetry.emit('success', undefined)
    expect(emitted()).toMatchObject({
      path: {root: expected, dependency: 'none'}
    })
  })

  it.each(['', undefined])('writes the commit %j as null', commit => {
    const missing = {...checkout, commit: commit as string}
    new Telemetry(missing).emit('success', undefined)
    expect(emitted()).toHaveProperty('commit', null)
  })

  it('never throws', () => {
    jest.spyOn(core, 'info').mockImplementation(() => {
      throw new Error('synthetic')
    })
    new Telemetry(checkout).emit('success', undefined)
    expect(debug).toHaveBeenCalledWith(expect.stringContaining('synthetic'))
  })
})
