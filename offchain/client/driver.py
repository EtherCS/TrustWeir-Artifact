"""High-level TrustRoot bootstrap, routed-transaction, feedback, and resolver driver."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Callable, Protocol, Sequence

from offchain.graph import TrustGraph
from offchain.pathfinder import (
    RouteResult,
    bounded_capacity_scaling_route,
    encode_canonical_witness,
    validate_route,
)

from .cast_backend import ReceiptView, TransactionResult


class ClientBackend(Protocol):
    def next_transaction_id(self) -> int: ...
    def max_resolution_batch(self) -> int: ...
    def block_timestamp(self) -> int: ...
    def receipt(self, transaction_id: int) -> ReceiptView: ...
    def seed_pay(
        self,
        private_key: str,
        sender_agent: int,
        trust_root_agent: int,
        receiver_agent: int,
        amount: int,
    ) -> TransactionResult: ...
    def add_provider_join_budget(
        self, private_key: str, trust_root_agent: int, amount: int
    ) -> TransactionResult: ...
    def join_provider(
        self, private_key: str, provider_agent: int, trust_root_agent: int, amount: int
    ) -> TransactionResult: ...
    def transact(
        self, private_key: str, sender_agent: int, receiver_agent: int, amount: int, paths, witness
    ) -> TransactionResult: ...
    def feedback(
        self,
        private_key: str,
        transaction_id: int,
        role: str,
        score: str,
        load_witness: bytes | None = None,
    ) -> TransactionResult: ...
    def resolve_batch(
        self,
        private_key: str,
        transaction_ids: Sequence[int],
        roles: Sequence[str],
        load_witnesses: Sequence[bytes],
    ) -> TransactionResult: ...


@dataclass(frozen=True, slots=True)
class TrackedOperation:
    operation: str
    reference_id: int | None
    query_started_at: str | None
    query_finished_at: str | None
    query_elapsed_ns: int | None
    transaction: TransactionResult

    def to_dict(self) -> dict[str, object]:
        return {
            "operation": self.operation,
            "reference_id": self.reference_id,
            "query_started_at": self.query_started_at,
            "query_finished_at": self.query_finished_at,
            "query_elapsed_ns": self.query_elapsed_ns,
            "transaction": self.transaction.to_dict(),
        }


class TrustRepClient:
    def __init__(
        self,
        backend: ClientBackend,
        graph: TrustGraph,
        *,
        max_hops: int,
        max_paths: int,
        max_unique_edges: int | None = None,
        witness_provider: Callable[[int], bytes | None] | None = None,
    ) -> None:
        self.backend = backend
        self.graph = graph
        self.max_hops = max_hops
        self.max_paths = max_paths
        self.max_unique_edges = max_unique_edges if max_unique_edges is not None else max_hops * max_paths
        self.witness_provider = witness_provider
        if self.max_hops <= 0 or self.max_paths <= 0 or self.max_unique_edges <= 0 or self.max_unique_edges > self.max_hops * self.max_paths:
            raise ValueError("route bounds must be positive and max_unique_edges cannot exceed max_hops*max_paths")
        self.operations: list[TrackedOperation] = []
        self.route_load_witnesses: dict[int, bytes] = {}

    def submit_seed_payment(
        self,
        private_key: str,
        sender_agent: int,
        trust_root_agent: int,
        receiver_agent: int,
        amount: int,
    ) -> int | None:
        result = self.backend.seed_pay(
            private_key, sender_agent, trust_root_agent, receiver_agent, amount
        )
        reference_id = result.event_reference_id if result.status else None
        self._track(result, reference_id)
        return reference_id

    def authorize_provider_joins(
        self, private_key: str, trust_root_agent: int, amount: int
    ) -> TransactionResult:
        result = self.backend.add_provider_join_budget(private_key, trust_root_agent, amount)
        self._track(result, None)
        return result

    def submit_provider_join(
        self, private_key: str, provider_agent: int, trust_root_agent: int, amount: int
    ) -> TransactionResult:
        result = self.backend.join_provider(
            private_key, provider_agent, trust_root_agent, amount
        )
        self._track(result, None)
        return result

    def submit_routed_transaction(
        self,
        private_key: str,
        sender_agent: int,
        receiver_agent: int,
        amount: int,
    ) -> tuple[int | None, RouteResult]:
        query_started_at = _now()
        query_started = time.perf_counter_ns()
        route = bounded_capacity_scaling_route(
            self.graph,
            sender_agent,
            receiver_agent,
            amount,
            max_hops=self.max_hops,
            max_paths=self.max_paths,
        )
        if not route.complete:
            raise RuntimeError(f"no admissible route for value {amount}; found {route.routed}")
        witness = encode_canonical_witness(route.paths)
        if len(witness.edge_loads) > self.max_unique_edges:
            raise RuntimeError(
                f"route witness has {len(witness.edge_loads)} unique edges; configured limit is {self.max_unique_edges}"
            )
        validate_route(
            self.graph,
            sender_agent,
            receiver_agent,
            amount,
            route.paths,
            witness,
            max_hops=self.max_hops,
            max_paths=self.max_paths,
        )
        query_elapsed = time.perf_counter_ns() - query_started
        query_finished_at = _now()
        result = self.backend.transact(
            private_key,
            sender_agent,
            receiver_agent,
            amount,
            route.paths,
            witness,
        )
        reference_id = result.event_reference_id if result.status else None
        if reference_id is not None:
            self.route_load_witnesses[reference_id] = witness.load_witness_bytes()
        self.operations.append(
            TrackedOperation(
                "transact",
                reference_id,
                query_started_at,
                query_finished_at,
                query_elapsed,
                result,
            )
        )
        return reference_id, route

    def submit_feedback(
        self, private_key: str, transaction_id: int, role: str, score: str
    ) -> TransactionResult:
        receipt = self.backend.receipt(transaction_id)
        load_witness = (
            self._route_load_witness(transaction_id)
            if role.lower() == "sender" and receipt.kind == "routed"
            else None
        )
        result = self.backend.feedback(
            private_key, transaction_id, role, score, load_witness
        )
        self._track(result, transaction_id)
        return result

    def resolve_expired(self, private_key: str) -> tuple[TransactionResult, ...]:
        now = self.backend.block_timestamp()
        expired: list[tuple[int, str, bytes]] = []
        for transaction_id in range(1, self.backend.next_transaction_id()):
            receipt = self.backend.receipt(transaction_id)
            if receipt.exists and not receipt.finalized and receipt.deadline <= now:
                if not receipt.sender_resolved:
                    witness = (
                        self._route_load_witness(transaction_id)
                        if receipt.kind == "routed"
                        else b""
                    )
                    expired.append((transaction_id, "sender", witness))
                if not receipt.receiver_resolved:
                    expired.append((transaction_id, "receiver", b""))
        batch_size = self.backend.max_resolution_batch()
        results = []
        for offset in range(0, len(expired), batch_size):
            batch = expired[offset : offset + batch_size]
            transaction_ids = [item[0] for item in batch]
            roles = [item[1] for item in batch]
            witnesses = [item[2] for item in batch]
            result = self.backend.resolve_batch(private_key, transaction_ids, roles, witnesses)
            self._track(result, transaction_ids[0] if len(batch) == 1 else None)
            results.append(result)
        return tuple(results)

    def export_operations(self, path: str | Path) -> None:
        destination = Path(path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(
            json.dumps(
                {"operations": [operation.to_dict() for operation in self.operations]},
                # Route loads are needed for sender feedback and permissionless timeout recovery.
                sort_keys=True,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )

    def export_witnesses(self, path: str | Path) -> None:
        destination = Path(path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(
            json.dumps(
                {
                    "version": 1,
                    "route_load_witnesses": {
                        str(transaction_id): "0x" + witness.hex()
                        for transaction_id, witness in sorted(self.route_load_witnesses.items())
                    },
                },
                sort_keys=True,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )

    def import_witnesses(self, path: str | Path) -> None:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        if payload.get("version") != 1:
            raise ValueError("unsupported route-load witness file")
        for transaction_id, encoded in payload.get("route_load_witnesses", {}).items():
            value = str(encoded)
            if not value.startswith("0x"):
                raise ValueError("route-load witnesses must be hex encoded")
            self.route_load_witnesses[int(transaction_id)] = bytes.fromhex(value[2:])

    def _track(self, result: TransactionResult, reference_id: int | None) -> None:
        self.operations.append(
            TrackedOperation(result.operation, reference_id, None, None, None, result)
        )

    def _route_load_witness(self, transaction_id: int) -> bytes:
        witness = self.route_load_witnesses.get(transaction_id)
        if witness is None and self.witness_provider is not None:
            witness = self.witness_provider(transaction_id)
        if witness is None:
            raise RuntimeError(
                f"route-load witness for transaction {transaction_id} is unavailable"
            )
        return witness


def _now() -> str:
    return datetime.now(UTC).isoformat()
