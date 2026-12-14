"""Run a complete TrustRep workflow against a temporary local Anvil chain."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import time
from dataclasses import asdict
from pathlib import Path

from offchain.client.cast_backend import CastBackend, TransactionResult
from offchain.client.driver import TrustRepClient
from offchain.indexer import JsonRpcClient, TrustRepIndexer


ANVIL_ACCOUNTS = (
    (
        "0xf39fd6e51aad88f6f4ce6ab8827279cfffb92266",
        "0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80",
    ),
    (
        "0x70997970c51812dc3a010c7d01b50e0d17dc79c8",
        "0x59c6995e998f97a5a0044966f0945389dc9e86dae88c7a8412f4603b6b78690d",
    ),
    (
        "0x3c44cdddb6a900fa2b585dd299e03d12fa4293bc",
        "0x5de4111afa1a4b94908f83103eb1f1706367c2e68ca870fc3fb9a804cdab365a",
    ),
)


def run_demo(
    repository: Path,
    output_directory: Path,
    *,
    port: int,
    anvil_bin: str,
    forge_bin: str,
    cast_bin: str,
) -> dict[str, object]:
    rpc_url = f"http://127.0.0.1:{port}"
    process = subprocess.Popen(
        [anvil_bin, "--port", str(port), "--silent"],
        cwd=repository,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        rpc = JsonRpcClient(rpc_url, timeout=2)
        _wait_for_rpc(rpc, process)
        alice, bob, carol = ANVIL_ACCOUNTS
        token = _deploy(
            forge_bin,
            repository,
            rpc_url,
            alice[1],
            "contracts/src/MockERC20.sol:MockERC20",
            [alice[0], str(10**24)],
        )
        trustrep = _deploy(
            forge_bin,
            repository,
            rpc_url,
            alice[1],
            "contracts/src/TrustRep.sol:TrustRep",
            [token["address"], "2", "3", "2", "6"],
        )
        deployment_receipt = rpc.call("eth_getTransactionReceipt", [trustrep["transaction_hash"]])
        deployment_block = int(deployment_receipt["blockNumber"], 16)
        backend = CastBackend(
            rpc_url,
            trustrep["address"],
            token["address"],
            cast_bin=cast_bin,
            cwd=repository,
        )

        setup: list[TransactionResult] = []
        alice_agent, result = backend.register(alice[1], "demo://alice")
        setup.append(_require_success(result))
        bob_agent, result = backend.register(bob[1], "demo://bob")
        setup.append(_require_success(result))
        carol_agent, result = backend.register(carol[1], "demo://carol")
        setup.append(_require_success(result))
        root_agent, result = backend.register(alice[1], "demo://trust-root")
        setup.append(_require_success(result))
        setup.append(
            _require_success(
                backend.initialize_trust_roots(
                    alice[1], [root_agent, root_agent], [bob_agent, carol_agent], [1_000, 1_000]
                )
            )
        )
        setup.append(_require_success(backend.transfer_asset(alice[1], bob[0], 1_000)))
        setup.append(_require_success(backend.approve(alice[1], (1 << 256) - 1)))
        setup.append(_require_success(backend.approve(bob[1], (1 << 256) - 1)))
        first_seed = _require_success(
            backend.seed_pay(alice[1], alice_agent, root_agent, bob_agent, 100)
        )
        setup.append(first_seed)
        setup.append(_require_success(backend.feedback(alice[1], int(first_seed.event_reference_id or 0), "sender", "positive")))
        second_seed = _require_success(
            backend.seed_pay(bob[1], bob_agent, root_agent, carol_agent, 100)
        )
        setup.append(second_seed)
        setup.append(_require_success(backend.feedback(bob[1], int(second_seed.event_reference_id or 0), "sender", "positive")))

        indexer = TrustRepIndexer(
            rpc,
            trustrep["address"],
            deployment_block,
            confirmation_depth=0,
        )
        initial_metrics = indexer.sync(check_contract=True)
        client = TrustRepClient(backend, indexer.graph, max_hops=3, max_paths=2)
        transaction_id, route = client.submit_routed_transaction(
            alice[1], alice_agent, carol_agent, 10
        )
        if transaction_id is None:
            raise RuntimeError("demo transaction reverted")
        _require_success(client.submit_feedback(carol[1], transaction_id, "receiver", "neutral"))
        backend.increase_time(3)
        for result in client.resolve_expired(alice[1]):
            _require_success(result)

        final_metrics = indexer.sync(check_contract=True)
        output_directory.mkdir(parents=True, exist_ok=True)
        snapshot_path = output_directory / "graph_snapshot.json"
        operations_path = output_directory / "operations.json"
        witnesses_path = output_directory / "route_load_witnesses.json"
        indexer.export_snapshot(snapshot_path)
        client.export_operations(operations_path)
        client.export_witnesses(witnesses_path)
        final_edge = backend.edge(alice_agent, bob_agent)
        summary = {
            "rpc_url": rpc_url,
            "contracts": {"asset_token": token["address"], "trustrep": trustrep["address"]},
            "agents": {"alice": alice_agent, "bob": bob_agent, "carol": carol_agent, "trust_root": root_agent},
            "route": route.to_dict(),
            "transaction_id": transaction_id,
            "final_alice_to_bob": asdict(final_edge),
            "initial_indexer_metrics": asdict(initial_metrics),
            "final_indexer_metrics": asdict(final_metrics),
            "setup_transactions": [result.to_dict() for result in setup],
            "operation_log": str(operations_path),
            "route_load_witnesses": str(witnesses_path),
            "snapshot": str(snapshot_path),
        }
        (output_directory / "summary.json").write_text(
            json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        return summary
    finally:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def _deploy(
    forge_bin: str,
    repository: Path,
    rpc_url: str,
    private_key: str,
    contract: str,
    arguments: list[str],
) -> dict[str, str]:
    command = [
        forge_bin,
        "create",
        "--json",
        "--broadcast",
        "--rpc-url",
        rpc_url,
        "--private-key",
        private_key,
        contract,
        "--constructor-args",
        *arguments,
    ]
    completed = subprocess.run(command, cwd=repository, text=True, capture_output=True, check=False)
    if completed.returncode:
        raise RuntimeError(completed.stderr.strip() or completed.stdout.strip())
    start = completed.stdout.find("{")
    payload = json.loads(completed.stdout[start:])
    return {"address": payload["deployedTo"], "transaction_hash": payload["transactionHash"]}


def _wait_for_rpc(rpc: JsonRpcClient, process: subprocess.Popen[str]) -> None:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if process.poll() is not None:
            stderr = process.stderr.read() if process.stderr is not None else ""
            raise RuntimeError(f"Anvil exited before becoming ready: {stderr}")
        try:
            rpc.block_number()
            return
        except Exception:
            time.sleep(0.05)
    raise RuntimeError("Anvil did not become ready")


def _require_success(result: TransactionResult) -> TransactionResult:
    if not result.status:
        raise RuntimeError(f"{result.operation} failed: {result.revert_cause}")
    return result


def _binary(name: str, environment_name: str) -> str:
    configured = os.environ.get(environment_name)
    if configured:
        return configured
    found = shutil.which(name)
    if found:
        return found
    raise RuntimeError(f"{name} not found; set {environment_name}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", type=Path, default=Path.cwd())
    parser.add_argument("--output", type=Path, default=Path("results/local_workflow"))
    parser.add_argument("--port", type=int, default=8545)
    args = parser.parse_args()
    summary = run_demo(
        args.repository.resolve(),
        args.output.resolve(),
        port=args.port,
        anvil_bin=_binary("anvil", "ANVIL"),
        forge_bin=_binary("forge", "FORGE"),
        cast_bin=_binary("cast", "CAST"),
    )
    print(json.dumps(summary, sort_keys=True))


if __name__ == "__main__":
    main()
