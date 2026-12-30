import * as fs from 'fs'
import * as path from 'path'
import {ledgerPath} from '../../lib/osdc-git-cache/lookup-client'
import {ITls, makeTls} from './fixture-tools'
import {
  answer,
  busy,
  Handler,
  hit,
  LookupFixture,
  miss,
  pending,
  question,
  reset,
  stale
} from './lookup-fixture'

const spentLedger = '{"pendingMs":15000,"failedMs":0,"failed":[],"answered":[]}'

describe('order, waits and budgets of lookups', () => {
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

  describe('order', () => {
    it('depends on the repository and commit only', async () => {
      await lookups.start([answer(miss)], [answer(miss)], [answer(miss)])
      const urls = lookups.configured.map(({url}) => url)
      const firsts = new Set<string>()
      for (let i = 0; i < 20; i++) {
        const oid = i.toString(16).padStart(40, '0')
        const orders: string[][] = []
        for (const client of [lookups.newClient(), lookups.newClient()]) {
          lookups.asked = []
          await client.find({...question, oid, wait: false})
          orders.push(lookups.asked)
        }
        const [order, again] = orders
        expect(again).toEqual(order)
        const first = urls.indexOf(order[0])
        expect(order).toEqual([...urls.slice(first), ...urls.slice(0, first)])
        firsts.add(order[0])
        fs.rmSync(lookups.ledger, {force: true})
      }
      expect(firsts.size).toBe(3)
    })

    it.each<[string, Handler]>([
      ['pending', answer(pending)],
      ['busy', answer(busy)],
      ['miss', answer(miss)],
      ['a failure', reset]
    ])('asks the next replica after %s', async (_, handler) => {
      const [first, second] = await lookups.start([handler], [answer(hit)])
      const result = await lookups.newClient().find(question)
      expect(result.hit?.replica).toBe(second.url)
      expect(first.requests).toHaveLength(1)
      expect(lookups.clock.sleeps).toEqual([])
    })

    it('asks nobody else after a hit', async () => {
      const [first, second] = await lookups.start([answer(hit)], [answer(hit)])
      expect((await lookups.newClient().find(question)).hit?.replica).toBe(
        first.url
      )
      expect(second.requests).toHaveLength(0)
    })

    it('asks a replica that failed last, until it answers', async () => {
      const [first, second] = await lookups.start(
        [reset, answer(miss)],
        [answer(miss)]
      )
      await lookups.newClient().find(question)
      lookups.asked = []
      await lookups.newClient().find(question)
      expect(lookups.asked).toEqual([second.url, first.url])
      lookups.asked = []
      await lookups.newClient().find(question)
      expect(lookups.asked).toEqual([first.url, second.url])
    })

    it('leaves out the replicas to avoid', async () => {
      const [first, second] = await lookups.start([answer(hit)], [answer(hit)])
      const avoid = new Set([first.url])
      const client = lookups.newClient()
      const {hit: found} = await client.find({...question, avoid})
      expect(found?.replica).toBe(second.url)
      avoid.add(second.url)
      expect(await client.find({...question, avoid})).toEqual({
        reason: 'unreachable'
      })
      expect(first.requests).toHaveLength(0)
    })

    it.each<[string, Handler, Handler]>([
      ['pending_budget', answer(stale), answer(pending)],
      ['stale_main', answer(busy), answer(stale)],
      ['busy', answer(miss), answer(busy)],
      ['miss', reset, answer(miss)],
      ['unreachable', reset, reset]
    ])('gives the reason %s', async (reason, one, two) => {
      await lookups.start([one], [two])
      const accept = jest.fn(({main}) => main?.refresh === 'fresh')
      const request = {...question, wait: false, accept}
      expect(await lookups.newClient().find(request)).toEqual({reason})
    })

    it.each<[string, Handler]>([
      ['miss', answer(miss)],
      ['busy', answer(busy)],
      ['stale_main', answer(stale)],
      ['unreachable', reset]
    ])('gives the reason %s after a wait', async (reason, last) => {
      await lookups.start([answer(pending), last], [answer(miss)])
      const request = {...question, accept: () => false}
      expect(await lookups.newClient().find(request)).toEqual({reason})
      expect(lookups.clock.sleeps).toHaveLength(1)
    })
  })

  describe('waiting', () => {
    it('asks again who was pending, after the shortest advice', async () => {
      const [first, second, third] = await lookups.start(
        [answer(busy)],
        [answer({...pending, retryAfterMs: 2000}), answer(miss)],
        [answer({...pending, retryAfterMs: 1000}), answer(hit)]
      )
      const client = lookups.newClient()
      const {hit: found} = await client.find(question)
      expect(found?.replica).toBe(third.url)
      expect(lookups.clock.sleeps).toEqual([1000])
      expect(client.totals).toMatchObject({
        ...{hit: 1, pending: 2, busy: 1, miss: 1, failed: 0},
        waitingMs: 1000
      })
      expect(first.requests).toHaveLength(1)
      expect(second.requests).toHaveLength(2)
    })

    it.each([
      [1000, 0, 850],
      [1000, 1, 1150],
      [1, 0.5, 100],
      [60000, 0.5, 3000]
    ])('turns %i ms and %d into %i ms', async (retryAfterMs, jitter, ms) => {
      lookups.clock.jitter = jitter
      await lookups.start([answer({...pending, retryAfterMs}), answer(hit)])
      expect((await lookups.newClient().find(question)).hit).toBeDefined()
      expect(lookups.clock.sleeps[0]).toBeCloseTo(ms, 6)
    })

    it('does not wait when told so', async () => {
      const [replica] = await lookups.start([answer(pending), answer(hit)])
      expect(
        await lookups.newClient().find({...question, wait: false})
      ).toEqual({
        reason: 'pending_budget'
      })
      expect(replica.requests).toHaveLength(1)
      expect(lookups.clock.sleeps).toEqual([])
    })

    it('shares 15 s between calls and clients, lookups included', async () => {
      const slowly =
        (reply: unknown): Handler =>
        (...exchange) => {
          lookups.clock.time += 200
          answer(reply)(...exchange)
        }
      const advice = {...pending, retryAfterMs: 1000}
      const [replica] = await lookups.start([slowly(advice)])
      replica.answers = [
        ...Array(5).fill(slowly(advice)),
        slowly(hit),
        slowly(advice)
      ]
      const started = lookups.clock.time
      expect((await lookups.newClient().find(question)).hit).toBeDefined()
      // The first lookup came before anything was pending.
      const spent = lookups.clock.time - started - 200
      expect(spent).toBe(6000)
      expect(JSON.parse(fs.readFileSync(lookups.ledger, 'utf8'))).toEqual({
        pendingMs: spent,
        failedMs: 0,
        failed: [],
        answered: [replica.url]
      })

      const again = lookups.clock.time
      expect(await lookups.newClient().find(question)).toEqual({
        reason: 'pending_budget'
      })
      // After the last wait, the last question took 200 of its 500 ms.
      expect(lookups.clock.time - again).toBe(200 + 15000 - spent - 300)
    })

    it.each([2, 5])('ends in time with %i slow replicas', async count => {
      const after = lookups.slowReplies()
      const slow = after(2400, answer({...pending, retryAfterMs: 500}))
      await lookups.start(...Array(count).fill([slow]))
      const firstPending = lookups.clock.time + 2400
      expect(await lookups.newClient().find(question)).toEqual({
        reason: 'pending_budget'
      })
      expect(lookups.clock.time - firstPending).toBe(15000)
      const {pendingMs} = JSON.parse(fs.readFileSync(lookups.ledger, 'utf8'))
      expect(pendingMs).toBe(15000)
    })

    it('gets a commit that is there just before the end', async () => {
      const advice = answer({...pending, retryAfterMs: 3000})
      const fill: Handler = (...exchange) =>
        (lookups.clock.time < ready ? advice : answer(hit))(...exchange)
      await lookups.start([fill])
      const ready = lookups.clock.time + 14400
      expect((await lookups.newClient().find(question)).hit).toBeDefined()
    })

    it('does not blame a replica that had no time left', async () => {
      const after = lookups.slowReplies()
      const advice = answer({...pending, retryAfterMs: 3000})
      const [first, second] = await lookups.start(
        [advice, advice, advice, advice, advice, after(2400, answer(hit))],
        [answer(miss)]
      )
      const client = lookups.newClient()
      expect(await client.find(question)).toEqual({reason: 'pending_budget'})
      const ledger = JSON.parse(fs.readFileSync(lookups.ledger, 'utf8'))
      expect(ledger).toMatchObject({failedMs: 0, failed: []})
      expect(client.totals.failed).toBe(0)
      expect((await client.find(question)).hit?.replica).toBe(first.url)
      expect(second.requests).toHaveLength(1)
    })

    it('is neither used nor needed by a lookup that does not wait', async () => {
      const after = lookups.slowReplies()
      const left = spentLedger.replace('15000', '14900')
      const [, second] = await lookups.start(
        [answer(pending)],
        [after(2400, answer(hit))]
      )
      fs.writeFileSync(lookups.ledger, left)
      const lookup = {...question, wait: false}
      const {hit: found} = await lookups.newClient().find(lookup)
      expect(found?.replica).toBe(second.url)
      const {pendingMs} = JSON.parse(fs.readFileSync(lookups.ledger, 'utf8'))
      expect(pendingMs).toBe(14900)
    })

    it('gives a lookup the usual time when nothing is left', async () => {
      const after = lookups.slowReplies()
      const [, second] = await lookups.start(
        [after(2400, answer(pending))],
        [after(2400, answer(hit))]
      )
      fs.writeFileSync(lookups.ledger, spentLedger)
      const {hit: found} = await lookups.newClient().find(question)
      expect(found?.replica).toBe(second.url)
    })

    it('runs one round when nothing is left', async () => {
      const [first, second] = await lookups.start(
        [answer(pending)],
        [answer(miss)]
      )
      fs.writeFileSync(lookups.ledger, spentLedger)
      expect(await lookups.newClient().find(question)).toEqual({
        reason: 'pending_budget'
      })
      expect(first.requests).toHaveLength(1)
      expect(second.requests).toHaveLength(1)
      expect(lookups.clock.sleeps).toEqual([])
    })
  })

  describe('what was spent', () => {
    const late: Handler = request => {
      lookups.clock.time += 2500
      request.socket.destroy()
    }

    it.each([2, 3, 5])('lets %i dead replicas cost 5 s', async count => {
      const dead = await lookups.start(...Array(count).fill([late]))
      const started = lookups.clock.time
      const client = lookups.newClient()
      for (let i = 0; i < 40; i++) {
        const asking = i < 20 ? client : lookups.newClient()
        expect(await asking.find(question)).toEqual({reason: 'unreachable'})
      }
      expect(lookups.clock.time - started).toBe(5000)
      expect(lookups.asked).toEqual([dead[0].url, dead[1].url])
    })

    it('finds a slow replica behind a dead one', async () => {
      const after = lookups.slowReplies()
      const [, alive] = await lookups.start(
        [after(Infinity, reset)],
        [after(2400, answer(hit))]
      )
      const {hit: found} = await lookups.newClient().find(question)
      expect(found?.replica).toBe(alive.url)
    })

    it('binds no replica that answered, until it fails', async () => {
      const after = lookups.slowReplies()
      const never = after(Infinity, reset)
      const [alive] = await lookups.start(
        [answer(miss), after(2400, answer(hit)), reset, answer(hit)],
        [never],
        [never]
      )
      const started = lookups.clock.time
      expect(await lookups.newClient().find(question)).toEqual({reason: 'miss'})
      expect(lookups.clock.time - started).toBe(5000)
      expect((await lookups.newClient().find(question)).hit?.replica).toBe(
        alive.url
      )
      for (let i = 0; i < 2; i++) {
        expect(await lookups.newClient().find(question)).toEqual({
          reason: 'unreachable'
        })
      }
      expect(alive.requests).toHaveLength(3)
    })

    it('still asks a replica that answers', async () => {
      const [dead, alive] = await lookups.start([late], [answer(miss)])
      const client = lookups.newClient()
      for (let i = 0; i < 10; i++) {
        expect(await client.find(question)).toEqual({reason: 'miss'})
      }
      expect(dead.requests).toHaveLength(2)
      expect(alive.requests).toHaveLength(10)
    })

    it.each([
      ['no JSON', '{"pendingMs":'],
      ['another shape', '[]'],
      ['a negative number', spentLedger.replace('15000', '-1')],
      ['a huge number', spentLedger.replace('15000', '1e9')],
      ['wrong failed names', spentLedger.replace('"failed":[', '$&1')],
      ['wrong answered names', spentLedger.replace('"answered":[', '$&1')]
    ])('counts as nothing in a ledger with %s', async (_, content) => {
      await lookups.start([answer({...pending, retryAfterMs: 3000})])
      fs.writeFileSync(lookups.ledger, content)
      await lookups.newClient().find(question)
      expect(lookups.clock.sleeps).toEqual([3000, 3000, 3000, 3000, 2500])
      expect(lookups.debug).toHaveBeenCalledWith(
        expect.stringContaining('not read')
      )
    })

    it('is logged when it cannot be saved', async () => {
      await lookups.start([answer(pending)])
      lookups.ledger = path.join(lookups.directory, 'missing', 'ledger.json')
      expect(await lookups.newClient().find(question)).toEqual({
        reason: 'pending_budget'
      })
      expect(lookups.debug).toHaveBeenCalledWith(
        expect.stringContaining('not saved')
      )
    })

    it('is not written again when nothing changed', async () => {
      await lookups.start([answer(hit)])
      const client = lookups.newClient()
      await client.find(question)
      fs.rmSync(lookups.ledger)
      await client.find(question)
      expect(fs.existsSync(lookups.ledger)).toBe(false)
    })

    it('is kept per job, attempt, repository path and commit', () => {
      const env = {
        RUNNER_TEMP: '/runner/temp',
        GITHUB_RUN_ID: '1',
        GITHUB_RUN_ATTEMPT: '1',
        GITHUB_JOB: 'build'
      }
      const paths = [
        ledgerPath(env, '/work/a', hit.oid),
        ledgerPath({...env, GITHUB_RUN_ID: '2'}, '/work/a', hit.oid),
        ledgerPath({...env, GITHUB_RUN_ATTEMPT: '2'}, '/work/a', hit.oid),
        ledgerPath({...env, GITHUB_JOB: 'test'}, '/work/a', hit.oid),
        ledgerPath(env, '/work/b', hit.oid),
        ledgerPath(env, '/work/a', '0'.repeat(40))
      ]
      expect(new Set(paths).size).toBe(paths.length)
      expect(ledgerPath(env, '/work/a', hit.oid)).toBe(paths[0])
      expect(paths[0]).toMatch(
        /^\/runner\/temp\/osdc-git-cache-[0-9a-f]{64}\.json$/
      )
    })
  })
})
