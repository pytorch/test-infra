import {getRefSpecDestination} from '../ref-helper'
import {
  IMainObservation,
  Profile,
  matches,
  maxClockSkewSeconds,
  maxStaleMainSeconds,
  normalizeName,
  oidPattern
} from './types'

const mainRef = 'refs/remotes/origin/main'
const mainRefSpec = `+refs/heads/main:${mainRef}`

const workflowRefPattern =
  /^([^/@]+\/[^/@]+)\/\.github\/workflows\/([^/@]+)@(.+)$/
const events = new Set([
  'pull_request',
  'push',
  'schedule',
  'workflow_dispatch'
])
/** Branches whose jobs release, or decide what lands or is released. */
const strictBranchPattern =
  /^(?:(?:.+\/)?release\/|nightly(?:$|[-/])|viable\/|landchecks?\/|gh-readonly-queue\/)/i

/**
 * Workflows of pytorch/pytorch whose Linux `test` jobs are ordinary CI. Each
 * one starts the `build` and `test` jobs of the reusable Linux workflows, and
 * no job of the same id with another purpose.
 */
const pytorchTests = [
  'attention_op_microbenchmark.yml',
  'b200-cuspy.yml',
  'b200-distributed.yml',
  'b200-symm-mem.yml',
  'better-benchmark-b200.yml',
  'cpp-faketensor-weekly.yml',
  'distributed-rdma.yml',
  'dtensor.yml',
  'dynamo-unittest.yml',
  'h100-cutlass-backend.yml',
  'h100-distributed.yml',
  'h100-symm-mem.yml',
  'inductor-micro-benchmark-x86.yml',
  'inductor-micro-benchmark.yml',
  'inductor-nightly.yml',
  'inductor-pallas.yml',
  'inductor-perf-compare.yml',
  'inductor-perf-test-b200.yml',
  'inductor-perf-test-nightly-aarch64.yml',
  'inductor-perf-test-nightly-h100.yml',
  'inductor-perf-test-nightly-rocm-mi300.yml',
  'inductor-perf-test-nightly-rocm-mi350.yml',
  'inductor-perf-test-nightly-x86-zen.yml',
  'inductor-perf-test-nightly-x86.yml',
  'inductor-perf-test-nightly-xpu.yml',
  'inductor-perf-test-nightly.yml',
  'inductor-periodic.yml',
  'inductor-rocm-mi200.yml',
  'inductor-rocm-mi300.yml',
  'inductor-rocm-mi350.yml',
  'inductor-unittest.yml',
  'inductor.yml',
  'native-aot.yml',
  'operator_benchmark.yml',
  'operator_microbenchmark.yml',
  'operator_microbenchmark_compare.yml',
  'periodic-rocm-mi200.yml',
  'periodic-rocm-mi300.yml',
  'periodic-rocm-mi350.yml',
  'periodic-strict.yml',
  'periodic.yml',
  'pull.yml',
  'rocm-mi200.yml',
  'rocm-mi300.yml',
  'rocm-mi350.yml',
  'rocm-preview.yml',
  'rocm-rx7900.yml',
  's390x-periodic.yml',
  'scheduled-rocm-mi200.yml',
  'scheduled-rocm-mi300.yml',
  'slow-rocm-mi200.yml',
  'slow.yml',
  'td-holdout-unstable.yml',
  'test-b200.yml',
  'test-gb300.yml',
  'test-h100.yml',
  'torchtitan.yml',
  'trunk-rocm-sandbox.yml',
  'trunk.yml',
  'tsan.yml',
  'unstable.yml',
  'xpu.yml'
]
/** Workflows of pytorch/executorch whose `linux_job` calls are ordinary CI. */
const executorchJobs = [
  'arm.yml',
  'build-cadence-runner.yml',
  'build-presets.yml',
  'cuda.yml',
  'cuda-windows.yml',
  'nxp-weekly.yml',
  'periodic.yml',
  'pull.yml',
  'riscv64.yml',
  'rocm.yml',
  'test-backend-arm.yml',
  'test-backend-cadence.yml',
  'test-backend-cortex-m.yml',
  'test-backend-cpu.yml',
  'test-backend-nxp.yml',
  'test-backend-openvino.yml',
  'test-backend-qnn.yml',
  'test-backend-vulkan.yml',
  'test-backend-webgpu.yml',
  'test-backend-xnnpack.yml',
  'test-espressif.yml',
  'test-native-gpu.yml',
  'test-pico2-build.yml',
  'test-webgpu-native.yml',
  'trunk.yml',
  'vulkan.yml'
]

