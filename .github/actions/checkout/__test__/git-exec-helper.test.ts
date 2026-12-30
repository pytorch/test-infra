import * as exec from '@actions/exec'
import * as fshelper from '../lib/fs-helper'
import * as commandManager from '../lib/git-command-manager'

let git: commandManager.IGitCommandManager
const mockExec = jest.fn()

describe('git command execution', () => {
  const executor = jest.fn()

  beforeEach(async () => {
    jest.spyOn(fshelper, 'fileExistsSync').mockImplementation(jest.fn())
    jest.spyOn(fshelper, 'directoryExistsSync').mockImplementation(jest.fn())
    mockExec.mockImplementation((path, args, options) => {
      options.listeners.stdout(Buffer.from('2.18'))
      return 0
    })
    jest.spyOn(exec, 'exec').mockImplementation(mockExec)
    executor.mockResolvedValue(0)
    git = await commandManager.createCommandManager('test', false, false)
    mockExec.mockClear()
  })

  afterEach(() => {
    jest.restoreAllMocks()
  })

  it('runs git directly by default, with the job environment under its own', async () => {
    process.env['EXEC_TEST'] = 'job'
    process.env['GIT_TERMINAL_PROMPT'] = '1'
    try {
      const output = await git.execGit(['status'], true, true)
      expect(output).toEqual({stdout: '2.18', exitCode: 0})
    } finally {
      delete process.env['EXEC_TEST']
      delete process.env['GIT_TERMINAL_PROMPT']
    }
    expect(mockExec).toHaveBeenCalledWith(
      expect.stringMatching(/^".*git.*"$/),
      ['status'],
      {
        cwd: 'test',
        env: expect.objectContaining({
          EXEC_TEST: 'job',
          GIT_TERMINAL_PROMPT: '0'
        }),
        silent: true,
        ignoreReturnCode: true,
        listeners: {stdout: expect.any(Function)}
      }
    )
  })

  it('runs git through an executor only inside its action', async () => {
    executor.mockImplementation(async (path, args, options) => {
      options.listeners.stdout(Buffer.from('scoped'))
      return 3
    })
    const output = await git.withExecutor(
      executor,
      async () => await git.execGit(['status'])
    )
    expect(output).toEqual({stdout: 'scoped', exitCode: 3})
    expect(executor).toHaveBeenCalledWith(
      expect.stringMatching(/^[^"]*git[^"]*$/),
      ['status'],
      expect.objectContaining({cwd: 'test'})
    )
    expect(mockExec).not.toHaveBeenCalled()

    await git.execGit(['status'])
    expect(mockExec).toHaveBeenCalledTimes(1)
    expect(executor).toHaveBeenCalledTimes(1)
  })

  it('puts the previous executor back when an action throws', async () => {
    const inner = jest.fn().mockRejectedValue(new Error('inner'))
    await git.withExecutor(executor, async () => {
      await expect(
        git.withExecutor(inner, async () => await git.checkoutDetach())
      ).rejects.toThrow('inner')
      await git.checkoutDetach()
    })
    expect(inner).toHaveBeenCalledTimes(1)
    expect(executor).toHaveBeenCalledTimes(1)
    await git.checkoutDetach()
    expect(mockExec).toHaveBeenCalledTimes(1)
  })

  it('fetches once with singleAttempt', async () => {
    mockExec.mockImplementation(() => {
      throw new Error('no route')
    })
    await expect(git.fetch(['a'], {singleAttempt: true})).rejects.toThrow(
      'no route'
    )
    expect(mockExec).toHaveBeenCalledTimes(1)
    expect(mockExec.mock.calls[0][1]).toEqual([
      '-c',
      'protocol.version=2',
      'fetch',
      '--no-tags',
      '--prune',
      '--no-recurse-submodules',
      'origin',
      'a'
    ])
  })
})
