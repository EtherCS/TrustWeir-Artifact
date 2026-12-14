"""Foundry Cast-backed adapter used by the TrustWeir prototype client."""

from __future__ import annotations

import json
import subprocess
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Sequence

from offchain.indexer.rpc import JsonRpcClient
from offchain.pathfinder import RoutePath, RouteWitness, encode_compact_route


TRANSACT_SIGNATURE = (
    "transact(uint256,uint256,uint256,(uint256[],uint256)[],"
    "((uint256,uint256,uint256)[],uint256[],uint256[]))"
)
TRANSACT_PROFILED_SIGNATURE = (
    "transactProfiled(uint256,uint256,uint256,(uint256[],uint256)[],"
    "((uint256,uint256,uint256)[],uint256[],uint256[]))"
)
TRANSACT_CANONICAL_STORE_SIGNATURE = (
    "transactCanonicalStore(uint256,uint256,uint256,(uint256[],uint256)[],"
    "((uint256,uint256,uint256)[],uint256[],uint256[]))"
)
TRANSACT_PACKED_SIGNATURE = (
    "transactPacked(uint256,uint256,uint256,(uint256[],uint256)[],"
    "((uint256,uint256,uint256)[],bytes,bytes))"
)
TRANSACT_COMPACT_SIGNATURE = "transactCompact(bytes)"
TRANSACT_QUADRATIC_SIGNATURE = "transactQuadratic(uint256,uint256,uint256,(uint256[],uint256)[])"
TRANSACT_QUADRATIC_STORE_SIGNATURE = "transactQuadraticStore(uint256,uint256,uint256,(uint256[],uint256)[])"
TRANSACT_QUADRATIC_PROFILED_SIGNATURE = "transactQuadraticProfiled(uint256,uint256,uint256,(uint256[],uint256)[])"
REFERENCE_TOPICS = {
    "register": "0x0d063c6022bff16d09991a9f91882ffa112f5fb2529136f65eb4c77bbd047e43",
    "transact": "0x86559b261f764dc20c2854d114ba3f02f1c4576cf628b6f6a7607d68cd8f79b1",
    "transact_canonical": "0x86559b261f764dc20c2854d114ba3f02f1c4576cf628b6f6a7607d68cd8f79b1",
    "transact_canonical_store": "0x86559b261f764dc20c2854d114ba3f02f1c4576cf628b6f6a7607d68cd8f79b1",
    "transact_compact": "0x86559b261f764dc20c2854d114ba3f02f1c4576cf628b6f6a7607d68cd8f79b1",
    "transact_profiled": "0x86559b261f764dc20c2854d114ba3f02f1c4576cf628b6f6a7607d68cd8f79b1",
    "transact_packed": "0x86559b261f764dc20c2854d114ba3f02f1c4576cf628b6f6a7607d68cd8f79b1",
    "transact_quadratic": "0x86559b261f764dc20c2854d114ba3f02f1c4576cf628b6f6a7607d68cd8f79b1",
    "transact_quadratic_store": "0x86559b261f764dc20c2854d114ba3f02f1c4576cf628b6f6a7607d68cd8f79b1",
    "transact_quadratic_profiled": "0x86559b261f764dc20c2854d114ba3f02f1c4576cf628b6f6a7607d68cd8f79b1",
    "seed_pay": "0x86559b261f764dc20c2854d114ba3f02f1c4576cf628b6f6a7607d68cd8f79b1",
}
GAS_PROFILE_TOPIC = "0x54e5d3f2b88255db18e37d48b45d91dda6426997834d672f663ba484cb5424e0"


@dataclass(frozen=True, slots=True)
class TransactionResult:
    operation: str
    transaction_hash: str | None
    status: bool
    gas_used: int
    block_number: int | None
    block_timestamp: int | None
    event_reference_id: int | None
    rpc_started_at: str
    submitted_at: str
    included_at: str | None
    finalized_at: str | None
    revert_cause: str | None
    gas_profile: dict[str, object] | None = None

    @property
    def wasted_gas(self) -> int:
        return self.gas_used if not self.status else 0

    def to_dict(self) -> dict[str, object]:
        return {**asdict(self), "wasted_gas": self.wasted_gas}


