#!/usr/bin/env bash
#
# Script to download PyTorch wheels from test channel, transform them using
# variant-repack, and upload to the variant staging bucket.
#
# This script is used to create wheel variants for the PyTorch ecosystem.
# It requires the variant-repack tool to be installed.
#
# Environment variables:
#   PACKAGE_NAME    - Package name (default: torch)
#   PACKAGE_VERSION - Package version (default: 1.0.0)
#   VERSION_SUFFIX  - URL-encoded version suffix (e.g., %2Bcu128 for +cu128)
#   PLATFORM        - Platform filter (e.g., manylinux_2_28_x86_64)
#   ARCH            - Architecture (e.g., cpu, cu126, cu128, cu130, rocm7.0, xpu)
#   VARIANT_CONFIG  - Variant config name in variant_config.toml (default: same as ARCH with dots removed)
#   PYTORCH_RELEASE - PyTorch release version for configs (default: 2.16)
#   DRY_RUN         - Set to "disabled" to actually upload (default: enabled)
#   VARIANT_REPACK_DIR - Path to variant-repack checkout (default: ./variant-repack)
#   VARIANT_CONFIG_DIR - Directory with torch_pyproject.toml and torch_variant_config.toml
#                     (default: release/variant_configs/torch-${PYTORCH_RELEASE} in test-infra,
#                     else configs/torch-${PYTORCH_RELEASE} in variant-repack for 2.8-2.10)
#   OUTPUT_BUCKET   - S3 bucket path for output (default: s3://pytorch/whl/test/variant/)
#   VARIANT_INFO_DIR - If set, save the METADATA of each variant wheel there, and a stub
#                     wheel holding only its variant.json under stubs/, which the workflow
#                     merges into <name>-<version>-variants.json
#
# Each variant wheel is uploaded with its <wheel>.metadata (PEP 658).

set -eou pipefail

DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null 2>&1 && pwd )"

# Package configuration
PACKAGE_NAME=${PACKAGE_NAME:-torch}
PACKAGE_VERSION=${PACKAGE_VERSION:-1.0.0}
VERSION_SUFFIX=${VERSION_SUFFIX:-}
PLATFORM=${PLATFORM:-}
ARCH=${ARCH:-cpu}

