"""Finality-aware TrustRep event indexer and deterministic snapshot support."""

from __future__ import annotations

import argparse
import json
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Mapping, Protocol

from offchain.graph import EdgeState, TrustGraph

from .rpc import JsonRpcClient, RpcError


EDGE_STATE_UPDATED_TOPIC = "0x7633fdfe30106b3ac12c265ab196afed1346d08e65dc246749fcfe03f3743fc3"
RECEIPT_LOAD_RECORDED_TOPIC = "0x1cf9b549aac24293111e47bb1d5f6eb720e758827dcd9989a5a49202a155810a"
GET_EDGE_SELECTOR = "73c7c9c9"
SNAPSHOT_VERSION = 3


class RpcLike(Protocol):
    def block_number(self) -> int: ...
    def chain_id(self) -> int: ...
    def block(self, block: str | int) -> dict[str, object]: ...
    def logs(
        self, *, address: str, topic0: str, from_block: int, to_block: int
    ) -> list[dict[str, object]]: ...
    def eth_call(self, *, to: str, data: str, block: int | str) -> str: ...


@dataclass(frozen=True, slots=True)
class IndexerMetrics:
    from_block: int
    to_block: int
    head_block: int
    lag_blocks: int
    logs_scanned: int
    edge_updates: int
    receipt_loads: int
    elapsed_seconds: float
    updates_per_second: float
    approximate_memory_bytes: int


@dataclass(frozen=True, slots=True)
class StateMismatch:
    source: int
    target: int
    indexed: EdgeState
    onchain: EdgeState | None


