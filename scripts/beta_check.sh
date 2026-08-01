#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPOSITORY_ROOT="$(cd -- "${SCRIPT_DIR}/.." && pwd)"
BETA_PYTHON="${AEGIS_BETA_PYTHON:-python3}"
BETA_TMP="$(mktemp -d -t aegis-beta-check.XXXXXXXX)"

cleanup() {
    rm -rf -- "${BETA_TMP}"
}
trap cleanup EXIT

SOURCE_COPY="${BETA_TMP}/source"
ARTIFACTS="${BETA_TMP}/artifacts"
RUNTIME_ROOT="${BETA_TMP}/runtime"
OUTSIDE_ROOT="${BETA_TMP}/outside"
FRESH_VENV="${BETA_TMP}/venv"
SOURCE_ARCHIVE="${BETA_TMP}/source.tar"

phase() {
    echo
    echo "==> $1"
}

phase "Copying release source into an isolated temporary directory"
mkdir -p -- "${SOURCE_COPY}" "${ARTIFACTS}" "${RUNTIME_ROOT}" "${OUTSIDE_ROOT}"
tar \
    --exclude=.git \
    --exclude=.venv \
    --exclude='*.db' \
    --exclude='*.sqlite' \
    --exclude='*.sqlite3' \
    --exclude='*.pyc' \
    --exclude='*.egg-info' \
    --exclude='.aegis-executor-*.tmp' \
    --exclude='.aegis-executor-rollback-*.tmp' \
    --exclude='.mypy_cache' \
    --exclude='.pytest_cache' \
    --exclude='.ruff_cache' \
    --exclude='__pycache__' \
    --exclude=backups \
    --exclude=build \
    --exclude=dist \
    --exclude=models \
    --exclude=restore_manifest \
    --exclude=restore_snapshot \
    --exclude='*.gguf' \
    --exclude='*.safetensors' \
    -C "${REPOSITORY_ROOT}" \
    -cf "${SOURCE_ARCHIVE}" \
    .
tar -C "${SOURCE_COPY}" -xf "${SOURCE_ARCHIVE}"

phase "Running the complete test suite"
(
    cd -- "${SOURCE_COPY}"
    unset AEGIS_PROJECT_ROOT
    PYTHONPYCACHEPREFIX="${BETA_TMP}/pycache-tests" \
    "${BETA_PYTHON}" -m pytest -q
)

phase "Building wheel and source distribution"
(
    cd -- "${SOURCE_COPY}"
    PYTHONPYCACHEPREFIX="${BETA_TMP}/pycache-build" \
    "${BETA_PYTHON}" -m build \
        --no-isolation \
        --wheel \
        --sdist \
        --outdir "${ARTIFACTS}"
)

WHEEL="${ARTIFACTS}/aegis-0.1.0b1-py3-none-any.whl"
SDIST="${ARTIFACTS}/aegis-0.1.0b1.tar.gz"
test -f "${WHEEL}"
test -f "${SDIST}"
wc -c -- "${WHEEL}" "${SDIST}"

phase "Creating a fresh virtual environment and installing the wheel"
"${BETA_PYTHON}" -m venv "${FRESH_VENV}"
PIP_CONFIG_FILE=/dev/null \
PIP_CACHE_DIR="${BETA_TMP}/pip-cache" \
    "${FRESH_VENV}/bin/python" -m pip install \
    --disable-pip-version-check \
    --no-input \
    "${WHEEL}"

phase "Running installed-wheel CLI and import smoke tests outside the source tree"
(
    cd -- "${OUTSIDE_ROOT}"
    unset PYTHONPATH
    export AEGIS_PROJECT_ROOT="${RUNTIME_ROOT}"
    "${FRESH_VENV}/bin/aegis" version
    "${FRESH_VENV}/bin/aegis" --help >/dev/null
    "${FRESH_VENV}/bin/aegis" plan --help >/dev/null
    "${FRESH_VENV}/bin/aegis" code --help >/dev/null
    "${FRESH_VENV}/bin/aegis" project --help >/dev/null
    "${FRESH_VENV}/bin/python" -c \
        "import aegis; import aegis.agents.coder; import aegis.agents.planner; import aegis.agents.reviewer; import aegis.execution; import aegis.project; import aegis.validation; print(aegis.__version__)"
)

test ! -e "${RUNTIME_ROOT}/aegis.db"
test ! -e "${RUNTIME_ROOT}/data/project_index.db"

phase "Running installed dependency and compilation checks"
"${FRESH_VENV}/bin/python" -m pip check
PYTHONPYCACHEPREFIX="${BETA_TMP}/pycache-installed" \
    "${FRESH_VENV}/bin/python" -m compileall -q \
    "${FRESH_VENV}/lib/python"*/site-packages/aegis

phase "Checking shell syntax"
for script in "${SOURCE_COPY}"/scripts/*.sh; do
    bash -n "${script}"
done

phase "Beta check passed"
echo "Aegis 0.1.0b1 passed tests, build, clean install, CLI smoke, and checks."
