"""E8: execute role-specific routed and seed-receipt liveness scenarios on Anvil."""

from __future__ import annotations

from typing import Mapping

from experiments.common import ExperimentResult, collect_latency_fields, distribution, transaction_end_to_end_latency_ms
from experiments.contract_runtime import local_deployment
from offchain.client.cast_backend import CastBackend, TransactionResult
from offchain.pathfinder import RoutePath, encode_canonical_witness


def run(repository, config: Mapping[str, object]) -> ExperimentResult:
    port = int(config.get("port", 8651))
    feedback_timeout = int(config.get("feedback_timeout", 2))
    batch_size = int(config.get("batch_size", 4))
    rows: list[dict[str, object]] = []
    with local_deployment(repository, port=port, feedback_timeout=feedback_timeout, max_hops=3, max_paths=4) as deployment:
        backend = deployment.backend
        alice, bob, finalizer = deployment.accounts[:3]
        _require(backend.approve(alice[1], (1 << 256) - 1))

        root, _ = _register(backend, alice[1], "e8://trust-root")
        source, _ = _register(backend, alice[1], "e8://alice")
        target, _ = _register(backend, bob[1], "e8://bob")
        _require(backend.initialize_trust_roots(alice[1], [root], [target], [10_000]))
        _activate_seed(backend, alice[1], bob[1], root, source, target, 1_000)

        for withheld in ("sender", "receiver", "both"):
            transaction_id, admission = _direct_transaction(backend, alice[1], source, target, 10)
            witness = _direct_load_witness(source, target, 10)
            if withheld == "receiver":
                _require(backend.feedback(alice[1], transaction_id, "sender", "neutral", witness))
            elif withheld == "sender":
                _require(backend.feedback(bob[1], transaction_id, "receiver", "neutral"))
            before = backend.edge(source, target)
            backend.increase_time(feedback_timeout + 1)
            resolutions = _resolve_missing(backend, finalizer[1], transaction_id, witness)
            after = backend.edge(source, target)
            rows.append(
                {
                    "scenario": f"routed-withhold-{withheld}",
                    "deadline_seconds": feedback_timeout,
                    "reserved_before_timeout": before.reserved,
                    "reserved_after_resolution": after.reserved,
                    "resolution_transactions": len(resolutions),
                    "resolution_gas": sum(result.gas_used for result in resolutions),
                    "admission_end_to_end_latency_ms": transaction_end_to_end_latency_ms(admission),
                    "resolution_end_to_end_latency_ms": sum(transaction_end_to_end_latency_ms(result) or 0.0 for result in resolutions),
                    "finalized": backend.receipt(transaction_id).finalized,
                }
            )

        rows.append(_seed_sender_timeout(backend, alice, bob, finalizer, root, feedback_timeout))
        rows.append(_seed_receiver_timeout_after_success(backend, alice, bob, finalizer, root, feedback_timeout))
        rows.append(_bounded_batch_timeout(backend, alice, bob, finalizer, source, target, batch_size, feedback_timeout))

    summary = {
        "scenarios": len(rows),
        "all_receipts_finalized": all(bool(row["finalized"]) for row in rows),
        "all_routed_reservations_resolved": all(int(row.get("reserved_after_resolution", 0)) == 0 for row in rows if str(row["scenario"]).startswith("routed-")),
        "failed_bootstrap_direct_capacity_not_created": bool(next(row for row in rows if row["scenario"] == "seed-sender-timeout")["direct_capacity_not_created"]),
        "successful_seed_capacity_preserved": bool(next(row for row in rows if row["scenario"] == "seed-receiver-timeout-after-success")["capacity_preserved"]),
        "batch_size": batch_size,
        "role_resolutions_per_fully_withheld_receipt": 2,
        "end_to_end_latency_ms": distribution(collect_latency_fields({"rows": rows})),
        "latency_definition": "RPC request start through receipt finalization for recorded Anvil operations.",
        "note": "Every scenario executes against TrustRep on Anvil. Chain time is advanced only to cross the configured feedback deadline. Timeout calls explicitly name one unresolved role, and bounded batches count role resolutions rather than receipts.",
    }
    return ExperimentResult({"rows": rows}, summary)


def _seed_sender_timeout(backend: CastBackend, alice, bob, finalizer, root: int, feedback_timeout: int) -> dict[str, object]:
    source, _ = _register(backend, alice[1], "e8://seed-timeout-source")
    target, _ = _register(backend, bob[1], "e8://seed-timeout-target")
    _require(backend.initialize_trust_roots(alice[1], [root], [target], [100]))
    admission = _require(backend.seed_pay(alice[1], source, root, target, 100))
    transaction_id = _reference(admission)
    _require(backend.feedback(bob[1], transaction_id, "receiver", "neutral"))
    before = backend.edge(root, target)
    backend.increase_time(feedback_timeout + 1)
    resolution = _require(backend.resolve(finalizer[1], transaction_id, "sender"))
    after = backend.edge(root, target)
    direct_after = backend.edge(source, target)
    return {
        "scenario": "seed-sender-timeout",
        "reserved_before_timeout": before.reserved,
        "reserved_after_resolution": after.reserved,
        "root_total_after_resolution": after.total,
        "direct_capacity_created": direct_after.total,
        "direct_capacity_not_created": direct_after.total == 0 and after.reserved == 0,
        "resolution_gas": resolution.gas_used,
        "admission_end_to_end_latency_ms": transaction_end_to_end_latency_ms(admission),
        "resolution_end_to_end_latency_ms": transaction_end_to_end_latency_ms(resolution),
        "finalized": backend.receipt(transaction_id).finalized,
    }


