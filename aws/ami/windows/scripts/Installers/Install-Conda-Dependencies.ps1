$parentDir = "C:\Jenkins"
$installationDir = "$parentDir\Miniconda3"

$condaHook = "$installationDir\shell\condabin\conda-hook.ps1"
if (-Not (Test-Path -Path $condaHook -PathType Leaf)) {
  Write-Error "Miniconda installation failed, no hook found at $condaHook"
  exit 1
}

# Load conda into powershell
& $condaHook
# and activate it (without this, python and pip commands won't be recognized)
conda activate base

Write-Output "Installing conda packages for building and testing PyTorch"
# The list of dependencies is copied from the current PyTorch miniconda installation script
#
# The Miniconda installer ships brotli-python 1.0.9 in base, which is flagged for
# CVE-2026-111497. Ask for a fixed release here so the solver upgrades it.
conda install -y mkl protobuf numba scipy typing_extensions `
numpy ninja pyyaml setuptools cmake=3.22.* cffi typing_extensions `
future six requests boto3 libuv "brotli-python>=1.2.1"

# Drop the package cache, which still holds the extracted brotli-python 1.0.9
# that vulnerability scanners pick up even though base no longer uses it
conda clean -y --all

$brotliVersion = python -c "import brotli; print(brotli.__version__)"
Write-Output "brotli-python version: $brotliVersion"
if ([version]$brotliVersion -lt [version]"1.2.1") {
  Write-Error "Expected brotli-python >= 1.2.1, found $brotliVersion"
  exit 1
}
