import * as core from '@actions/core'
import * as exec from '@actions/exec'
import * as fshelper from './fs-helper'

export type GitExecutor = (
  gitPath: string,
  args: string[],
  options: exec.ExecOptions
) => Promise<number>

export interface IGitCommandContext {
  gitPath: string
  gitEnv: {[key: string]: string}
  workingDirectory: string
  executor: GitExecutor
}

export class GitOutput {
  stdout = ''
  exitCode = 0
}

export const defaultExecutor: GitExecutor = async (gitPath, args, options) =>
  await exec.exec(`"${gitPath}"`, args, options)

export async function execGit(
  context: IGitCommandContext,
  args: string[],
  allowAllExitCodes = false,
  silent = false,
  customListeners = {}
): Promise<GitOutput> {
  fshelper.directoryExistsSync(context.workingDirectory, true)

  const result = new GitOutput()

  const env: {[key: string]: string} = {}
  for (const key of Object.keys(process.env)) {
    env[key] = process.env[key] as string
  }
  for (const key of Object.keys(context.gitEnv)) {
    env[key] = context.gitEnv[key]
  }

  const defaultListener = {
    stdout: (data: Buffer) => {
      stdout.push(data.toString())
    }
  }

  const mergedListeners = {...defaultListener, ...customListeners}

  const stdout: string[] = []
  const options = {
    cwd: context.workingDirectory,
    env,
    silent,
    ignoreReturnCode: allowAllExitCodes,
    listeners: mergedListeners
  }

  result.exitCode = await context.executor(context.gitPath, args, options)
  result.stdout = stdout.join('')

  core.debug(result.exitCode.toString())
  core.debug(result.stdout)

  return result
}