def _seed_receiver_timeout_after_success(backend: CastBackend, alice, bob, finalizer, root: int, feedback_timeout: int) -> dict[str, object]:
    source, _ = _register(backend, alice[1], "e8://seed-success-source")
    target, _ = _register(backend, bob[1], "e8://seed-success-target")
    _require(backend.initialize_trust_roots(alice[1], [root], [target], [100]))
    admission = _require(backend.seed_pay(alice[1], source, root, target, 100))
    transaction_id = _reference(admission)
    _require(backend.feedback(alice[1], transaction_id, "sender", "positive"))
    before = backend.edge(source, target)
    root_before = backend.edge(root, target)
    backend.increase_time(feedback_timeout + 1)
    resolution = _require(backend.resolve(finalizer[1], transaction_id, "receiver"))
    after = backend.edge(source, target)
    root_after = backend.edge(root, target)
    return {
        "scenario": "seed-receiver-timeout-after-success",
        "available_before_timeout": before.available,
        "available_after_resolution": after.available,
        "capacity_preserved": after.available == 100 and after.total == 100,
        "root_available_before_timeout": root_before.available,
        "root_available_after_resolution": root_after.available,
        "resolution_gas": resolution.gas_used,
        "admission_end_to_end_latency_ms": transaction_end_to_end_latency_ms(admission),
        "resolution_end_to_end_latency_ms": transaction_end_to_end_latency_ms(resolution),
        "finalized": backend.receipt(transaction_id).finalized,
    }


def _bounded_batch_timeout(backend: CastBackend, alice, bob, finalizer, source: int, target: int, batch_size: int, feedback_timeout: int) -> dict[str, object]:
    if batch_size <= 0 or batch_size * 2 > backend.max_resolution_batch():
        raise ValueError("E8 batch_size must be positive and two role resolutions per receipt must fit MAX_RESOLUTION_BATCH")
    transaction_ids: list[int] = []
    for _index in range(batch_size):
        transaction_id, _result = _direct_transaction(backend, alice[1], source, target, 1)
        transaction_ids.append(transaction_id)
    backend.increase_time(feedback_timeout + 1)
    ids = [transaction_id for transaction_id in transaction_ids for _role in range(2)]
    roles = [role for _transaction_id in transaction_ids for role in ("sender", "receiver")]
    witness = _direct_load_witness(source, target, 1)
    witnesses = [witness if role == "sender" else b"" for role in roles]
    result = _require(backend.resolve_batch(finalizer[1], ids, roles, witnesses))
    return {
        "scenario": "bounded-batch-role-timeout",
        "receipts": batch_size,
        "role_resolutions": len(ids),
        "resolution_gas": result.gas_used,
        "gas_per_role_resolution": result.gas_used / len(ids),
        "resolution_end_to_end_latency_ms": transaction_end_to_end_latency_ms(result),
        "finalized": all(backend.receipt(transaction_id).finalized for transaction_id in transaction_ids),
    }


def _activate_seed(backend: CastBackend, sender_key: str, receiver_key: str, root: int, source: int, target: int, amount: int) -> None:
    admission = _require(backend.seed_pay(sender_key, source, root, target, amount))
    transaction_id = _reference(admission)
    _require(backend.feedback(sender_key, transaction_id, "sender", "positive"))
    _require(backend.feedback(receiver_key, transaction_id, "receiver", "neutral"))


def _resolve_missing(backend: CastBackend, finalizer_key: str, transaction_id: int, witness: bytes) -> tuple[TransactionResult, ...]:
    receipt = backend.receipt(transaction_id)
    output: list[TransactionResult] = []
    if not receipt.sender_resolved:
        output.append(_require(backend.resolve(finalizer_key, transaction_id, "sender", witness)))
    receipt = backend.receipt(transaction_id)
    if not receipt.receiver_resolved:
        output.append(_require(backend.resolve(finalizer_key, transaction_id, "receiver")))
    return tuple(output)


def _register(backend: CastBackend, key: str, metadata: str) -> tuple[int, TransactionResult]:
    agent, result = backend.register(key, metadata)
    return agent, _require(result)


def _direct_transaction(backend: CastBackend, sender_key: str, source: int, target: int, amount: int) -> tuple[int, TransactionResult]:
    paths = (RoutePath((source, target), amount),)
    result = _require(backend.transact(sender_key, source, target, amount, paths, encode_canonical_witness(paths)))
    return _reference(result), result


def _direct_load_witness(source: int, target: int, amount: int) -> bytes:
    paths = (RoutePath((source, target), amount),)
    return encode_canonical_witness(paths).load_witness_bytes()


def _reference(result: TransactionResult) -> int:
    if result.event_reference_id is None:
        raise RuntimeError(f"{result.operation} emitted no reference ID")
    return result.event_reference_id


def _require(result: TransactionResult) -> TransactionResult:
    if not result.status:
        raise RuntimeError(f"{result.operation} failed: {result.revert_cause}")
    return result
