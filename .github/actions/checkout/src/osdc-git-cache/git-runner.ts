/* eslint-disable i18n-text/no-en */
import * as core from '@actions/core'
import * as exec from '@actions/exec'
import {spawn} from 'child_process'
import * as fs from 'fs'
import * as os from 'os'
import {Readable} from 'stream'
import {StringDecoder} from 'string_decoder'
import {TrafficCounter} from './telemetry'

const stopGraceMs = 2000
const stopPollMs = 50
const drainMs = 2000
/** They print headers to the log, or change what the counter reads. */
const untracedVariables = [
  'GIT_CURL_VERBOSE',
  'GIT_TRACE_BARE',
  'GIT_TRACE_CURL_COMPONENTS',
  'GIT_TRACE_CURL_NO_DATA'
]
const signals = ['SIGINT', 'SIGTERM'] as const
type Signal = (typeof signals)[number]

export interface IRunLimits {
  /** How long git may try to connect without sending a request. */
  connectMs: number
  totalMs: number
}

/** Of exec.ExecOptions: cwd, env, silent, ignoreReturnCode, and the listeners but debug. */
export interface IRunOptions extends exec.ExecOptions {
  /** Shown after the command in the log. */
  note?: string
  limits?: IRunLimits
  counter: TrafficCounter
}

export class GitTimeoutError extends Error {}

/**
 * Runs git as exec.exec() does, in its own process group, with its HTTP traffic counted.
 * Linux only.
 */
export async function runGit(
  gitPath: string,
  args: string[],
  options: IRunOptions,
  shownArgs = args
): Promise<number> {
  const {counter, cwd, limits, listeners, note, silent} = options
  if (!silent) {
    const command = [gitPath, ...shownArgs, ...(note ? [`(${note})`] : [])]
    process.stdout.write(`[command]${command.join(' ')}${os.EOL}`)
  }
  if (cwd && !fs.existsSync(cwd)) {
    throw new Error(`The cwd: ${cwd} does not exist!`)
  }

  const child = spawn(gitPath, args, {
    cwd,
    env: tracedEnv(options.env ?? process.env),
    detached: true,
    stdio: ['ignore', 'pipe', 'pipe', 'pipe']
  })
  const exited = new Promise<number>((resolve, reject) => {
    child.on('error', error =>
      reject(
        new Error(
          `There was an error when attempting to execute the process '${gitPath}'. This may indicate the process failed to start. Error: ${error.message}`
        )
      )
    )
    child.on('exit', (code, signal) =>
      resolve(code ?? 128 + (signal ? os.constants.signals[signal] : 0))
    )
  })
  const [, stdout, stderr, trace] = child.stdio as (Readable | undefined)[]
  const closed = Promise.all([
    forward(stdout, silent, listeners?.stdout, listeners?.stdline),
    forward(stderr, silent, listeners?.stderr, listeners?.errline),
    count(trace, counter)
  ])

  let ending: Promise<void> | undefined
  let timeout: GitTimeoutError | undefined
  const end = (message: string): void => {
    if (!ending) {
      timeout = new GitTimeoutError(message)
      ending = endGroup(child.pid)
    }
  }
  const stopListening = (): void => {
    for (const signal of signals) {
      process.removeListener(signal, onSignal)
    }
  }
  const passOn = async (
    signal: Signal,
    ended: Promise<void>
  ): Promise<void> => {
    await ended
    stopListening()
    process.kill(process.pid, signal)
  }
  const onSignal = (signal: Signal): void => {
    ending = passOn(signal, ending ?? endGroup(child.pid))
  }
  for (const signal of signals) {
    process.on(signal, onSignal)
  }
  const stopLimits = limits && watch(trace, counter, limits, end)
  try {
    const code = await exited.finally(stopLimits)
    await closedWithin(closed, drainMs)
    if (trace && !trace.closed) {
      counter.fail()
      core.debug('Traffic was not counted: the trace of git is still open')
    }
    await ending
    if (timeout) {
      throw timeout
    }
    if (code !== 0 && !options.ignoreReturnCode) {
      throw new Error(`The process '${gitPath}' failed with exit code ${code}`)
    }
    return code
  } finally {
    stopListening()
    for (const pipe of [stdout, stderr, trace]) {
      pipe?.destroy()
    }
  }
}

