#!/usr/bin/env bash

set -euo pipefail

FOUNDRY_VERSION="1.7.1"
SOLIDITY_VERSION="0.8.35"
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPOSITORY_ROOT="$(cd -- "${SCRIPT_DIR}/.." && pwd)"
FOUNDRY_BIN_DIR="${HOME}/.foundry/bin"

if ! command -v curl >/dev/null 2>&1; then
    echo "error: curl is required to install Foundry" >&2
    exit 1
fi

if [[ ! -x "${FOUNDRY_BIN_DIR}/foundryup" ]] && ! command -v foundryup >/dev/null 2>&1; then
    echo "Installing foundryup..."
    curl -fsSL https://foundry.paradigm.xyz | bash
fi

export PATH="${FOUNDRY_BIN_DIR}:${PATH}"

if ! command -v foundryup >/dev/null 2>&1; then
    echo "error: foundryup was not found after installation" >&2
    echo "Add ${FOUNDRY_BIN_DIR} to PATH and rerun this script" >&2
    exit 1
fi

echo "Installing Foundry ${FOUNDRY_VERSION}..."
foundryup -i "${FOUNDRY_VERSION}"

export PATH="${FOUNDRY_BIN_DIR}:${PATH}"

for binary in forge anvil cast; do
    if ! command -v "${binary}" >/dev/null 2>&1; then
        echo "error: ${binary} was not found after Foundry installation" >&2
        exit 1
    fi
done

echo "Verifying Foundry ${FOUNDRY_VERSION}..."
for binary in forge anvil cast; do
    version_output="$("${binary}" --version)"
    echo "${version_output}"
    if [[ "${version_output}" != *"${FOUNDRY_VERSION}"* ]]; then
        echo "error: ${binary} is not Foundry ${FOUNDRY_VERSION}" >&2
        exit 1
    fi
done

echo "Installing and verifying Solidity ${SOLIDITY_VERSION} through Foundry..."
forge build --root "${REPOSITORY_ROOT}" --use "${SOLIDITY_VERSION}" --silent
echo "Solidity ${SOLIDITY_VERSION} is available to Foundry."

echo "Toolchain installation complete."
