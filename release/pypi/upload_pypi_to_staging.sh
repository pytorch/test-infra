#!/usr/bin/env bash

set -eou pipefail

DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null 2>&1 && pwd )"
# Allow for users to pass PACKAGE_NAME

# For use with other packages, i.e. torchvision, etc.
PACKAGE_NAME=${PACKAGE_NAME:-torch}

PACKAGE_VERSION=${PACKAGE_VERSION:-1.0.0}
# Refers to the specific package we'd like to promote
# i.e. VERSION_SUFFIX='%2Bcu102'
#      torch-1.8.0+cu102 -> torch-1.8.0
VERSION_SUFFIX=${VERSION_SUFFIX:-}
# Refers to the specific platofmr we'd like to promote
# i.e. PLATFORM=linux_x86_64
# For domains like torchaudio / torchtext this is to be left blank
PLATFORM=${PLATFORM:-}
# Refers to the specific architecture we'd like to promote
# i.e. cpu, cu121, cu124
ARCH=${ARCH:-cpu}

# This extract links to packages from the index.html
# We strip all extra characters including final sha256 char
echo "Retrieving packages for promotion for ${PACKAGE_NAME} ${PACKAGE_VERSION}"
pkgs_to_promote=$(\
    curl -fsSL "https://download-s3.pytorch.org/whl/test/${ARCH}/${PACKAGE_NAME}/index.html" \
        | grep "${PACKAGE_NAME}-${PACKAGE_VERSION}${VERSION_SUFFIX}-" \
        | grep "${PLATFORM}" \
        | cut -d '"' -f2 \
        | cut -d "#" -f1
)
echo "Found ${pkgs_to_promote}"

tmp_dir="$(mktemp -d)"
output_tmp_dir="$(mktemp -d)"
trap 'rm -rf ${tmp_dir} ${output_tmp_dir}' EXIT
pushd "${output_tmp_dir}"

prep_args=(--output-dir .)
# The torch wheels on PyPI all declare the same Requires-Dist: the Linux CUDA wheels
# drop the Windows CUDA requirements (the PyPI Windows wheel is a CPU build), and the
# Windows and macOS wheels get the Linux ones,
# PYTORCH_EXTRA_INSTALL_REQUIREMENTS[CUDA_STABLE]["linux"] and triton, read from the
# release branch (see requires_dist.py). macOS wheels have no version suffix, so
# they are the only ones that go through prep_binary_for_pypi.py without one.
# check_staged_metadata.py --record checks that they all agree.
prep_binary="${VERSION_SUFFIX}"
if [[ "${PACKAGE_NAME}" == "torch" ]]; then
    prep_binary="yes"
    python -c "import packaging.requirements" 2>/dev/null || pip install packaging==24.2
    requires_dist_file="${tmp_dir}/requires-dist.txt"
    python "${DIR}/requires_dist.py" --branch "release/${PACKAGE_VERSION%.*}" > "${requires_dist_file}"
    echo "Platform requirements for the torch wheels:"
    cat "${requires_dist_file}"
    prep_args+=(--requires-dist-file "${requires_dist_file}")
fi

# Dry run by default
DRY_RUN=${DRY_RUN:-enabled}
# On dry run just echo the commands that are meant to be run
DRY_RUN_FLAG="--dryrun"
if [[ $DRY_RUN = "disabled" ]]; then
    DRY_RUN_FLAG=""
fi

for pkg in ${pkgs_to_promote}; do
    pkg_basename="$(basename "${pkg}")"

    orig_pkg="${tmp_dir}/${pkg_basename}"
    (
        set -x
        curl -fSL -o "${orig_pkg}" "https://download-s3.pytorch.org${pkg}"
    )


    if [[ -n "${prep_binary}" ]]; then
        OUTPUT_DIR="${output_tmp_dir}" python "${DIR}/prep_binary_for_pypi.py" "${orig_pkg}" "${prep_args[@]}"
    else
        mv "${orig_pkg}" "${output_tmp_dir}/"
    fi

    # Keep the METADATA and size of what is staged (also on a dry run) for
    # check_staged_metadata.py, and stop before uploading a wheel whose metadata
    # differs from the first wheel's; the wheels themselves are removed below
    if [[ -n "${STAGED_METADATA_DIR:-}" ]]; then
        for whl in *.whl; do
            python "${DIR}/check_staged_metadata.py" --record "${whl}" --dir "${STAGED_METADATA_DIR}" --version "${PACKAGE_VERSION}"
        done
    fi

    (
        set -x
        aws s3 cp ${DRY_RUN_FLAG} *.whl "s3://pytorch-backup/${PACKAGE_NAME}-${PACKAGE_VERSION}-pypi-staging/"
        rm -rf ./*.whl
    )
done
