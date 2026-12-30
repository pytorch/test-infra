import * as fs from 'fs'
import * as os from 'os'
import * as path from 'path'
import {execFile, execFileSync} from 'child_process'

const commandLimitMs = 60000

/** git's own programs. A `git` found first on PATH can be a wrapper that retries. */
export const gitDirectory = execFileSync('git', ['--exec-path'])
  .toString()
  .trim()

/** What git servers and git itself get: no configuration, credentials or proxy of this host. */
export const bareEnvironment = {
  PATH: `${gitDirectory}:${process.env['PATH']}`,
  HOME: '/nonexistent',
  LC_ALL: 'C',
  GIT_CONFIG_NOSYSTEM: '1',
  GIT_CONFIG_GLOBAL: '/dev/null',
  GIT_TERMINAL_PROMPT: '0'
}

export type Environment = Record<string, string | undefined>

interface ICommandOptions {
  cwd?: string
  env?: Environment
  input?: string
}

export async function run(
  command: string,
  args: string[],
  options: ICommandOptions = {}
): Promise<string> {
  return new Promise((resolve, reject) => {
    const child = execFile(
      command,
      args,
      {
        cwd: options.cwd,
        env: options.env ?? bareEnvironment,
        timeout: commandLimitMs,
        maxBuffer: 64 * 1024 * 1024
      },
      (error, stdout, stderr) =>
        error
          ? reject(new Error(`${error.message}\n${stdout}${stderr}`))
          : resolve(stdout)
    )
    child.stdin?.on('error', () => undefined)
    child.stdin?.end(options.input ?? '')
  })
}

export interface ITls {
  key: string
  cert: string
  ca: string
}

export async function makeTls(names: string): Promise<ITls> {
  const directory = await fs.promises.mkdtemp(path.join(os.tmpdir(), 'tls-'))
  const openssl = async (args: string): Promise<string> =>
    run('openssl', args.split(' '), {cwd: directory})
  const read = async (name: string): Promise<string> =>
    fs.promises.readFile(path.join(directory, name), 'utf8')
  const newKey = '-newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes'
  try {
    await fs.promises.writeFile(
      path.join(directory, 'san'),
      `subjectAltName=${names}\nbasicConstraints=critical,CA:FALSE\n`
    )
    await openssl(
      `req -x509 ${newKey} -keyout ca.key -out ca.pem -days 2 -subj /CN=fixture-ca`
    )
    await openssl(
      `req -new ${newKey} -keyout key.pem -out csr.pem -subj /CN=fixture`
    )
    await openssl(
      'x509 -req -in csr.pem -CA ca.pem -CAkey ca.key -set_serial 1 -days 2 -extfile san -out cert.pem'
    )
    return {
      key: await read('key.pem'),
      cert: await read('cert.pem'),
      ca: await read('ca.pem')
    }
  } finally {
    await fs.promises.rm(directory, {recursive: true})
  }
}

export function lines(output: string): string[] {
  return output.split('\n').filter(line => line)
}

/** Copies a directory of git, which never changes a file in place. */
export function linkTree(from: string, to: string): void {
  fs.mkdirSync(to, {recursive: true})
  for (const entry of fs.readdirSync(from, {withFileTypes: true})) {
    const [source, target] = [from, to].map(dir => path.join(dir, entry.name))
    if (entry.isDirectory()) {
      linkTree(source, target)
    } else {
      fs.linkSync(source, target)
    }
  }
}
