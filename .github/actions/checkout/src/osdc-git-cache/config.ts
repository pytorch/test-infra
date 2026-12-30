/* eslint-disable i18n-text/no-en */
import * as core from '@actions/core'
import * as crypto from 'crypto'
import * as fs from 'fs'
import * as path from 'path'
import {IGitCommandManager} from '../git-command-manager'
import {
  Control,
  ICacheConfig,
  IHit,
  IRepoEntry,
  contractVersion,
  generationHeader,
  hasExactKeys,
  hasUniqueNames,
  isInteger,
  isRepoEntry,
  isRepoName,
  matches,
  maxStaleMainSeconds,
  normalizeName
} from './types'

const maxFileBytes = 1024 * 1024
const originPattern =
  /^https:\/\/[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?(?::([0-9]{1,5}))?$/
const certificatePattern =
  /^-----BEGIN CERTIFICATE-----\r?\n[A-Za-z0-9+/=\r\n]+-----END CERTIFICATE-----\r?$/gm
const githubUrl = 'https://github.com/'

/** Global and system settings that decide how files are checked out. */
const homeSections = new Set([
  'advice',
  'checkout',
  'core',
  'filter',
  'index',
  'init',
  'safe'
])
/** Settings of those sections that git uses to reach another repository. */
const transportKeys = new Set([
  'core.alternaterefscommand',
  'core.askpass',
  'core.gitproxy',
  'core.sshcommand'
])
const keptGitVariables = new Set([
  'GCM_INTERACTIVE',
  'GIT_HTTP_USER_AGENT',
  'GIT_INDEX_FILE',
  'GIT_LFS_SKIP_SMUDGE',
  'GIT_TERMINAL_PROMPT'
])
const transportVariablePattern =
  /^(?:GIT_|SSL_CERT_|CURL_|SSH_.*ASKPASS|XDG_CONFIG_HOME$|NETRC$)|_proxy$/i

interface IGitSetting {
  key: string
  /** undefined: the key stands alone, which git reads as true. */
  value: string | undefined
}

export function mountDirectory(): string {
  return '/etc/osdc-git-cache/v1'
}

/** The mounted configuration, or undefined when there is none to use. */
export async function loadConfig(
  directory: string
): Promise<ICacheConfig | undefined> {
  if (process.platform !== 'linux') {
    return undefined
  }

  const caPath = path.join(directory, 'ca.pem')
  try {
    const config = await readFile(path.join(directory, 'config.json'))
    const ca = await readFile(caPath)
    if (config === undefined && ca === undefined) {
      return undefined
    }
    if (config === undefined || ca === undefined) {
      throw new Error('config.json or ca.pem is missing')
    }
    checkCertificates(ca)
    return {...parseConfig(config), caPath, ca}
  } catch (error) {
    core.info(
      `The Git object cache is not used, its configuration in ${directory} is invalid: ${
        (error as Error).message
      }`
    )
    return undefined
  }
}

export function parseControl(value: string | undefined): Control {
  if (!value) {
    return 'normal'
  }
  if (value !== 'direct' && value !== 'mixed') {
    core.warning(
      `OSDC_GIT_CACHE_CONTROL must be 'direct' or 'mixed'; the Git object cache is not used`
    )
    return 'direct'
  }
  return value
}

/** The normalized `owner/repo` of a plain GitHub HTTPS URL. */
export function parseRepositoryUrl(url: string): string | undefined {
  const name = /^https:\/\/github\.com\/([^/]+\/[^/]+)\/?$/i.exec(url)?.[1]
  if (!isRepoName(name)) {
    return undefined
  }
  const normalized = normalizeName(name)
  return normalized.endsWith('.git') ? undefined : normalized
}

export function mirrorUrl(hit: IHit): string {
  return `${hit.replica}/v1/git/${hit.repoId}.git`
}

/**
 * The git options that send the requests of one command for this URL to the
 * mirror. git rewrites URLs by prefix, so the command must not reach for any
 * other repository whose URL starts with it.
 */
export function mirrorOptions(
  hit: IHit,
  url: string,
  caPath: string,
  emptyDirectory: string
): string[] {
  const mirror = mirrorUrl(hit)
  // An `http.cookieFile`, even an empty one, would turn cookies on.
  const http = [
    'extraHeader=',
    `extraHeader=${generationHeader}: ${hit.generation}`,
    'sslVerify=true',
    `sslCAInfo=${caPath}`,
    // Without it libcurl trusts its built-in directory next to the bundle.
    `sslCAPath=${emptyDirectory}`,
    'proxy=',
    'followRedirects=false',
    'emptyAuth=false',
    'lowSpeedLimit=1',
    'lowSpeedTime=60'
  ]
  return [
    `url.${mirror}.insteadOf=${url}`,
    ...http.map(setting => `http.${mirror}.${setting}`),
    'credential.helper=',
    'core.askPass=',
    'protocol.version=2',
    'fetch.recurseSubmodules=no',
    'submodule.recurse=false',
    'gc.auto=0',
    'maintenance.auto=false'
  ].flatMap(setting => ['-c', setting])
}

/** The environment of a mirror command, from that of a direct one. */
export function mirrorEnvironment(
  env: {[key: string]: string | undefined},
  home: string
): {[key: string]: string} {
  const result: {[key: string]: string} = {}
  for (const [name, value] of Object.entries(env)) {
    if (
      value !== undefined &&
      (keptGitVariables.has(name) || !transportVariablePattern.test(name))
    ) {
      result[name] = value
    }
  }
  return {...result, HOME: home, GIT_CONFIG_NOSYSTEM: '1'}
}

/**
 * Writes the `.gitconfig` of mirror commands. It is a file because older git
 * reads `safe.directory` from no other place.
 */
export async function createMirrorHome(
  git: IGitCommandManager,
  directory: string
): Promise<void> {
  const settings = [
    ...((await readSettings(git, ['--system'])) ?? []),
    ...((await readSettings(git, ['--global'])) ?? [])
  ].filter(
    ({key}) =>
      homeSections.has(key.substring(0, key.indexOf('.'))) &&
      !transportKeys.has(key)
  )
  await fs.promises.writeFile(
    path.join(directory, '.gitconfig'),
    settings.map(formatSetting).join(''),
    'latin1'
  )
}

/**
 * The first setting of the repository's own configuration that could change
 * where or how a mirror command connects to fetch `url`. Without its
 * subsection, which can be a URL that holds a credential.
 */
export async function findConflictingConfig(
  git: IGitCommandManager,
  directory: string,
  url: string
): Promise<string | undefined> {
  const repository = ['-C', directory]
  const settings = await readSettings(git, ['--local'], repository)
  if (!settings) {
    return '(unreadable)'
  }
  if (settings.some(({key}) => key === 'extensions.worktreeconfig')) {
    settings.push(
      ...((await readSettings(git, ['--worktree'], repository)) ?? [])
    )
  }
  // git fetches from the first of several URLs.
  const urls = settings.filter(({key}) => key === 'remote.origin.url')
  const conflict =
    settings.find(isConflicting) ??
    urls.find(({value}, index) => index > 0 || value !== url)
  const names = conflict?.key.split('.')
  return names && `${names[0]}.${names[names.length - 1]}`
}

async function readFile(file: string): Promise<string | undefined> {
  let handle: fs.promises.FileHandle
  try {
    handle = await fs.promises.open(file, 'r')
  } catch (error) {
    if ((error as {code?: string}).code === 'ENOENT') {
      return undefined
    }
    throw error
  }
  try {
    if ((await handle.stat()).size > maxFileBytes) {
      throw new Error(`${path.basename(file)} is over ${maxFileBytes} bytes`)
    }
    return await handle.readFile('utf8')
  } finally {
    await handle.close()
  }
}

function parseConfig(text: string): Omit<ICacheConfig, 'caPath' | 'ca'> {
  const config: unknown = JSON.parse(text)
  if (
    !hasExactKeys(config, [
      'version',
      'replicas',
      'roots',
      'maxStaleMainSeconds'
    ]) ||
    config.version !== contractVersion
  ) {
    throw new Error(`config.json is no version ${contractVersion} document`)
  }
  if (!isReplicaList(config.replicas)) {
    throw new Error('replicas must be distinct https origins')
  }
  if (!isRootList(config.roots)) {
    throw new Error('roots must be repositories with distinct ids and names')
  }
  if (!isInteger(config.maxStaleMainSeconds, 0, maxStaleMainSeconds)) {
    throw new Error(`maxStaleMainSeconds must be 0 to ${maxStaleMainSeconds}`)
  }
  return {
    replicas: config.replicas,
    roots: config.roots,
    maxStaleMainSeconds: config.maxStaleMainSeconds
  }
}

function isReplicaList(value: unknown): value is string[] {
  return (
    Array.isArray(value) &&
    value.length > 0 &&
    new Set(value).size === value.length &&
    value.every(origin => {
      const port = matches(origin, originPattern)
        ? (originPattern.exec(origin)?.[1] ?? '443')
        : ''
      return isInteger(Number(port), 1, 65535)
    })
  )
}

function isRootList(value: unknown): value is IRepoEntry[] {
  return (
    Array.isArray(value) &&
    value.length > 0 &&
    value.every(entry => isRepoEntry(entry)) &&
    new Set(value.map((entry: IRepoEntry) => entry.repoId)).size ===
      value.length &&
    hasUniqueNames(value)
  )
}

function checkCertificates(bundle: string): void {
  const blocks = bundle.match(certificatePattern) ?? []
  const rest = bundle.replace(certificatePattern, '').split('\n')
  if (
    blocks.length === 0 ||
    rest.some(line => line.trim() && !line.startsWith('#'))
  ) {
    throw new Error('ca.pem is no list of PEM certificates')
  }
  for (const block of blocks) {
    new crypto.X509Certificate(block)
  }
}

/**
 * Reads one configuration source of git with the files it includes, or
 * undefined when git cannot. The values are bytes, one per character, and must
 * not reach a log: they can be credentials.
 */
async function readSettings(
  git: IGitCommandManager,
  source: string[],
  options: string[] = []
): Promise<IGitSetting[] | undefined> {
  const output: Buffer[] = []
  const {exitCode} = await git.execGit(
    [...options, 'config', ...source, '--includes', '--null', '--list'],
    true,
    true,
    {stdout: (data: Buffer) => output.push(data)}
  )
  if (exitCode !== 0) {
    return undefined
  }
  return Buffer.concat(output)
    .toString('latin1')
    .split('\0')
    .slice(0, -1)
    .map(entry => {
      const end = entry.indexOf('\n')
      return end < 0
        ? {key: entry, value: undefined}
        : {key: entry.substring(0, end), value: entry.substring(end + 1)}
    })
}

function formatSetting({key, value}: IGitSetting): string {
  const quote = (text: string): string =>
    `"${text.replace(/["\\]/g, '\\$&').replace(/\n/g, '\\n')}"`
  const first = key.indexOf('.')
  const last = key.lastIndexOf('.')
  const section =
    first === last
      ? key.substring(0, first)
      : `${key.substring(0, first)} ${quote(key.substring(first + 1, last))}`
  const name = key.substring(last + 1)
  return value === undefined
    ? `[${section}]\n\t${name}\n`
    : `[${section}]\n\t${name} = ${quote(value)}\n`
}

function isConflicting({key, value}: IGitSetting): boolean {
  const section = key.substring(0, key.indexOf('.'))
  const name = key.substring(key.lastIndexOf('.') + 1)
  const subsection = key.slice(section.length + 1, -name.length - 1)

  switch (section) {
    case 'http':
    case 'https':
      return key !== `http.${githubUrl}.extraheader`
    case 'url': {
      const prefix = value?.toLowerCase() ?? ''
      return (
        subsection !== githubUrl ||
        prefix.startsWith(githubUrl) ||
        githubUrl.startsWith(prefix)
      )
    }
    case 'remote':
      return (
        ['vcs', 'proxy', 'proxyauthmethod', 'uploadpack'].includes(name) ||
        (['promisor', 'partialclonefilter'].includes(name) &&
          subsection !== 'origin')
      )
    case 'protocol':
      return key !== 'protocol.version'
    default:
      return (
        ['core.gitproxy', 'fetch.bundleuri'].includes(key) ||
        (key === 'extensions.partialclone' && value !== 'origin')
      )
  }
}
