# The OSDC Git cache client

On OSDC's Linux job pods this action fetches public Git objects from a cache inside the cluster, so that a job whose commit the cluster has seen does not need GitHub to check it out. When the cache does not have something, or fails, the action gets it from GitHub as it always did.

The service is `osdc/modules/git-object-cache` in [pytorch/ci-infra](https://github.com/pytorch/ci-infra). Its README and `fixtures/v1` define the contract. The client is in `src/osdc-git-cache/`.

## Contents

- [When it is used](#when-it-is-used)
- [What it does](#what-it-does)
- [When something fails](#when-something-fails)
- [An older `origin/main`](#an-older-originmain)
- [Isolation](#isolation)
- [Controls](#controls)
- [Telemetry](#telemetry)
- [Tests](#tests)

## When it is used

Two files switch it on: `config.json` and `ca.pem` in `/etc/osdc-git-cache/v1/`, mounted read-only into the job. No input, environment variable or file of the workspace can do that, or name a server. Without them, with a file that is not valid, or on another system than Linux, the action runs the same commands as before.

| | From the cache | From GitHub |
|---|---|---|
| Repository | the roots in `config.json` (PyTorch and ExecuTorch), and the public submodules the service lists for them | all others |
| Root | a pinned commit, with `refs/heads/main` and tags when asked for | all branches (`fetch-depth: 0` without `single-branch`), a ref without a commit, other refs in `additional-fetch-refs` |
| Submodules | `https://github.com/<owner>/<repo>`, any pin, also when the root itself came from GitHub | other URLs, `submodule.active` set, an update strategy other than `checkout`, a `.gitmodules` over 1 MiB |
| Modes | any depth, filter and sparse checkout | `ssh-key`, `lfs`, the REST API fallback |

Only this action's own commands use the cache: the fetch, the objects a filtered checkout reads later, and the submodules. A `git fetch`, `git push` or lazy read in a later step goes to GitHub, because the remotes keep their GitHub URLs. A submodule from the cache has its commit and history, but no remote branches or tags until something fetches them. With a `fetch-depth`, a later `git fetch` in it gets all branches, where one cloned from GitHub follows only the default branch. One marked `shallow = true` in `.gitmodules` comes with its whole history, unless there is a `fetch-depth`.

## What it does

1. It asks a replica for the commit. The replica is chosen by repository and commit, so that jobs of one commit share its work.
2. On a hit it runs `git fetch` with options for that one command that send the repository's URL to the replica, bound to one immutable view of the repository. The files are then checked out through the same view.
3. Each submodule is looked up by itself, with the commit its parent pins, and updated with a `git submodule update` of its own. One repository at two commits, one of them in the cache, is no problem, and neither is a cached submodule inside one from GitHub.

If the service is still fetching a commit, the action waits up to 15 seconds per checkout, for everything together. The second checkout attempt of `checkout-pytorch` shares these 15 seconds.

## When something fails

A failed command is undone (refs, index, shallow boundary, configuration, packs), then the other replica is tried, then GitHub with the action's usual command and retries. What ends in the workspace is what GitHub alone would have given. The commit, the requested refs and every submodule's `HEAD` are checked, not only git's exit code.

| Limit | |
|---|---|
| A lookup | 2.5 s; a replica that fails is asked last from then on. Failed lookups cost at most 5 s per checkout, and 2.5 s more for each replica that had answered before |
| A connection for git | 10 s |
| A transfer without a byte | 60 s |
| One git command from the cache | 600 s; a replica that takes 10 s or more to fail is not used again in that checkout |
| Wait before the first fetch from GitHub after a miss or failure | 0.2 to 1.2 s, once per checkout, so that a burst of jobs does not hit GitHub at once |

If a failed command cannot be undone, the checkout ends with an error instead of going on from GitHub over a half-restored repository.

With `clean: false` on an existing repository, and no sparse checkout, everything the new commit needs is fetched before the working tree is touched.

## An older `origin/main`

While GitHub cannot be asked, the service still knows the last `main` it saw. Ordinary CI jobs of PyTorch and ExecuTorch take it for `origin/main`, up to 12 hours old (`maxStaleMainSeconds` in `config.json`; 0 forbids it), and say so in a warning with the commit and its age. Comparisons with it can differ from the live `main`: a build may pick another wheel to reuse.

`src/osdc-git-cache/job-classifier.ts` lists which jobs may, by repository, job id and the workflow file that started the run. Every other job, such as target determination, a release, a tag, a pull request without a known base branch or a workflow nobody listed, needs a `main` that is confirmed now, and goes to GitHub without one. To add a workflow, add its file name there after checking that none of its jobs with that id needs the live `main`.

The commit to check out, submodule pins, tags and the ref being checked out are never older than asked for.

## Isolation

Commands that go to a replica get no credentials, headers, cookies, credential helpers, proxies or TLS settings of the job. They trust only `ca.pem` and follow no redirect. Of the job's system and global git configuration they see only what decides how files are written, such as `core.autocrlf`. A repository whose own configuration has transport settings that could change this goes to GitHub.

Nothing of the cache stays in any git configuration.

## Controls

`OSDC_GIT_CACHE_CONTROL` in the environment of the step compares the paths on a mounted job. It can only reduce what comes from the cache.

| Value | Effect |
|---|---|
| unset | the cache when possible |
| `direct` | everything from GitHub, no lookup |
| `mixed` | the root from GitHub, submodules from the cache |
| anything else | like `direct`, with a warning |

## Telemetry

Every mounted checkout of a root repository ends with one log line, `OSDC_GIT_CACHE_TELEMETRY_V1` and a JSON object:

| Key | |
|---|---|
| `repository`, `commit`, `control`, `outcome` | `control` is `normal`, `direct` or `mixed`; `outcome` is `success` or `failure`; `commit` is `null` for a ref without a pinned commit |
| `path.root`, `path.dependency` | where git got objects from: `cache`, `direct`, `mixed`, or `none` when nothing had to be transferred; `null` when that could not be measured |
| `git.<root or dependency>.<cache or direct>` | `commands`, `failed`, `requests`, `headerBytes`, `bodyBytes`, `statuses` (HTTP 400 and up). Failed attempts, retries and later reads of a filtered checkout are included |
| `lookups` | answers by status, `failed`, `responseBytes`, `askingMs`, and `waitingMs` for commits still being fetched |
| `fallbacks.<root or dependency>` | how often something went to GitHub, by reason: `control`, `unsupported`, `conflicting_config`, `miss`, `busy`, `pending_budget`, `stale_main`, `unreachable`, `gone`, `withdrawn`, `timeout`, `git_error`, `wrong_output` |
| `staleMainAgeSeconds` | the age of an older `main` that was used, else `null` |
| `durationsMs`, `totalMs` | time of the fetch, the checkout and the submodules, and of all |

`null` means not measured; it is never written as 0. Requests and bytes are git's own, as its libcurl reports them: HTTP/2 headers count uncompressed, and the bodies of HTTP/1.1 answers include their chunk framing. They come from git's curl trace, which goes through a pipe and is counted without being kept. TLS, LFS and the GitHub API are not counted. The line holds no URL, header or token.

## Tests

`npm test` runs them on Linux with git and `openssl`: units, and the whole action with real git against a stand-in for GitHub and two for the replicas (`__test__/osdc-git-cache/`).