/** `<repository> <job id>`: the files of the workflows that may start the job. */
const ordinaryJobs = new Map([
  [
    'pytorch/pytorch build',
    new Set([...pytorchTests, 'riscv64.yml', 's390.yml'])
  ],
  ['pytorch/pytorch lint', new Set(['lint.yml'])],
  ['pytorch/pytorch test', new Set(pytorchTests)],
  ['pytorch/executorch job', new Set(executorchJobs)]
])

export interface IRootFetchPlan {
  profile: Profile
  /** The refspecs for a hit: `main` is fetched as the commit it observed. */
  refSpecs(main: IMainObservation | null): string[]
}

/** How the cache can serve a root fetch, or undefined when it cannot. */
export function planRootFetch(
  refSpecs: string[],
  fetchTags: boolean,
  commit: string
): IRootFetchPlan | undefined {
  const [primary, ...others] = refSpecs
  const destination = getRefSpecDestination(primary ?? '')
  const wantsMain = others.length === 1 && others[0] === mainRefSpec
  if (
    !oidPattern.test(commit) ||
    (primary !== commit &&
      (!destination || primary !== `+${commit}:${destination}`)) ||
    (others.length > 0 && !wantsMain) ||
    (wantsMain && destination === mainRef)
  ) {
    return undefined
  }

  return {
    profile: fetchTags ? 'pin-main-tags' : wantsMain ? 'pin-main' : 'pin',
    refSpecs: main => {
      if (!wantsMain) {
        return [primary]
      }
      if (!main) {
        throw new Error('The Git object cache reported no main')
      }
      return [primary, `+${main.oid}:${mainRef}`]
    }
  }
}

/** Whether a hit's `main` may be used, or undefined when it may not. */
export function checkMain(
  main: IMainObservation | null,
  profile: Profile,
  staleAllowed: boolean,
  maxStaleSeconds: number,
  nowSeconds: number
): 'fresh' | 'stale' | undefined {
  if (profile === 'pin') {
    return 'fresh'
  }
  if (!main || main.observedAt > nowSeconds + maxClockSkewSeconds) {
    return undefined
  }
  if (main.refresh === 'fresh') {
    return 'fresh'
  }
  return profile === 'pin-main' &&
    staleAllowed &&
    maxStaleSeconds > 0 &&
    nowSeconds - main.observedAt <=
      Math.min(maxStaleSeconds, maxStaleMainSeconds)
    ? 'stale'
    : undefined
}

/**
 * Whether this job is one that may compare with an older `main`: a listed job
 * of ordinary CI, on an ordinary branch or pull request, that checks out the
 * repository its workflow comes from.
 */
export function allowsStaleMain(
  env: {[key: string]: string | undefined},
  targetRepository: string
): boolean {
  const [, workflowRepository, workflow, workflowRef] =
    workflowRefPattern.exec(env['GITHUB_WORKFLOW_REF'] ?? '') ?? []
  const repository = normalizeName(targetRepository)
  const ref = env['GITHUB_REF'] ?? ''
  const event = env['GITHUB_EVENT_NAME'] ?? ''
  const branch =
    event === 'pull_request'
      ? /^refs\/pull\/\d+\/merge$/.test(ref) && env['GITHUB_BASE_REF']
      : /^refs\/heads\/(.+)$/.exec(ref)?.[1]

  return (
    normalizeName(env['GITHUB_REPOSITORY'] ?? '') === repository &&
    normalizeName(workflowRepository ?? '') === repository &&
    workflowRef === ref &&
    matches(env['GITHUB_SHA'], oidPattern) &&
    env['GITHUB_WORKFLOW_SHA'] === env['GITHUB_SHA'] &&
    events.has(event) &&
    env['GITHUB_REF_TYPE'] !== 'tag' &&
    !!branch &&
    !strictBranchPattern.test(branch) &&
    !strictBranchPattern.test(env['GITHUB_BASE_REF'] ?? '') &&
    !!ordinaryJobs.get(`${repository} ${env['GITHUB_JOB']}`)?.has(workflow)
  )
}
