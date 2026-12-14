#!/usr/bin/env python3
"""Filter owner interaction transactions to those supported by reputation feedback usage."""

from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal, getcontext
import json
from pathlib import Path
import sys
from typing import Any

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from dataset.scripts.download_agent_owner_interactions import ZERO_ADDRESS
    from dataset.scripts.download_contract_transactions import _coerce_int, _normalize_address
else:
    from dataset.scripts.download_agent_owner_interactions import ZERO_ADDRESS
    from dataset.scripts.download_contract_transactions import _coerce_int, _normalize_address

DEFAULT_INTERACTIONS_INPUT = "agent_owner_interactions.json"
DEFAULT_CONTRACT_TRANSACTIONS_INPUT = "contract_transactions.json"
DEFAULT_FILTERED_OUTPUT = "agent_usage_interactions.json"
DEFAULT_GRAPH_OUTPUT = "agent_usage_interaction_graph.json"
REPUTATION_REGISTRY_ADDRESS = "0x8004baa17c55a88189ae136b182e5fda19de9b63"
GIVE_FEEDBACK_METHOD_ID = "0x3c036a7e"
WEI_PER_ETH = Decimal("1000000000000000000")

getcontext().prec = 50


@dataclass(frozen=True, order=True)
class OwnershipInterval:
    agent_id: int
    owner: str
    start_block: int
    start_transaction_index: int
    end_block: int | None
    end_transaction_index: int | None


def _load_json(path: str) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _save_json(path: str, payload: Any) -> None:
    output = Path(path)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")


def _parse_ownership_intervals(payload: dict[str, Any]) -> list[OwnershipInterval]:
    intervals: list[OwnershipInterval] = []
    for item in payload.get("ownership_intervals", []):
        intervals.append(
            OwnershipInterval(
                agent_id=int(item["agent_id"]),
                owner=str(item["owner"]).lower(),
                start_block=int(item["start_block"]),
                start_transaction_index=int(item["start_transaction_index"]),
                end_block=None if item["end_block"] is None else int(item["end_block"]),
                end_transaction_index=None if item["end_transaction_index"] is None else int(item["end_transaction_index"]),
            )
        )
    return intervals


def _agent_owner_at(
    intervals_by_agent: dict[int, list[OwnershipInterval]],
    agent_id: int,
    block_number: int,
    transaction_index: int,
) -> str | None:
    intervals = intervals_by_agent.get(agent_id, [])
    for interval in intervals:
        if (block_number, transaction_index) < (interval.start_block, interval.start_transaction_index):
            continue
        if interval.end_block is not None and (block_number, transaction_index) >= (
            interval.end_block,
            interval.end_transaction_index or 0,
        ):
            continue
        return interval.owner
    return None


def _decode_give_feedback_agent_id(input_data: str | None) -> int | None:
    if not isinstance(input_data, str):
        return None
    normalized = input_data.lower()
    if not normalized.startswith(GIVE_FEEDBACK_METHOD_ID):
        return None
    body = normalized[10:]
    if len(body) < 64:
        return None
    return int(body[:64], 16)


def _build_sender_to_receivers_index(
    contract_transactions_payload: dict[str, Any],
    intervals_by_agent: dict[int, list[OwnershipInterval]],
) -> tuple[dict[str, set[str]], dict[tuple[str, str], set[int]], list[dict[str, Any]]]:
    sender_to_receivers: dict[str, set[str]] = defaultdict(set)
    sender_receiver_agent_ids: dict[tuple[str, str], set[int]] = defaultdict(set)
    matched_feedback_txs: list[dict[str, Any]] = []

    for tx in contract_transactions_payload.get("transactions", []):
        sender = _normalize_address(tx.get("from"))
        receiver = _normalize_address(tx.get("to"))
        if sender is None or receiver != REPUTATION_REGISTRY_ADDRESS:
            continue
        if str(tx.get("methodId", "")).lower() != GIVE_FEEDBACK_METHOD_ID:
            continue
        agent_id = _decode_give_feedback_agent_id(tx.get("input"))
        if agent_id is None:
            continue
        owner = _agent_owner_at(
            intervals_by_agent,
            agent_id=agent_id,
            block_number=_coerce_int(tx.get("blockNumber")) or 0,
            transaction_index=_coerce_int(tx.get("transactionIndex")) or 0,
        )
        if owner is None or owner == ZERO_ADDRESS:
            continue
        sender_to_receivers[sender].add(owner)
        sender_receiver_agent_ids[(sender, owner)].add(agent_id)
        matched_feedback_txs.append(
            {
                "transaction_hash": tx.get("hash"),
                "sender": sender,
                "receiver": owner,
                "agent_id": agent_id,
                "block_number": _coerce_int(tx.get("blockNumber")) or 0,
                "transaction_index": _coerce_int(tx.get("transactionIndex")) or 0,
            }
        )

    return sender_to_receivers, sender_receiver_agent_ids, matched_feedback_txs


