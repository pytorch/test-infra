
SCRIPT_DIR=$( cd -- "$( dirname -- "${BASH_SOURCE[0]}" )" &> /dev/null && pwd )
source "${SCRIPT_DIR}/uv_env.sh"
install_uv
create_uv_venv "${ENV_NAME}_poetry" "${MATRIX_PYTHON_VERSION}"
# linux_job_v3 runs `conda shell.bash hook`, which activates conda base. Poetry
# then ignores the active venv and installs into the uv-managed interpreter
# behind it, which is externally managed (PEP 668), so updating a package fails.
unset CONDA_DEFAULT_ENV
pip install "numpy<3"
# Pin Poetry to a released version. Installing from @main has caused
# recurring CI flakes whenever Poetry's dev branch regresses. Bump
# POETRY_VERSION deliberately when you want to upgrade.
POETRY_VERSION="${POETRY_VERSION:-2.4.1}"
curl -sSL https://install.python-poetry.org | python3 - --version "${POETRY_VERSION}"
export PATH="/root/.local/bin:$PATH"

poetry --version
# `poetry init` (instead of `poetry new`) so we can give the project a
# narrow Python range. `poetry new` always writes an open-ended
# requires-python = ">=X.Y", which breaks Poetry resolution whenever a
# target wheel excludes a future Python that falls in the range (e.g.
# torchvision 0.27.0 excludes Python 3.14.1 -- pytorch/vision#9307).
mkdir test_poetry
cd test_poetry
poetry init --no-interaction --name test_poetry \
    --python ">=${MATRIX_PYTHON_VERSION},<3.$((${MATRIX_PYTHON_VERSION#*.} + 1))"

TEST_SUFFIX=""
if [[ ${TORCH_ONLY} == 'true' ]]; then
    TEST_SUFFIX=" --package torchonly"
elif [[ ${INCLUDE_TORCHAUDIO:-} == 'true' ]]; then
    TEST_SUFFIX=""
else
    TEST_SUFFIX=" --package torch_torchvision"
fi

RELEASE_SUFFIX=""
# if RELESE version is passed as parameter - install speific version
if [[ ! -z ${RELEASE_VERSION} ]]; then
    RELEASE_SUFFIX="@${RELEASE_VERSION}"
fi

if [[ ${TORCH_ONLY} == 'true' ]]; then
    poetry add --no-interaction torch${RELEASE_SUFFIX}
elif [[ ${INCLUDE_TORCHAUDIO:-} == 'true' ]]; then
    poetry add --no-interaction torch${RELEASE_SUFFIX} torchaudio torchvision
else
    poetry add --no-interaction torch${RELEASE_SUFFIX} torchvision
fi

pushd ${PWD}/../.ci/pytorch/
python ./smoke_test/smoke_test.py ${TEST_SUFFIX} --runtime-error-check disabled
popd
cd ..
remove_uv_venv "${ENV_NAME}_poetry"
