---
name: release-go-live-binary-build-matrix
description: Release go-live changes in tools/scripts/generate_binary_build_matrix.py and the pytorch.org Get Started page data (tools/quick_start). Advances CURRENT_STABLE_VERSION, promotes the release-channel CUDA/ROCm arches to the test channel's, makes accelerators without a matching torchvision install torch alone, and regenerates the test fixtures and the quick-start JSON. Triggered by "release go live", "move X.Y to prod", "update getting started page", "get-started page for X.Y", "advance stable version", "promote release matrix", or "update binary build matrix" for a new PyTorch X.Y release.
---

# Release Go-Live: binary build matrix and Get Started page

When PyTorch X.Y.0 is promoted, `tools/scripts/generate_binary_build_matrix.py`
moves its release channel to X.Y. Two PRs carry the change:

| PR | Branch | What it changes |
|----|--------|-----------------|
| `[release/X.Y] Move X.Y to prod` (e.g. #9798) | `release/X.Y` | The matrix used by the release-channel validation workflows run from the release branch |
| `Release X.Y go live: update the Get Started page` | `main` | The same matrix change, plus the regenerated `tools/quick_start/*.json` that pytorch.org builds the install selector from |

The Get Started page is generated only from `main`. Until the `main` PR lands,
https://pytorch.org/get-started/locally/ keeps showing the previous release and
release portal step 4.9 ("Get-started page shows the new release") stays open.

## Steps

Work in a clean branch off `upstream/main` (or `upstream/release/X.Y` for the
release-branch PR). If the release-branch PR has already landed, cherry-pick it
onto `main` and resolve conflicts; `main` can lack release-branch-only changes.

### 1. Version and arches

In `tools/scripts/generate_binary_build_matrix.py`:

- `CURRENT_STABLE_VERSION` = `CURRENT_CANDIDATE_VERSION` (the release going live).
  Leave `CURRENT_NIGHTLY_VERSION` and `CURRENT_CANDIDATE_VERSION` alone.
- `CUDA_ARCHES_DICT["release"]` and `ROCM_ARCHES_DICT["release"]` = their `"test"` lists.
- `STABLE_CUDA_VERSIONS["release"]` = the CUDA version of the Linux torch on PyPI.
  Check `Requires-Dist` in `https://pypi.org/pypi/torch/X.Y.0/json`
  (`cuda-toolkit[...]==13.2.*` means 13.2).
- `PYTHON_ARCHES_DICT["release"]` and `PYPI_UNPUBLISHED_PYTHON_ARCHES`: match
  the Python versions that have wheels on PyPI.

### 2. torchvision coverage

The validation matrix installs `torch torchvision`. A release can ship without a new
torchvision (2.16 kept torchvision 0.29.2), and that torchvision has no wheels for
accelerators added in X.Y. List them:

```bash
for a in cu132 cu134 cu135 rocm10.1 rocm10.2; do
  echo "$a: $(curl -s https://download.pytorch.org/whl/$a/torchvision/ | grep -o 'torchvision-[0-9.]*+[a-z0-9.]*' | sort -uV | tail -1)"
done
```

Accelerators with no torchvision wheel of the release's torchvision version go in
`TORCH_ONLY_DESIRED_CUDA["release"]`. Their validation commands then install torch
alone. Keep `"test"` and `"nightly"` empty on `main`, since those channels build
their own torchvision.

The Get Started page installs torch alone on every channel
(`PACKAGES_TO_INSTALL_GETTING_STARTED_WHL = "torch"`). Don't add torchvision back.

### 3. Regenerate

```bash
# test fixtures (indent=2 JSON); tools/tests/update_test_assets.sh is stale, don't use it
python3 -m tools.tests.test_generate_binary_build_matrix --update-reference-files

# Get Started data: published_versions.json, releases.json, additional-platforms.json
pip install lintrunner==0.12.5 && lintrunner init   # once
lintrunner --take QUICKSTART --all-files -a
```

### 4. Fix tests that encode the old release

Tests such as `test_release_channel_cuda_arches` and `test_cuda_13_5_on_all_channels`
assert the previous release's arches. Update them to the new release, and keep a test
that `TORCH_ONLY_DESIRED_CUDA["release"]` accelerators install torch alone.

```bash
python3 -m unittest tools.tests.test_generate_binary_build_matrix
lintrunner --take PYFMT,RUFF,QUICKSTART --paths-cmd 'git diff --name-only upstream/main' -a
```

### 5. Check the generated page data

```bash
python3 - <<'EOF'
import json
d = json.load(open("tools/quick_start/releases.json"))
for os_, rows in d["release"].items():
    print(os_, {r["stable_version"] for r in rows})
    for c in sorted({r["installation"] for r in rows if r["installation"].startswith("pip")}):
        print("  ", c)
EOF
python3 -c 'import json; print(json.load(open("tools/quick_start/published_versions.json"))["latest_stable"])'
```

Expect `latest_stable` X.Y.0, a new `"X.Y.0"` entry in `published_versions.json`,
`stable_version` X.Y.0 in every release row, and `pip3 install torch ...` commands
with no torchvision. Every `--index-url` must exist on download.pytorch.org:
`curl -sI https://download.pytorch.org/whl/<acc>/torch/` must return 200. The stable
Linux CUDA, Windows CPU and macOS rows have no `--index-url`, because they install
from PyPI.

### 6. PR

Title: `Release X.Y go live: update the Get Started page`. Open it against
`pytorch/test-infra:main`, in draft unless the user asks otherwise. The body should
list the version and arch changes, the accelerators made torch-only with the
torchvision version that lacks them, and the test commands.

## Pitfalls

- Only `main` feeds the Get Started page. A release-branch-only change never reaches pytorch.org.
- The getting-started matrix lists only the newest ROCm, so `releases.json` has one ROCm row even when `ROCM_ARCHES_DICT["release"]` has two.
- Linux aarch64 release rows install from PyPI unless `get_wheel_install_command` sends them to download.pytorch.org. Check them against what PyPI actually has.
- The cherry-pick of a release-branch commit can bring constants that are not on `main` (for example `TORCH_ONLY_DESIRED_CUDA`). Port what the page needs; leave validation-only workarounds such as `TORCHVISION_FALLBACK_DESIRED_CUDA` on the release branch.
