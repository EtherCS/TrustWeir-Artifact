"""Temporary Anvil deployment shared by the E6 and E8 contract experiments."""

from __future__ import annotations

import os
import shutil
import subprocess
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from offchain.client.cast_backend import CastBackend
from offchain.client.local_demo import ANVIL_ACCOUNTS, _deploy, _wait_for_rpc
from offchain.indexer import JsonRpcClient


@dataclass(frozen=True, slots=True)
class LocalDeployment:
    backend: CastBackend
    rpc: JsonRpcClient
    accounts: tuple[tuple[str, str], ...]
    asset_token: str
    trustrep: str
    deployment_gas: int


def deploy_contract(repository: Path, rpc_url: str, private_key: str, contract: str, arguments: list[str]) -> dict[str, str]:
    """Deploy an auxiliary benchmark contract on an already-running local chain."""
    forge = binary("forge", "FORGE")
    return _deploy(forge, repository, rpc_url, private_key, contract, arguments)


@contextmanager
def local_deployment(repository: Path, *, port: int, feedback_timeout: int, max_hops: int, max_paths: int, max_unique_edges: int | None = None, gas_limit: int = 10_000_000) -> Iterator[LocalDeployment]:
    anvil = binary("anvil", "ANVIL")
    forge = binary("forge", "FORGE")
    cast = binary("cast", "CAST")
    rpc_url = f"http://127.0.0.1:{port}"
    process = subprocess.Popen([anvil, "--port", str(port), "--silent"], cwd=repository, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    try:
        rpc = JsonRpcClient(rpc_url, timeout=2)
        _wait_for_rpc(rpc, process)
        deployer = ANVIL_ACCOUNTS[0]
        token = _deploy(forge, repository, rpc_url, deployer[1], "contracts/src/MockERC20.sol:MockERC20", [deployer[0], str(10**24)])
        unique_edge_limit = max_unique_edges if max_unique_edges is not None else max_hops * max_paths
        trustrep = _deploy(forge, repository, rpc_url, deployer[1], "contracts/src/TrustRep.sol:TrustRep", [token["address"], str(feedback_timeout), str(max_hops), str(max_paths), str(unique_edge_limit)])
        receipt = rpc.call("eth_getTransactionReceipt", [trustrep["transaction_hash"]])
        backend = CastBackend(rpc_url, trustrep["address"], token["address"], cast_bin=cast, gas_limit=gas_limit, cwd=repository)
        yield LocalDeployment(backend, rpc, ANVIL_ACCOUNTS, token["address"], trustrep["address"], int(receipt["gasUsed"], 16))
    finally:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def binary(name: str, environment_name: str) -> str:
    configured = os.environ.get(environment_name)
    if configured:
        return configured
    found = shutil.which(name)
    if found:
        return found
    raise RuntimeError(f"{name} not found; install Foundry or set {environment_name} to its executable")


def calldata_bytes(rpc: JsonRpcClient, transaction_hash: str | None) -> int:
    if transaction_hash is None:
        return 0
    transaction = rpc.call("eth_getTransactionByHash", [transaction_hash])
    data = str(transaction.get("input", "0x"))
    return max(0, (len(data) - 2) // 2)