class TrustRepIndexer:
    def __init__(
        self,
        rpc: RpcLike,
        contract_address: str,
        deployment_block: int,
        *,
        confirmation_depth: int | None = 12,
        query_size: int = 5_000,
        graph: TrustGraph | None = None,
        last_processed_block: int | None = None,
        last_block_hash: str | None = None,
        chain_id: int | None = None,
        receipt_loads: Mapping[int, list[tuple[int, int, int]]] | None = None,
    ) -> None:
        if deployment_block < 0:
            raise ValueError("deployment_block must be nonnegative")
        if confirmation_depth is not None and confirmation_depth < 0:
            raise ValueError("confirmation_depth must be nonnegative or None")
        if query_size <= 0:
            raise ValueError("query_size must be positive")
        self.rpc = rpc
        self.contract_address = _normalize_address(contract_address)
        self.deployment_block = deployment_block
        self.confirmation_depth = confirmation_depth
        self.query_size = query_size
        self.graph = graph or TrustGraph()
        self.last_processed_block = (
            deployment_block - 1 if last_processed_block is None else last_processed_block
        )
        self.last_block_hash = last_block_hash
        self.chain_id = chain_id
        self.receipt_loads = {
            int(transaction_id): list(loads)
            for transaction_id, loads in (receipt_loads or {}).items()
        }

    def finalized_head(self) -> tuple[int, int]:
        latest = self.rpc.block_number()
        if self.confirmation_depth is None:
            finalized = self.rpc.block("finalized")
            return int(str(finalized["number"]), 16), latest
        return max(0, latest - self.confirmation_depth), latest

    def sync(
        self, *, target_block: int | None = None, check_contract: bool = False
    ) -> IndexerMetrics:
        started = time.perf_counter()
        if self.last_processed_block >= self.deployment_block and self.last_block_hash is not None:
            current_hash = str(self.rpc.block(self.last_processed_block)["hash"])
            if current_hash.lower() != self.last_block_hash.lower():
                raise RuntimeError("previously indexed finalized block was reorganized")
        safe_head, latest = self.finalized_head()
        if target_block is not None:
            if target_block > safe_head:
                raise ValueError(
                    f"target block {target_block} is not finalized; safe head is {safe_head}"
                )
            safe_head = target_block
        start_block = max(self.deployment_block, self.last_processed_block + 1)
        logs_scanned = 0
        edge_updates = 0
        receipt_loads = 0
        if safe_head >= start_block:
            cursor = start_block
            while cursor <= safe_head:
                chunk_end = min(safe_head, cursor + self.query_size - 1)
                edge_logs = self.rpc.logs(
                    address=self.contract_address,
                    topic0=EDGE_STATE_UPDATED_TOPIC,
                    from_block=cursor,
                    to_block=chunk_end,
                )
                load_logs = self.rpc.logs(
                    address=self.contract_address,
                    topic0=RECEIPT_LOAD_RECORDED_TOPIC,
                    from_block=cursor,
                    to_block=chunk_end,
                )
                logs = edge_logs + load_logs
                logs.sort(key=_log_position)
                logs_scanned += len(logs)
                for log in logs:
                    if bool(log.get("removed", False)):
                        continue
                    self.apply_log(log)
                    if str(log["topics"][0]).lower() == EDGE_STATE_UPDATED_TOPIC:
                        edge_updates += 1
                    else:
                        receipt_loads += 1
                cursor = chunk_end + 1
            self.last_processed_block = safe_head
            self.last_block_hash = str(self.rpc.block(safe_head)["hash"])
        if self.chain_id is None:
            self.chain_id = self.rpc.chain_id()
        if check_contract:
            mismatches = self.compare_contract_state(block=self.last_processed_block)
            if mismatches:
                first = mismatches[0]
                raise RuntimeError(
                    f"indexed state differs from getEdge for {first.source}->{first.target}"
                )
        elapsed = time.perf_counter() - started
        return IndexerMetrics(
            from_block=start_block,
            to_block=safe_head,
            head_block=latest,
            lag_blocks=max(0, latest - safe_head),
            logs_scanned=logs_scanned,
            edge_updates=edge_updates,
            receipt_loads=receipt_loads,
            elapsed_seconds=elapsed,
            updates_per_second=edge_updates / elapsed if elapsed else 0.0,
            approximate_memory_bytes=self.approximate_memory_bytes(),
        )

    def apply_log(self, log: Mapping[str, object]) -> None:
        address = _normalize_address(str(log.get("address", self.contract_address)))
        if address != self.contract_address:
            raise ValueError("log belongs to another contract")
        topics = log.get("topics")
        if not isinstance(topics, list) or len(topics) != 4:
            raise ValueError("malformed TrustRep event topics")
        topic0 = str(topics[0]).lower()
        if topic0 == RECEIPT_LOAD_RECORDED_TOPIC:
            transaction_id = _hex_int(str(topics[1]))
            source = _hex_int(str(topics[2]))
            target = _hex_int(str(topics[3]))
            words = _decode_words(str(log.get("data", "")))
            if len(words) != 1 or words[0] <= 0:
                raise ValueError("malformed ReceiptLoadRecorded data")
            loads = self.receipt_loads.setdefault(transaction_id, [])
            if loads and (source, target) <= (loads[-1][0], loads[-1][1]):
                raise ValueError("receipt loads are not strictly canonical")
            loads.append((source, target, words[0]))
            return
        if topic0 != EDGE_STATE_UPDATED_TOPIC:
            raise ValueError("unexpected event topic")
        source = _hex_int(str(topics[1]))
        target = _hex_int(str(topics[2]))
        words = _decode_words(str(log.get("data", "")))
        if len(words) != 4:
            raise ValueError("malformed EdgeStateUpdated data")
        available, reserved, total, _kind = words
        if total != available + reserved:
            raise ValueError("event violates total = available + reserved")
        self.graph.update_edge(
            source,
            target,
            EdgeState(available=available, reserved=reserved),
        )

    def compare_contract_state(self, *, block: int | None = None) -> list[StateMismatch]:
        query_block = self.last_processed_block if block is None else block
        mismatches: list[StateMismatch] = []
        for source, target, indexed in self.graph.edges():
            call_data = "0x" + GET_EDGE_SELECTOR + _uint_word(source) + _uint_word(target)
            raw = self.rpc.eth_call(to=self.contract_address, data=call_data, block=query_block)
            words = _decode_words(raw)
            if len(words) != 4:
                raise RpcError("getEdge returned malformed data")
            available, reserved, total, exists = words
            onchain = None
            if exists:
                if total != available + reserved:
                    raise RpcError("getEdge violated total = available + reserved")
                onchain = EdgeState(available, reserved)
            if onchain != indexed:
                mismatches.append(StateMismatch(source, target, indexed, onchain))
        return mismatches

    def approximate_memory_bytes(self) -> int:
        # Stable approximation suitable for comparing experiment runs across graph sizes.
        load_count = sum(len(loads) for loads in self.receipt_loads.values())
        return (
            256
            + len(self.graph) * 256
            + len(self.graph.nodes()) * 32
            + len(self.receipt_loads) * 72
            + load_count * 96
        )

    def receipt_witness(self, transaction_id: int) -> bytes | None:
        loads = self.receipt_loads.get(transaction_id)
        if not loads:
            return None
        if len(loads) > 0xFFFF:
            raise ValueError("receipt load count exceeds uint16")
        encoded = bytearray(len(loads).to_bytes(2, "big"))
        for source, target, amount in loads:
            encoded.extend(source.to_bytes(8, "big"))
            encoded.extend(target.to_bytes(8, "big"))
            encoded.extend(amount.to_bytes(16, "big"))
        return bytes(encoded)

    def snapshot(self) -> dict[str, object]:
        return {
            "version": SNAPSHOT_VERSION,
            "chain_id": self.chain_id,
            "contract_address": self.contract_address,
            "deployment_block": self.deployment_block,
            "confirmation_depth": self.confirmation_depth,
            "last_processed_block": self.last_processed_block,
            "last_block_hash": self.last_block_hash,
            "graph": self.graph.to_dict(),
            "receipt_loads": {
                str(transaction_id): [list(load) for load in loads]
                for transaction_id, loads in sorted(self.receipt_loads.items())
            },
        }

    def export_snapshot(self, path: str | Path) -> None:
        destination = Path(path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(
            json.dumps(self.snapshot(), sort_keys=True, separators=(",", ":")) + "\n",
            encoding="utf-8",
        )

    @classmethod
    def import_snapshot(cls, rpc: RpcLike, path: str | Path) -> "TrustRepIndexer":
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        if payload.get("version") not in (1, SNAPSHOT_VERSION):
            raise ValueError("unsupported snapshot version")
        indexer = cls(
            rpc,
            str(payload["contract_address"]),
            int(payload["deployment_block"]),
            confirmation_depth=payload.get("confirmation_depth"),
            graph=TrustGraph.from_dict(payload["graph"]),
            last_processed_block=int(payload["last_processed_block"]),
            last_block_hash=payload.get("last_block_hash"),
            chain_id=int(payload["chain_id"]) if payload.get("chain_id") is not None else None,
            receipt_loads={
                int(transaction_id): [tuple(int(value) for value in load) for load in loads]
                for transaction_id, loads in payload.get("receipt_loads", {}).items()
            },
        )
        if indexer.chain_id is not None and rpc.chain_id() != indexer.chain_id:
            raise ValueError("snapshot chain ID does not match RPC")
        if indexer.last_processed_block >= indexer.deployment_block:
            block = rpc.block(indexer.last_processed_block)
            if str(block["hash"]).lower() != str(indexer.last_block_hash).lower():
                raise ValueError("snapshot block hash does not match RPC")
        return indexer


def _normalize_address(address: str) -> str:
    value = address.lower()
    if not value.startswith("0x") or len(value) != 42:
        raise ValueError(f"invalid address: {address}")
    int(value[2:], 16)
    return value


def _hex_int(value: str) -> int:
    return int(value, 16)


def _uint_word(value: int) -> str:
    if value < 0 or value >= 1 << 256:
        raise ValueError("uint256 out of range")
    return f"{value:064x}"


def _decode_words(value: str) -> list[int]:
    if not value.startswith("0x"):
        raise ValueError("ABI data must be hexadecimal")
    body = value[2:]
    if len(body) % 64:
        raise ValueError("ABI data is not word aligned")
    return [int(body[offset : offset + 64], 16) for offset in range(0, len(body), 64)]


def _log_position(log: Mapping[str, object]) -> tuple[int, int, int]:
    return (
        _hex_int(str(log["blockNumber"])),
        _hex_int(str(log["transactionIndex"])),
        _hex_int(str(log["logIndex"])),
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rpc-url", required=True)
    parser.add_argument("--contract", required=True)
    parser.add_argument("--deployment-block", type=int, required=True)
    parser.add_argument("--snapshot", required=True)
    parser.add_argument("--confirmation-depth", type=int, default=12)
    parser.add_argument("--finalized-tag", action="store_true")
    parser.add_argument("--query-size", type=int, default=5_000)
    parser.add_argument("--check-state", action="store_true")
    args = parser.parse_args()

    rpc = JsonRpcClient(args.rpc_url)
    snapshot_path = Path(args.snapshot)
    if snapshot_path.exists():
        indexer = TrustRepIndexer.import_snapshot(rpc, snapshot_path)
    else:
        indexer = TrustRepIndexer(
            rpc,
            args.contract,
            args.deployment_block,
            confirmation_depth=None if args.finalized_tag else args.confirmation_depth,
            query_size=args.query_size,
        )
    metrics = indexer.sync(check_contract=args.check_state)
    indexer.export_snapshot(snapshot_path)
    print(json.dumps(asdict(metrics), sort_keys=True))


if __name__ == "__main__":
    main()
