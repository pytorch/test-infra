---
name: release-tutorials-binaries
description: Open the two pytorch/tutorials PRs of a PyTorch X.Y release - "Enable nightly build to test X.Y" at the branch cut (pins the release candidate from the test channel in .jenkins/build.sh) and "Move to stable binaries X.Y" at the release (bumps torch in .ci/docker/requirements.txt). Use when asked to enable testing of a PyTorch release candidate in tutorials, move tutorials to the stable binaries of a release, or "open the tutorials PRs for the X.Y release". Release portal steps 2.13, 4.15 and 4.16.
---

# PyTorch release: tutorials PRs

Each PyTorch X.Y release changes the pytorch/tutorials CI twice. The PRs are
opened in pytorch/tutorials, not in this repo: work in a pytorch/tutorials
checkout (clone it next to this one if there is none).

| Step | When | File | Portal step | Examples (pytorch/tutorials) |
|------|------|------|-------------|------------------------------|
| 1. `Enable nightly build to test X.Y` | After the X.Y branch cut, once the first RC is on the test channel | `.jenkins/build.sh` | 2.13 (tested), 4.15 (landed) | #3955 (2.14), #3983 (2.15), #4008 (2.16) |
| 2. `Move to stable binaries X.Y` | After X.Y.0 is published on PyPI | `.ci/docker/requirements.txt` | 4.16 | #3933 (2.13), #3959 (2.14), #4013 (2.16) |

Ask for the release version (X.Y) if the request does not give it. Branch from
`origin/main` of pytorch/tutorials, keep each PR to its own file, and open it as
a draft (see "Opening the PR").

## Step 1: Enable nightly build to test X.Y

`.github/workflows/build-tutorials-nightly.yml` runs `.jenkins/build.sh` with
`USE_NIGHTLY=1`, which installs torch from the index in `build.sh`. In
`.jenkins/build.sh`, change the previous version to X.Y in three places:

```bash
# USE_NIGHTLY block
  pip3 install torch==X.Y.0 torchvision torchaudio --index-url https://download.pytorch.org/whl/test/<cuda>
# comment
# Install X.Y to merge all X.Y PRs - uncomment to install nightly binaries (update the version as needed).
# commented reference line
# pip3 install torch==X.Y.0 torchvision torchaudio --no-cache-dir --index-url https://download.pytorch.org/whl/test/<cuda>
```

- **CUDA channel.** Keep the `<cuda>` the previous release used, if X.Y still builds it.
  If it doesn't, use the release's stable CUDA version
  (`STABLE_CUDA_VERSIONS` in `tools/scripts/generate_binary_build_matrix.py` in this repo).
  Changing the channel otherwise is a separate PR.
- **Workflow trigger.** Check that the `push: branches: [main]` trigger in
  `build-tutorials-nightly.yml` is uncommented. If a previous cycle disabled it,
  uncomment it in this PR, as pytorch/tutorials#3929 did.
- **Leave `.ci/docker/requirements.txt` alone.** It moves at step 2.

Verify:

```bash
curl -s https://download.pytorch.org/whl/test/<cuda>/torch/ | grep -o "torch-X.Y.0+<cuda>-cp312-cp312-manylinux_2_28_[a-z0-9_]*" | sort -u
uv pip install --dry-run --python-version 3.12 --python-platform x86_64-manylinux_2_28 \
  torch==X.Y.0 torchvision torchaudio --index-url https://download.pytorch.org/whl/test/<cuda>
uv pip install --dry-run --python-version 3.12 --python-platform aarch64-manylinux_2_28 \
  torch==X.Y.0 torchvision torchaudio --index-url https://download.pytorch.org/whl/test/<cuda>
bash -n .jenkins/build.sh
```

The dry runs must pick `torch==X.Y.0+<cuda>`. If a release ships without a new
torchvision or torchaudio, the previous one is fine as long as its `Requires-Dist`
allows torch X.Y.

## Step 2: Move to stable binaries X.Y

Only after `https://pypi.org/pypi/torch/X.Y.0/json` exists. In
`.ci/docker/requirements.txt`, change `torch==<previous>` to `torch==X.Y`.
`torchvision` and `torchdata` stay unpinned and resolve against it.

Verify that the torch-related pins in that file still resolve together:

```bash
grep -E '^(torch|cuda-bindings|torchvision|torchdata|torchao|torchrec|torchrl)\b' .ci/docker/requirements.txt > /tmp/req.in
uv pip compile /tmp/req.in --python-version 3.12 --python-platform x86_64-manylinux_2_28
```

If a pinned package such as `torchao`, `torchrec` or `torchrl` refuses torch X.Y,
report it and leave the pin alone; bumping it is a separate PR. Leave
`.jenkins/build.sh` on the X.Y test pin; the next release's step 1 moves it.

## Opening the PR

- Title: exactly `Enable nightly build to test X.Y` or `Move to stable binaries X.Y`.
  Portal step 4.16 finds the step 2 PR by this title.
- Push the branch (`X-Y-enable-nightly` or `move-to-stable-binaries-X.Y`) and open the
  PR against pytorch/tutorials `main` as a **draft**. Never push to `main`: if the
  branch was created from `origin/main` with tracking, push with an explicit refspec
  (`git push origin <branch>:refs/heads/<branch>`).
- Labels (ask the user to add them; don't add them yourself): step 1 needs
  `release-test`, which portal step 4.15 looks for, and `ciflow/docs` to run the
  docs build (#4008). Step 2 needs `ciflow/docker` to rebuild the image (#4013).
- Body: use `.github/PULL_REQUEST_TEMPLATE.md`. Say what changed and which earlier PR
  it mirrors. Put AI-generated text, including the verification output, under an
  `## Agent details (AI-generated)` heading. For step 1, add the playbook table
  above with the previous and new release's PRs, so the step 2 follow-up is visible.
- CI: the docker image build and the tutorial shards run on the PR. Unrelated breakage
  from dependency drift, such as #3959's katex pin, goes in a separate PR or a clearly
  separated section of the body.
