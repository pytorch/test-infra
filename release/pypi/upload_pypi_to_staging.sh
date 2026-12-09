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
check_requires_dist() { :; }
# The Linux and Windows torch wheels on PyPI declare the same Requires-Dist: the Linux
# CUDA wheels drop the Windows CUDA requirements (the PyPI Windows wheel is a CPU
# build) and the Windows wheel gets the Linux ones,
# PYTORCH_EXTRA_INSTALL_REQUIREMENTS[CUDA_STABLE]["linux"] and triton, read from the
# release branch (see requires_dist.py). macOS wheels have no version suffix and are
# staged as they are.
if [[ "${PACKAGE_NAME}" == "torch" && -n "${VERSION_SUFFIX}" ]]; then
    python -c "import packaging.requirements" 2>/dev/null || pip install packaging==24.2
    requires_dist_file="${tmp_dir}/requires-dist.txt"
    python "${DIR}/requires_dist.py" --branch "release/${PACKAGE_VERSION%.*}" > "${requires_dist_file}"
    echo "Platform requirements for the Linux and Windows torch wheels:"
    cat "${requires_dist_file}"
    # One "<hash of Requires-Dist> <wheel>" line per wheel, kept across the per-platform
    # calls of one job, so a wheel that differs from those staged before it fails
    requires_dist_record="${RUNNER_TEMP:-/tmp}/torch-${PACKAGE_VERSION}-requires-dist.txt"
    prep_args+=(--requires-dist-file "${requires_dist_file}" --requires-dist-record "${requires_dist_record}")
    check_requires_dist() {
        if [[ $(cut -d' ' -f1 "${requires_dist_record}" | sort -u | wc -l) -ne 1 ]]; then
            cat "${requires_dist_record}"
            echo "Error: the Linux and Windows torch wheels do not all declare the same Requires-Dist"
            exit 1
        fi
    }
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


    if [[ -n "${VERSION_SUFFIX}" ]]; then
        OUTPUT_DIR="${output_tmp_dir}" python "${DIR}/prep_binary_for_pypi.py" "${orig_pkg}" "${prep_args[@]}"
        check_requires_dist
    else
        mv "${orig_pkg}" "${output_tmp_dir}/"
    fi

    # Keep the METADATA and size of what is staged (also on a dry run) for
    # check_staged_metadata.py; the wheels themselves are removed below
    if [[ -n "${STAGED_METADATA_DIR:-}" ]]; then
        for whl in *.whl; do
            python "${DIR}/check_staged_metadata.py" --record "${whl}" --dir "${STAGED_METADATA_DIR}"
        done
    fi

    (
        set -x
        aws s3 cp ${DRY_RUN_FLAG} *.whl "s3://pytorch-backup/${PACKAGE_NAME}-${PACKAGE_VERSION}-pypi-staging/"
        rm -rf ./*.whl
    )
done
