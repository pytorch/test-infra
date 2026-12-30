import * as net from 'net'
import * as path from 'path'
import {once} from 'events'
import {
  ILookupRequest,
  LookupResult
} from '../../lib/osdc-git-cache/lookup-client'
import {ILookupReply} from '../../lib/osdc-git-cache/types'
import {bareEnvironment, ITls, makeTls, run} from './fixture-tools'
import {
  answer,
  busy,
  fixture,
  Handler,
  hit,
  Json,
  lookupFixtures,
  LookupFixture,
  miss,
  pending,
  question,
  questionOf,
  Replica,
  reset,
  stale
} from './lookup-fixture'

describe('replies and requests of lookups', () => {
  let tls: ITls
  let lookups: LookupFixture

  beforeAll(async () => {
    tls = await makeTls('IP:127.0.0.1')
  })

  beforeEach(() => {
    lookups = new LookupFixture(tls)
  })

  afterEach(async () => {
    await lookups.close()
  })

  /** What one replica with one answer makes of a question. */
  async function askOne(
    handler: Handler,
    request: ILookupRequest = question
  ): Promise<LookupResult> {
    await lookups.start([handler])
    return lookups.newClient().find({...request, wait: false})
  }

  describe('replies', () => {
    it.each(lookupFixtures)('accepts %s', async name => {
      const reply = fixture(name)
      await lookups.start([answer(reply)])
      const client = lookups.newClient()
      const result = await client.find(questionOf(reply))
      expect(client.totals).toMatchObject({[reply.status]: 1, failed: 0})
      if (reply.status === 'hit') {
        const {repoId, oid, generation, main} = reply
        const replica = lookups.configured[0].url
        expect(result).toEqual({hit: {replica, repoId, oid, generation, main}})
      } else {
        const reason =
          reply.status === 'pending' ? 'pending_budget' : reply.status
        expect(result).toEqual({reason})
      }
      expect([...client.dependencies.values()]).toEqual(reply.dependencies)
    })

    const tags = fixture('lookup_hit_pin_main_tags.json')
    const pin = fixture('lookup_hit_pin.json')
    const [dependency, other] = hit.dependencies
    const mutations: [string, ILookupReply, Json][] = [
      ['another version', hit, {version: 2}],
      ['another repository', hit, {repoId: 'other'}],
      ['another commit', hit, {oid: '0'.repeat(40)}],
      ['another profile', hit, {profile: 'pin'}],
      ['an extra key', hit, {extra: null}],
      ['a missing key', hit, {tagsComplete: undefined}],
      ['an unknown status', miss, {status: 'gone'}],
      ['a status in a list', hit, {status: ['hit']}],
      ['a hit without a generation', hit, {generation: null}],
      ['a generation that is no handle', hit, {generation: 'a\r\nb'}],
      ['a miss with a generation', miss, {generation: 'g1'}],
      ['a miss with a main', miss, {main: hit.main}],
      ['a miss with complete tags', miss, {tagsComplete: true}],
      ['a pin with a main', pin, {main: hit.main}],
      ['pin-main without a main', hit, {main: null}],
      ['tags with a main that is not fresh', tags, {main: stale.main}],
      ['tags without a main', tags, {main: null}],
      ['incomplete tags', tags, {tagsComplete: false}],
      ['tags of the wrong type', hit, {tagsComplete: 0}],
      ['pending without a wait', pending, {retryAfterMs: null}],
      ['pending with no wait at all', pending, {retryAfterMs: 0}],
      ['pending with a fraction', pending, {retryAfterMs: 1.5}],
      ['a hit with a wait', hit, {retryAfterMs: 750}],
      ['a main with an extra key', hit, {main: {...hit.main, name: 'x'}}],
      ['a main with a short id', hit, {main: {...hit.main, oid: 'abc'}}],
      ['a main never observed', hit, {main: {...hit.main, observedAt: 0}}],
      ['a main in no state', hit, {main: {...hit.main, refresh: 'old'}}],
      ['dependencies as an object', hit, {dependencies: {}}],
      ['an empty dependency', hit, {dependencies: [null]}],
      [
        'a dependency without pins',
        hit,
        {dependencies: [{...dependency, pins: undefined}]}
      ],
      [
        'a dependency with a bad pin',
        hit,
        {dependencies: [{...dependency, pins: ['main']}]}
      ],
      [
        'a dependency with a pin twice',
        hit,
        {
          dependencies: [
            {...dependency, pins: [...dependency.pins, ...dependency.pins]}
          ]
        }
      ],
      [
        'a dependency that is no repository',
        hit,
        {dependencies: [{...dependency, name: 'https://example.com/a/b'}]}
      ],
      [
        'two dependencies of one name',
        hit,
        {
          dependencies: [
            dependency,
            {...other, aliases: [`${dependency.name.toUpperCase()}.git`]}
          ]
        }
      ]
    ]

    it.each(mutations)('refuses %s', async (_, base, change) => {
      const result = await askOne(
        answer({...base, ...change}),
        questionOf(base)
      )
      expect(result).toEqual({reason: 'unreachable'})
    })

    it.each<[string, Handler]>([
      ['nothing', (_, response) => response.end()],
      ['null', answer(null)],
      ['a list', answer([hit])],
      [
        'a reply that is cut',
        (_, response) => {
          response.writeHead(200, {'Content-Length': 5000})
          response.write('{', () => response.destroy())
        }
      ],
      ['a reset', reset],
      ...[404, 500, 201].map((status): [string, Handler] => [
        `status ${status}`,
        (_, response) => {
          response.statusCode = status
          response.end(JSON.stringify(hit))
        }
      ])
    ])('takes %s for no answer', async (_, handler) => {
      expect(await askOne(handler)).toEqual({reason: 'unreachable'})
    })

    it('does not follow a redirect', async () => {
      const [first, second] = await lookups.start([answer(busy)], [answer(hit)])
      first.answers = [
        (request, response) =>
          response
            .writeHead(302, {Location: `${second.url}${request.url}`})
            .end()
      ]
      const avoid = new Set([second.url])
      expect(await lookups.newClient().find({...question, avoid})).toEqual({
        reason: 'unreachable'
      })
      expect(second.requests).toHaveLength(0)
    })

    it('reads no more than 4 MiB', async () => {
      let sent = 0
      await lookups.start([
        (_, response) => {
          const more = (): void => {
            while (!response.destroyed && response.write(' '.repeat(65536))) {
              sent += 65536
            }
          }
          response.on('drain', more)
          more()
        }
      ])
      const client = lookups.newClient()
      expect(await client.find(question)).toEqual({reason: 'unreachable'})
      expect(client.totals.responseBytes).toBeGreaterThan(4 * 1024 * 1024)
      expect(client.totals.responseBytes).toBeLessThan(5 * 1024 * 1024)
      expect(sent).toBeLessThan(32 * 1024 * 1024)
    })

    it('never logs a body', async () => {
      await askOne((_, response) => response.end('synthetic-body'))
      expect(lookups.debug).toHaveBeenCalledWith(
        expect.stringContaining('not JSON')
      )
      expect(JSON.stringify(lookups.debug.mock.calls)).not.toContain(
        'synthetic'
      )
    })
  })

  describe('requests', () => {
    it('ask the documented question over one connection', async () => {
      const [replica] = await lookups.start([answer(miss)])
      const client = lookups.newClient()
      await client.find(question)
      await client.find(question)
      const [first, second] = replica.requests
      expect(first.url).toBe(
        `/v1/lookup/pt/${hit.oid}?profile=${question.profile}`
      )
      expect(Object.keys(first.headers).sort()).toEqual([
        'accept',
        'connection',
        'host'
      ])
      expect(first.headers.accept).toBe('application/json')
      expect(second.socket).toBe(first.socket)
    })

    it.each([
      ['another CA', 'IP:127.0.0.1'],
      ['another host', 'DNS:git-a.example.com']
    ])('refuse a certificate of %s', async (kind, names) => {
      const others = await makeTls(names)
      const replica = await lookups.startReplica(others)
      replica.answers = [answer(hit)]
      const ca = kind === 'another CA' ? tls.ca : others.ca
      expect(await lookups.newClient([replica], ca).find(question)).toEqual({
        reason: 'unreachable'
      })
      expect(replica.requests).toHaveLength(0)
    })

    it('ignore the TLS and proxy settings of the job', async () => {
      await lookups.start([answer(hit)])
      const untrusted = await makeTls('IP:127.0.0.1')
      const script = `
        const [lib, replica, ca, untrusted, ledger, question] = process.argv.slice(1)
        const {LookupClient} = require(lib)
        const ask = async ca => {
          const config = {replicas: [replica], roots: [], maxStaleMainSeconds: 0, caPath: '', ca}
          const client = new LookupClient(config, ledger)
          const result = await client.find(JSON.parse(question))
          client.close()
          return result.hit ? 'hit' : result.reason
        }
        ask(untrusted).then(async first => console.log(first, await ask(ca)))
      `
      const output = await run(
        process.execPath,
        [
          ...['--no-warnings', '-e', script],
          path.join(__dirname, '../../lib/osdc-git-cache/lookup-client'),
          ...[lookups.configured[0].url, tls.ca, untrusted.ca, lookups.ledger],
          JSON.stringify({...question, wait: false})
        ],
        {
          env: {
            ...bareEnvironment,
            NODE_TLS_REJECT_UNAUTHORIZED: '0',
            NODE_USE_ENV_PROXY: '1',
            HTTPS_PROXY: 'http://127.0.0.1:1'
          }
        }
      )
      expect(output).toContain('failed a lookup: self-signed certificate')
      expect(output).toMatch(/^unreachable hit$/m)
    })

    it('end after 2.5 s, whatever they wait for', async () => {
      const silent = net.createServer(() => undefined)
      silent.listen(0, '127.0.0.1')
      await once(silent, 'listening')
      const {port} = silent.address() as net.AddressInfo
      await lookups.start([() => undefined])
      const [slowHeaders] = lookups.configured
      await lookups.start([
        (_, response) => {
          response.write('{')
          const timer = setInterval(() => response.write(' '), 100)
          response.on('close', () => clearInterval(timer))
        }
      ])
      const [slowBody] = lookups.configured
      const noTls = {url: `https://127.0.0.1:${port}`} as Replica
      const started = Date.now()
      const results = await Promise.all(
        [noTls, slowHeaders, slowBody].map(async replica => {
          const result = await lookups.newClient([replica]).find(question)
          return [result, Date.now() - started]
        })
      )
      silent.close()
      for (const [result, ms] of results) {
        expect(result).toEqual({reason: 'unreachable'})
        expect(ms).toBeGreaterThanOrEqual(2400)
        expect(ms).toBeLessThan(4500)
      }
    }, 20000)
  })
})