@dataclass(frozen=True, slots=True)
class ReceiptView:
    sender_agent: int
    receiver_agent: int
    amount: int
    deadline: int
    sender_resolved: bool
    receiver_resolved: bool
    finalized: bool
    exists: bool
    kind: str
    trust_root_agent: int = 0


@dataclass(frozen=True, slots=True)
class EdgeView:
    available: int
    reserved: int
    total: int
    exists: bool


class CastBackend:
    def __init__(
        self,
        rpc_url: str,
        trustrep_address: str,
        asset_token_address: str,
        *,
        cast_bin: str = "cast",
        confirmations: int = 1,
        gas_limit: int = 10_000_000,
        cwd: str | Path | None = None,
    ) -> None:
        if confirmations <= 0 or gas_limit <= 0:
            raise ValueError("confirmations and gas_limit must be positive")
        self.rpc_url = rpc_url
        self.trustrep_address = trustrep_address
        self.asset_token_address = asset_token_address
        self.cast_bin = cast_bin
        self.confirmations = confirmations
        self.gas_limit = gas_limit
        self.cwd = str(cwd) if cwd is not None else None
        self.rpc = JsonRpcClient(rpc_url)

    def register(self, private_key: str, metadata_uri: str) -> tuple[int, TransactionResult]:
        result = self._send(
            "register", private_key, self.trustrep_address, "register(string)", [metadata_uri]
        )
        if result.status and result.event_reference_id is None:
            raise RuntimeError("successful registration emitted no AgentRegistered event")
        return result.event_reference_id or 0, result

    def initialize_trust_roots(
        self,
        private_key: str,
        roots: Sequence[int],
        providers: Sequence[int],
        capacities: Sequence[int],
    ) -> TransactionResult:
        if not roots or len(roots) != len(providers) or len(roots) != len(capacities):
            raise ValueError("TrustRoot setup arrays must be nonempty and have equal lengths")
        return self._send(
            "initialize_trust_roots",
            private_key,
            self.trustrep_address,
            "initializeTrustRoots(uint256[],uint256[],uint256[])",
            [
                "[" + ",".join(str(value) for value in roots) + "]",
                "[" + ",".join(str(value) for value in providers) + "]",
                "[" + ",".join(str(value) for value in capacities) + "]",
            ],
        )

    def approve(self, private_key: str, amount: int, spender: str | None = None) -> TransactionResult:
        return self._send(
            "approve",
            private_key,
            self.asset_token_address,
            "approve(address,uint256)",
            [spender or self.trustrep_address, str(amount)],
        )

    def add_provider_join_budget(
        self, private_key: str, trust_root_agent: int, amount: int
    ) -> TransactionResult:
        if amount <= 0:
            raise ValueError("provider-join budget must be positive")
        return self._send(
            "add_provider_join_budget",
            private_key,
            self.trustrep_address,
            "addProviderJoinBudget(uint256,uint256)",
            [str(trust_root_agent), str(amount)],
        )

    def join_provider(
        self, private_key: str, provider_agent: int, trust_root_agent: int, amount: int
    ) -> TransactionResult:
        if amount <= 0:
            raise ValueError("provider joining fee must be positive")
        return self._send(
            "join_provider",
            private_key,
            self.trustrep_address,
            "joinProvider(uint256,uint256,uint256)",
            [str(provider_agent), str(trust_root_agent), str(amount)],
        )

    def transfer_asset(self, private_key: str, recipient: str, amount: int) -> TransactionResult:
        return self._send(
            "transfer_asset",
            private_key,
            self.asset_token_address,
            "transfer(address,uint256)",
            [recipient, str(amount)],
        )

    def transfer_from_asset(self, private_key: str, owner: str, recipient: str, amount: int) -> TransactionResult:
        return self._send(
            "transfer_from_asset",
            private_key,
            self.asset_token_address,
            "transferFrom(address,address,uint256)",
            [owner, recipient, str(amount)],
        )

    def transfer_native(self, private_key: str, recipient: str, amount_wei: int) -> TransactionResult:
        if amount_wei <= 0:
            raise ValueError("native transfer amount must be positive")
        return self._send("transfer_native", private_key, recipient, None, (), value_wei=amount_wei)

    def send_contract(self, private_key: str, address: str, signature: str, arguments: Sequence[str], operation: str) -> TransactionResult:
        return self._send(operation, private_key, address, signature, arguments)

    def seed_pay(
        self,
        private_key: str,
        sender_agent: int,
        trust_root_agent: int,
        receiver_agent: int,
        amount: int,
    ) -> TransactionResult:
        return self._send(
            "seed_pay",
            private_key,
            self.trustrep_address,
            "seedPay(uint256,uint256,uint256,uint256)",
            [str(sender_agent), str(trust_root_agent), str(receiver_agent), str(amount)],
        )

    def transact(
        self,
        private_key: str,
        sender_agent: int,
        receiver_agent: int,
        amount: int,
        paths: Sequence[RoutePath],
        witness: RouteWitness,
    ) -> TransactionResult:
        route = encode_compact_route(sender_agent, receiver_agent, amount, paths, witness)
        return self._send(
            "transact_compact",
            private_key,
            self.trustrep_address,
            TRANSACT_COMPACT_SIGNATURE,
            ["0x" + route.hex()],
        )

    def transact_canonical(
        self,
        private_key: str,
        sender_agent: int,
        receiver_agent: int,
        amount: int,
        paths: Sequence[RoutePath],
        witness: RouteWitness,
    ) -> TransactionResult:
        path_argument = "[" + ",".join(
            f"([{','.join(str(node) for node in path.nodes)}],{path.amount})" for path in paths
        ) + "]"
        return self._send(
            "transact_canonical",
            private_key,
            self.trustrep_address,
            TRANSACT_SIGNATURE,
            [
                str(sender_agent),
                str(receiver_agent),
                str(amount),
                path_argument,
                witness.cast_argument(),
            ],
        )

    def transact_profiled(
        self,
        private_key: str,
        sender_agent: int,
        receiver_agent: int,
        amount: int,
        paths: Sequence[RoutePath],
        witness: RouteWitness,
    ) -> TransactionResult:
        path_argument = "[" + ",".join(
            f"([{','.join(str(node) for node in path.nodes)}],{path.amount})" for path in paths
        ) + "]"
        return self._send(
            "transact_profiled",
            private_key,
            self.trustrep_address,
            TRANSACT_PROFILED_SIGNATURE,
            [
                str(sender_agent),
                str(receiver_agent),
                str(amount),
                path_argument,
                witness.cast_argument(),
            ],
        )

    def transact_canonical_store(
        self,
        private_key: str,
        sender_agent: int,
        receiver_agent: int,
        amount: int,
        paths: Sequence[RoutePath],
        witness: RouteWitness,
    ) -> TransactionResult:
        path_argument = "[" + ",".join(
            f"([{','.join(str(node) for node in path.nodes)}],{path.amount})" for path in paths
        ) + "]"
        return self._send(
            "transact_canonical_store",
            private_key,
            self.trustrep_address,
            TRANSACT_CANONICAL_STORE_SIGNATURE,
            [
                str(sender_agent),
                str(receiver_agent),
                str(amount),
                path_argument,
                witness.cast_argument(),
            ],
        )

    def transact_packed(
        self,
        private_key: str,
        sender_agent: int,
        receiver_agent: int,
        amount: int,
        paths: Sequence[RoutePath],
        witness: RouteWitness,
    ) -> TransactionResult:
        path_argument = "[" + ",".join(
            f"([{','.join(str(node) for node in path.nodes)}],{path.amount})" for path in paths
        ) + "]"
        return self._send(
            "transact_packed",
            private_key,
            self.trustrep_address,
            TRANSACT_PACKED_SIGNATURE,
            [
                str(sender_agent),
                str(receiver_agent),
                str(amount),
                path_argument,
                witness.packed_cast_argument(),
            ],
        )

    def transact_quadratic(
        self,
        private_key: str,
        sender_agent: int,
        receiver_agent: int,
        amount: int,
        paths: Sequence[RoutePath],
    ) -> TransactionResult:
        path_argument = "[" + ",".join(
            f"([{','.join(str(node) for node in path.nodes)}],{path.amount})" for path in paths
        ) + "]"
        return self._send(
            "transact_quadratic",
            private_key,
            self.trustrep_address,
            TRANSACT_QUADRATIC_SIGNATURE,
            [str(sender_agent), str(receiver_agent), str(amount), path_argument],
        )

    def transact_quadratic_store(
        self,
        private_key: str,
        sender_agent: int,
        receiver_agent: int,
        amount: int,
        paths: Sequence[RoutePath],
    ) -> TransactionResult:
        path_argument = "[" + ",".join(
            f"([{','.join(str(node) for node in path.nodes)}],{path.amount})" for path in paths
        ) + "]"
        return self._send(
            "transact_quadratic_store",
            private_key,
            self.trustrep_address,
            TRANSACT_QUADRATIC_STORE_SIGNATURE,
            [str(sender_agent), str(receiver_agent), str(amount), path_argument],
        )

    def transact_quadratic_profiled(
        self,
        private_key: str,
        sender_agent: int,
        receiver_agent: int,
        amount: int,
        paths: Sequence[RoutePath],
    ) -> TransactionResult:
        path_argument = "[" + ",".join(
            f"([{','.join(str(node) for node in path.nodes)}],{path.amount})" for path in paths
        ) + "]"
        return self._send(
            "transact_quadratic_profiled",
            private_key,
            self.trustrep_address,
            TRANSACT_QUADRATIC_PROFILED_SIGNATURE,
            [str(sender_agent), str(receiver_agent), str(amount), path_argument],
        )

    def feedback(
        self,
        private_key: str,
        transaction_id: int,
        role: str,
        score: str,
        load_witness: bytes | None = None,
    ) -> TransactionResult:
        roles = {"sender": 0, "receiver": 1}
        scores = {"positive": 0, "neutral": 1, "negative": 2}
        try:
            role_value = roles[role.lower()]
            score_value = scores[score.lower()]
        except KeyError as exc:
            raise ValueError("unknown feedback role or score") from exc
        witness = load_witness or b""
        return self._send(
            f"feedback_{role.lower()}",
            private_key,
            self.trustrep_address,
            "feedback(uint256,uint8,uint8,bytes)",
            [str(transaction_id), str(role_value), str(score_value), "0x" + witness.hex()],
        )

    def resolve(
        self, private_key: str, transaction_id: int, role: str, load_witness: bytes = b""
    ) -> TransactionResult:
        roles = {"sender": 0, "receiver": 1}
        try:
            role_value = roles[role.lower()]
        except KeyError as exc:
            raise ValueError("unknown feedback role") from exc
        return self._send(
            f"resolve_{role.lower()}",
            private_key,
            self.trustrep_address,
            "resolve(uint256,uint8,bytes)",
            [str(transaction_id), str(role_value), "0x" + load_witness.hex()],
        )

    def resolve_batch(
        self,
        private_key: str,
        transaction_ids: Sequence[int],
        roles: Sequence[str],
        load_witnesses: Sequence[bytes],
    ) -> TransactionResult:
        if len(transaction_ids) != len(roles) or len(transaction_ids) != len(load_witnesses):
            raise ValueError("one role and route-load witness are required per resolution")
        role_values = {"sender": 0, "receiver": 1}
        try:
            encoded_roles = [role_values[role.lower()] for role in roles]
        except KeyError as exc:
            raise ValueError("unknown feedback role") from exc
        argument = "[" + ",".join(str(value) for value in transaction_ids) + "]"
        role_argument = "[" + ",".join(str(value) for value in encoded_roles) + "]"
        witness_argument = "[" + ",".join("0x" + value.hex() for value in load_witnesses) + "]"
        return self._send(
            "resolve_batch",
            private_key,
            self.trustrep_address,
            "resolveBatch(uint256[],uint8[],bytes[])",
            [argument, role_argument, witness_argument],
        )

    def next_transaction_id(self) -> int:
        return self._call_uint(self.trustrep_address, "nextTransactionId()(uint256)")

    def asset_balance(self, account: str) -> int:
        return self._call_uint(self.asset_token_address, "balanceOf(address)(uint256)", [account])

    def max_resolution_batch(self) -> int:
        return self._call_uint(self.trustrep_address, "MAX_RESOLUTION_BATCH()(uint256)")

    def call_uint_contract(self, address: str, signature: str, arguments: Sequence[str] = ()) -> int:
        return self._call_uint(address, signature, arguments)

    def receipt(self, transaction_id: int) -> ReceiptView:
        values = self._call_values(
            self.trustrep_address,
            "receipts(uint256)(uint256,uint256,uint256,uint256,bool,bool,bool,bool)",
            [str(transaction_id)],
        )
        if len(values) != 8:
            raise RuntimeError("malformed receipts response")
        kind_value = self._call_uint(
            self.trustrep_address, "getReceiptKind(uint256)(uint8)", [str(transaction_id)]
        )
        trust_root_agent = self._call_uint(
            self.trustrep_address, "getReceiptTrustRoot(uint256)(uint256)", [str(transaction_id)]
        )
        return ReceiptView(
            int(values[0]),
            int(values[1]),
            int(values[2]),
            int(values[3]),
            _parse_bool(values[4]),
            _parse_bool(values[5]),
            _parse_bool(values[6]),
            _parse_bool(values[7]),
            "seed" if kind_value == 1 else "routed",
            trust_root_agent,
        )

    def edge(self, from_agent: int, to_agent: int) -> EdgeView:
        values = self._call_values(
            self.trustrep_address,
            "getEdge(uint256,uint256)(uint256,uint256,uint256,bool)",
            [str(from_agent), str(to_agent)],
        )
        if len(values) != 4:
            raise RuntimeError("malformed getEdge response")
        return EdgeView(
            int(values[0]),
            int(values[1]),
            int(values[2]),
            _parse_bool(values[3]),
        )

    def block_timestamp(self) -> int:
        return int(str(self.rpc.block("latest")["timestamp"]), 16)

    def increase_time(self, seconds: int) -> None:
        if seconds < 0:
            raise ValueError("seconds must be nonnegative")
        self.rpc.call("evm_increaseTime", [seconds])
        self.rpc.call("evm_mine", [])

    def _call_uint(self, address: str, signature: str, arguments: Sequence[str] = ()) -> int:
        values = self._call_values(address, signature, arguments)
        if len(values) != 1:
            raise RuntimeError(f"malformed response for {signature}")
        return int(values[0])

    def _call_values(self, address: str, signature: str, arguments: Sequence[str]) -> list[str]:
        command = [
            self.cast_bin,
            "call",
            "--rpc-url",
            self.rpc_url,
            address,
            signature,
            *arguments,
        ]
        completed = subprocess.run(
            command, cwd=self.cwd, text=True, capture_output=True, check=False
        )
        if completed.returncode:
            raise RuntimeError(completed.stderr.strip() or completed.stdout.strip())
        return [
            _strip_cast_annotation(line)
            for line in completed.stdout.splitlines()
            if line.strip()
        ]

    def _send(
        self,
        operation: str,
        private_key: str,
        address: str,
        signature: str | None,
        arguments: Sequence[str],
        *,
        value_wei: int | None = None,
    ) -> TransactionResult:
        rpc_started_at = _now()
        command = [
            self.cast_bin,
            "send",
            "--async",
            "--rpc-url",
            self.rpc_url,
            "--private-key",
            private_key,
            "--gas-limit",
            str(self.gas_limit),
        ]
        if value_wei is not None:
            command.extend(["--value", f"{value_wei}wei"])
        command.append(address)
        if signature is not None:
            command.extend([signature, *arguments])
        completed = subprocess.run(
            command, cwd=self.cwd, text=True, capture_output=True, check=False
        )
        submitted_at = _now()
        if completed.returncode:
            reason = completed.stderr.strip() or completed.stdout.strip() or "submission failed"
            return TransactionResult(
                operation,
                None,
                False,
                0,
                None,
                None,
                None,
                rpc_started_at,
                submitted_at,
                None,
                None,
                reason,
            )
        transaction_hash = completed.stdout.strip().splitlines()[-1]
        first_receipt = self._receipt(transaction_hash, confirmations=1)
        included_at = _now()
        final_receipt = first_receipt
        if self.confirmations > 1:
            final_receipt = self._receipt(transaction_hash, confirmations=self.confirmations)
        finalized_at = _now()
        status = _quantity(final_receipt["status"]) == 1
        revert_cause = None if status else self._diagnose_revert(transaction_hash)
        return TransactionResult(
            operation=operation,
            transaction_hash=transaction_hash,
            status=status,
            gas_used=_quantity(final_receipt["gasUsed"]),
            block_number=_quantity(final_receipt["blockNumber"]),
            block_timestamp=(
                _quantity(final_receipt["blockTimestamp"])
                if final_receipt.get("blockTimestamp") is not None
                else None
            ),
            event_reference_id=self._event_reference_id(final_receipt, operation),
            rpc_started_at=rpc_started_at,
            submitted_at=submitted_at,
            included_at=included_at,
            finalized_at=finalized_at,
            revert_cause=revert_cause,
            gas_profile=_gas_profile(final_receipt, self.trustrep_address),
        )

    def _receipt(self, transaction_hash: str, *, confirmations: int) -> dict[str, object]:
        command = [
            self.cast_bin,
            "receipt",
            "--json",
            "--confirmations",
            str(confirmations),
            "--rpc-url",
            self.rpc_url,
            transaction_hash,
        ]
        completed = subprocess.run(
            command, cwd=self.cwd, text=True, capture_output=True, check=False
        )
        if completed.returncode:
            raise RuntimeError(completed.stderr.strip() or completed.stdout.strip())
        return json.loads(completed.stdout)

    def _diagnose_revert(self, transaction_hash: str) -> str:
        command = [
            self.cast_bin,
            "run",
            "--quick",
            "--with-local-artifacts",
            "--rpc-url",
            self.rpc_url,
            transaction_hash,
        ]
        completed = subprocess.run(
            command, cwd=self.cwd, text=True, capture_output=True, check=False
        )
        output = (completed.stdout + "\n" + completed.stderr).strip()
        for line in reversed(output.splitlines()):
            if "revert" in line.lower() or "error" in line.lower():
                return line.strip()
        return output[-1_000:] or "transaction reverted"

    def _event_reference_id(
        self, receipt: dict[str, object], operation: str
    ) -> int | None:
        expected_topic = REFERENCE_TOPICS.get(operation)
        if expected_topic is None:
            return None
        for log in receipt.get("logs", []):
            if not isinstance(log, dict):
                continue
            if str(log.get("address", "")).lower() != self.trustrep_address.lower():
                continue
            topics = log.get("topics", [])
            if (
                isinstance(topics, list)
                and len(topics) > 1
                and str(topics[0]).lower() == expected_topic
            ):
                return int(str(topics[1]), 16)
        return None