function tracedEnv(env: typeof process.env): typeof process.env {
  const traced = {...env, GIT_TRACE_CURL: '3', GIT_TRACE_REDACT: '1'}
  for (const name of untracedVariables) {
    delete traced[name]
  }
  return traced
}

/** Passes output on as exec.exec() does. Resolves when the pipe is closed. */
async function forward(
  pipe: Readable | undefined,
  silent: boolean | undefined,
  onData?: (data: Buffer) => void,
  onLine?: (line: string) => void
): Promise<void> {
  const decoder = new StringDecoder('utf8')
  let rest = ''
  pipe?.on('data', (data: Buffer) => {
    onData?.(data)
    if (!silent) {
      process.stdout.write(data)
    }
    if (onLine) {
      const lines = (rest + decoder.write(data)).split(os.EOL)
      rest = lines.pop() ?? ''
      for (const line of lines) {
        try {
          onLine(line)
        } catch (error) {
          core.debug(`A listener failed: ${(error as Error)?.stack}`)
        }
      }
    }
  })
  return closing(pipe, error =>
    core.debug(`Output of git was lost: ${error.stack}`)
  )
}

async function count(
  pipe: Readable | undefined,
  counter: TrafficCounter
): Promise<void> {
  const fail = (error: unknown): void => {
    counter.fail()
    core.debug(`Traffic was not counted: ${(error as Error)?.stack}`)
  }
  pipe?.on('data', (data: Buffer) => {
    try {
      counter.push(data)
    } catch (error) {
      fail(error)
    }
  })
  return closing(pipe, fail)
}

async function closing(
  pipe: Readable | undefined,
  onError: (error: Error) => void
): Promise<void> {
  return new Promise(resolve => {
    if (!pipe) {
      resolve()
      return
    }
    pipe.on('error', onError)
    pipe.on('close', resolve)
  })
}

/** Calls `end` when a limit is reached. Returns what stops that. */
function watch(
  trace: Readable | undefined,
  counter: TrafficCounter,
  {connectMs, totalMs}: IRunLimits,
  end: (message: string) => void
): () => void {
  let requests: number | null = 0
  let connecting: ReturnType<typeof setTimeout> | undefined
  const total = setTimeout(
    () => end(`git did not finish within ${totalMs} ms`),
    totalMs
  )
  const check = (): void => {
    const isAnother = counter.traffic.requests !== requests
    requests = counter.traffic.requests
    if (isAnother || !counter.connecting) {
      clearTimeout(connecting)
      connecting = undefined
    }
    if (counter.connecting && !connecting) {
      connecting = setTimeout(
        () => end(`git did not connect within ${connectMs} ms`),
        connectMs
      )
    }
  }
  trace?.on('data', check)
  return () => {
    trace?.removeListener('data', check)
    clearTimeout(total)
    clearTimeout(connecting)
  }
}

/** A process that git left behind may hold the pipes open for longer. */
async function closedWithin(
  closed: Promise<unknown>,
  ms: number
): Promise<void> {
  let timer: ReturnType<typeof setTimeout> | undefined
  const late = new Promise(resolve => {
    timer = setTimeout(resolve, ms)
  })
  await Promise.race([closed, late])
  clearTimeout(timer)
}

async function sleep(ms: number): Promise<void> {
  return new Promise(resolve => setTimeout(resolve, ms))
}

async function endGroup(pid: number | undefined): Promise<void> {
  if (!pid || !signalGroup(pid, 'SIGTERM')) {
    return
  }
  for (let ms = 0; ms < stopGraceMs && signalGroup(pid, 0); ms += stopPollMs) {
    await sleep(stopPollMs)
  }
  signalGroup(pid, 'SIGKILL')
}

/** Whether the process group still exists. Signal 0 only asks. */
function signalGroup(pid: number, signal: 'SIGTERM' | 'SIGKILL' | 0): boolean {
  try {
    return process.kill(-pid, signal)
  } catch (error) {
    if ((error as {code?: string}).code !== 'ESRCH') {
      core.debug(`git was not signalled: ${(error as Error)?.stack}`)
    }
    return false
  }
}