# Variant-repack configuration
PYTORCH_RELEASE=${PYTORCH_RELEASE:-2.16}
VARIANT_REPACK_DIR=${VARIANT_REPACK_DIR:-./variant-repack}
# Remove dots from ARCH to get variant config name (e.g., rocm7.0 -> rocm70)
VARIANT_CONFIG=${VARIANT_CONFIG:-${ARCH//./}}
OUTPUT_BUCKET=${OUTPUT_BUCKET:-s3://pytorch/whl/test/variant/}
VARIANT_INFO_DIR=${VARIANT_INFO_DIR:-}
if [[ -n "${VARIANT_INFO_DIR}" ]]; then
    mkdir -p "${VARIANT_INFO_DIR}"
fi

# Validate variant-repack installation
if ! command -v variant_repack &> /dev/null; then
    echo "ERROR: variant_repack command not found. Please install variant-repack first."
    echo "  pip install -e ${VARIANT_REPACK_DIR}"
    exit 1
fi

# Configs for a release live in release/variant_configs/ in test-infra; the ones for
# 2.8-2.10 are in variant-repack.
if [[ -z "${VARIANT_CONFIG_DIR:-}" ]]; then
    VARIANT_CONFIG_DIR="${DIR}/../variant_configs/torch-${PYTORCH_RELEASE}"
    if [[ ! -d "${VARIANT_CONFIG_DIR}" ]]; then
        VARIANT_CONFIG_DIR="${VARIANT_REPACK_DIR}/configs/torch-${PYTORCH_RELEASE}"
    fi
fi

# Validate config files exist
PYPROJECT_TOML="${VARIANT_CONFIG_DIR}/torch_pyproject.toml"
VARIANT_CONFIG_TOML="${VARIANT_CONFIG_DIR}/torch_variant_config.toml"

if [[ ! -f "${PYPROJECT_TOML}" ]]; then
    echo "ERROR: PyProject config not found: ${PYPROJECT_TOML}"
    exit 1
fi

if [[ ! -f "${VARIANT_CONFIG_TOML}" ]]; then
    echo "ERROR: Variant config not found: ${VARIANT_CONFIG_TOML}"
    exit 1
fi

echo "========================================"
echo "Variant Wheel Upload Configuration"
echo "========================================"
echo "Package:         ${PACKAGE_NAME}"
echo "Version:         ${PACKAGE_VERSION}"
echo "Version Suffix:  ${VERSION_SUFFIX}"
echo "Platform:        ${PLATFORM}"
echo "Architecture:    ${ARCH}"
echo "Variant Config:  ${VARIANT_CONFIG}"
echo "PyTorch Release: ${PYTORCH_RELEASE}"
echo "Config Dir:      ${VARIANT_CONFIG_DIR}"
echo "Output Bucket:   ${OUTPUT_BUCKET}"
echo "========================================"

# Retrieve packages from test index
echo "Retrieving packages for ${PACKAGE_NAME} ${PACKAGE_VERSION}${VERSION_SUFFIX} from test index..."
pkgs_to_promote=$(\
    curl -fsSL "https://download.pytorch.org/whl/test/${ARCH}/${PACKAGE_NAME}/index.html" \
        | grep "${PACKAGE_NAME}-${PACKAGE_VERSION}${VERSION_SUFFIX}-" \
        | grep "${PLATFORM}" \
        | cut -d '"' -f2 \
        | cut -d "#" -f1
) || {
    echo "ERROR: Failed to retrieve package list or no packages found."
    exit 1
}

if [[ -z "${pkgs_to_promote}" ]]; then
    echo "ERROR: No packages found matching criteria."
    exit 1
fi

# A wheel rebuilt with a build tag (torch-2.16.0+cu135-1-cp312-...) sits next to the
# original. Keep only the newest build of each Python and platform: the config describes
# its requirements.
pkgs_to_promote=$(python3 - "${pkgs_to_promote}" <<'EOF'
import os
import sys

newest = {}
for pkg in sys.argv[1].split():
    parts = os.path.basename(pkg)[: -len(".whl")].split("-")
    build = int(parts[2]) if len(parts) == 6 else -1
    key = (parts[0], parts[1], *parts[-3:])
    if key not in newest or build > newest[key][0]:
        newest[key] = (build, pkg)
print("\n".join(sorted(pkg for _, pkg in newest.values())))
EOF
)

echo "Found packages:"
echo "${pkgs_to_promote}"
echo ""

# Create temporary directories
tmp_dir="$(mktemp -d)"
output_dir="$(mktemp -d)"
trap 'rm -rf ${tmp_dir} ${output_dir}' EXIT

# Dry run by default
DRY_RUN=${DRY_RUN:-enabled}
DRY_RUN_FLAG="--dryrun"
if [[ "${DRY_RUN}" == "disabled" ]]; then
    DRY_RUN_FLAG=""
fi

for pkg in ${pkgs_to_promote}; do
    pkg_basename="$(basename "${pkg}")"
    # Decode URL-encoded characters (e.g., %2B -> +)
    decoded_fname=$(echo "${pkg_basename}" | sed "s/%2B/+/g")
    orig_pkg="${tmp_dir}/${decoded_fname}"

    echo "----------------------------------------"
    echo "Processing: ${decoded_fname}"
    echo "----------------------------------------"

    # Download the wheel
    echo "Downloading wheel..."
    (
        set -x
        curl -fSL -o "${orig_pkg}" "https://download.pytorch.org${pkg}"
    )

    # Unpack and repack wheel to ensure consistent format
    echo "Repacking wheel..."
    pushd "${tmp_dir}" > /dev/null
    mkdir -p unpacked
    unzip -q "${orig_pkg}" -d unpacked
    # unzip keeps every entry inside the directory, but it restores symlinks, and
    # `wheel pack` would copy what they point at (any file on the runner) into the
    # repacked wheel. Real wheels have none, so refuse the wheel.
    if [[ -n "$(find unpacked -type l -print -quit)" ]]; then
        echo "ERROR: symlink in ${orig_pkg}"
        exit 1
    fi
    rm "${orig_pkg}"
    wheel pack unpacked -d "${tmp_dir}" > /dev/null
    rm -rf unpacked
    popd > /dev/null

    # Find the repacked wheel
    repacked_whl=$(find "${tmp_dir}" -name "*.whl" -type f | head -1)
    if [[ -z "${repacked_whl}" ]]; then
        echo "ERROR: Failed to find repacked wheel"
        exit 1
    fi

    # Transform using variant-repack
    echo "Transforming wheel with variant-repack..."
    (
        set -x
        variant_repack build \
            -i "${repacked_whl}" \
            -o "${output_dir}" \
            --pyproject-toml "${PYPROJECT_TOML}" \
            --variant-config-toml "${VARIANT_CONFIG_TOML}" \
            --variant-config-name "${VARIANT_CONFIG}" \
            --metadata-config-name "${PACKAGE_NAME}"
    )

    # Clean up the repacked wheel
    rm -f "${repacked_whl}"

    # Upload transformed wheels
    echo "Uploading transformed wheels to ${OUTPUT_BUCKET}..."
    for variant_whl in "${output_dir}"/*.whl; do
        if [[ -f "${variant_whl}" ]]; then
            # <wheel>.metadata (PEP 658) lets installers read the requirements without
            # downloading the wheel. VARIANT_INFO_DIR gets a copy, and a stub wheel with only
            # the variant.json (macOS wheels are not variants and have none).
            python3 - "${variant_whl}" "${VARIANT_INFO_DIR}" <<'EOF'
import sys
import zipfile
from pathlib import Path

wheel, info_dir = Path(sys.argv[1]), sys.argv[2]
with zipfile.ZipFile(wheel) as zf:
    dist_info = [n for n in zf.namelist() if n.count("/") == 1 and n.split("/")[0].endswith(".dist-info")]
    metadata = zf.read(next(n for n in dist_info if n.endswith("/METADATA")))
    variant_json = next((n for n in dist_info if n.endswith("/variant.json")), None)
    Path(f"{wheel}.metadata").write_bytes(metadata)
    if info_dir:
        out = Path(info_dir)
        (out / f"{wheel.name}.METADATA").write_bytes(metadata)
        if variant_json is not None:
            (out / "stubs").mkdir(exist_ok=True)
            with zipfile.ZipFile(out / "stubs" / wheel.name, "w") as stub:
                stub.writestr(variant_json, zf.read(variant_json))
EOF
            for f in "${variant_whl}" "${variant_whl}.metadata"; do
                (
                    set -x
                    aws s3 cp ${DRY_RUN_FLAG} "${f}" "${OUTPUT_BUCKET}" --acl public-read \
                        --metadata "checksum-sha256=$(sha256sum "${f}" | cut -d' ' -f1)"
                )
            done
            rm -f "${variant_whl}" "${variant_whl}.metadata"
        fi
    done

    echo "Completed: ${decoded_fname}"
done

echo ""
echo "========================================"
echo "Variant wheel upload completed!"
echo "========================================"