def _strip_cast_annotation(value: str) -> str:
    return value.strip().split(" ", 1)[0]


def _parse_bool(value: str) -> bool:
    lowered = value.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    raise ValueError(f"invalid boolean: {value}")


def _quantity(value: object) -> int:
    text = str(value)
    return int(text, 16) if text.startswith("0x") else int(text)


def _gas_profile(receipt: dict[str, object], trustrep_address: str) -> dict[str, object] | None:
    for log in receipt.get("logs", []):
        if not isinstance(log, dict) or str(log.get("address", "")).lower() != trustrep_address.lower():
            continue
        topics = log.get("topics", [])
        if not isinstance(topics, list) or len(topics) != 2 or str(topics[0]).lower() != GAS_PROFILE_TOPIC:
            continue
        data = str(log.get("data", "0x"))
        if not data.startswith("0x") or len(data[2:]) != 7 * 64:
            continue
        values = [int(data[2 + offset : 2 + offset + 64], 16) for offset in range(0, 7 * 64, 64)]
        names = (
            "gas_start",
            "gas_after_headers",
            "gas_after_route_validation",
            "gas_after_receipt",
            "gas_after_edge_updates",
            "gas_after_token_transfer",
            "gas_after_admission_event",
        )
        checkpoints = dict(zip(names, values))
        phase_order = (
            ("headers", "gas_start", "gas_after_headers"),
            ("route_validation", "gas_after_headers", "gas_after_route_validation"),
            ("receipt_storage", "gas_after_route_validation", "gas_after_receipt"),
            ("edge_updates_and_receipt_loads", "gas_after_receipt", "gas_after_edge_updates"),
            ("token_transfer", "gas_after_edge_updates", "gas_after_token_transfer"),
            ("admission_event", "gas_after_token_transfer", "gas_after_admission_event"),
        )
        phases = {
            name: checkpoints[start] - checkpoints[end] for name, start, end in phase_order
        }
        return {
            "transaction_id": int(str(topics[1]), 16),
            "checkpoints": checkpoints,
            "phase_gas": phases,
            "profile_event_excluded": True,
        }
    return None


def _now() -> str:
    return datetime.now(UTC).isoformat()
