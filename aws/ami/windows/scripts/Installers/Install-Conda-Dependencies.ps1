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

# Conda 26.x refuses the Anaconda channels non-interactively until their Terms of
# Service are accepted. It only does that automatically when CI=true, which packer
# does not set.
$env:CONDA_PLUGINS_AUTO_ACCEPT_TOS = "yes"

Write-Output "Installing conda packages for building and testing PyTorch"
# The list of dependencies is copied from the current PyTorch miniconda installation script
conda install -y mkl protobuf numba scipy typing_extensions `
numpy ninja pyyaml setuptools cmake=3.22.* cffi typing_extensions `
future six requests boto3 libuv
