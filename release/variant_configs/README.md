# Wheel variant configs

Configs for [variant-repack](https://github.com/wheelnext/variant-repack), used by
`.github/workflows/release-wheel-variants.yml` (through
`release/pypi/upload_variant_to_staging.sh`) to turn the wheels on
`download.pytorch.org/whl/test` into wheel variants. Each release has a directory
`torch-<major>.<minor>/` with:

- `torch_pyproject.toml`: the variant providers (`[variant.providers.*]`) and the
  namespace priorities.
- `torch_variant_config.toml`: `metadata_configs.<package>` (how the dependencies of the
  `torch` and `torchvision` wheels change) and `variant_configs.<name>` (the variant label
  and properties of each build). `<name>` is the download.pytorch.org channel without dots:
  `cu132`, `rocm101`, `xpu`, `cpu`.

The upload script looks for `torch-<release>/` here first. The configs for 2.8 to 2.10 are
in variant-repack's `configs/` directory.

A run of the workflow publishes to `download.pytorch.org/whl/test/variant/` in three steps:

1. `promote-variants` repacks the torch (and torchvision) wheels of each architecture and
   platform and uploads them, each with its `<wheel>.metadata` (PEP 658). When a wheel was
   rebuilt with a build tag, only the newest build is repacked.
2. `nvidia-packages` lists the NVIDIA packages the CUDA variants require, with their
   dependencies, from the wheel variants on https://pypi.nvidia.com/nvidia-variants/0.2.0.0/
   (`release/pypi/resolve_nvidia_variants.py`). Their `deps_add_list` entries use the names
   of that index, without the `-cu13` suffix of the PyPI packages.
3. `update-index`, once all uploads are done, merges the `variant.json` of the new wheels into
   `<name>-<version>-variants.json` and uploads it. It then runs
   `release/pypi/update_variant_index.py`, which only writes under `whl/test/variant/`: the
   pages of the packages the run uploaded, a page for each NVIDIA package (such as
   `whl/test/variant/nvidia-cublas/`) that links to the files on the NVIDIA index, so no
   NVIDIA wheel is copied, and the root page. The hourly index update
   (`s3_management/manage_v2.py`) does not cover this prefix.

Dry runs (and pull requests) upload nothing; they print what they would upload and the
NVIDIA pages.

To add a release, copy the previous directory and update it from the release's wheels:

- The GPU requirements: each variant's `deps_add_list` entries are the wheel's own GPU
  requirements with `and variant_label == "<label>"` added to the marker, so check the
  `Requires-Dist` lines of the wheels for every channel and platform.
- The channels (`variant_configs`), the CUDA `sm_arch` values
  (`.ci/wheel/linux/build_env_setup.py` and `.ci/wheel/windows/build_env_setup.py` in
  pytorch) and the ROCm `gfx_arch` values (`.ci/docker/manywheel/build.sh`).
- The default `pytorch_release`, `pytorch_version` and `torchvision_version` in the
  workflow.
