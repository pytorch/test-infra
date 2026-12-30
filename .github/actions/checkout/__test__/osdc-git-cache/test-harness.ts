import * as fs from 'fs'
import * as os from 'os'
import * as path from 'path'
import * as config from '../../lib/osdc-git-cache/config'
import * as gitSourceProvider from '../../lib/git-source-provider'
import * as stateHelper from '../../lib/state-helper'
import {IGitSourceSettings} from '../../lib/git-source-settings'
import {RetryHelper} from '../../lib/retry-helper'
import {IRepoEntry} from '../../lib/osdc-git-cache/types'
import {
  IPin,
  IProject,
  makeProject,
  openRepository,
  repositoryPath,
  Repository
} from './fixture-repositories'
import {GitHub, Replica} from './fixture-servers'
import {
  bareEnvironment,
  Environment,
  ITls,
  linkTree,
  makeTls,
  run
} from './fixture-tools'

export const fakeToken = 'fixture-token-never-to-be-seen'

const roots: IRepoEntry[] = [
  {repoId: 'pt', name: 'pytorch/pytorch', aliases: []},
  {repoId: 'et', name: 'pytorch/executorch', aliases: []}
]

let certificates: Promise<ITls[]> | undefined
let template: Promise<IProject> | undefined
const templateDirectory = fs.mkdtempSync(
  path.join(os.tmpdir(), 'git-cache-template-')
)

afterAll(() => fs.rmSync(templateDirectory, {recursive: true}))

type Overrides = Partial<IGitSourceSettings> & {
  /** Variables of the runner to change; undefined removes one. */
  env?: Environment
}

/**
 * A runner's disk, GitHub and two cache replicas. The process runs one
 * checkout at a time: it changes process.env and captures stdout meanwhile.
 */
export class World {
  readonly root: string
  readonly workspace: string
  readonly mount: string
  /** What the last checkout() or cleanup() printed, but for `::add-mask::`. */
  log = ''
  /** What the last checkout() set with core.setOutput. */
  outputs: Record<string, string> = {}
  private environment: Environment = {}

  private constructor(
    root: string,
    readonly github: GitHub,
    readonly replicas: Replica[]
  ) {
    this.root = root
    this.workspace = path.join(root, 'workspace')
    this.mount = path.join(root, 'mount')
  }

  static async create(): Promise<World> {
    certificates ??= Promise.all([
      makeTls('DNS:github.com'),
      makeTls('IP:127.0.0.1,IP:127.0.0.2')
    ])
    const [githubTls, cacheTls] = await certificates
    // git reports real paths.
    const root = await fs.promises.realpath(
      await fs.promises.mkdtemp(path.join(os.tmpdir(), 'git-cache-world-'))
    )
    const github = new GitHub(githubTls, path.join(root, 'github'))
    const replicas = ['127.0.0.1', '127.0.0.2'].map(
      host =>
        new Replica(cacheTls, {host, roots, directory: path.join(root, host)})
    )
    const world = new World(root, github, replicas)
    for (const name of ['workspace', 'temp', 'home', 'github']) {
      await fs.promises.mkdir(path.join(root, name))
    }
    const proxy = await github.start()
    await Promise.all(replicas.map(async replica => replica.start()))
    await fs.promises.writeFile(path.join(root, 'github-ca.pem'), githubTls.ca)
    await fs.promises.writeFile(path.join(root, 'system.gitconfig'), '')
    await fs.promises.writeFile(
      path.join(root, 'home', '.gitconfig'),
      `[http]\n\tproxy = ${proxy}\n[http "https://github.com/"]\n\tproxy = ${proxy}\n\tsslCAInfo = ${root}/github-ca.pem\n`
    )
    world.environment = jobEnvironment(root, proxy)
    world.writeMount(cacheTls.ca)
    return world
  }

  /** Ends everything. Fails when a server met an error of its own. */
  async close(): Promise<void> {
    try {
      const servers = [this.github, ...this.replicas]
      await Promise.all(servers.map(async server => server.close()))
    } finally {
      await fs.promises.rm(this.root, {recursive: true, force: true})
    }
  }

  /** Changes the mounted config.json. */
  configure(changes: Record<string, unknown>): void {
    const file = path.join(this.mount, 'config.json')
    const current = JSON.parse(fs.readFileSync(file, 'utf8'))
    fs.writeFileSync(file, JSON.stringify({...current, ...changes}))
  }

  unmount(): void {
    fs.rmSync(this.mount, {recursive: true})
  }

  /** The repository on GitHub, made when there is none yet. */
  async repository(name: string): Promise<Repository> {
    return await openRepository(
      name,
      repositoryPath(this.github.directory, name)
    )
  }

  /** The repositories of makeProject(), as if made for this world alone. */
  async project(): Promise<IProject> {
    template ??= makeProject(templateDirectory)
    const project = await template
    linkTree(templateDirectory, this.github.directory)
    return project
  }

  /** Lets replicas serve these commits, with GitHub's refs of now. */
  async publish(pins: IPin[], replicas = this.replicas): Promise<void> {
    for (const {repository, oid} of pins) {
      const upstream = await this.repository(repository)
      const refs = await upstream.refs()
      for (const replica of replicas) {
        replica.publish(repository, oid, upstream.directory, refs)
      }
    }
  }