def filter_agent_usage_interactions(
    interactions_payload: dict[str, Any],
    contract_transactions_payload: dict[str, Any],
) -> dict[str, Any]:
    ownership_intervals = _parse_ownership_intervals(interactions_payload)
    intervals_by_agent: dict[int, list[OwnershipInterval]] = defaultdict(list)
    owner_to_agent_ids: dict[str, set[int]] = defaultdict(set)

    for interval in ownership_intervals:
        intervals_by_agent[interval.agent_id].append(interval)
        owner_to_agent_ids[interval.owner].add(interval.agent_id)
    for interval_list in intervals_by_agent.values():
        interval_list.sort(key=lambda item: (item.start_block, item.start_transaction_index))

    sender_to_receivers, sender_receiver_agent_ids, matched_feedback_txs = _build_sender_to_receivers_index(
        contract_transactions_payload,
        intervals_by_agent,
    )

    filtered_interactions: list[dict[str, Any]] = []
    for record in interactions_payload.get("interactions", []):
        source = _normalize_address(record.get("source"))
        target = _normalize_address(record.get("target"))
        if source is None or target is None:
            continue
        if target not in owner_to_agent_ids:
            continue
        if target not in sender_to_receivers.get(source, set()):
            continue

        related_agent_ids = sorted(sender_receiver_agent_ids[(source, target)])
        filtered_interactions.append(
            {
                **record,
                "source": source,
                "target": target,
                "from": _normalize_address(record.get("from")),
                "to": _normalize_address(record.get("to")),
                "matched_feedback_agent_ids": related_agent_ids,
            }
        )

    graph = build_agent_usage_graph(filtered_interactions, owner_to_agent_ids)
    return {
        "source": "filtered-agent-usage-interactions",
        "filters": {
            "receiver_must_own_registered_agent": True,
            "sender_must_have_giveFeedback_to_receiver_owned_agent": True,
            "reputation_registry_address": REPUTATION_REGISTRY_ADDRESS,
            "method_id": GIVE_FEEDBACK_METHOD_ID,
        },
        "matched_feedback_transaction_count": len(matched_feedback_txs),
        "filtered_interaction_count": len(filtered_interactions),
        "matched_feedback_transactions": matched_feedback_txs,
        "interactions": filtered_interactions,
        "graph": graph,
    }


def build_agent_usage_graph(
    interactions: list[dict[str, Any]],
    owner_to_agent_ids: dict[str, set[int]],
) -> dict[str, Any]:
    vertices: dict[str, dict[str, Any]] = {}
    edges: dict[tuple[str, str], dict[str, Any]] = {}

    def ensure_vertex(address: str) -> None:
        if address in vertices:
            return
        agent_ids = sorted(owner_to_agent_ids.get(address, set()))
        vertices[address] = {
            "id": address,
            "is_agent_owner": bool(agent_ids),
            "agent_ids": agent_ids,
            "agent_count": len(agent_ids),
        }

    for record in interactions:
        source = str(record["source"])
        target = str(record["target"])
        ensure_vertex(source)
        ensure_vertex(target)
        value_wei = int(record.get("value_wei", 0) or 0)
        edge = edges.setdefault(
            (source, target),
            {
                "source": source,
                "target": target,
                "count": 0,
                "total_value_wei": 0,
                "transaction_hashes": [],
                "agent_ids": set(),
                "first_block": int(record.get("block_number", 0) or 0),
                "last_block": int(record.get("block_number", 0) or 0),
            },
        )
        edge["count"] += 1
        edge["total_value_wei"] += value_wei
        edge["transaction_hashes"].append(record.get("transaction_hash"))
        edge["agent_ids"].update(int(x) for x in record.get("matched_feedback_agent_ids", []))
        edge["first_block"] = min(edge["first_block"], int(record.get("block_number", 0) or 0))
        edge["last_block"] = max(edge["last_block"], int(record.get("block_number", 0) or 0))

    edge_list = []
    for edge in edges.values():
        total_value_eth = Decimal(edge["total_value_wei"]) / WEI_PER_ETH
        edge_list.append(
            {
                **edge,
                "agent_ids": sorted(edge["agent_ids"]),
                "total_value_eth": format(total_value_eth.normalize(), "f"),
                "weight": format(total_value_eth.normalize(), "f"),
            }
        )

    return {
        "vertex_count": len(vertices),
        "edge_count": len(edge_list),
        "vertices": sorted(vertices.values(), key=lambda item: item["id"]),
        "edges": sorted(edge_list, key=lambda item: (item["source"], item["target"])),
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Filter agent-owner interactions to directed transactions whose receiver owns registered agents "
            "and whose sender has matching giveFeedback calls to the reputation registry."
        )
    )
    parser.add_argument("--interactions", default=DEFAULT_INTERACTIONS_INPUT, help="Input agent owner interactions JSON")
    parser.add_argument(
        "--contract-transactions",
        default=DEFAULT_CONTRACT_TRANSACTIONS_INPUT,
        help="Input contract transactions JSON",
    )
    parser.add_argument("--output", default=DEFAULT_FILTERED_OUTPUT, help="Output filtered interactions JSON")
    parser.add_argument("--graph-output", default=DEFAULT_GRAPH_OUTPUT, help="Output graph JSON")
    args = parser.parse_args()

    interactions_payload = _load_json(args.interactions)
    contract_transactions_payload = _load_json(args.contract_transactions)
    payload = filter_agent_usage_interactions(interactions_payload, contract_transactions_payload)
    _save_json(args.output, payload)
    _save_json(args.graph_output, payload["graph"])
    print(
        f"Saved {payload['filtered_interaction_count']} filtered interactions and "
        f"{payload['graph']['edge_count']} graph edges"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
