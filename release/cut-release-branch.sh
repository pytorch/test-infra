#!/usr/bin/env bash

: '
So you are looking to cut a release branch? Well you came
to the right script.

This script can be used to cut any branch on any repository

For `pytorch/test-infra` or domains usage would be like:
> DRY_RUN=disabled GIT_BRANCH_TO_CUT_FROM=main RELEASE_VERSION={version} ./release/cut-release-branch.sh
'

set -eou pipefail
RELEASE_VERSION=${RELEASE_VERSION:-""}
if [[ -z "${RELEASE_VERSION}" ]]; then
    echo "RELEASE_VERSION is not set"
    exit 1
fi
GIT_TOP_DIR=$(git rev-parse --show-toplevel)
GIT_REMOTE=${GIT_REMOTE:-origin}
GIT_BRANCH_TO_CUT_FROM=${GIT_BRANCH_TO_CUT_FROM:-main}

TEST_INFRA_BRANCH=${TEST_INFRA_BRANCH:-"release/${RELEASE_VERSION}"}

DRY_RUN_FLAG="--dry-run"
if [[ ${DRY_RUN:-enabled} == "disabled" ]]; then
    DRY_RUN_FLAG=""
fi

# The validation workflows check out pytorch/pytorch to run its smoke tests. On a
# test-infra release branch they must use the matching pytorch release branch, not
# main, or the release candidates are validated with main's smoke_test.py. Only
# test-infra has these workflows; elsewhere this is off unless set.
if [[ -z "${PYTORCH_RELEASE_BRANCH+x}" ]]; then
    PYTORCH_RELEASE_BRANCH=""
    if git remote get-url "${GIT_REMOTE}" 2>/dev/null | grep -q "pytorch/test-infra"; then
        PYTORCH_RELEASE_BRANCH="release/${RELEASE_VERSION}"
    fi
fi

function update_pytorch_ref() {
    # In the validate-*.yml workflows: `ref: main` on the line right after
    # `repository: "pytorch/pytorch"` -> `ref: ${PYTORCH_RELEASE_BRANCH}`
    [[ -n "${PYTORCH_RELEASE_BRANCH}" ]] || return 0
    local script="/repository:[[:space:]]*\"\{0,1\}pytorch\/pytorch\"\{0,1\}[[:space:]]*\$/{n;s#^\([[:space:]]*ref:[[:space:]]*\)main[[:space:]]*\$#\1${PYTORCH_RELEASE_BRANCH}#;}"
    for i in .github/workflows/validate-*.yml; do
      [[ -e "$i" ]] || continue
      if [[ "$OSTYPE" == "darwin"* ]]; then
        sed -i '' -e "${script}" "$i";
      else
        sed -i -e "${script}" "$i";
      fi
    done
}

function update_test_infra_branch() {
    # Change all GitHub Actions to reference the test-infra release branch
    # as opposed to main as copied from pytorch/vision/packaging/cut_release.sh
    for i in .github/workflows/*.yml; do
      if [[ "$OSTYPE" == "darwin"* ]]; then
        sed -i '' -e s#@main#@"${TEST_INFRA_BRANCH}"# $i;
        sed -i '' -e s#test-infra-ref:[[:space:]]main#"test-infra-ref: ${TEST_INFRA_BRANCH}"# $i;
        sed -i '' -e "/^[[:space:]]*test-infra-ref:[[:space:]]*\$/,/type:/ s#default: \"main\"#default: \"${TEST_INFRA_BRANCH}\"#" $i;
      else
        sed -i -e s#@main#@"${TEST_INFRA_BRANCH}"# $i;
        sed -i -e s#test-infra-ref:[[:space:]]main#"test-infra-ref: ${TEST_INFRA_BRANCH}"# $i;
        sed -i -e "/^[[:space:]]*test-infra-ref:[[:space:]]*\$/,/type:/ s#default: \"main\"#default: \"${TEST_INFRA_BRANCH}\"#" $i;
      fi
    done
}

(
    set -x
    git fetch --all
    git checkout "${GIT_REMOTE}/${GIT_BRANCH_TO_CUT_FROM}"
)

for branch in "release/${RELEASE_VERSION}" "orig/release/${RELEASE_VERSION}"; do
    if git rev-parse --verify "${branch}" >/dev/null 2>/dev/null; then
        echo "+ Branch ${branch} already exists, skipping..."
        continue
    else
        (
            set -x
            git checkout "${GIT_REMOTE}/${GIT_BRANCH_TO_CUT_FROM}"
            git checkout -b "${branch}"
            # Apply common steps to automate release
            update_test_infra_branch
            update_pytorch_ref

            if [[ "${DRY_RUN:-enabled}" == "disabled" ]]; then
                git add .github/workflows/*.yml
                git commit -m "[RELEASE-ONLY CHANGES] Branch Cut for Release ${RELEASE_VERSION}"
                git push "${GIT_REMOTE}" "${branch}"
            fi
        )
    fi
done
