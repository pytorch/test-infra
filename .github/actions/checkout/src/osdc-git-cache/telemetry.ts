/* eslint-disable i18n-text/no-en */
import * as core from '@actions/core'
import {performance} from 'perf_hooks'
import {ILookupTotals} from './lookup-client'
import {Control, FallbackReason, ITraffic, Scope, Source} from './types'

const linePrefix = String.raw`^\d\d:\d\d:\d\d\.\d{6} \S*http\.c:\d+ *`
const traceLine = new RegExp(`${linePrefix}(?:=>|<=|==) `, 'm')
/**
 * The rows of content that follow a count start with the same prefix, so whatever a server sends
 * can only appear after `data: ` or `header: ` and never matches.
 */
const countedLines = new RegExp(
  `${linePrefix}(?:${[
    String.raw`(?:=> Send|<= Recv) (header|data), (\d{10,15}) bytes`,
    '=> Send header: (GET|POST|HEAD) ',
    String.raw`<= Recv header: HTTP/[\d.]+ (\d{3})\b`,
    '== Info: +(Trying) '
  ].join('|')})`,
  'gm'
)
/** Everything that is matched lies at the start of a line, well within this. */
const maxKeptLine = 4096

/** Counts HTTP traffic from the output of git's GIT_TRACE_CURL, keeping none of it. */
export class TrafficCounter {
  readonly statuses = new Map<number, number>()
  private requests = 0
  private headerBytes = 0
  private bodyBytes = 0
  private isConnecting = false
  private rest = ''
  private hasInput = false
  private hasTrace = false
  private hasFailed = false

  push(chunk: Buffer): void {
    if (this.hasFailed || chunk.length === 0) {
      return
    }
    this.hasInput = true
    const text = this.rest + chunk.toString('latin1')
    const end = text.lastIndexOf('\n') + 1
    this.rest = text.slice(end, end + maxKeptLine)
    if (end > 0) {
      this.count(text.slice(0, end))
    }
  }

  /** What was counted cannot be trusted. */
  fail(): void {
    this.hasFailed = true
  }

  get traffic(): ITraffic {
    if (this.hasFailed || (this.hasInput && !this.hasTrace)) {
      return {requests: null, headerBytes: null, bodyBytes: null}
    }
    return {
      requests: this.requests,
      headerBytes: this.headerBytes,
      bodyBytes: this.bodyBytes
    }
  }

  /** Whether git is trying to connect and has not sent a request since. */
  get connecting(): boolean {
    return this.isConnecting && !this.hasFailed
  }

  private count(lines: string): void {
    this.hasTrace = this.hasTrace || traceLine.test(lines)
    for (const [, kind, bytes, method, status, trying] of lines.matchAll(
      countedLines
    )) {
      if (kind === 'data') {
        this.bodyBytes += Number(bytes)
      } else if (kind === 'header') {
        this.headerBytes += Number(bytes)
        this.isConnecting = false
      } else if (method) {
        this.requests++
      } else if (status) {
        const code = Number(status)
        this.statuses.set(code, (this.statuses.get(code) ?? 0) + 1)
      } else if (trying) {
        this.isConnecting = true
      }
    }
  }
}

interface ICommandTotals extends ITraffic {
  commands: number
  failed: number
  /** HTTP statuses of 400 and up. */
  statuses: Record<string, number>
}

type Phase = 'fetch' | 'checkout' | 'submodules'

function newTotals(): ICommandTotals {
  return {
    commands: 0,
    failed: 0,
    requests: 0,
    headerBytes: 0,
    bodyBytes: 0,
    statuses: {}
  }
}

function add(total: number | null, value: number | null): number | null {
  return total === null || value === null ? null : total + value
}

/** What one checkout did, for one log line. Holds only counts and codes. */
export class Telemetry {
  private readonly started = performance.now()
  private readonly git: Record<Scope, Record<Source, ICommandTotals>> = {
    root: {cache: newTotals(), direct: newTotals()},
    dependency: {cache: newTotals(), direct: newTotals()}
  }
  /** Sources of successful commands: whether they had traffic, if known. */
  private readonly used: Record<Scope, Map<Source, boolean>> = {
    root: new Map(),
    dependency: new Map()
  }
  private readonly fallbacks: Record<
    Scope,
    Partial<Record<FallbackReason, number>>
  > = {root: {}, dependency: {}}
  private readonly durationsMs: Partial<Record<Phase, number>> = {}
  private staleMainAgeSeconds: number | null = null

  constructor(
    private readonly checkout: {
      repository: string
      commit: string
      control: Control
    }
  ) {}

  command(
    scope: Scope,
    source: Source,
    counter: TrafficCounter,
    ok: boolean
  ): void {
    const totals = this.git[scope][source]
    const {requests, headerBytes, bodyBytes} = counter.traffic
    totals.commands++
    totals.failed += ok ? 0 : 1
    totals.requests = add(totals.requests, requests)
    totals.headerBytes = add(totals.headerBytes, headerBytes)
    totals.bodyBytes = add(totals.bodyBytes, bodyBytes)
    if (ok && requests !== 0) {
      const isKnown = requests !== null || !!this.used[scope].get(source)
      this.used[scope].set(source, isKnown)
    }
    for (const [status, count] of counter.statuses) {
      if (status >= 400) {
        totals.statuses[status] = (totals.statuses[status] ?? 0) + count
      }
    }
  }

  fallback(scope: Scope, reason: FallbackReason): void {
    this.fallbacks[scope][reason] = (this.fallbacks[scope][reason] ?? 0) + 1
  }

  staleMain(ageSeconds: number): void {
    this.staleMainAgeSeconds = ageSeconds
  }

  time(phase: Phase, ms: number): void {
    this.durationsMs[phase] = (this.durationsMs[phase] ?? 0) + ms
  }

  emit(outcome: 'success' | 'failure', lookups?: ILookupTotals): void {
    try {
      const {repository, commit, control} = this.checkout
      const totals = {
        version: 1,
        repository,
        commit: commit || null,
        control,
        outcome,
        path: {
          root: this.path('root'),
          dependency: this.path('dependency')
        },
        git: this.git,
        lookups: lookups ?? null,
        fallbacks: this.fallbacks,
        staleMainAgeSeconds: this.staleMainAgeSeconds,
        durationsMs: this.durationsMs,
        totalMs: performance.now() - this.started
      }
      const line = JSON.stringify(totals, (_key, value: unknown) =>
        typeof value === 'number' ? Math.round(value) : value
      )
      core.info(`OSDC_GIT_CACHE_TELEMETRY_V1 ${line}`)
    } catch (error) {
      core.debug(`Telemetry was not written: ${(error as Error)?.stack}`)
    }
  }

  /** null when traffic that was not measured could change the answer. */
  private path(scope: Scope): Source | 'mixed' | 'none' | null {
    const used = this.used[scope]
    if ([...used.values()].includes(false)) {
      return null
    }
    const [source, another] = used.keys()
    return another ? 'mixed' : (source ?? 'none')
  }
}