  /**
   * Runs the action as checkout-pytorch does for a treeless recursive checkout
   * into the workspace. Rejects when the action does, with the log.
   */
  async checkout({env, ...overrides}: Overrides = {}): Promise<void> {
    const settings: IGitSourceSettings = {
      repositoryPath: this.workspace,
      repositoryOwner: 'pytorch',
      repositoryName: 'pytorch',
      ref: '',
      commit: '',
      singleBranch: true,
      additionalFetchRefs: ['refs/heads/main'],
      clean: true,
      filter: 'tree:0',
      sparseCheckout: undefined as unknown as string[],
      sparseCheckoutConeMode: true,
      fetchDepth: 0,
      fetchTags: false,
      showProgress: false,
      lfs: false,
      submodules: true,
      nestedSubmodules: true,
      submodulesFilter: 'tree:0',
      authToken: fakeToken,
      sshKey: '',
      sshKnownHosts: '',
      sshStrict: true,
      sshUser: 'git',
      persistCredentials: true,
      workflowOrganizationId: undefined,
      setSafeDirectory: true,
      githubServerUrl: undefined,
      ...overrides
    }
    await this.asJob(env, async () => gitSourceProvider.getSource(settings))
  }

  /** Runs the action's post step. */
  async cleanup(directory = this.workspace): Promise<void> {
    const saved = jest.replaceProperty(
      stateHelper,
      'PostSetSafeDirectory',
      true
    )
    try {
      await this.asJob({}, async () => gitSourceProvider.cleanup(directory))
    } finally {
      saved.restore()
    }
  }

  /** Runs git as a later step of the job would. Resolves with its stdout. */
  async git(args: string[], cwd = this.workspace): Promise<string> {
    return await run('git', args, {cwd, env: this.environment})
  }

  private writeMount(ca: string): void {
    fs.mkdirSync(this.mount)
    fs.writeFileSync(path.join(this.mount, 'ca.pem'), ca)
    fs.writeFileSync(
      path.join(this.mount, 'config.json'),
      JSON.stringify({
        version: 1,
        replicas: this.replicas.map(({origin}) => origin),
        roots,
        maxStaleMainSeconds: 43200
      })
    )
  }

  private async asJob(
    env: Environment = {},
    action: () => Promise<void>
  ): Promise<void> {
    const chunks: Buffer[] = []
    const capture = (chunk: string | Uint8Array): boolean =>
      chunks.push(Buffer.from(chunk as string)) > 0
    const outputFile = path.join(this.root, 'output')
    fs.writeFileSync(outputFile, '')
    fs.writeFileSync(path.join(this.root, 'state'), '')

    const before = {...process.env}
    setEnvironment({...this.environment, ...env})
    const spies = [
      jest.spyOn(process.stdout, 'write').mockImplementation(capture),
      jest.spyOn(process.stderr, 'write').mockImplementation(capture),
      jest.spyOn(config, 'mountDirectory').mockReturnValue(this.mount),
      // Random waits get their shortest.
      jest.spyOn(Math, 'random').mockReturnValue(0),
      jest
        .spyOn(
          RetryHelper.prototype as unknown as {sleep(): Promise<void>},
          'sleep'
        )
        .mockResolvedValue()
    ]
    let failure: Error | undefined
    try {
      await action()
    } catch (error) {
      failure = error as Error
    } finally {
      for (const spy of spies) {
        spy.mockRestore()
      }
      setEnvironment(before)
    }
    this.log = Buffer.concat(chunks)
      .toString()
      .replace(/^::add-mask::.*\n/gm, '')
    this.outputs = Object.fromEntries(
      [
        ...fs
          .readFileSync(outputFile, 'utf8')
          .matchAll(/^(.+)<<(ghadelimiter_.+)\n([^]*?)\n\2$/gm)
      ].map(([, name, , value]) => [name, value])
    )
    if (failure) {
      failure.message += `\n--- log ---\n${this.log}`
      throw failure
    }
  }
}

function jobEnvironment(root: string, proxy: string): Environment {
  return {
    PATH: bareEnvironment.PATH,
    LC_ALL: 'C',
    HOME: path.join(root, 'home'),
    TMPDIR: path.join(root, 'temp'),
    GIT_CONFIG_SYSTEM: path.join(root, 'system.gitconfig'),
    http_proxy: proxy,
    https_proxy: proxy,
    HTTPS_PROXY: proxy,
    CI: 'true',
    GITHUB_ACTIONS: 'true',
    GITHUB_ACTOR: 'octocat',
    GITHUB_API_URL: 'https://api.github.com',
    GITHUB_BASE_REF: 'main',
    GITHUB_EVENT_NAME: 'pull_request',
    GITHUB_JOB: 'build',
    GITHUB_OUTPUT: path.join(root, 'output'),
    GITHUB_REF: 'refs/pull/1/merge',
    GITHUB_REPOSITORY: 'pytorch/pytorch',
    GITHUB_RUN_ATTEMPT: '1',
    GITHUB_RUN_ID: '1000',
    GITHUB_SERVER_URL: 'https://github.com',
    GITHUB_SHA: '1'.repeat(40),
    GITHUB_STATE: path.join(root, 'state'),
    GITHUB_WORKFLOW: 'pull',
    GITHUB_WORKFLOW_REF:
      'pytorch/pytorch/.github/workflows/pull.yml@refs/pull/1/merge',
    GITHUB_WORKFLOW_SHA: '1'.repeat(40),
    GITHUB_WORKSPACE: path.join(root, 'workspace'),
    RUNNER_ARCH: 'X64',
    RUNNER_ENVIRONMENT: 'self-hosted',
    RUNNER_OS: 'Linux',
    RUNNER_TEMP: path.join(root, 'temp')
  }
}

function setEnvironment(env: Environment): void {
  for (const name of Object.keys(process.env)) {
    delete process.env[name]
  }
  for (const [name, value] of Object.entries(env)) {
    if (value !== undefined) {
      process.env[name] = value
    }
  }
}
