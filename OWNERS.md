# Component owners: test-infra

This page lists the components of the PyTorch CI infrastructure that have code in pytorch/test-infra, what each one does and who owns it. Owners review changes to their paths: [CODEOWNERS](CODEOWNERS) requests their review automatically.

The full map of components across all the CI repos is on the PyTorch wiki: [CI infra components and owners](https://github.com/pytorch/pytorch/wiki/CI-infra-components-and-owners).

| Component | What it does | Where in this repo | Owners |
|---|---|---|---|
| HUD (the torchci web app) | The CI dashboard, a Next.js app, in four subgroups. Pages that show another component's data are listed under that component. | `torchci/` app, 4 subgroups | Huy Do (@huydhn), Ivan Zaitsev (@izaitsevfb), Andrey Talman (@atalman) |
| HUD: Platform | The app shell, login, data clients and the HUD API framework that every page uses. | app shell, auth, clients, HUD API | Huy Do (@huydhn), Ivan Zaitsev (@izaitsevfb), Andrey Talman (@atalman) |
| HUD: Core views | The pages people open to read CI signal: the main grid, commit and PR pages, and failure search. | grid, commit and PR pages | George Hong (@georgehong), Jathu Satkunarajah (@jathu) |
| HUD: Test results | Test results, per-test cost and owners, and the flaky, disabled and per-platform test pages. | `pages/tests/`, tests API | George Hong (@georgehong), Jathu Satkunarajah (@jathu) |
| HUD: PR status and Dr. CI | The Dr. CI and PR status services behind the bots' PR comments, and PR notifications to Slack. | Dr. CI and PR status APIs | Ivan Zaitsev (@izaitsevfb), Jane Xu (@janeyx99) |
| GitHub bots | Webhook handlers for the PyTorch GitHub App, hosted inside torchci. | `torchci/lib/bot/` | Huy Do (@huydhn), Andrey Talman (@atalman), Jean Schmidt (@jeanschmidt) |
| Autorevert and AI advisor | Services that revert bad commits and classify trunk failures with an AI advisor. | 2 Lambdas, HUD pages | Ivan Zaitsev (@izaitsevfb), Jean Schmidt (@jeanschmidt) |
| Greenlight | The service that decides whether each PR is safe to land automatically. | `greenlight/` service | Jean Schmidt (@jeanschmidt), Huy Do (@huydhn). Also requested for review on `greenlight/`: @drisspg, @albanD, @izaitsevfb, @jathu. Also requested for review on `.claude/hooks/greenlight/`, `.claude/skills/greenlight-review/`: @ezyang, @drisspg, @albanD |
| CI data pipeline | Lambda functions and scripts that move CI events and logs into ClickHouse. | 9 Lambdas, schemas | Huy Do (@huydhn), George Hong (@georgehong), Ivan Zaitsev (@izaitsevfb) |
| ClickHouse queries | The named SQL queries that HUD and the Python tools send to ClickHouse, plus the tools that lint, run and time them. | 187 named queries, query tools | Ivan Zaitsev (@izaitsevfb), Huy Do (@huydhn), Andrey Talman (@atalman) |
| Target determination (TD) | Picks which tests to run for each PR. | `tools/torchci/td/` | Jean Schmidt (@jeanschmidt), Huy Do (@huydhn), Andrey Talman (@atalman) |
| Benchmarks infra | Upload, storage and dashboards for benchmark results. | 3 Lambdas, HUD pages | Huy Do (@huydhn), Andrey Talman (@atalman) |
| Observability and alerting | Dashboards, alert rules, alert routing and health checks for the CI fleet. | alert queries and scripts | Jean Schmidt (@jeanschmidt), Jathu Satkunarajah (@jathu), Andrey Talman (@atalman) |
| Cost monitoring | Cost data, cost dashboards and cost analysis for CI runners and Claude usage. | cost Lambda, HUD page | George Hong (@georgehong), Huy Do (@huydhn), Jathu Satkunarajah (@jathu) |
| EC2 Linux runners (ALI) | The older runner fleet, Linux side: Lambda functions start Amazon Linux EC2 instances when jobs queue. | autoscaler module, Linux setup | Jean Schmidt (@jeanschmidt), Huy Do (@huydhn), Thanh Ha (@zxiiro), Mick Tarsel (@mtarsel) |
| EC2 Windows runners (ALI) | The older runner fleet, Windows side: the same Lambda functions start Windows Server 2019 instances from an AMI built in test-infra. | Windows AMI build, autoscaler module | Andrey Talman (@atalman), Jean Schmidt (@jeanschmidt), Huy Do (@huydhn), Thanh Ha (@zxiiro), Mick Tarsel (@mtarsel) |
| OSDC (Kubernetes runners on EKS) | The newer runner fleet: ARC (Actions Runner Controller) runners on Amazon EKS clusters. | CUDA images, HUD page | Jean Schmidt (@jeanschmidt), Huy Do (@huydhn), Thanh Ha (@zxiiro), Mick Tarsel (@mtarsel) |
| CRCR (Cross-Repo CI Relay) | Forwards pytorch/pytorch PR events to downstream repos so they run their own CI, and triages vLLM CI failures on PyTorch nightly builds. | Lambda source, HUD pages, vLLM triage | Andrey Talman (@atalman), Alban Desmaison (@albanD), Jean Schmidt (@jeanschmidt) |
| CRCR: Release candidate dispatch | Sends the newest pytorch/pytorch release candidate to the downstream repos that opted in, once its binary builds all pass. Those repos then run their CI against it. | release candidate dispatch | Andrey Talman (@atalman) |
| Nova workflows | Shared building blocks that other pytorch/* repos call from their workflows. | workflows, 35 actions | Andrey Talman (@atalman), Huy Do (@huydhn), Scott Schneider (@scotts), Klaus Zimmermann (@zklaus) *. Klaus Zimmermann is with OpenTeam |
| Claude GHA | GitHub Actions workflows that run Claude Code when a maintainer mentions @claude in an issue or comment. | shared `_claude-code.yml` | Ivan Zaitsev (@izaitsevfb), Driss Guessous (@drisspg) |
| Release and distribution | Cuts release branches, builds release images, and promotes release builds to PyPI and download.pytorch.org. | `release/`, `s3_management/` | Andrey Talman (@atalman), Scott Schneider (@scotts), Nikita Shulga (@malfet). Also requested for review on `tools/quick_start/`: @albanD, @zxiiro, @NicolasHug, @georgehong, @jeanschmidt, @huydhn, @izaitsevfb, @jathu |
| Release and distribution: Release portal | A read-only HUD view that shows the state of each PyTorch release step by step. A daily collector checks each step and stores what it finds in ClickHouse. | release portal | Andrey Talman (@atalman), Scott Schneider (@scotts, maybe) |
| Developer tools and linters | Linters, compiler builds and command-line tools for PyTorch developers. Mostly unused, except `tools/linter/`. | `tools/`, `setup-ssh/`, mostly unused | Andrey Talman (@atalman) |
| Developer tools and linters: BC linter (stronghold) | The backward-compatibility linter. | `tools/stronghold/`, action `bc-lint` | Andrey Talman (@atalman), Ivan Zaitsev (@izaitsevfb, for the BC linter (stronghold)) |

\* No write access to this repo yet, so CODEOWNERS leaves them out and GitHub does not request their review.

To change an owner, update CODEOWNERS and this page in the same PR.
